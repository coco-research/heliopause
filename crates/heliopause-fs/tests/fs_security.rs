// SPDX-License-Identifier: Apache-2.0
use heliopause_fs::{
    check, chmod, makedirs, parts_of, read, write, FsError, WriteOutcome, DEFAULT_DIR_MODE,
    DEFAULT_FILE_MODE, DEFAULT_READ_CAP,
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
