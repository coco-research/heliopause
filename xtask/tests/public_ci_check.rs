// SPDX-License-Identifier: Apache-2.0

use std::ffi::OsStr;
use std::fs;
use std::os::unix::fs::{symlink, PermissionsExt};
use std::path::{Path, PathBuf};
use std::process::{Command, Output, Stdio};
use std::sync::atomic::{AtomicU64, Ordering};

static TMP_SEQ: AtomicU64 = AtomicU64::new(0);
const HOSTED_CI: &str = "jobs:\n  test:\n    runs-on: ${{ matrix.os }}\n    strategy:\n      matrix:\n        os: [ubuntu-latest, macos-latest]\n";
const ALL_HOSTED_CI: &str = "jobs:\n  all:\n    runs-on: ${{  matrix.os  }}  # inline comment\n    strategy:\n      matrix:\n        os: [ubuntu-latest, ubuntu-24.04, ubuntu-22.04, ubuntu-24.04-arm, ubuntu-22.04-arm, macos-latest, \"macos-15\", 'macos-14', macos-13, macos-15-large, macos-14-large, macos-13-large, windows-latest, windows-2025, windows-2022, windows-11-arm]\n";

struct TempTree(PathBuf);

impl TempTree {
    fn new(label: &str) -> Self {
        let dir = std::env::temp_dir().join(format!(
            "hp-xtask-{label}-{}-{}",
            std::process::id(),
            TMP_SEQ.fetch_add(1, Ordering::Relaxed)
        ));
        let _ = fs::remove_dir_all(&dir);
        fs::create_dir_all(&dir).expect("create temp dir");
        Self(dir)
    }

    fn write(&self, rel: &str, bytes: &[u8]) {
        let full = self.0.join(rel);
        fs::create_dir_all(full.parent().unwrap()).expect("create parent dirs");
        fs::write(full, bytes).expect("write fixture");
    }

    fn with_ci(label: &str, ci: &[u8]) -> Self {
        let tree = Self::new(label);
        tree.write(".github/workflows/ci.yml", ci);
        tree
    }
}

impl Drop for TempTree {
    fn drop(&mut self) {
        let _ = fs::remove_dir_all(&self.0);
    }
}

fn xtask<S: AsRef<OsStr>>(args: &[S]) -> Output {
    Command::new(env!("CARGO_BIN_EXE_xtask"))
        .args(args)
        .output()
        .unwrap()
}

fn check_path(path: &Path) -> Output {
    xtask(&[OsStr::new("public-ci-check"), path.as_os_str()])
}

fn text(bytes: &[u8]) -> String {
    String::from_utf8_lossy(bytes).into_owned()
}

fn assert_code(label: &str, out: &Output, expected: i32, needle: &str) {
    let err = text(&out.stderr);
    assert_eq!(out.status.code(), Some(expected), "{label}: {err}");
    if expected != 0 {
        assert!(!err.is_empty(), "{label}: expected error output");
    }
    assert!(err.contains(needle), "{label}: {err}");
}

fn assert_ci(label: &str, ci: &[u8], expected: i32, needle: &str) {
    let tree = TempTree::with_ci(label, ci);
    assert_code(label, &check_path(&tree.0), expected, needle);
}

fn assert_parity(name: &str, path: &Path) {
    let script = Path::new(env!("CARGO_MANIFEST_DIR"))
        .parent()
        .unwrap()
        .join("scripts/public-ci-check.sh");
    let sh = Command::new("sh").arg(script).arg(path).output().unwrap();
    let rs = check_path(path);
    assert_eq!(rs.status.code(), sh.status.code(), "case={name}");
    assert_eq!(text(&rs.stdout), text(&sh.stdout), "case={name}");
    if sh.status.code() == Some(2) {
        assert_eq!(text(&rs.stderr).trim(), "usage: public-ci-check <tree>");
        assert_eq!(text(&sh.stderr).trim(), "usage: public-ci-check.sh <tree>");
    } else {
        assert_eq!(text(&rs.stderr).trim(), text(&sh.stderr).trim());
    }
}

#[test]
fn help_and_usage_contracts() {
    let flags = [
        &["--help"][..],
        &["-h"],
        &["public-ci-check", "--help"],
        &["public-ci-check", "-h"],
    ];
    for args in flags {
        let out = xtask(args);
        let stdout = text(&out.stdout);
        assert_eq!(out.status.code(), Some(0), "args={args:?}");
        assert!(stdout.contains("scripts/public-ci-check.sh") && stdout.contains("parity"));
    }
    assert_code("unknown", &xtask(&["nope"]), 2, "public-ci-check");

    let tree = TempTree::new("usage");
    let file = tree.0.join("plain-file");
    let miss = tree.0.join("missing");
    fs::write(&file, b"x").unwrap();
    let (cmd, dir, usage) = (
        OsStr::new("public-ci-check"),
        tree.0.as_os_str(),
        "usage: public-ci-check <tree>",
    );
    for args in [
        &[cmd][..],
        &[cmd, dir, dir],
        &[cmd, file.as_os_str()],
        &[cmd, miss.as_os_str()],
    ] {
        assert_code("usage", &xtask(args), 2, usage);
    }
}

