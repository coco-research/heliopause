// SPDX-License-Identifier: Apache-2.0
//! Compiler-backed filesystem and dependency guard for Heliopause.
//!
//! Works together with root `clippy.toml` and `crates/heliopause-fs/clippy.toml`
//! (enforced via `cargo clippy ... -F unsafe_code -F clippy::disallowed_methods
//! -F clippy::disallowed_types` in CI):
//! 1. Verifies that exactly two Clippy config files exist in the tree —
//!    `clippy.toml` and `crates/heliopause-fs/clippy.toml` — with zero extra
//!    `clippy.toml` or `.clippy.toml` overrides and no symlinks.
//! 2. Verifies via `cargo tree` that every direct and transitive crate across
//!    all features, all targets, and normal/build/dev edges is either a
//!    workspace member (with `Apache-2.0` licence) or listed letter for letter
//!    in `xtask/fs_guard_crates.txt` (empty today).
//!
//! Replaces `tests/test_fs_guard.py`, which stays in place until the legacy
//! Python runtime is retired.

use std::collections::BTreeSet;
use std::env;
use std::ffi::{OsStr, OsString};
use std::fs;
use std::io;
use std::path::{Path, PathBuf};
use std::process::{Command, ExitCode};

use crate::{write_stderr, write_stdout};

pub const HELP_TEXT: &str = "\
usage: cargo xtask fs-guard <tree>
Compiler-backed (clippy + cargo tree) filesystem and dependency guard:
  1. Verifies exact regular files `clippy.toml` and `crates/heliopause-fs/clippy.toml`
     exist with zero extra `clippy.toml` or `.clippy.toml` files and no symlinks.
  2. Runs `cargo tree --locked --offline` across all features, all targets, and
     normal/build/dev edges; refuses any crate not in workspace members (Apache-2.0)
     or listed letter for letter in `<tree>/xtask/fs_guard_crates.txt`.
Honest limits: Clippy checks compiled CI targets (Linux/macOS across default,
--no-default-features, and --all-features; other OS targets and mixed feature
combinations are outside scope), std::process::Command is not banned globally,
and unused [workspace.dependencies] entries are checked once referenced.
Replaces: tests/test_fs_guard.py (kept until legacy Python runtime is retired).
Exit: 0 ok, 2 bad usage/missing dir, 3 violation/symlink/cargo tree failure.";

const REQUIRED_CLIPPY_CONFIGS: [&str; 2] = ["clippy.toml", "crates/heliopause-fs/clippy.toml"];
const WORKSPACE_LICENSE: &str = "Apache-2.0";

pub fn run(args: &[OsString]) -> ExitCode {
    if args.len() == 1 && matches!(args[0].to_str(), Some("-h") | Some("--help")) {
        write_stdout(HELP_TEXT);
        return ExitCode::SUCCESS;
    }
    if args.len() != 1 {
        write_stderr(HELP_TEXT);
        return ExitCode::from(2);
    }
    let raw: PathBuf = Path::new(&args[0]).components().collect();
    match fs::symlink_metadata(&raw) {
        Ok(meta) if meta.file_type().is_symlink() => {
            return fail(3, format!("symlink refused: {}", raw.display()));
        }
        Ok(meta) if !meta.file_type().is_dir() => {
            return fail(2, format!("not a directory: {}", raw.display()));
        }
        Ok(_) => {}
        Err(err)
            if matches!(
                err.kind(),
                io::ErrorKind::NotFound | io::ErrorKind::NotADirectory
            ) =>
        {
            return fail(2, format!("missing tree: {}", raw.display()));
        }
        Err(err) => return fail(3, format!("cannot inspect {}: {err}", raw.display())),
    }
    let root = match fs::canonicalize(&raw) {
        Ok(path) if path.is_dir() => path,
        Ok(_) => return fail(2, format!("not a directory: {}", raw.display())),
        Err(err) => return fail(3, format!("cannot access {}: {err}", raw.display())),
    };

    match check_tree(&root) {
        Ok(findings) if findings.is_empty() => {
            write_stdout("fs-guard: ok");
            ExitCode::SUCCESS
        }
        Ok(findings) => {
            for finding in findings {
                write_stderr(&format!("fs-guard: {finding}"));
            }
            ExitCode::from(3)
        }
        Err(msg) => fail(3, msg),
    }
}

