// SPDX-License-Identifier: Apache-2.0
use heliopause_fs::{
    append, check, chmod, makedirs, parts_of, read, rename, rmdir, unlink, write, FsError,
    WriteOutcome, DEFAULT_DIR_MODE, DEFAULT_FILE_MODE, DEFAULT_READ_CAP,
};
use std::env;
use std::error::Error;
use std::fs;
use std::io;
use std::os::unix::fs::{symlink, MetadataExt};
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicU64, Ordering};

static TEST_SEQ: AtomicU64 = AtomicU64::new(0);

struct TempDir(PathBuf);

impl TempDir {
    fn new(label: &str) -> Self {
        let n = TEST_SEQ.fetch_add(1, Ordering::Relaxed);
        let path = env::temp_dir().join(format!("hp-fs-{label}-{}-{n}", std::process::id()));
        let _ = fs::remove_dir_all(&path);
        fs::create_dir_all(&path).expect("create tempdir");
        Self(path)
    }
}

impl Drop for TempDir {
    fn drop(&mut self) {
        let _ = fs::remove_dir_all(&self.0);
    }
}

#[test]
fn parts_of_refuses_traversal_absolute_and_invalid_segments() {
    for bad in [
        "",
        "/etc/passwd",
        "..",
        ".",
        "a/../b",
        "a/./b",
        "a//b",
        "a/",
        "/a",
        "a\\b",
        "a\0b",
    ] {
        assert!(
            parts_of(bad).unwrap_err().is_refused(),
            "expected Refused for {bad:?}"
        );
    }
    assert_eq!(parts_of("a/b/c.json").unwrap(), vec!["a", "b", "c.json"]);
}

#[test]
fn write_creates_owner_only_dirs_and_files_and_preserves_mode_on_replace() {
    let td = TempDir::new("modes");
    let root = td.0.join("lab");

    assert_eq!(
        write(&root, "nested/sub/token", b"first", None, false).unwrap(),
        WriteOutcome::Created
    );
    assert_eq!(
        fs::metadata(root.join("nested/sub")).unwrap().mode() & 0o777,
        DEFAULT_DIR_MODE
    );
    assert_eq!(
        fs::metadata(root.join("nested/sub/token")).unwrap().mode() & 0o777,
        DEFAULT_FILE_MODE
    );

    chmod(&root, "nested/sub/token", 0o640, false).unwrap();
    assert_eq!(
        write(&root, "nested/sub/token", b"second", None, false).unwrap(),
        WriteOutcome::Replaced
    );
    assert_eq!(
        read(&root, "nested/sub/token", DEFAULT_READ_CAP).unwrap(),
        Some(b"second".to_vec())
    );
    assert_eq!(
        fs::metadata(root.join("nested/sub/token")).unwrap().mode() & 0o777,
        0o640
    );

    let entries: Vec<_> = fs::read_dir(root.join("nested/sub"))
        .unwrap()
        .map(|e| e.unwrap().file_name().to_string_lossy().into_owned())
        .collect();
    assert_eq!(entries, vec!["token".to_string()]);
}

#[test]
fn refuses_symlink_directory_at_any_depth() {
    let td = TempDir::new("symdir");
    let (root, outside) = (td.0.join("lab"), td.0.join("outside"));
    fs::create_dir_all(&root).unwrap();
    fs::create_dir_all(&outside).unwrap();
    symlink(&outside, root.join("escape")).unwrap();

    assert!(write(&root, "escape/pwn.txt", b"no", None, false)
        .unwrap_err()
        .is_refused());
    assert!(!outside.join("pwn.txt").exists());
    assert!(read(&root, "escape/pwn.txt", DEFAULT_READ_CAP)
        .unwrap_err()
        .is_refused());
    assert!(check(&root, "escape", true).unwrap_err().is_refused());
    assert!(rmdir(&root, "escape").unwrap_err().is_refused());
    assert!(outside.exists());
}

