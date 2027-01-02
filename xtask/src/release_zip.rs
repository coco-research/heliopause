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

use crate::unicode_fold_data::{self, CaseFold};
use crate::{path_bytes, write_stderr, write_stdout_bytes};

const HELP_TEXT: &str = "\
usage: cargo xtask release-zip-check <tree> [--exclude <file>] [--list-files]
       [--strict-rules] [--allow-missing <path> | --allow-missing=<path>]...

Replaces the .public-exclude filtering and tree validation logic of
scripts/release-zip.sh. The shell copy stays until the Rust rewrite
reaches full parity and legacy scripts are retired.
Performs no signing or publishing.

Output prefixes entries with file\\t or stub\\t unless --list-files is set.

options:
  --exclude <file>      Path to .public-exclude (default: <tree>/.public-exclude).
  --list-files          Print bare sorted relative file paths (no type prefix).
  --strict-rules        Fail if any drop or stub rule matches nothing.
  --allow-missing <p>   Permit an unmatched rule path under --strict-rules
                        (repeatable; use --allow-missing=<p> if <p> starts with '-').
  -h, --help            Show this help text.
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
    strict_rules: bool,
    allow_missing: BTreeSet<Vec<u8>>,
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
    rel.contains(&0)
        || rel
            .split(|&b| b == b'/')
            .any(|part| part.is_empty() || part == b"." || part == b"..")
}

fn nfd_push(cp: u32, out: &mut Vec<char>) {
    if (0xac00..=0xd7a3).contains(&cp) {
        let s_index = cp - 0xac00;
        let parts = [
            0x1100 + s_index / 588,
            0x1161 + (s_index % 588) / 28,
            0x11a7 + s_index % 28,
        ];
        for (i, part) in parts.into_iter().enumerate() {
            if i == 2 && s_index % 28 == 0 {
                continue;
            }
            if let Some(ch) = char::from_u32(part) {
                out.push(ch);
            }
        }
        return;
    }
    match unicode_fold_data::lookup_decomp(cp) {
        Some((a, None)) => nfd_push(a, out),
        Some((a, Some(b))) => {
            nfd_push(a, out);
            nfd_push(b, out);
        }
        None => {
            if let Some(ch) = char::from_u32(cp) {
                out.push(ch);
            }
        }
    }
}

fn canonical_order(chars: &mut [char]) {
    let mut i = 0;
    while i < chars.len() {
        if unicode_fold_data::combining_class(chars[i] as u32) == 0 {
            i += 1;
            continue;
        }
        let start = i;
        while i < chars.len() && unicode_fold_data::combining_class(chars[i] as u32) != 0 {
            i += 1;
        }
        chars[start..i].sort_by_key(|&c| unicode_fold_data::combining_class(c as u32));
    }
}

fn to_nfd(chars: impl Iterator<Item = char>) -> Vec<char> {
    let mut out = Vec::new();
    for ch in chars {
        nfd_push(ch as u32, &mut out);
    }
    canonical_order(&mut out);
    out
}

fn fold_utf8_chunk(chunk: &str, out: &mut Vec<u8>) {
    // Unicode Standard section 3.13 Canonical Caseless Match: NFD(toCasefold(NFD(x))).
    let nfd1 = to_nfd(chunk.chars());
    let mut folded = Vec::with_capacity(nfd1.len());
    for ch in nfd1 {
        match unicode_fold_data::lookup_casefold(ch as u32) {
            Some(CaseFold::Single(c)) => folded.push(c),
            Some(CaseFold::Multi(s)) => folded.extend(s.chars()),
            None => folded.push(ch),
        }
    }
    let nfd2 = to_nfd(folded.into_iter());
    let mut buf = [0u8; 4];
    for ch in nfd2 {
        out.extend_from_slice(ch.encode_utf8(&mut buf).as_bytes());
    }
}

fn fold_path_key(raw: &[u8]) -> Vec<u8> {
    let mut out = Vec::with_capacity(raw.len());
    let mut rest = raw;
    while !rest.is_empty() {
        match std::str::from_utf8(rest) {
            Ok(valid) => {
                fold_utf8_chunk(valid, &mut out);
                break;
            }
            Err(err) => {
                let valid_len = err.valid_up_to();
                if valid_len > 0 {
                    if let Ok(prefix) = std::str::from_utf8(&rest[..valid_len]) {
                        fold_utf8_chunk(prefix, &mut out);
                    }
                }
                let invalid_len = err.error_len().unwrap_or(rest.len() - valid_len);
                for &byte in &rest[valid_len..valid_len + invalid_len] {
                    out.push(byte.to_ascii_lowercase());
                }
                rest = &rest[valid_len + invalid_len..];
            }
        }
    }
    out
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

type FoldedIndex = BTreeMap<Vec<u8>, Vec<Vec<u8>>>;

fn build_folded_index(scan: &TreeScan) -> FoldedIndex {
    let mut index: FoldedIndex = BTreeMap::new();
    for rel in scan.files.keys().chain(scan.dirs.iter()) {
        index
            .entry(fold_path_key(rel))
            .or_default()
            .push(rel.clone());
    }
    index
}

fn handle_unmatched(
    rule: &Rule,
    scan: &TreeScan,
    folded_index: &mut Option<FoldedIndex>,
    strict_rules: bool,
    allow_missing: &BTreeSet<Vec<u8>>,
) -> Result<(), String> {
    let index = folded_index.get_or_insert_with(|| build_folded_index(scan));
    let key = fold_path_key(&rule.rel);
    if let Some(candidates) = index.get(&key) {
        if let Some(matched) = candidates
            .iter()
            .find(|p| scan.files.contains_key(*p) || scan.dirs.contains(*p))
        {
            return Err(format!(
                "release-zip: rule {} did not match exact path, but {} exists (case or accent mismatch)",
                lossy(&rule.rel),
                lossy(matched)
            ));
        }
    }
    if strict_rules && !allow_missing.contains(&rule.rel) {
        return Err(format!(
            "release-zip: rule matched nothing: {}",
            lossy(&rule.rel)
        ));
    }
    write_stderr(&format!(
        "release-zip: rule matched nothing: {}",
        lossy(&rule.rel)
    ));
    Ok(())
}

fn apply_rules(
    rules: &[Rule],
    scan: &mut TreeScan,
    strict_rules: bool,
    allow_missing: &BTreeSet<Vec<u8>>,
) -> Result<(), String> {
    let mut folded_index: Option<FoldedIndex> = None;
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
                continue;
            }
            handle_unmatched(rule, scan, &mut folded_index, strict_rules, allow_missing)?;
            continue;
        }
        if scan.files.remove(&rule.rel).is_some() {
            continue;
        }
        if scan.dirs.remove(&rule.rel) {
            scan.files.retain(|p, _| !matches_rule(p, &rule.rel));
            scan.dirs.retain(|p| !matches_rule(p, &rule.rel));
        } else {
            handle_unmatched(rule, scan, &mut folded_index, strict_rules, allow_missing)?;
        }
    }
    Ok(())
}

