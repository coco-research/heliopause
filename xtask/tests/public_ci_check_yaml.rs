// SPDX-License-Identifier: Apache-2.0

use std::ffi::OsStr;
use std::fs;
use std::os::unix::ffi::OsStrExt;
use std::os::unix::fs::symlink;
use std::path::{Path, PathBuf};
use std::process::{Command, Output};
use std::sync::atomic::{AtomicU64, Ordering};

static TMP_SEQ: AtomicU64 = AtomicU64::new(0);
const HOSTED_CI: &str = "jobs:\n  t:\n    runs-on: ubuntu-latest\n";

const REJECT_CASES: &[(&str, &str)] = &[
    ("sq-key", "jobs:\n  t:\n    'runs-on': private-linux\n"),
    ("dq-key", "jobs:\n  t:\n    \"runs-on\" : private-linux\n"),
    ("sp-key", "jobs:\n  t:\n    runs-on : private-linux\n"),
    ("inline-jobs", "jobs: { a: { runs-on: private } }\n"),
    ("inline-job", "jobs:\n  build: {runs-on: private-pool, steps: [{run: echo ok}]}\n"),
    ("flow-job", "jobs:\n  build:\n    {runs-on: private-runner, steps: [{run: echo ok}]}\n"),
    ("flow-include", "jobs:\n  t:\n    runs-on: ${{ matrix.os }}\n    strategy:\n      matrix:\n        os: [ubuntu-latest]\n        include:\n          - {os: private-runner}\n"),
    ("bare-cr", "on: push\rjobs:\r  t:\r    runs-on: private-runner\r"),
    ("multiline-scalar", "jobs:\n  t:\n    runs-on: ubuntu-latest\n      private\n"),
    ("inline-include", "jobs:\n  t:\n    runs-on: ${{ matrix.os }}\n    strategy:\n      matrix:\n        os: [ubuntu-latest]\n        include: [{os: private-pool}]\n"),
    ("escaped-key", "jobs:\n  t:\n    \"runs\\u002don\": private-pool\n"),
    ("dyn-matrix", "jobs:\n  t:\n    runs-on: ${{ matrix.os }}\n    strategy:\n      matrix: ${{ fromJSON(needs.plan.outputs.matrix) }}\n"),
    ("no-matrix-b", "jobs:\n  a:\n    runs-on: ${{ matrix.os }}\n    strategy:\n      matrix:\n        os: [ubuntu-latest]\n  b:\n    runs-on: ${{ matrix.os }}\n"),
    ("nested-os", "jobs:\n  t:\n    runs-on: ${{ matrix.os }}\n    strategy:\n      matrix:\n        target:\n          os: [ubuntu-latest]\n"),
    ("comma-scalar", "jobs:\n  t:\n    runs-on: ubuntu-latest,windows-2022\n"),
    ("dangling-quote", "jobs:\n  t:\n    runs-on: ubuntu-latest\"\n"),
    ("open-bracket", "jobs:\n  t:\n    runs-on: [ubuntu-latest\n"),
    ("close-bracket", "jobs:\n  t:\n    runs-on: ubuntu-latest]\n"),
    ("mismatched-q", "jobs:\n  t:\n    runs-on: \"ubuntu-latest'\n"),
    ("indented-root", "  on: push\n  jobs:\n    build: {runs-on: private-pool, steps: [{run: echo ok}]}\n"),
    ("explicit-key", "jobs:\n  t:\n    ? runs-on\n    : private-pool\n"),
    ("block-runs-on-pipe", "jobs:\n  t:\n    runs-on: |\n      ubuntu-latest\n"),
    ("quoted-ws", "jobs:\n  t:\n    runs-on: \" ubuntu-latest \"\n"),
    ("inline-doc-start", "--- {on: push, jobs: {b: {runs-on: private}}}\n"),
    ("inline-doc-end", "... {extra: true}\n"),
    ("upper-runs-on", "jobs:\n  t:\n    Runs-On: private-pool\n"),
    ("quoted-upper-jobs", "\"JOBS\":\n  t:\n    'Runs-On': private-pool\n"),
    ("upper-strategy-os", "jobs:\n  t:\n    runs-on: ${{ matrix.os }}\n    STRATEGY:\n      MATRIX:\n        OS: [private-pool]\n"),
    ("unmatched-key-q", "jobs:\n  t:\n    runs-on': private-pool\n"),
    ("node-prop-key", "jobs:\n  t:\n    &a runs-on: ubuntu-latest\n"),
    ("node-prop-alias-val", "jobs:\n  t:\n    runs-on: *runner\n"),
    ("node-prop-tag-val", "jobs:\n  t:\n    matrix: !custom\n"),
    ("merge-key", "jobs:\n  t:\n    <<: *base\n"),
    ("leading-tab", "\tjobs:\n\t  t:\n\t    runs-on: ubuntu-latest\n"),
    ("multiline-flow-include", "jobs:\n  t:\n    runs-on: ${{ matrix.os }}\n    strategy:\n      matrix:\n        os: [ubuntu-latest]\n        include:\n          [{os: private-linux}]\n"),
    ("bom-private", "\u{feff}jobs:\n  t:\n    runs-on: private-pool\n"),
    ("expr-include", "jobs:\n  t:\n    runs-on: ${{ matrix.os }}\n    strategy:\n      matrix:\n        os: [ubuntu-latest]\n        include:\n          ${{ fromJSON(vars.EXTRA_ROWS) }}\n"),
    ("escaped-include-scalar", "jobs:\n  t:\n    runs-on: ${{ matrix.os }}\n    strategy:\n      matrix:\n        os: [ubuntu-latest]\n        include:\n          - \"\\u0024{{ fromJSON(inputs.extra) }}\"\n"),
    ("empty-list", "jobs:\n  t:\n    runs-on: []\n"),
    ("bad-suffix", "jobs:\n  t:\n    runs-on: ubuntu-24.04-large\n"),
    ("trailing-comma", "jobs:\n  t:\n    runs-on: [ubuntu-latest,]\n"),
    ("self-hosted-case", "jobs:\n  t:\n    runs-on: [Self-Hosted, Linux]\n"),
    ("custom-label", "jobs:\n  t:\n    runs-on: atlas\n"),
    ("expr-on-os", "jobs:\n  t:\n    runs-on: ${{ matrix.os }}\n    strategy:\n      matrix:\n        os: [${{ matrix.os }}]\n"),
    ("other-matrix", "jobs:\n  t:\n    runs-on: ${{ matrix.platform }}\n"),
    ("block-runs-on", "jobs:\n  t:\n    runs-on:\n      - ubuntu-latest\n"),
    ("block-os", "jobs:\n  t:\n    runs-on: ${{ matrix.os }}\n    strategy:\n      matrix:\n        os:\n          - my-runner\n"),
    ("indentless-include", "jobs:\n  t:\n    runs-on: ${{ matrix.os }}\n    strategy:\n      matrix:\n        os: [ubuntu-latest]\n        include:\n        - os: private-runner\n"),
    ("indentless-runs-on", "jobs:\n  t:\n    runs-on:\n    - private-runner\n"),
    ("nested-config-include", "jobs:\n  t:\n    runs-on: ${{ matrix.os }}\n    strategy:\n      matrix:\n        os: [ubuntu-latest]\n        include:\n          - config:\n              include:\n                flag: true\n            os: private-runner\n"),
    ("empty-ci", ""),
    ("include-item", "jobs:\n  t:\n    runs-on: ${{ matrix.os }}\n    strategy:\n      matrix:\n        os: [ubuntu-latest]\n        include:\n          - os: atlas\n"),
    ("comment-after-dash", "jobs:\n  t:\n    runs-on: ${{ matrix.os }}\n    strategy:\n      matrix:\n        os: [ubuntu-latest]\n        include:\n          -   # target: extra\n            os: private-runner\n"),
    ("include-only-missing-os", "jobs:\n  t:\n    runs-on: ${{ matrix.os }}\n    strategy:\n      matrix:\n        include:\n          - os: ubuntu-latest\n          - name: extra\n"),
    ("partial-include-other-axis", "jobs:\n  t:\n    runs-on: ${{ matrix.os }}\n    strategy:\n      matrix:\n        version: [1, 2]\n        include:\n          - version: 1\n            os: ubuntu-latest\n"),
    ("job-named-runs-on", "jobs:\n  runs-on:\n    runs-on: ubuntu-latest\n    steps:\n      - run: echo ok\n"),
    ("flow-explicit-key-quote", "jobs:\n  t:\n    env: { ? \"KEY }\nx: y\n    \"\n    runs-on: private-runner\n"),
];