fn fail(code: u8, msg: String) -> ExitCode {
    write_stderr(&format!("fs-guard: {msg}"));
    ExitCode::from(code)
}

fn rel_str(root: &Path, path: &Path) -> String {
    path.strip_prefix(root)
        .unwrap_or(path)
        .to_string_lossy()
        .replace(std::path::MAIN_SEPARATOR, "/")
}

fn check_tree(root: &Path) -> Result<Vec<String>, String> {
    let mut findings = Vec::new();
    check_clippy_configs(root, &mut findings);
    let allowed = match load_allowed_crates(root) {
        Ok(set) => set,
        Err(errs) => {
            findings.extend(errs);
            BTreeSet::new()
        }
    };
    if findings.is_empty() {
        check_crate_tree(root, &allowed, &mut findings);
    }
    Ok(findings)
}

fn check_clippy_configs(root: &Path, findings: &mut Vec<String>) {
    let mut found = BTreeSet::new();
    let mut stack = vec![root.to_path_buf()];
    while let Some(dir) = stack.pop() {
        let mut entries = match fs::read_dir(&dir) {
            Ok(rd) => {
                let mut paths = Vec::new();
                for item in rd {
                    match item {
                        Ok(entry) => paths.push(entry.path()),
                        Err(err) => {
                            findings.push(format!("{}: read error: {err}", rel_str(root, &dir)));
                        }
                    }
                }
                paths
            }
            Err(err) => {
                findings.push(format!("{}: cannot read dir: {err}", rel_str(root, &dir)));
                continue;
            }
        };
        entries.sort();

        for entry in entries {
            let rel = rel_str(root, &entry);
            let meta = match fs::symlink_metadata(&entry) {
                Ok(meta) => meta,
                Err(err) => {
                    findings.push(format!("{rel}: cannot stat: {err}"));
                    continue;
                }
            };
            let name = entry.file_name().and_then(OsStr::to_str);
            let is_symlink = meta.file_type().is_symlink();
            let is_clippy = name.is_some_and(|n| {
                n.eq_ignore_ascii_case("clippy.toml") || n.eq_ignore_ascii_case(".clippy.toml")
            });
            if dir == root && matches!(name, Some(".git" | "target" | ".venv")) {
                if is_symlink {
                    findings.push(format!("{rel}: symlink refused"));
                }
                continue;
            }
            if is_clippy {
                if is_symlink || !meta.file_type().is_file() {
                    findings.push(format!("{rel}: clippy config must be a regular file"));
                } else {
                    found.insert(rel);
                }
                continue;
            }
            if is_symlink {
                findings.push(format!("{rel}: symlink refused"));
            } else if meta.file_type().is_dir() {
                stack.push(entry);
            }
        }
    }

    for required in REQUIRED_CLIPPY_CONFIGS {
        if !found.contains(required) {
            findings.push(format!("{required}: missing required clippy config"));
        }
    }
    for path in &found {
        if !REQUIRED_CLIPPY_CONFIGS.contains(&path.as_str()) {
            findings.push(format!(
                "{path}: unexpected clippy config (only clippy.toml and crates/heliopause-fs/clippy.toml are allowed)"
            ));
        }
    }
}

fn load_allowed_crates(root: &Path) -> Result<BTreeSet<String>, Vec<String>> {
    let xtask_dir = root.join("xtask");
    match fs::symlink_metadata(&xtask_dir) {
        Ok(meta) if !meta.file_type().is_symlink() && meta.file_type().is_dir() => {}
        Ok(_) => return Err(vec!["xtask: must be a real directory".into()]),
        Err(err) => return Err(vec![format!("xtask: cannot inspect: {err}")]),
    }
    let path = xtask_dir.join("fs_guard_crates.txt");
    match fs::symlink_metadata(&path) {
        Ok(meta) if !meta.file_type().is_symlink() && meta.file_type().is_file() => {}
        Ok(_) => {
            return Err(vec![
                "xtask/fs_guard_crates.txt: must be a regular file".into()
            ]);
        }
        Err(err) => {
            return Err(vec![format!(
                "xtask/fs_guard_crates.txt: missing or unreadable: {err}"
            )]);
        }
    }
    let bytes = fs::read(&path)
        .map_err(|err| vec![format!("xtask/fs_guard_crates.txt: cannot read: {err}")])?;
    let text = std::str::from_utf8(&bytes)
        .map_err(|_| vec!["xtask/fs_guard_crates.txt: must be valid UTF-8".into()])?;
    parse_allowed_crates(text)
}