#[test]
fn differential_parity_with_shell_script() {
    let live = Path::new(env!("CARGO_MANIFEST_DIR")).parent().unwrap();
    assert_parity("live-repo", live);

    let no_ci = TempTree::new("no-ci");
    fs::create_dir_all(no_ci.0.join(".github")).unwrap();
    assert_parity("no-ci", &no_ci.0);
    assert_parity("missing-dir", &no_ci.0.join("does-not-exist"));

    let t = TempTree::with_ci("all-hosted", ALL_HOSTED_CI.as_bytes());
    assert_parity("all-hosted", &t.0);
}

#[test]
fn adversarial_bad_bytes_huge_input_pipe_and_permissions() {
    let bin = TempTree::with_ci("bad-bin", HOSTED_CI.as_bytes());
    bin.write(".github/notes.bin", b"\xff\xfe\x00\nSeLf-HoStEd");
    assert_code("bad-bin", &check_path(&bin.0), 3, "self-hosted");
    let wf = b"\xff\xfe\njobs:\n  t:\n    runs-on: evil-runner\n";
    let same = b"jobs:\n  t:\n    runs-on: ubuntu\xff-latest\n";
    assert_ci("bad-wf", wf, 3, "evil-runner");
    assert_ci("bad-same-line", same, 3, "hosted label");

    let mut blob = vec![b'x'; 65_532];
    blob.extend_from_slice(b"SeLf-HoStEd");
    blob.extend(vec![b'y'; 8 * 1024 * 1024]);
    let huge = TempTree::with_ci("huge", HOSTED_CI.as_bytes());
    huge.write(".github/blob.bin", &blob);
    assert_code("huge", &check_path(&huge.0), 3, "self-hosted");

    let parent = TempTree::new("locked-parent");
    let child = parent.0.join("repo");
    fs::create_dir_all(&child).unwrap();
    fs::set_permissions(&parent.0, fs::Permissions::from_mode(0o000)).unwrap();
    let blocked = fs::metadata(&child).is_err();
    let out = check_path(&child);
    fs::set_permissions(&parent.0, fs::Permissions::from_mode(0o755)).unwrap();
    if blocked {
        assert_code("locked-parent", &out, 3, "STOP: cannot inspect");
    }

    let ok = TempTree::with_ci("pipe", b"jobs:\n  t:\n    runs-on: ubuntu-latest\n");
    let mut proc = Command::new(env!("CARGO_BIN_EXE_xtask"))
        .args([OsStr::new("public-ci-check"), ok.0.as_os_str()])
        .stdout(Stdio::piped())
        .stderr(Stdio::piped())
        .spawn()
        .unwrap();
    drop(proc.stdout.take());
    let pipe_out = proc.wait_with_output().unwrap();
    assert!(!text(&pipe_out.stderr).contains("panicked"));
}

#[test]
fn symlinks_and_include_matrix_guards() {
    let real = TempTree::with_ci("real", HOSTED_CI.as_bytes());
    let sym_ci = TempTree::new("sym-ci");
    let ci_rel = ".github/workflows/ci.yml";
    fs::create_dir_all(sym_ci.0.join(".github/workflows")).unwrap();
    symlink(real.0.join(ci_rel), sym_ci.0.join(ci_rel)).unwrap();
    assert_code("sym-ci", &check_path(&sym_ci.0), 3, "STOP: symlink refused");

    let cmt = "jobs:\n  t:\n    runs-on: ${{ matrix.os }}\n    strategy:\n      matrix:\n        os: [ubuntu-latest]\n        include:\n          -   # target: extra\n            os: private-runner\n";
    let inc_ok = "jobs:\n  t:\n    runs-on: ${{ matrix.os }}\n    strategy:\n      matrix:\n        include:\n          - os: ubuntu-latest\n          - os: macos-latest\n";
    let inc_miss = "jobs:\n  t:\n    runs-on: ${{ matrix.os }}\n    strategy:\n      matrix:\n        include:\n          - os: ubuntu-latest\n          - name: extra\n";
    assert_ci("comment-after-dash", cmt.as_bytes(), 3, "STOP:");
    assert_ci("include-only-ok", inc_ok.as_bytes(), 0, "");
    assert_ci("include-only-missing-os", inc_miss.as_bytes(), 3, "STOP:");
}

