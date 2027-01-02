// SPDX-License-Identifier: Apache-2.0

use std::collections::BTreeSet;
use std::fs;
use std::path::{Path, PathBuf};
use std::process::{Command, Output};
use std::sync::atomic::{AtomicU64, Ordering};

static TMP_SEQ: AtomicU64 = AtomicU64::new(0);

struct TempDir {
    path: PathBuf,
}

impl TempDir {
    fn new(label: &str) -> Self {
        let id = TMP_SEQ.fetch_add(1, Ordering::Relaxed);
        let path = std::env::temp_dir().join(format!(
            "hp-xtask-node-ui-{label}-{}-{id}",
            std::process::id()
        ));
        let _ = fs::remove_dir_all(&path);
        fs::create_dir_all(&path).expect("create temp dir");
        Self { path }
    }

    fn write(&self, rel: &str, bytes: &[u8]) -> PathBuf {
        let full = self.path.join(rel);
        if let Some(parent) = full.parent() {
            fs::create_dir_all(parent).expect("create parent dir");
        }
        fs::write(&full, bytes).expect("write fixture file");
        full
    }
}

impl Drop for TempDir {
    fn drop(&mut self) {
        let _ = fs::remove_dir_all(&self.path);
    }
}

fn xtask_cmd() -> Command {
    Command::new(env!("CARGO_BIN_EXE_xtask"))
}

fn repo_root() -> PathBuf {
    PathBuf::from(env!("CARGO_MANIFEST_DIR"))
        .parent()
        .expect("workspace root")
        .to_path_buf()
}

fn collect_entries(root: &Path) -> BTreeSet<PathBuf> {
    let mut out = BTreeSet::new();
    let mut stack = vec![root.to_path_buf()];
    while let Some(dir) = stack.pop() {
        for entry in fs::read_dir(&dir).expect("read dir") {
            let entry = entry.expect("dir entry");
            let path = entry.path();
            let rel = path.strip_prefix(root).expect("relative").to_path_buf();
            let ft = entry.file_type().expect("file type");
            out.insert(rel);
            if ft.is_dir() {
                stack.push(path);
            }
        }
    }
    out
}

fn stderr_str(out: &Output) -> String {
    String::from_utf8_lossy(&out.stderr).into_owned()
}

fn stdout_str(out: &Output) -> String {
    String::from_utf8_lossy(&out.stdout).into_owned()
}

fn assert_err_contains(out: &Output, code: Option<i32>, needle: &str) {
    let err = stderr_str(out);
    match code {
        Some(expected) => assert_eq!(out.status.code(), Some(expected), "stderr: {err}"),
        None => assert_ne!(out.status.code(), Some(0), "stderr: {err}"),
    }
    assert!(err.contains(needle), "expected {needle:?} in stderr: {err}");
}

#[test]
fn help_names_replaced_script_and_retirement_note() {
    for args in [&["--help"][..], &["node-ui", "--help"][..]] {
        let out = xtask_cmd().args(args).output().expect("run xtask help");
        assert_eq!(out.status.code(), Some(0));
        let text = stdout_str(&out);
        assert!(text.contains("node-ui"), "{text}");
        assert!(text.contains("tests/node_run.py"), "{text}");
        assert!(text.contains("full parity"), "{text}");
        assert!(text.contains("retired"), "{text}");
    }
}

#[test]
fn live_repo_list_and_check_pass_without_writing_files() {
    let root = repo_root();
    let before = collect_entries(&root.join("atlas/static"));

    let listed = xtask_cmd()
        .arg("node-ui")
        .arg(&root)
        .arg("--list")
        .output()
        .expect("run node-ui --list");
    assert_eq!(
        listed.status.code(),
        Some(0),
        "stderr: {}",
        stderr_str(&listed)
    );
    let lines: Vec<String> = stdout_str(&listed).lines().map(str::to_string).collect();
    let mut sorted = lines.clone();
    sorted.sort();
    assert_eq!(lines, sorted, "list output must be sorted");
    assert!(lines.contains(&"atlas/static/app.js".to_string()));
    assert!(lines.contains(&"atlas/static/graph.js".to_string()));
    assert!(lines.contains(&"atlas/static/views/now.js".to_string()));
    assert!(lines.iter().all(|line| line.ends_with(".js")));

    let checked = xtask_cmd()
        .arg("node-ui")
        .arg(&root)
        .output()
        .expect("run node-ui");
    assert_eq!(
        checked.status.code(),
        Some(0),
        "stderr: {}",
        stderr_str(&checked)
    );

    let after = collect_entries(&root.join("atlas/static"));
    assert_eq!(before, after, "node-ui must not write inside tree");
}

