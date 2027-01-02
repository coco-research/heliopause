// SPDX-License-Identifier: Apache-2.0
//! Pure-Rust `.public-exclude` parser and release tree validator.
//!
//! Replaces the `.public-exclude` filtering and tree validation logic of
//! `scripts/release-zip.sh`. The shell copy stays until the Rust rewrite
//! reaches full parity and legacy scripts are retired.
//! Does not sign manifests or publish archives.

use std::collections::{BTreeMap, BTreeSet};
use std::ffi::{OsStr, OsString};
use std::fs;
use std::path::{Path, PathBuf};
use std::process::ExitCode;

use crate::{path_bytes, write_stderr, write_stdout_bytes};

const HELP_TEXT: &str = "\
usage: cargo xtask release-zip-check <tree> [--exclude <file>] [--list-files]

Replaces the .public-exclude filtering and tree validation logic of
scripts/release-zip.sh. The shell copy stays until the Rust rewrite
reaches full parity and legacy scripts are retired.
Performs no signing or publishing.

Output prefixes entries with file\\t or stub\\t unless --list-files is set.

options:
  --exclude <file>  Path to .public-exclude (default: <tree>/.public-exclude).
  --list-files      Print bare sorted relative file paths (no type prefix).
  -h, --help        Show this help text.
";

struct Rule {
    rel: Vec<u8>,
    stub: bool,
}

struct TreeScan {
    dirs: BTreeSet<Vec<u8>>,
    files: BTreeMap<Vec<u8>, bool>,
    first_symlink: Option<Vec<u8>>,
}

struct Args {
    tree: PathBuf,
    exclude: Option<PathBuf>,
    list_files: bool,
}

fn lossy(bytes: &[u8]) -> std::borrow::Cow<'_, str> {
    String::from_utf8_lossy(bytes)
}

fn is_shell_space(byte: u8) -> bool {
    byte.is_ascii_whitespace() || byte == 0x0b
}

fn trim_space(bytes: &[u8]) -> &[u8] {
    let start = bytes
        .iter()
        .position(|&b| !is_shell_space(b))
        .unwrap_or(bytes.len());
    let end = bytes
        .iter()
        .rposition(|&b| !is_shell_space(b))
        .map_or(start, |i| i + 1);
    &bytes[start..end]
}

fn is_bad_exclude_path(rel: &[u8]) -> bool {
    rel.split(|&b| b == b'/')
        .any(|part| part.is_empty() || part == b"." || part == b"..")
}

fn parse_rules(raw: &[u8]) -> Result<Vec<Rule>, String> {
    let mut rules = Vec::new();
    let slice = raw.strip_suffix(b"\n").unwrap_or(raw);
    for line in slice.split(|&b| b == b'\n') {
        let line = line.strip_suffix(b"\r").unwrap_or(line);
        let without_comment = line.split(|&b| b == b'#').next().unwrap_or(b"");
        let trimmed = trim_space(without_comment);
        if trimmed.is_empty() {
            continue;
        }
        let (rel_raw, stub) = match trimmed.strip_suffix(b" => {}") {
            Some(prefix) => (trim_space(prefix), true),
            None => (trimmed, false),
        };
        if stub && rel_raw.ends_with(b"/") {
            return Err(format!(
                "release-zip: stub rule cannot target directory: {}",
                lossy(rel_raw)
            ));
        }
        let rel = rel_raw.strip_suffix(b"/").unwrap_or(rel_raw);
        if is_bad_exclude_path(rel) {
            return Err(format!("bad exclude path: {}", lossy(rel)));
        }
        rules.push(Rule {
            rel: rel.to_vec(),
            stub,
        });
    }
    Ok(rules)
}

fn join_rel(parent: &[u8], name: &[u8]) -> Vec<u8> {
    if parent.is_empty() {
        return name.to_vec();
    }
    let mut out = Vec::with_capacity(parent.len() + 1 + name.len());
    out.extend_from_slice(parent);
    out.push(b'/');
    out.extend_from_slice(name);
    out
}

