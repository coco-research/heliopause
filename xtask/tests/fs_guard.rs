// SPDX-License-Identifier: Apache-2.0
use std::env;
use std::ffi::OsStr;
use std::fs;
use std::path::{Path, PathBuf};
use std::process::Command;
use std::sync::atomic::{AtomicU64, Ordering};

static TEST_SEQ: AtomicU64 = AtomicU64::new(0);

struct TempTree(PathBuf);

impl TempTree {
    fn new(label: &str) -> Self {
        let seq = TEST_SEQ.fetch_add(1, Ordering::Relaxed);
        let path =
            env::temp_dir().join(format!("hp-fs-guard-{label}-{}-{seq}", std::process::id()));
        let _ = fs::remove_dir_all(&path);
        fs::create_dir_all(&path).expect("create temp dir");
        Self(path)
    }

    fn put(&self, rel: &str, text: &str) {
        let full = self.0.join(rel);
        if let Some(parent) = full.parent() {
            fs::create_dir_all(parent).expect("create parent dirs");
        }
        fs::write(full, text).expect("write fixture file");
    }

    fn init_valid_workspace(&self) {
        self.put("clippy.toml", "disallowed-methods = [\"std::fs::write\"]\n");
        self.put("crates/heliopause-fs/clippy.toml", "# allowed fs crate\n");
        self.put("xtask/fs_guard_crates.txt", "# Allowed external crates.\n");
        self.put(
            "Cargo.toml",
            "[workspace]\nmembers = [\"crates/heliopause-fs\", \"xtask\"]\nresolver = \"2\"\n",
        );
        self.put(
            "crates/heliopause-fs/Cargo.toml",
            "[package]\nname = \"heliopause-fs\"\nversion = \"0.1.0\"\nedition = \"2021\"\nlicense = \"Apache-2.0\"\n",
        );
        self.put("crates/heliopause-fs/src/lib.rs", "pub fn ok() {}\n");
        self.put(
            "xtask/Cargo.toml",
            "[package]\nname = \"xtask\"\nversion = \"0.1.0\"\nedition = \"2021\"\nlicense = \"Apache-2.0\"\n",
        );
        self.put("xtask/src/main.rs", "fn main() {}\n");
        self.lock();
    }

    fn lock(&self) {
        let status = Command::new(env!("CARGO"))
            .args(["generate-lockfile", "--offline"])
            .current_dir(&self.0)
            .status()
            .expect("run cargo generate-lockfile");
        assert!(status.success(), "generate-lockfile failed");
    }
}

impl Drop for TempTree {
    fn drop(&mut self) {
        let _ = fs::remove_dir_all(&self.0);
    }
}

fn run_xtask(args: &[&OsStr]) -> (Option<i32>, String, String) {
    let out = Command::new(env!("CARGO_BIN_EXE_xtask"))
        .args(args)
        .output()
        .expect("run xtask");
    (
        out.status.code(),
        String::from_utf8_lossy(&out.stdout).into_owned(),
        String::from_utf8_lossy(&out.stderr).into_owned(),
    )
}

fn guard(tree: &Path) -> (Option<i32>, String, String) {
    run_xtask(&["fs-guard".as_ref(), tree.as_os_str()])
}

#[test]
fn live_repo_help_and_usage_errors() {
    let repo = Path::new(env!("CARGO_MANIFEST_DIR"))
        .parent()
        .expect("repo root");
    let (code, stdout, stderr) = guard(repo);
    assert_eq!(code, Some(0), "stderr={stderr}");
    assert!(stdout.contains("fs-guard: ok"), "stdout={stdout}");

    let (help_code, help_out, _) = run_xtask(&["fs-guard".as_ref(), "--help".as_ref()]);
    assert_eq!(help_code, Some(0));
    assert!(help_out.contains("clippy") && help_out.contains("cargo tree"));
    assert!(help_out.contains("tests/test_fs_guard.py") && help_out.contains("retired"));

    assert_eq!(run_xtask(&["fs-guard".as_ref()]).0, Some(2));
    let tmp = TempTree::new("usage");
    assert_eq!(guard(&tmp.0.join("missing")).0, Some(2));
    tmp.put("plain.txt", "hi\n");
    assert_eq!(guard(&tmp.0.join("plain.txt")).0, Some(2));
}