const ACCEPT_CASES: &[(&str, &str)] = &[
    ("step-os", "jobs:\n  t:\n    runs-on: ubuntu-latest\n    steps:\n      - uses: x/y@0123\n        with:\n          os: linux\n"),
    ("strat-first", "jobs:\n  t:\n    strategy:\n      matrix:\n        os: [ubuntu-latest]\n    runs-on: ${{ matrix.os }}\n"),
    ("block-scalar-run", "jobs:\n  t:\n    runs-on: ubuntu-latest\n    steps:\n      - run: |\n          { echo result=ok; } >> \"$GITHUB_OUTPUT\"\n"),
    ("include-sibling", "jobs:\n  t:\n    runs-on: ${{ matrix.os }}\n    strategy:\n      matrix:\n        os: [ubuntu-latest]\n        include:\n          - os: ubuntu-latest\n            toolchain: stable\n"),
    ("input-named-runs-on", "on:\n  workflow_dispatch:\n    inputs:\n      runs-on:\n        type: string\njobs:\n  t:\n    runs-on: ubuntu-latest\n"),
    ("bom-hosted", "\u{feff}jobs:\n  t:\n    runs-on: ubuntu-latest\n"),
    ("env-strategy", "jobs:\n  t:\n    runs-on: ${{ matrix.os }}\n    strategy:\n      matrix:\n        os: [ubuntu-latest]\n    env:\n      STRATEGY: fast\n"),
    ("escaped-scalar", "on:\n  push:\n    paths:\n      - 'docs/it''s.md'\njobs:\n  t:\n    runs-on: ubuntu-latest\n"),
    ("cross-compile-os", "jobs:\n  t:\n    strategy:\n      matrix:\n        os: [linux, android]\n    runs-on: ubuntu-latest\n"),
    ("target-axis-os", "jobs:\n  t:\n    runs-on: ${{ matrix.os }}\n    strategy:\n      matrix:\n        os: [ubuntu-latest]\n        target:\n          - os: linux\n"),
    ("fail-fast-expr", "jobs:\n  t:\n    runs-on: ${{ matrix.os }}\n    strategy:\n      fail-fast: ${{ inputs.fail_fast }}\n      matrix:\n        os: [ubuntu-latest]\n"),
    ("bare-dash-include", "jobs:\n  t:\n    runs-on: ${{ matrix.os }}\n    strategy:\n      matrix:\n        os: [ubuntu-latest]\n        include:\n          -\n            os: macos-latest\n"),
    ("crlf", "jobs:\r\n  t:\r\n    runs-on: ubuntu-latest\r\n"),
    ("include-only-ok", "jobs:\n  t:\n    runs-on: ${{ matrix.os }}\n    strategy:\n      matrix:\n        include:\n          - os: ubuntu-latest\n          - os: macos-latest\n"),
    ("base-os-with-other-axis", "jobs:\n  t:\n    runs-on: ${{ matrix.os }}\n    strategy:\n      matrix:\n        os: [ubuntu-latest]\n        version: [1, 2]\n"),
];