#[test]
fn missing_or_bad_args_and_missing_folder_exit_2() {
    let no_arg = xtask_cmd().arg("node-ui").output().expect("no arg");
    assert_eq!(no_arg.status.code(), Some(2));

    let list_only = xtask_cmd()
        .args(["node-ui", "--list"])
        .output()
        .expect("list only");
    assert_eq!(list_only.status.code(), Some(2));

    let unknown = xtask_cmd()
        .args(["node-ui", ".", "--bogus"])
        .output()
        .expect("unknown flag");
    assert_eq!(unknown.status.code(), Some(2));

    let tmp = TempDir::new("missing");
    let absent = tmp.path.join("does-not-exist");
    let missing_tree = xtask_cmd()
        .arg("node-ui")
        .arg(&absent)
        .output()
        .expect("missing tree");
    assert_eq!(missing_tree.status.code(), Some(2));
    assert!(stderr_str(&missing_tree).contains("does not exist"));

    let no_static = TempDir::new("no-static");
    let missing_static = xtask_cmd()
        .arg("node-ui")
        .arg(&no_static.path)
        .output()
        .expect("missing atlas/static");
    assert_eq!(missing_static.status.code(), Some(2));
    assert!(stderr_str(&missing_static).contains("atlas/static"));

    let empty = TempDir::new("empty");
    fs::create_dir_all(empty.path.join("atlas/static")).expect("mkdir");
    let empty_out = xtask_cmd()
        .arg("node-ui")
        .arg(&empty.path)
        .arg("--list")
        .output()
        .expect("empty static");
    assert_ne!(empty_out.status.code(), Some(0));
    assert!(stderr_str(&empty_out).contains("no .js files"));
}

#[test]
fn missing_or_non_executable_node_fails_closed_exit_3() {
    let root = repo_root();

    let override_out = xtask_cmd()
        .arg("node-ui")
        .arg(&root)
        .env("HELIOPAUSE_NODE", "/nonexistent/node")
        .output()
        .expect("missing override node");
    assert_err_contains(
        &override_out,
        Some(3),
        "STOP: node is required for xtask node-ui",
    );

    let empty_path = xtask_cmd()
        .arg("node-ui")
        .arg(&root)
        .env_remove("HELIOPAUSE_NODE")
        .env("PATH", "")
        .output()
        .expect("empty PATH");
    assert_err_contains(
        &empty_path,
        Some(3),
        "STOP: node is required for xtask node-ui",
    );

    let tmp = TempDir::new("nonexec-node");
    let fake = tmp.write("node", b"#!/bin/sh\nexit 0\n");
    let nonexec = xtask_cmd()
        .arg("node-ui")
        .arg(&root)
        .env("HELIOPAUSE_NODE", &fake)
        .output()
        .expect("non-exec override");
    assert_err_contains(
        &nonexec,
        Some(3),
        "STOP: node is required for xtask node-ui",
    );
}

#[test]
fn invalid_js_syntax_fails_nonzero() {
    let tmp = TempDir::new("syntax");
    tmp.write("atlas/static/broken.js", b"const value = ;\n");
    let out = xtask_cmd()
        .arg("node-ui")
        .arg(&tmp.path)
        .output()
        .expect("broken js");
    assert_err_contains(&out, None, "broken.js");
}

#[test]
fn adversarial_bad_bytes_fail_closed() {
    for (name, content) in [
        ("raw.js", &b"\xff\xfe"[..]),
        ("comment.js", &b"// \xff\xfe\nvar ok = 1;\n"[..]),
    ] {
        let tmp = TempDir::new(name);
        tmp.write(&format!("atlas/static/{name}"), content);
        let out = xtask_cmd()
            .arg("node-ui")
            .arg(&tmp.path)
            .output()
            .expect("bad bytes");
        assert_err_contains(&out, None, "invalid UTF-8");
    }
}