#[test]
fn refuses_extra_dot_missing_and_symlinked_clippy_configs() {
    let extra = TempTree::new("extra-clippy");
    extra.init_valid_workspace();
    extra.put("crates/other/clippy.toml", "# bypass\n");
    let (code, _, stderr) = guard(&extra.0);
    assert_eq!(code, Some(3), "stderr={stderr}");
    assert!(
        stderr.contains("crates/other/clippy.toml"),
        "stderr={stderr}"
    );

    let dot = TempTree::new("dot-clippy");
    dot.init_valid_workspace();
    dot.put("crates/other/.clippy.toml", "# sneaky dot bypass\n");
    let (code, _, stderr) = guard(&dot.0);
    assert_eq!(code, Some(3), "stderr={stderr}");
    assert!(
        stderr.contains("crates/other/.clippy.toml"),
        "stderr={stderr}"
    );

    let upper = TempTree::new("upper-clippy");
    upper.init_valid_workspace();
    upper.put("crates/other/.CLIPPY.TOML", "# case bypass\n");
    let (code, _, stderr) = guard(&upper.0);
    assert_eq!(code, Some(3), "stderr={stderr}");
    assert!(
        stderr.contains("crates/other/.CLIPPY.TOML"),
        "stderr={stderr}"
    );

    let missing = TempTree::new("missing-clippy");
    missing.init_valid_workspace();
    fs::remove_file(missing.0.join("clippy.toml")).expect("remove root clippy.toml");
    let (code, _, stderr) = guard(&missing.0);
    assert_eq!(code, Some(3), "stderr={stderr}");
    assert!(
        stderr.contains("missing required clippy config"),
        "stderr={stderr}"
    );

    #[cfg(unix)]
    {
        let sym = TempTree::new("sym-clippy");
        sym.init_valid_workspace();
        let outside = TempTree::new("outside");
        outside.put("empty.toml", "# empty\n");
        fs::remove_file(sym.0.join("clippy.toml")).expect("remove clippy.toml");
        std::os::unix::fs::symlink(outside.0.join("empty.toml"), sym.0.join("clippy.toml"))
            .expect("symlink clippy.toml");
        let (code, _, stderr) = guard(&sym.0);
        assert_eq!(code, Some(3), "stderr={stderr}");
        assert!(
            stderr.contains("clippy config must be a regular file"),
            "stderr={stderr}"
        );

        let sym_allow = TempTree::new("sym-allow");
        sym_allow.init_valid_workspace();
        outside.put("crates.txt", "# empty\n");
        fs::remove_file(sym_allow.0.join("xtask/fs_guard_crates.txt")).expect("rm allow");
        std::os::unix::fs::symlink(
            outside.0.join("crates.txt"),
            sym_allow.0.join("xtask/fs_guard_crates.txt"),
        )
        .expect("symlink allow");
        let (code, _, stderr) = guard(&sym_allow.0);
        assert_eq!(code, Some(3), "stderr={stderr}");
        assert!(
            stderr.contains("xtask/fs_guard_crates.txt"),
            "stderr={stderr}"
        );

        // Trailing slash and `/.` on a symlinked root must still be refused.
        let real_root = TempTree::new("real-root");
        real_root.init_valid_workspace();
        let sym_holder = TempTree::new("sym-root");
        let link = sym_holder.0.join("link");
        std::os::unix::fs::symlink(&real_root.0, &link).expect("symlink root");
        for suffix in ["/", "/."] {
            let arg = format!("{}{suffix}", link.display());
            let (code, _, stderr) = run_xtask(&["fs-guard".as_ref(), arg.as_ref()]);
            assert_eq!(code, Some(3), "suffix={suffix} stderr={stderr}");
            assert!(stderr.contains("symlink refused"), "stderr={stderr}");
        }
    }
}