struct TempTree {
    root: PathBuf,
}

impl TempTree {
    fn new(label: &str) -> Self {
        let root = std::env::temp_dir().join(format!(
            "hp-xtask-yaml-{label}-{}-{}",
            std::process::id(),
            TMP_SEQ.fetch_add(1, Ordering::Relaxed)
        ));
        let _ = fs::remove_dir_all(&root);
        fs::create_dir_all(&root).expect("create temp dir");
        Self { root }
    }

    fn write(&self, rel: &str, bytes: &[u8]) {
        let full = self.root.join(rel);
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
        let _ = fs::remove_dir_all(&self.root);
    }
}

fn check_tree(path: &Path) -> Output {
    Command::new(env!("CARGO_BIN_EXE_xtask"))
        .arg("public-ci-check")
        .arg(path)
        .output()
        .expect("run xtask public-ci-check")
}

fn assert_code(name: &str, out: &Output, expected: i32, needle: &str) {
    let stderr = String::from_utf8_lossy(&out.stderr);
    assert_eq!(out.status.code(), Some(expected), "{name}: {stderr}");
    if expected != 0 {
        assert!(!stderr.is_empty(), "{name}: expected error output");
    }
    assert!(stderr.contains(needle), "{name}: {stderr}");
}

#[test]
fn yaml_regression_matrix_reject_and_accept_cases() {
    for &(name, ci) in REJECT_CASES {
        let tree = TempTree::with_ci(name, ci.as_bytes());
        let needle = if name == "job-named-runs-on" {
            "unexpected runs-on key after jobs"
        } else {
            "STOP:"
        };
        assert_code(name, &check_tree(&tree.root), 3, needle);
    }
    for &(name, ci) in ACCEPT_CASES {
        let tree = TempTree::with_ci(name, ci.as_bytes());
        assert_code(name, &check_tree(&tree.root), 0, "");
    }
}