fn walk_dir(dir: &Path, prefix: &[u8], depth: usize, scan: &mut TreeScan) -> Result<(), String> {
    let reader =
        fs::read_dir(dir).map_err(|e| format!("release-zip: read {}: {e}", dir.display()))?;
    let mut entries = Vec::new();
    for item in reader {
        let entry = item.map_err(|e| format!("release-zip: entry in {}: {e}", dir.display()))?;
        entries.push((entry.file_name(), entry.path()));
    }
    entries.sort_by(|a, b| path_bytes(a.0.as_os_str()).cmp(path_bytes(b.0.as_os_str())));

    for (name, path) in entries {
        let name_bytes = path_bytes(name.as_os_str());
        if depth == 0 && name_bytes == b".git" {
            continue;
        }
        let rel = join_rel(prefix, name_bytes);
        if rel.contains(&b'\n') {
            return Err("release-zip: refusing a path that contains a newline".to_owned());
        }
        let ft = fs::symlink_metadata(&path)
            .map_err(|e| format!("release-zip: stat {}: {e}", lossy(&rel)))?
            .file_type();
        if ft.is_symlink() {
            scan.first_symlink.get_or_insert(rel);
        } else if ft.is_dir() {
            scan.dirs.insert(rel.clone());
            walk_dir(&path, &rel, depth + 1, scan)?;
        } else if ft.is_file() {
            scan.files.insert(rel, false);
        } else {
            return Err(format!(
                "release-zip: refusing special file {}",
                lossy(&rel)
            ));
        }
    }
    Ok(())
}

fn matches_rule(candidate: &[u8], rule: &[u8]) -> bool {
    candidate == rule || (candidate.starts_with(rule) && candidate.get(rule.len()) == Some(&b'/'))
}

fn apply_rules(rules: &[Rule], scan: &mut TreeScan) -> Result<(), String> {
    for rule in rules {
        if rule.stub {
            if scan.dirs.contains(&rule.rel) {
                return Err(format!(
                    "release-zip: stub rule targets a directory: {}",
                    lossy(&rule.rel)
                ));
            }
            if let Some(is_stub) = scan.files.get_mut(&rule.rel) {
                *is_stub = true;
            }
            continue;
        }
        if scan.files.remove(&rule.rel).is_some() {
            continue;
        }
        if scan.dirs.remove(&rule.rel) {
            scan.files.retain(|p, _| !matches_rule(p, &rule.rel));
            scan.dirs.retain(|p| !matches_rule(p, &rule.rel));
        } else {
            write_stderr(&format!(
                "release-zip: rule matched nothing: {}",
                lossy(&rule.rel)
            ));
        }
    }
    Ok(())
}

fn parse_args(args: &[OsString]) -> Result<Option<Args>, String> {
    let mut tree = None;
    let mut exclude = None;
    let mut list_files = false;
    let mut pos_only = false;
    let mut i = 0;

    while i < args.len() {
        let arg: &OsStr = &args[i];
        if !pos_only {
            if arg == "--help" || arg == "-h" {
                return Ok(None);
            }
            if arg == "--" {
                pos_only = true;
                i += 1;
                continue;
            }
            if arg == "--list-files" {
                list_files = true;
                i += 1;
                continue;
            }
            if arg == "--exclude" {
                let val = args.get(i + 1).ok_or("--exclude needs a file path")?;
                exclude = Some(PathBuf::from(val));
                i += 2;
                continue;
            }
            if path_bytes(arg).starts_with(b"-") {
                return Err(format!("unknown option: {}", arg.to_string_lossy()));
            }
        }
        if tree.is_some() {
            return Err("unexpected extra argument".to_owned());
        }
        tree = Some(PathBuf::from(arg));
        i += 1;
    }
    let tree = tree.ok_or_else(|| HELP_TEXT.trim_end().to_owned())?;
    Ok(Some(Args {
        tree,
        exclude,
        list_files,
    }))
}