#[test]
fn refuses_final_symlink_and_hard_link_on_read_write_append_chmod_unlink() {
    let td = TempDir::new("links");
    let (root, outside) = (td.0.join("lab"), td.0.join("outside.txt"));
    fs::create_dir_all(&root).unwrap();
    fs::write(&outside, b"secret").unwrap();

    symlink(&outside, root.join("sym.txt")).unwrap();
    fs::hard_link(&outside, root.join("hard.txt")).unwrap();

    for name in ["sym.txt", "hard.txt"] {
        assert!(read(&root, name, DEFAULT_READ_CAP)
            .unwrap_err()
            .is_refused());
        assert!(write(&root, name, b"x", None, false)
            .unwrap_err()
            .is_refused());
        assert!(append(&root, name, b"y", DEFAULT_FILE_MODE)
            .unwrap_err()
            .is_refused());
        assert!(chmod(&root, name, 0o600, false).unwrap_err().is_refused());
        assert!(unlink(&root, name).unwrap_err().is_refused());
    }
    assert_eq!(fs::read(&outside).unwrap(), b"secret");
}

#[test]
fn new_only_read_cap_append_rename_makedirs_and_cleanup() {
    let td = TempDir::new("ops");
    let root = td.0.join("lab");

    assert_eq!(
        makedirs(&root, "a/b", DEFAULT_DIR_MODE).unwrap(),
        vec!["a", "a/b"]
    );
    assert!(check(&root, "a/b", true).unwrap());
    assert!(!check(&root, "a/b/file.txt", false).unwrap());

    write(&root, "a/b/file.txt", b"hello", None, true).unwrap();
    assert_eq!(
        write(&root, "a/b/file.txt", b"nope", None, true)
            .unwrap_err()
            .io_kind(),
        Some(io::ErrorKind::AlreadyExists)
    );
    assert!(read(&root, "a/b/file.txt", 3).unwrap_err().is_refused());
    assert_eq!(read(&root, "a/b/missing.txt", 64).unwrap(), None);

    append(&root, "a/b/log.txt", b"line1\n", DEFAULT_FILE_MODE).unwrap();
    append(&root, "a/b/log.txt", b"line2\n", DEFAULT_FILE_MODE).unwrap();
    assert_eq!(
        read(&root, "a/b/log.txt", 1024).unwrap(),
        Some(b"line1\nline2\n".to_vec())
    );

    rename(&root, "a/b/file.txt", "a/b/moved.txt", false).unwrap();
    assert_eq!(read(&root, "a/b/file.txt", 64).unwrap(), None);
    assert_eq!(
        read(&root, "a/b/moved.txt", 64).unwrap(),
        Some(b"hello".to_vec())
    );
    assert_eq!(
        rename(&root, "a/b/log.txt", "a/b/moved.txt", false)
            .unwrap_err()
            .io_kind(),
        Some(io::ErrorKind::AlreadyExists)
    );

    unlink(&root, "a/b/moved.txt").unwrap();
    unlink(&root, "a/b/log.txt").unwrap();
    rmdir(&root, "a/b").unwrap();
    assert!(!check(&root, "a/b", true).unwrap());
}

#[test]
fn makedirs_and_check_refuse_symlink_directory() {
    let td = TempDir::new("check-symdir");
    let (root, outside) = (td.0.join("lab"), td.0.join("outside"));
    fs::create_dir_all(&root).unwrap();
    fs::create_dir_all(&outside).unwrap();
    symlink(&outside, root.join("escape")).unwrap();

    assert_eq!(
        makedirs(&root, "nested/sub", DEFAULT_DIR_MODE).unwrap(),
        vec!["nested", "nested/sub"]
    );
    assert_eq!(
        fs::metadata(root.join("nested/sub")).unwrap().mode() & 0o777,
        DEFAULT_DIR_MODE
    );
    assert!(check(&root, "nested/sub", true).unwrap());
    assert!(!check(&root, "nested/sub/missing", false).unwrap());
    assert!(check(&root, "escape", true).unwrap_err().is_refused());
    assert!(makedirs(&root, "escape/sub", DEFAULT_DIR_MODE)
        .unwrap_err()
        .is_refused());
}

#[test]
fn fs_error_source_and_root_mode_masking() {
    let io_err = FsError::io("x", io::Error::new(io::ErrorKind::NotFound, "gone"));
    assert!(io_err.source().is_some());
    assert!(FsError::refused("x", "no").source().is_none());
    let td = TempDir::new("root-mode");
    let root = td.0.join("fresh");
    makedirs(&root, "child", 0o1750).unwrap();
    assert_eq!(fs::metadata(&root).unwrap().mode() & 0o7777, 0o750);
}