fn parse_allowed_crates(text: &str) -> Result<BTreeSet<String>, Vec<String>> {
    let mut allowed = BTreeSet::new();
    let mut errors = Vec::new();
    for (idx, raw) in text.lines().enumerate() {
        let line_no = idx + 1;
        let line = raw.trim();
        if line.is_empty() || line.starts_with('#') {
            continue;
        }
        if line.ends_with(" (*)") {
            errors.push(format!(
                "xtask/fs_guard_crates.txt:{line_no}: remove trailing ' (*)' marker"
            ));
            continue;
        }
        let Some((pkg, lic)) = line.rsplit_once('|') else {
            errors.push(format!(
                "xtask/fs_guard_crates.txt:{line_no}: expected '<package>|<license>'"
            ));
            continue;
        };
        if pkg != pkg.trim() || lic != lic.trim() || pkg.is_empty() || lic.is_empty() {
            errors.push(format!(
                "xtask/fs_guard_crates.txt:{line_no}: empty or padded package/license"
            ));
            continue;
        }
        let base = pkg.strip_suffix(" (proc-macro)").unwrap_or(pkg);
        if base.contains('(') || base.contains(')') {
            errors.push(format!(
                "xtask/fs_guard_crates.txt:{line_no}: path or git crate sources are refused"
            ));
            continue;
        }
        let mut parts = base.split_whitespace();
        let valid_pkg = matches!(
            (parts.next(), parts.next(), parts.next()),
            (Some(name), Some(ver), None) if !name.is_empty() && is_semver_version(ver)
        );
        if !valid_pkg {
            errors.push(format!(
                "xtask/fs_guard_crates.txt:{line_no}: expected '<name> v<version>[ (proc-macro)]|<license>'"
            ));
            continue;
        }
        allowed.insert(line.to_string());
    }
    if errors.is_empty() {
        Ok(allowed)
    } else {
        Err(errors)
    }
}

fn is_semver_ident(part: &str) -> bool {
    !part.is_empty()
        && part.split('.').all(|seg| {
            !seg.is_empty() && seg.bytes().all(|b| b.is_ascii_alphanumeric() || b == b'-')
        })
}

fn is_semver_version(ver: &str) -> bool {
    let Some(rest) = ver.strip_prefix('v') else {
        return false;
    };
    let (before_build, build) = rest
        .split_once('+')
        .map_or((rest, None), |(a, b)| (a, Some(b)));
    let (core, pre) = before_build
        .split_once('-')
        .map_or((before_build, None), |(a, b)| (a, Some(b)));
    let mut nums = core.split('.');
    let core_ok = matches!(
        (nums.next(), nums.next(), nums.next(), nums.next()),
        (Some(a), Some(b), Some(c), None)
            if !a.is_empty()
                && !b.is_empty()
                && !c.is_empty()
                && a.bytes().all(|x| x.is_ascii_digit())
                && b.bytes().all(|x| x.is_ascii_digit())
                && c.bytes().all(|x| x.is_ascii_digit())
                && (a.len() == 1 || !a.starts_with('0'))
                && (b.len() == 1 || !b.starts_with('0'))
                && (c.len() == 1 || !c.starts_with('0'))
    );
    core_ok && pre.is_none_or(is_semver_ident) && build.is_none_or(is_semver_ident)
}

fn parse_tree_rows(stdout: &str) -> Result<BTreeSet<(String, String)>, String> {
    let mut rows = BTreeSet::new();
    for raw in stdout.lines() {
        let line = raw.trim_end_matches('\r');
        if line.is_empty() {
            continue;
        }
        let no_dedupe = line.strip_suffix(" (*)").unwrap_or(line);
        let Some(clean) = no_dedupe.strip_suffix('\t') else {
            return Err(format!("unexpected cargo tree output line: {line}"));
        };
        let Some((pkg, lic)) = clean.split_once('\t') else {
            return Err(format!("unexpected cargo tree output line: {line}"));
        };
        if lic.contains('\t') {
            return Err(format!("ambiguous cargo tree license field: {line}"));
        }
        rows.insert((pkg.to_string(), lic.to_string()));
    }
    Ok(rows)
}