#[test]
fn multiline_quoted_and_flow_attacks_fail_closed() {
    for (name, ci) in [
        ("dq-col0", "jobs:\n  t:\n    name: \"abc\nx: y\n    \"\n    runs-on: private-runner\n"),
        ("dq-col1", "jobs:\n  t:\n    name: \"abc\n x: y\n    \"\n    runs-on: private-runner\n"),
        ("sq-col0", "jobs:\n  t:\n    name: 'abc\nx: y\n    '\n    runs-on: private-runner\n"),
        ("flow-map", "jobs:\n  t:\n    env: {\nA: 1\n}\n    runs-on: private-runner\n"),
        ("flow-list", "jobs:\n  t:\n    args: [\nfoo\n]\n    runs-on: private-runner\n"),
        ("quote-on", "jobs:\n  t:\n    name: \"a\non: push\n\"\n    runs-on: private-runner\n"),
        ("quote-next-runs-on", "name: \"a\nb\"\nruns-on: private-runner\n"),
        ("quote-hides-job2", "jobs:\n  a:\n    runs-on: ubuntu-latest\n    steps:\n      - name: \"x\ny: z\n\"\n  b:\n    runs-on: private-runner\n"),
        ("quote-hides-include", "jobs:\n  t:\n    runs-on: ${{ matrix.os }}\n    strategy:\n      matrix:\n        os: [ubuntu-latest]\n        note: \"a\nb\"\n        include:\n          - os: private-runner\n"),
        ("quoted-key-2lines", "jobs:\n  t:\n    \"a\nb\": c\n    runs-on: private-runner\n"),
        ("fake-block-in-quote", "jobs:\n  t:\n    name: \"|\n  x: y\n\"\n    runs-on: private-runner\n"),
        ("anchor-block", "A: &a |\n  x: y\n  runs-on: private-runner\n"),
        ("top-runs-on", "on: push\nruns-on: private-runner\njobs:\n  t:\n    runs-on: ubuntu-latest\n"),
        ("top-matrix-os", "on: push\nruns-on: ${{ matrix.os }}\njobs:\n  t:\n    runs-on: ubuntu-latest\n"),
    ] {
        assert_ci(name, ci.as_bytes(), 3, "STOP:");
    }
    for (name, ci) in [
        ("closed-brackets", "jobs:\n  t:\n    runs-on: ubuntu-latest\n    env:\n      V: \"[ \\\"a]\\\", 'b' ]\"\n    args: [ \"a]\", 'b' ]\n"),
        ("plain-apostrophe", "jobs:\n  t:\n    name: it's fine\n    runs-on: ubuntu-latest\n"),
        ("block-unclosed-quote", "jobs:\n  t:\n    runs-on: ubuntu-latest\n    steps:\n      - run: |\n          echo \"unclosed\n"),
        ("comment-quote", "# don't break\njobs:\n  t:\n    runs-on: ubuntu-latest # don't break\n"),
        ("list-block-scalar", "jobs:\n  t:\n    runs-on: ubuntu-latest\n    steps:\n      - |\n          echo \"unclosed\n"),
    ] {
        assert_ci(name, ci.as_bytes(), 0, "");
    }
}

#[test]
fn value_start_quote_and_post_jobs_locks() {
    for (name, ci, needle) in [
        (
            "flow-apos-sq",
            "jobs:\n  t:\n    needs: [a 'b, \"c']\n    runs-on: private-runner\n",
            "STOP:",
        ),
        (
            "flow-apos-dq",
            "jobs:\n  t:\n    needs: [a \"b, 'c\"]\n    runs-on: private-runner\n",
            "STOP:",
        ),
        (
            "key-apos",
            "jobs:\n  t:\n    A 'b: \"c'\n    runs-on: private-runner\n",
            "STOP:",
        ),
        (
            "list-key-apos",
            "jobs:\n  t:\n    steps:\n      - A 'b: \"c'\n    runs-on: private-runner\n",
            "STOP:",
        ),
        (
            "anchor-unclosed-q",
            "jobs:\n  t:\n    name: &a \"unclosed\n    runs-on: private-runner\n",
            "STOP:",
        ),
        (
            "second-jobs",
            "jobs:\n  a:\n    runs-on: ubuntu-latest\njobs:\n  b:\n    runs-on: ubuntu-latest\n",
            "duplicate jobs",
        ),
        (
            "on-after-jobs",
            "jobs:\n  a:\n    runs-on: ubuntu-latest\non: push\n",
            "unexpected on",
        ),
        (
            "empty-runs-on-after-jobs",
            "jobs:\n  runs-on:\n    runs-on: ubuntu-latest\n",
            "unexpected runs-on",
        ),
    ] {
        let tree = TempTree::with_ci(name, ci.as_bytes());
        let out = check_path(&tree.0);
        assert!(out.status.code().is_some_and(|c| c != 0), "{name}");
        assert_code(name, &out, 3, needle);
    }
    for (name, ci) in [
        ("json-flow-map", "on: {\"push\":{\"branches\":[\"main\"]}}\njobs:\n  t:\n    runs-on: ubuntu-latest\n"),
        ("input-runs-on-above-jobs", "on:\n  workflow_dispatch:\n    inputs:\n      runs-on:\n        type: string\njobs:\n  t:\n    runs-on: ubuntu-latest\n"),
    ] {
        assert_ci(name, ci.as_bytes(), 0, "");
    }
}
