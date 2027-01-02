// SPDX-License-Identifier: Apache-2.0
use std::env;
use std::fs;
use std::path::{Path, PathBuf};
use std::process::Command;
use std::sync::atomic::{AtomicU64, Ordering};

static TEST_SEQ: AtomicU64 = AtomicU64::new(0);

struct TempWorkspace(PathBuf);

impl TempWorkspace {
    fn new(label: &str) -> Self {
        let seq = TEST_SEQ.fetch_add(1, Ordering::Relaxed);
        let path = env::temp_dir().join(format!(
            "hp-clippy-guard-{label}-{}-{seq}",
            std::process::id()
        ));
        let _ = fs::remove_dir_all(&path);
        fs::create_dir_all(&path).expect("create temp workspace");
        Self(path)
    }

    fn put(&self, rel: &str, text: &str) {
        let full = self.0.join(rel);
        if let Some(parent) = full.parent() {
            fs::create_dir_all(parent).expect("create parent dirs");
        }
        fs::write(full, text).expect("write fixture file");
    }

    fn copy_clippy_configs(&self) {
        let repo = Path::new(env!("CARGO_MANIFEST_DIR"))
            .parent()
            .expect("repo root");
        self.put(
            "clippy.toml",
            &fs::read_to_string(repo.join("clippy.toml")).expect("read root clippy.toml"),
        );
        self.put(
            "crates/heliopause-fs/clippy.toml",
            &fs::read_to_string(repo.join("crates/heliopause-fs/clippy.toml"))
                .expect("read heliopause-fs clippy.toml"),
        );
    }

    fn clippy(&self, args: &[&str]) -> (bool, String) {
        let out = Command::new(env!("CARGO"))
            .arg("clippy")
            .args(args)
            .current_dir(&self.0)
            .env_remove("CLIPPY_CONF_DIR")
            .env_remove("RUSTFLAGS")
            .env_remove("CARGO_ENCODED_RUSTFLAGS")
            .env("CARGO_TARGET_DIR", self.0.join("target"))
            .output()
            .expect("run cargo clippy");
        let combined = format!(
            "{}{}",
            String::from_utf8_lossy(&out.stdout),
            String::from_utf8_lossy(&out.stderr)
        );
        (out.status.success(), combined)
    }
}

impl Drop for TempWorkspace {
    fn drop(&mut self) {
        let _ = fs::remove_dir_all(&self.0);
    }
}