fn extract_member_dir(pkg: &str) -> Option<&Path> {
    let rest = pkg.split_once(' ')?.1;
    let rest = rest.split_once(' ')?.1;
    let rest = rest.strip_prefix("(proc-macro) ").unwrap_or(rest);
    let dir = rest.strip_prefix('(')?.strip_suffix(')')?;
    Some(Path::new(dir))
}

fn run_cargo_tree(root: &Path, extra_args: &[&str]) -> Result<BTreeSet<(String, String)>, String> {
    let manifest = root.join("Cargo.toml");
    match fs::symlink_metadata(&manifest) {
        Ok(meta) if !meta.file_type().is_symlink() && meta.file_type().is_file() => {}
        Ok(_) => return Err("Cargo.toml: must be a regular file".into()),
        Err(err) => return Err(format!("Cargo.toml: cannot inspect: {err}")),
    }
    if let Ok(meta) = fs::symlink_metadata(root.join("Cargo.lock")) {
        if meta.file_type().is_symlink() || !meta.file_type().is_file() {
            return Err("Cargo.lock: must be a regular file".into());
        }
    }
    let cargo = env::var_os("CARGO").unwrap_or_else(|| OsString::from("cargo"));
    let output = Command::new(cargo)
        .arg("tree")
        .arg("--manifest-path")
        .arg(&manifest)
        .args(extra_args)
        .args([
            "--prefix",
            "none",
            "--locked",
            "--offline",
            "-f",
            "{p}\t{l}\t",
        ])
        .current_dir(root)
        .env_remove("CLIPPY_CONF_DIR")
        .output()
        .map_err(|err| format!("failed to run cargo tree: {err}"))?;
    if !output.status.success() {
        let stderr = String::from_utf8_lossy(&output.stderr);
        let detail = stderr.trim();
        return Err(format!("cargo tree failed: {detail}"));
    }
    let stdout = String::from_utf8(output.stdout)
        .map_err(|_| "cargo tree produced non-UTF-8 output".to_string())?;
    parse_tree_rows(&stdout)
}

fn verify_crate_lists(
    root: &Path,
    own_members: &BTreeSet<(String, String)>,
    all_crates: &BTreeSet<(String, String)>,
    allowed: &BTreeSet<String>,
    findings: &mut Vec<String>,
) {
    if own_members.is_empty() {
        findings.push("cargo tree returned zero workspace members".into());
        return;
    }
    for (pkg, lic) in own_members {
        if lic != WORKSPACE_LICENSE {
            findings.push(format!(
                "workspace member must declare license {WORKSPACE_LICENSE}: {pkg}|{lic}"
            ));
        }
        let Some(member_dir) = extract_member_dir(pkg) else {
            findings.push(format!("workspace member missing local path: {pkg}"));
            continue;
        };
        let Ok(rel) = member_dir.strip_prefix(root) else {
            findings.push(format!("workspace member outside tree root: {pkg}"));
            continue;
        };
        if let Some(first) = rel.components().next().and_then(|c| c.as_os_str().to_str()) {
            if matches!(first, ".git" | "target" | ".venv") {
                findings.push(format!(
                    "workspace member inside skipped directory '{first}': {pkg}"
                ));
            }
        }
    }
    if all_crates.is_empty() {
        findings.push("cargo tree returned zero crates".into());
        return;
    }
    for row @ (pkg, lic) in all_crates {
        let formatted = format!("{pkg}|{lic}");
        if !own_members.contains(row) && !allowed.contains(&formatted) {
            findings.push(format!("unapproved crate: {formatted}"));
        }
    }
}