#[test]
fn write_strips_special_bits_and_handles_long_filename() {
    let td = TempDir::new("special-long");
    let root = td.0.join("lab");
    write(&root, "target.txt", b"v1", None, false).unwrap();
    chmod(&root, "target.txt", 0o1644, false).unwrap();
    assert_eq!(
        fs::metadata(root.join("target.txt")).unwrap().mode() & 0o7777,
        0o1644
    );
    write(&root, "target.txt", b"v2", None, false).unwrap();
    assert_eq!(
        fs::metadata(root.join("target.txt")).unwrap().mode() & 0o7777,
        0o644
    );

    let long_name = "a".repeat(230);
    assert_eq!(
        write(&root, &long_name, b"ok", None, true).unwrap(),
        WriteOutcome::Created
    );
    assert_eq!(
        read(&root, &long_name, DEFAULT_READ_CAP).unwrap(),
        Some(b"ok".to_vec())
    );
}

#[test]
fn rename_atomic_non_clobber_and_refuses_link_dest_on_replace() {
    let td = TempDir::new("rename-sec");
    let (root, outside) = (td.0.join("lab"), td.0.join("outside.txt"));
    makedirs(&root, "dst", DEFAULT_DIR_MODE).unwrap();
    fs::write(&outside, b"keep").unwrap();
    write(&root, "src.txt", b"new", None, true).unwrap();
    write(&root, "existing.txt", b"old", None, true).unwrap();
    symlink(&outside, root.join("sym.txt")).unwrap();
    fs::hard_link(&outside, root.join("hard.txt")).unwrap();

    assert_eq!(
        rename(&root, "src.txt", "existing.txt", false)
            .unwrap_err()
            .io_kind(),
        Some(io::ErrorKind::AlreadyExists)
    );
    assert_eq!(
        read(&root, "existing.txt", 64).unwrap(),
        Some(b"old".to_vec())
    );
    assert_eq!(read(&root, "src.txt", 64).unwrap(), Some(b"new".to_vec()));
    assert!(rename(&root, "src.txt", "sym.txt", true)
        .unwrap_err()
        .is_refused());
    assert!(rename(&root, "src.txt", "hard.txt", true)
        .unwrap_err()
        .is_refused());
    assert_eq!(fs::read(&outside).unwrap(), b"keep");

    let src_meta = fs::symlink_metadata(root.join("src.txt")).unwrap();
    rename(&root, "src.txt", "dst/moved.txt", false).unwrap();
    let dst_meta = fs::symlink_metadata(root.join("dst/moved.txt")).unwrap();
    assert_eq!(
        (dst_meta.dev(), dst_meta.ino(), dst_meta.nlink()),
        (src_meta.dev(), src_meta.ino(), 1)
    );
    assert_eq!(read(&root, "src.txt", 64).unwrap(), None);
    assert_eq!(
        read(&root, "dst/moved.txt", 64).unwrap(),
        Some(b"new".to_vec())
    );
    assert!(rename(&root, "sym.txt", "dst/from_sym.txt", false)
        .unwrap_err()
        .is_refused());
    assert!(!root.join("dst/from_sym.txt").exists());
    assert_eq!(fs::read(&outside).unwrap(), b"keep");
    rename(&root, "dst/moved.txt", "existing.txt", true).unwrap();
    assert_eq!(
        read(&root, "existing.txt", 64).unwrap(),
        Some(b"new".to_vec())
    );
}

#[test]
fn workspace_manifests_have_zero_http_client_crates_and_apache_license() {
    let dir = Path::new(env!("CARGO_MANIFEST_DIR"));
    let root = fs::read_to_string(dir.join("../../Cargo.toml")).unwrap();
    let krate = fs::read_to_string(dir.join("Cargo.toml")).unwrap();
    assert!(root.contains("license = \"Apache-2.0\""));
    for bad in ["reqwest", "ureq", "hyper", "isahc", "surf", "attohttpc"] {
        assert!(
            !root.contains(bad) && !krate.contains(bad),
            "forbidden crate {bad}"
        );
    }
}