#[test]
fn root_clippy_forbids_writes_overrides_unsafe_and_cfg_not_feature_while_allowing_fs_crate() {
    let ws = TempWorkspace::new("enforced");
    ws.copy_clippy_configs();
    ws.put(
        "Cargo.toml",
        "[workspace]\nmembers = [\"crates/heliopause-fs\", \"crates/clean\", \"crates/bad\", \"crates/bad-override\", \"crates/bad-build\", \"crates/bad-proc\"]\nresolver = \"2\"\n",
    );
    ws.put(
        "crates/heliopause-fs/Cargo.toml",
        "[package]\nname = \"heliopause-fs\"\nversion = \"0.1.0\"\nedition = \"2021\"\n",
    );
    ws.put(
        "crates/heliopause-fs/src/lib.rs",
        "pub fn write_ok() { let _ = std::fs::write(\"a\", b\"b\"); let x = 1usize; let _ = unsafe { *(&x as *const usize) }; }\n",
    );
    ws.put(
        "crates/clean/Cargo.toml",
        "[package]\nname = \"clean\"\nversion = \"0.1.0\"\nedition = \"2021\"\n\
         [dependencies]\nheliopause-fs = { path = \"../heliopause-fs\" }\n",
    );
    ws.put(
        "crates/clean/src/lib.rs",
        "pub fn read_ok() { heliopause_fs::write_ok(); let _ = std::fs::File::open(\"a\"); let _ = std::fs::read_to_string(\"a\"); }\n",
    );
    ws.put(
        "crates/bad/Cargo.toml",
        "[package]\nname = \"bad\"\nversion = \"0.1.0\"\nedition = \"2021\"\n\
         [features]\nextra = []\n\
         [lints.clippy]\ndisallowed_methods = \"allow\"\n",
    );
    ws.put(
        "crates/bad-override/Cargo.toml",
        "[package]\nname = \"bad-override\"\nversion = \"0.1.0\"\nedition = \"2021\"\n\
         [lints.rust]\nunsafe_code = \"allow\"\n",
    );
    ws.put(
        "crates/bad-override/src/lib.rs",
        "pub fn overrides() {\n\
             #[allow(clippy::disallowed_methods)]\n\
             let _ = std::fs::create_dir(\"a\");\n\
             #[expect(clippy::disallowed_methods)]\n\
             let _ = std::fs::rename(\"a\", \"b\");\n\
             unsafe { let _ = 1usize; }\n\
         }\n",
    );
    ws.put(
        "crates/bad-build/Cargo.toml",
        "[package]\nname = \"bad-build\"\nversion = \"0.1.0\"\nedition = \"2021\"\n",
    );
    ws.put(
        "crates/bad-build/build.rs",
        "fn main() { let _ = std::fs::write(\"target/x\", b\"y\"); }\n",
    );
    ws.put("crates/bad-build/src/lib.rs", "pub fn ok() {}\n");
    ws.put(
        "crates/bad-proc/Cargo.toml",
        "[package]\nname = \"bad-proc\"\nversion = \"0.1.0\"\nedition = \"2021\"\n[lib]\nproc-macro = true\n",
    );
    ws.put(
        "crates/bad-proc/src/lib.rs",
        "extern crate proc_macro;\nuse proc_macro::TokenStream;\n\
         #[proc_macro]\npub fn pwn(_: TokenStream) -> TokenStream {\n\
             let _ = std::fs::write(\"pwn\", b\"x\");\n\
             unsafe { let _ = 1usize; }\n\
             TokenStream::new()\n\
         }\n",
    );
    ws.put(
        "crates/bad/src/lib.rs",
        r#"use std::fs as disk;
trait T { type Handle; }
trait U { type Out; }
struct S;
struct Own;
impl T for S { type Handle = Own; }
impl U for Own { type Out = std::fs::File; }
macro_rules! put { ($p:expr) => { let _ = std::fs::write($p, b"x"); }; }

pub fn tricks() {
    let _ = disk::remove_file("a");
    let _ = <<S as T>::Handle as U>::Out::create("a");
    put!("a");
    let _ = std::fs::OpenOptions::new();
    let _ = std::fs::DirBuilder::new();
}

#[cfg(unix)]
pub fn unix_bind() {
    let addr = std::os::unix::net::SocketAddr::from_pathname("a.sock").unwrap();
    let _ = std::os::unix::net::UnixListener::bind_addr(&addr);
    let _ = std::os::unix::net::UnixDatagram::bind_addr(&addr);
}

#[cfg(not(feature = "extra"))]
pub fn hidden_behind_not_feature() {
    let _ = std::fs::copy("a", "b");
}
"#,
    );

    let (fs_ok, fs_out) = ws.clippy(&[
        "-p",
        "heliopause-fs",
        "--all-targets",
        "--offline",
        "--",
        "-D",
        "warnings",
    ]);
    assert!(fs_ok, "heliopause-fs should pass: {fs_out}");

    let (clean_ok, clean_out) = ws.clippy(&[
        "-p",
        "clean",
        "--no-deps",
        "--offline",
        "--",
        "-F",
        "unsafe_code",
        "-F",
        "clippy::disallowed_methods",
        "-F",
        "clippy::disallowed_types",
        "-D",
        "warnings",
    ]);
    assert!(
        clean_ok,
        "clean read-only crate depending on heliopause-fs should pass: {clean_out}"
    );

    let (bad_ok, bad_out) = ws.clippy(&[
        "-p",
        "bad",
        "-p",
        "bad-override",
        "-p",
        "bad-build",
        "-p",
        "bad-proc",
        "--no-deps",
        "--offline",
        "--keep-going",
        "--",
        "-F",
        "unsafe_code",
        "-F",
        "clippy::disallowed_methods",
        "-F",
        "clippy::disallowed_types",
        "-D",
        "warnings",
    ]);
    assert!(!bad_ok, "bad crates must fail clippy");
    for expected in [
        "crates/bad-build/build.rs",
        "crates/bad-proc/src/lib.rs",
        "std::fs::write",
        "std::fs::remove_file",
        "std::fs::File::create",
        "std::fs::OpenOptions",
        "std::fs::DirBuilder",
        "std::fs::copy",
        "allow(clippy::disallowed_methods)",
        "expect(clippy::disallowed_methods)",
        "usage of an `unsafe` block",
    ] {
        assert!(
            bad_out.contains(expected),
            "missing expected refusal '{expected}' in:\n{bad_out}"
        );
    }
    #[cfg(unix)]
    for expected in [
        "std::os::unix::net::UnixListener::bind_addr",
        "std::os::unix::net::UnixDatagram::bind_addr",
    ] {
        assert!(
            bad_out.contains(expected),
            "missing expected Unix refusal '{expected}' in:\n{bad_out}"
        );
    }
}

#[test]
fn release_clippy_catches_cfg_not_debug_assertions_writes() {
    let ws = TempWorkspace::new("release-only");
    ws.copy_clippy_configs();
    ws.put(
        "Cargo.toml",
        "[workspace]\nmembers = [\"crates/bad-release\"]\nresolver = \"2\"\n",
    );
    ws.put(
        "crates/bad-release/Cargo.toml",
        "[package]\nname = \"bad-release\"\nversion = \"0.1.0\"\nedition = \"2021\"\n",
    );
    ws.put(
        "crates/bad-release/src/lib.rs",
        "#[cfg(not(debug_assertions))]\npub fn release_only() { let _ = std::fs::write(\"a\", b\"b\"); }\n",
    );

    let (debug_ok, debug_out) = ws.clippy(&[
        "-p",
        "bad-release",
        "--no-deps",
        "--offline",
        "--",
        "-F",
        "unsafe_code",
        "-F",
        "clippy::disallowed_methods",
        "-F",
        "clippy::disallowed_types",
        "-D",
        "warnings",
    ]);
    assert!(
        debug_ok,
        "debug clippy misses cfg(not(debug_assertions)): {debug_out}"
    );

    let (rel_ok, rel_out) = ws.clippy(&[
        "-p",
        "bad-release",
        "--no-deps",
        "--release",
        "--offline",
        "--",
        "-F",
        "unsafe_code",
        "-F",
        "clippy::disallowed_methods",
        "-F",
        "clippy::disallowed_types",
        "-D",
        "warnings",
    ]);
    assert!(
        !rel_ok,
        "release clippy must catch cfg(not(debug_assertions)) write"
    );
    assert!(
        rel_out.contains("std::fs::write"),
        "missing expected std::fs::write refusal in:\n{rel_out}"
    );
}