#[test]
fn adversarial_huge_js_fixture_and_clean_tree() {
    let tmp = TempDir::new("huge");
    let mut big = String::from("var big = \"");
    big.extend(std::iter::repeat_n('a', 210_000));
    big.push_str("\";\n");
    tmp.write("atlas/static/huge.js", big.as_bytes());
    let before = collect_entries(&tmp.path);

    let out = xtask_cmd()
        .arg("node-ui")
        .arg(&tmp.path)
        .output()
        .expect("huge js");
    assert_eq!(out.status.code(), Some(0), "stderr: {}", stderr_str(&out));
    assert_eq!(before, collect_entries(&tmp.path));
}

#[cfg(unix)]
#[test]
fn adversarial_killed_node_reports_signal_without_hanging() {
    use std::os::unix::fs::PermissionsExt;

    let tmp = TempDir::new("killed");
    tmp.write("atlas/static/ok.js", b"var ok = 1;\n");
    let killer = tmp.write("kill-node.sh", b"#!/bin/sh\nkill -9 $$\n");
    let mut perms = fs::metadata(&killer).expect("stat").permissions();
    perms.set_mode(0o755);
    fs::set_permissions(&killer, perms).expect("chmod");

    let out = xtask_cmd()
        .arg("node-ui")
        .arg(&tmp.path)
        .env("HELIOPAUSE_NODE", &killer)
        .output()
        .expect("killed node");
    assert_ne!(out.status.code(), Some(0));
    let err = stderr_str(&out);
    assert!(err.contains("signal"), "stderr: {err}");
    assert!(err.contains('9'), "stderr: {err}");
}

#[cfg(unix)]
#[test]
fn adversarial_symlink_escape_and_non_utf8_paths_do_not_go_quiet() {
    use std::ffi::{OsStr, OsString};
    use std::os::unix::ffi::{OsStrExt, OsStringExt};
    use std::os::unix::fs::symlink;

    let outside = TempDir::new("outside");
    let escaped = outside.write("evil.js", b"var evil = 1;\n");
    let tree = TempDir::new("symlink-tree");
    tree.write("atlas/static/ok.js", b"var ok = 1;\n");
    symlink(&escaped, tree.path.join("atlas/static/escape.js")).expect("symlink");

    let esc_out = xtask_cmd()
        .arg("node-ui")
        .arg(&tree.path)
        .arg("--list")
        .output()
        .expect("symlink escape");
    assert_err_contains(&esc_out, None, "escapes atlas/static");

    let root_link = TempDir::new("symlink-to-root");
    root_link.write("atlas/static/ok.js", b"var ok = 1;\n");
    root_link.write("other.js", b"var other = 1;\n");
    symlink(&root_link.path, root_link.path.join("atlas/static/up")).expect("root symlink");
    let root_esc = xtask_cmd()
        .arg("node-ui")
        .arg(&root_link.path)
        .arg("--list")
        .output()
        .expect("symlink to tree root");
    assert_err_contains(&root_esc, None, "escapes atlas/static");

    let dangling_tree = TempDir::new("dangling-tree");
    dangling_tree.write("atlas/static/ok.js", b"var ok = 1;\n");
    symlink(
        dangling_tree.path.join("nope.js"),
        dangling_tree.path.join("atlas/static/dangling.js"),
    )
    .expect("dangling symlink");
    let dangling_out = xtask_cmd()
        .arg("node-ui")
        .arg(&dangling_tree.path)
        .arg("--list")
        .output()
        .expect("dangling symlink");
    assert_err_contains(&dangling_out, None, "broken symlink");

    let bad_arg = xtask_cmd()
        .arg("node-ui")
        .arg(OsString::from_vec(vec![0xff, 0xfe]))
        .output()
        .expect("non-utf8 tree arg");
    assert_eq!(bad_arg.status.code(), Some(2));

    let badname = TempDir::new("non-utf8-name");
    let bad_path = badname
        .path
        .join("atlas/static")
        .join(OsStr::from_bytes(b"bad-\xff.js"));
    fs::create_dir_all(bad_path.parent().unwrap()).expect("mkdir");
    // Linux filesystems allow non-UTF-8 filenames; macOS APFS rejects them with EILSEQ (92).
    match fs::write(&bad_path, b"const x = ;\n") {
        Ok(()) => {
            let out = xtask_cmd()
                .arg("node-ui")
                .arg(&badname.path)
                .output()
                .expect("non-utf8 filename");
            assert_ne!(out.status.code(), Some(0));
        }
        Err(err) if cfg!(target_os = "macos") && err.raw_os_error() == Some(92) => {}
        Err(err) => panic!("write bad filename: {err}"),
    }
}