fn check_crate_tree(root: &Path, allowed: &BTreeSet<String>, findings: &mut Vec<String>) {
    let own_members = match run_cargo_tree(root, &["--workspace", "--depth", "0"]) {
        Ok(rows) => rows,
        Err(err) => {
            findings.push(err);
            return;
        }
    };
    let all_crates = match run_cargo_tree(
        root,
        &[
            "--workspace",
            "--all-features",
            "--target",
            "all",
            "-e",
            "normal,build,dev",
        ],
    ) {
        Ok(rows) => rows,
        Err(err) => {
            findings.push(err);
            return;
        }
    };
    verify_crate_lists(root, &own_members, &all_crates, allowed, findings);
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn allow_list_parser_accepts_registry_rows_and_rejects_bad_sources() {
        let ok = "\
# comment
serde v1.0.219|MIT OR Apache-2.0
serde_derive v1.0.219 (proc-macro)|MIT OR Apache-2.0
r-efi v5.2.0|MIT OR Apache-2.0 OR LGPL-2.1-or-later
";
        let parsed = parse_allowed_crates(ok).expect("valid allow-list");
        assert_eq!(parsed.len(), 3);
        assert!(parsed.contains("serde v1.0.219|MIT OR Apache-2.0"));

        for bad in [
            "helper v0.1.0 (/tmp/vendor/helper)|MIT",
            "helper v0.1.0 (https://example.com/repo.git#abc)|MIT",
            "helper v0.1.0 (proc-macro) (/tmp/pm)|MIT",
            "empty-lic v0.1.0|",
            "no-pipe-row",
            "serde v1.0.219|MIT (*)",
            "serde 1.0.219|MIT",
            "serde v|MIT",
            "serde vgarbage|MIT",
            "serde v1.0.0-|MIT",
        ] {
            assert!(
                parse_allowed_crates(bad).is_err(),
                "expected rejection for {bad:?}"
            );
        }
    }

    #[test]
    fn verify_crate_lists_enforces_exact_match_license_paths_and_dedupe_normalization() {
        let root = Path::new("/repo");
        let own = parse_tree_rows(
            "heliopause-fs v0.1.0 (/repo/crates/heliopause-fs)\tApache-2.0\t (*)\n\
             xtask v0.1.0 (/repo/xtask)\tApache-2.0\t\n",
        )
        .unwrap();
        let all = parse_tree_rows(
            "heliopause-fs v0.1.0 (/repo/crates/heliopause-fs)\tApache-2.0\t\n\
             xtask v0.1.0 (/repo/xtask)\tApache-2.0\t\n\
             r-efi v5.2.0\tMIT OR Apache-2.0 OR LGPL-2.1-or-later\t (*)\n",
        )
        .unwrap();
        let allowed =
            parse_allowed_crates("r-efi v5.2.0|MIT OR Apache-2.0 OR LGPL-2.1-or-later\n").unwrap();
        let mut findings = Vec::new();
        verify_crate_lists(root, &own, &all, &allowed, &mut findings);
        assert!(findings.is_empty(), "findings={findings:?}");

        let changed_lic = parse_allowed_crates("r-efi v5.2.0|MIT\n").unwrap();
        let mut lic_findings = Vec::new();
        verify_crate_lists(root, &own, &all, &changed_lic, &mut lic_findings);
        assert_eq!(lic_findings.len(), 1);
        assert!(lic_findings[0].contains("unapproved crate: r-efi v5.2.0|"));

        let pipe_lic =
            parse_tree_rows("app v0.1.0 (/repo/crates/app)\tMIT|Apache-2.0\t\n").unwrap();
        let mut pipe_findings = Vec::new();
        verify_crate_lists(
            root,
            &pipe_lic,
            &pipe_lic,
            &BTreeSet::new(),
            &mut pipe_findings,
        );
        assert_eq!(pipe_findings.len(), 1);
        assert!(pipe_findings[0].contains("Apache-2.0"));

        let literal_star_lic =
            parse_tree_rows("app v0.1.0 (/repo/crates/app)\tApache-2.0 (*)\t\n").unwrap();
        let mut star_findings = Vec::new();
        verify_crate_lists(
            root,
            &literal_star_lic,
            &literal_star_lic,
            &BTreeSet::new(),
            &mut star_findings,
        );
        assert_eq!(star_findings.len(), 1);
        assert!(star_findings[0].contains("Apache-2.0"));

        let venv_member =
            parse_tree_rows("helper v0.1.0 (/repo/.venv/helper)\tApache-2.0\t\n").unwrap();
        let mut venv_findings = Vec::new();
        verify_crate_lists(
            root,
            &venv_member,
            &venv_member,
            &BTreeSet::new(),
            &mut venv_findings,
        );
        assert_eq!(venv_findings.len(), 1);
        assert!(venv_findings[0].contains("skipped directory '.venv'"));
    }
}