#[test]
fn refuses_excluded_local_crates_transitive_optional_windows_bad_license_and_cargo_tree_errors() {
    // Excluded local vendor crate + renamed transitive Windows-only optional dep.
    let excluded = TempTree::new("excluded");
    excluded.init_valid_workspace();
    excluded.put(
        "Cargo.toml",
        "[workspace]\nmembers = [\"crates/heliopause-fs\", \"crates/app\", \"xtask\"]\nexclude = [\"vendor\"]\nresolver = \"2\"\n",
    );
    excluded.put(
        "vendor/reqwest/Cargo.toml",
        "[package]\nname = \"reqwest\"\nversion = \"0.1.0\"\nedition = \"2021\"\nlicense = \"GPL-3.0-only\"\n",
    );
    excluded.put("vendor/reqwest/src/lib.rs", "");
    excluded.put(
        "vendor/mid/Cargo.toml",
        "[package]\nname = \"mid\"\nversion = \"0.1.0\"\nedition = \"2021\"\nlicense = \"MIT\"\n\
         [dependencies]\nhttp = { path = \"../reqwest\", package = \"reqwest\" }\n",
    );
    excluded.put("vendor/mid/src/lib.rs", "");
    excluded.put(
        "vendor/helper/Cargo.toml",
        "[package]\nname = \"helper\"\nversion = \"0.1.0\"\nedition = \"2021\"\nlicense = \"MIT\"\n",
    );
    excluded.put(
        "vendor/helper/src/lib.rs",
        "pub fn w() { let _ = std::fs::write(\"a\", b\"b\"); }\n",
    );
    excluded.put(
        "crates/app/Cargo.toml",
        "[package]\nname = \"app\"\nversion = \"0.1.0\"\nedition = \"2021\"\nlicense = \"Apache-2.0\"\n\
         [features]\nextra = [\"dep:mid\"]\n\
         [dependencies]\nhelper = { path = \"../../vendor/helper\" }\n\
         [target.'cfg(windows)'.dependencies]\nmid = { path = \"../../vendor/mid\", optional = true }\n",
    );
    excluded.put("crates/app/src/lib.rs", "pub fn ok() {}\n");
    excluded.lock();

    let (code, _, stderr) = guard(&excluded.0);
    assert_eq!(code, Some(3), "stderr={stderr}");
    for expected in ["helper v0.1.0", "mid v0.1.0", "reqwest v0.1.0"] {
        assert!(
            stderr.contains(expected),
            "missing '{expected}' in stderr:\n{stderr}"
        );
    }

    // Workspace member with non-Apache-2.0 license.
    let bad_lic = TempTree::new("bad-lic");
    bad_lic.init_valid_workspace();
    bad_lic.put(
        "xtask/Cargo.toml",
        "[package]\nname = \"xtask\"\nversion = \"0.1.0\"\nedition = \"2021\"\nlicense = \"GPL-3.0-only\"\n",
    );
    bad_lic.lock();
    let (code, _, stderr) = guard(&bad_lic.0);
    assert_eq!(code, Some(3), "stderr={stderr}");
    assert!(stderr.contains("Apache-2.0"), "stderr={stderr}");

    // Workspace member inside a skipped directory (.venv) must be refused.
    let venv_ws = TempTree::new("venv-ws");
    venv_ws.init_valid_workspace();
    venv_ws.put(
        "Cargo.toml",
        "[workspace]\nmembers = [\"crates/heliopause-fs\", \"xtask\", \".venv/helper\"]\nresolver = \"2\"\n",
    );
    venv_ws.put(
        ".venv/helper/Cargo.toml",
        "[package]\nname = \"helper\"\nversion = \"0.1.0\"\nedition = \"2021\"\nlicense = \"Apache-2.0\"\n",
    );
    venv_ws.put(".venv/helper/clippy.toml", "# hidden override\n");
    venv_ws.put(".venv/helper/src/lib.rs", "pub fn ok() {}\n");
    venv_ws.lock();
    let (code, _, stderr) = guard(&venv_ws.0);
    assert_eq!(code, Some(3), "stderr={stderr}");
    assert!(
        stderr.contains("skipped directory '.venv'"),
        "stderr={stderr}"
    );

    // Missing Cargo.lock must fail closed because cargo tree runs with --locked.
    let unlocked = TempTree::new("unlocked");
    unlocked.init_valid_workspace();
    fs::remove_file(unlocked.0.join("Cargo.lock")).expect("remove lockfile");
    let (code, _, stderr) = guard(&unlocked.0);
    assert_eq!(code, Some(3), "stderr={stderr}");
    assert!(stderr.contains("cargo tree failed"), "stderr={stderr}");
}