#[test]
fn utf16le_workflow_fails_closed_on_nul_byte() {
    let utf16le: Vec<u8> = "jobs:\n  t:\n    runs-on: self-hosted\n"
        .bytes()
        .flat_map(|b| [b, 0])
        .collect();
    let tree = TempTree::with_ci("utf16le", &utf16le);
    assert_code("utf16le", &check_tree(&tree.root), 3, "NUL");
}

#[test]
fn multi_file_github_symlink_and_non_utf8_path() {
    let ok = TempTree::with_ci("release-ok", HOSTED_CI.as_bytes());
    let release = b"jobs:\n  r:\n    runs-on: ubuntu-24.04\n";
    ok.write(".github/workflows/release.yaml", release);
    assert_code("release-ok", &check_tree(&ok.root), 0, "");

    let bad_rel = TempTree::with_ci("release-bad", HOSTED_CI.as_bytes());
    let bad_yaml = b"jobs:\n  r:\n    runs-on: private-runner\n";
    bad_rel.write(".github/workflows/release.yaml", bad_yaml);
    assert_code("release-bad", &check_tree(&bad_rel.root), 3, "STOP:");

    let other = TempTree::with_ci("self-hosted-other", HOSTED_CI.as_bytes());
    other.write(".github/other.txt", b"runner=self-hosted\n");
    let other_out = check_tree(&other.root);
    assert_code("self-hosted-other", &other_out, 3, "self-hosted");

    let sym_dir = TempTree::new("sym-github");
    symlink(ok.root.join(".github"), sym_dir.root.join(".github")).unwrap();
    assert_code("sym-github", &check_tree(&sym_dir.root), 3, "STOP:");

    let holder = TempTree::new("nonutf8");
    let bad_arg = holder.root.join(OsStr::from_bytes(b"tree-\xff"));
    let created = fs::create_dir_all(bad_arg.join(".github/workflows")).is_ok();
    if created {
        fs::write(bad_arg.join(".github/workflows/ci.yml"), HOSTED_CI).unwrap();
    }
    let expected = if created { 0 } else { 2 };
    assert_code("nonutf8", &check_tree(&bad_arg), expected, "");
}