fn run_checked(args: &[OsString]) -> Result<(), (u8, String)> {
    let Some(cfg) = parse_args(args).map_err(|msg| (2, msg))? else {
        write_stdout_bytes(HELP_TEXT.as_bytes())
            .map_err(|e| (1, format!("release-zip-check: write stdout: {e}")))?;
        return Ok(());
    };
    if cfg.tree.as_os_str().is_empty() {
        return Err((2, "release-zip-check: empty tree path".to_owned()));
    }
    // Strip trailing slashes and "." components so symlink_metadata("link/" or "link/.")
    // does not follow a symlinked root directory on Unix.
    let mut normalized: PathBuf = cfg
        .tree
        .components()
        .filter(|c| !matches!(c, std::path::Component::CurDir))
        .collect();
    if normalized.as_os_str().is_empty() {
        normalized.push(".");
    }
    let root_path = normalized.as_path();

    let meta = fs::symlink_metadata(root_path).map_err(|e| {
        (
            2,
            format!(
                "release-zip-check: cannot access {}: {e}",
                root_path.display()
            ),
        )
    })?;
    if meta.file_type().is_symlink() {
        return Err((
            1,
            format!("release-zip: refusing a symlink in {}", root_path.display()),
        ));
    }
    if !meta.file_type().is_dir() {
        return Err((
            2,
            format!(
                "release-zip-check: not a directory: {}",
                root_path.display()
            ),
        ));
    }

    // Walk before reading the exclude file so symlink checks run before fs::read
    // can follow a symlinked .public-exclude inside the tree, matching shell precedence.
    let mut scan = TreeScan {
        dirs: BTreeSet::new(),
        files: BTreeMap::new(),
        first_symlink: None,
    };
    walk_dir(root_path, b"", 0, &mut scan).map_err(|msg| (1, msg))?;
    if let Some(sym) = scan.first_symlink {
        return Err((
            1,
            format!("release-zip: refusing a symlink in {}", lossy(&sym)),
        ));
    }

    let exclude_path = cfg
        .exclude
        .unwrap_or_else(|| root_path.join(".public-exclude"));
    let exclude_raw = fs::read(&exclude_path).map_err(|e| {
        (
            2,
            format!(
                "release-zip-check: cannot read {}: {e}",
                exclude_path.display()
            ),
        )
    })?;

    let rules = parse_rules(&exclude_raw).map_err(|msg| (1, msg))?;
    apply_rules(&rules, &mut scan).map_err(|msg| (1, msg))?;

    // Output lists files only, so directories emptied by drop rules are omitted.
    // Prefix each entry with file\t or stub\t so names ending in " stub" stay unambiguous.
    let mut line = Vec::new();
    for (rel, is_stub) in scan.files {
        line.clear();
        if !cfg.list_files {
            line.extend_from_slice(if is_stub { b"stub\t" } else { b"file\t" });
        }
        line.extend_from_slice(&rel);
        line.push(b'\n');
        if !write_stdout_bytes(&line)
            .map_err(|e| (1, format!("release-zip-check: write stdout: {e}")))?
        {
            return Ok(());
        }
    }
    Ok(())
}

pub fn run(args: &[OsString]) -> ExitCode {
    match run_checked(args) {
        Ok(()) => ExitCode::SUCCESS,
        Err((code, msg)) => {
            write_stderr(&msg);
            ExitCode::from(code)
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::env;
    use std::time::{SystemTime, UNIX_EPOCH};

    #[test]
    fn parse_args_handles_help_and_errors() {
        assert!(matches!(parse_args(&[OsString::from("-h")]), Ok(None)));
        assert!(matches!(parse_args(&[OsString::from("--help")]), Ok(None)));
        assert!(parse_args(&[OsString::from("--bogus")]).is_err());
        assert!(parse_args(&[OsString::from("--exclude")]).is_err());
        assert!(parse_args(&[OsString::from("a"), OsString::from("b")]).is_err());
    }

    #[test]
    fn walk_dir_skips_only_root_git() {
        let nanos = SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .expect("clock")
            .as_nanos();
        let root = env::temp_dir().join(format!("hp-rel-unit-{}-{nanos}", std::process::id()));
        fs::create_dir_all(root.join(".git")).expect("mkdir .git");
        fs::write(root.join(".git/HEAD"), b"ref: refs/heads/main\n").expect("write HEAD");
        fs::create_dir_all(root.join("sub/.git")).expect("mkdir sub/.git");
        fs::write(root.join("sub/.git/config"), b"[core]\n").expect("write config");
        let mut scan = TreeScan {
            dirs: BTreeSet::new(),
            files: BTreeMap::new(),
            first_symlink: None,
        };
        let res = walk_dir(&root, b"", 0, &mut scan);
        let _ = fs::remove_dir_all(&root);
        res.expect("walk_dir");
        assert!(!scan.files.contains_key(b".git/HEAD".as_slice()));
        assert!(scan.files.contains_key(b"sub/.git/config".as_slice()));
    }
}