fn parse_allow_missing(raw: &[u8]) -> Result<Vec<u8>, String> {
    let rel = raw.strip_suffix(b"/").unwrap_or(raw);
    if is_bad_exclude_path(rel) {
        return Err(format!("bad --allow-missing path: {}", lossy(rel)));
    }
    Ok(rel.to_vec())
}

fn parse_args(args: &[OsString]) -> Result<Option<Args>, String> {
    let mut tree = None;
    let mut exclude = None;
    let mut list_files = false;
    let mut strict_rules = false;
    let mut allow_missing = BTreeSet::new();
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
            if arg == "--strict-rules" {
                strict_rules = true;
                i += 1;
                continue;
            }
            if let Some(raw) = path_bytes(arg).strip_prefix(b"--allow-missing=") {
                allow_missing.insert(parse_allow_missing(raw)?);
                i += 1;
                continue;
            }
            if arg == "--allow-missing" {
                let val = args.get(i + 1).ok_or("--allow-missing needs a path")?;
                let raw = path_bytes(val.as_os_str());
                if raw.starts_with(b"-") {
                    return Err(
                        "--allow-missing needs a rule path (use --allow-missing=<path> if it starts with '-')"
                            .to_owned(),
                    );
                }
                allow_missing.insert(parse_allow_missing(raw)?);
                i += 2;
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
        strict_rules,
        allow_missing,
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
    if exclude_path.as_os_str().is_empty() {
        return Err((2, "release-zip-check: empty exclude path".to_owned()));
    }
    let excl_meta = fs::metadata(&exclude_path).map_err(|e| {
        (
            2,
            format!(
                "release-zip-check: cannot access {}: {e}",
                exclude_path.display()
            ),
        )
    })?;
    if !excl_meta.is_file() {
        return Err((
            2,
            format!(
                "release-zip-check: exclude path is not a regular file: {}",
                exclude_path.display()
            ),
        ));
    }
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
    apply_rules(&rules, &mut scan, cfg.strict_rules, &cfg.allow_missing).map_err(|msg| (1, msg))?;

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

    #[test]
    fn fold_path_key_matches_unicode_canonical_equivalents_and_invalid_bytes() {
        let eq_pairs: &[(&[u8], &[u8])] = &[
            (
                "über/näme.txt".as_bytes(),
                "u\u{0308}ber/na\u{0308}me.txt".as_bytes(),
            ),
            ("über/näme.txt".as_bytes(), "ÜBER/NÄME.TXT".as_bytes()),
            ("ḉ".as_bytes(), "c\u{0327}\u{0301}".as_bytes()),
            ("ḉ".as_bytes(), "c\u{0301}\u{0327}".as_bytes()),
            ("ΟΣ".as_bytes(), "ος".as_bytes()),
            ("ß".as_bytes(), "SS".as_bytes()),
            ("한".as_bytes(), "\u{1112}\u{1161}\u{11ab}".as_bytes()),
            ("\u{01f0}".as_bytes(), "j\u{030c}".as_bytes()),
            ("\u{0390}".as_bytes(), "ι\u{0308}\u{0301}".as_bytes()),
            (b"Docs/\xff/Priv.md", b"docs/\xff/priv.md"),
            (b"A\xc3", b"a\xc3"),
        ];
        for (a, b) in eq_pairs {
            assert_eq!(fold_path_key(a), fold_path_key(b));
        }
        assert_ne!(
            fold_path_key(b"docs/\xff/priv.md"),
            fold_path_key(b"docs/\xfe/priv.md")
        );
        assert!(is_bad_exclude_path(b"a\0b"));
    }

    #[test]
    fn lazy_index_skips_paths_removed_after_index_creation() {
        let mut scan = TreeScan {
            dirs: BTreeSet::from([b"docs".to_vec()]),
            files: BTreeMap::from([(b"docs/priv.md".to_vec(), false)]),
            first_symlink: None,
        };
        let rules = vec![
            Rule {
                rel: b"unrelated.txt".to_vec(),
                stub: false,
            },
            Rule {
                rel: b"docs/priv.md".to_vec(),
                stub: false,
            },
            Rule {
                rel: b"docs/Priv.md".to_vec(),
                stub: false,
            },
        ];
        apply_rules(&rules, &mut scan, false, &BTreeSet::new()).expect("no stale near-match");
    }
}
