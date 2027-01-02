// SPDX-License-Identifier: Apache-2.0
//! Rule B manifest checker for Heliopause (`Cargo.toml`).
//!
//! Consumes `crate::fs_guard_toml` to reject banned HTTP-client crates,
//! copyleft `license` expressions, invalid `license` table forms, and
//! malformed or symlinked workspace manifests.

use std::fs;
use std::io;
use std::path::Path;

use crate::fs_guard_toml::{parse_toml, TomlEntry, TomlHeader, TomlValue};

pub(crate) const BANNED_CRATES: [&str; 5] = ["reqwest", "ureq", "hyper-client", "isahc", "surf"];
pub(crate) const COPYLEFT_PREFIXES: [&str; 13] = [
    "GPL", "AGPL", "LGPL", "MPL", "EUPL", "SSPL", "OSL", "CPAL", "EPL", "CDDL", "CC-BY-SA",
    "CC-BY-NC", "WTFPL",
];

#[derive(Debug, Clone, PartialEq, Eq, PartialOrd, Ord)]
pub(crate) struct ManifestFinding {
    pub(crate) path: String,
    pub(crate) line: usize,
    pub(crate) reason: String,
}

fn is_dep_kind(seg: &str) -> bool {
    matches!(
        seg,
        "dependencies"
            | "build-dependencies"
            | "dev-dependencies"
            | "build_dependencies"
            | "dev_dependencies"
    )
}

fn dep_table_tail(path: &[String]) -> Option<&[String]> {
    match path {
        [kind, rest @ ..] if is_dep_kind(kind) => Some(rest),
        [ws, kind, rest @ ..] if ws == "workspace" && kind == "dependencies" => Some(rest),
        [target, _cfg, kind, rest @ ..] if target == "target" && is_dep_kind(kind) => Some(rest),
        _ => None,
    }
}

fn license_tail(path: &[String]) -> Option<&[String]> {
    let body = match path {
        [ws, rest @ ..] if ws == "workspace" => rest,
        other => other,
    };
    match body {
        [pkg, lic, rest @ ..]
            if matches!(pkg.as_str(), "package" | "project") && lic == "license" =>
        {
            Some(rest)
        }
        _ => None,
    }
}

fn normalize_crate_name(name: &str) -> String {
    name.to_ascii_lowercase().replace('_', "-")
}

fn is_banned_crate(name: &str) -> bool {
    let normalized = normalize_crate_name(name);
    BANNED_CRATES.iter().any(|&banned| banned == normalized)
}

fn find_copyleft_license(expr: &str) -> Option<String> {
    for raw in expr.split(|c: char| c.is_whitespace() || matches!(c, '(' | ')' | '/')) {
        let upper = raw.to_ascii_uppercase();
        if raw.is_empty() || matches!(upper.as_str(), "AND" | "OR" | "WITH") {
            continue;
        }
        for prefix in COPYLEFT_PREFIXES {
            if let Some(rest) = upper.strip_prefix(prefix) {
                let boundary = rest.is_empty()
                    || rest.starts_with(['-', '+', '.'])
                    || rest.starts_with(|c: char| c.is_ascii_digit())
                    || rest
                        .strip_prefix('V')
                        .is_some_and(|tail| tail.starts_with(|c: char| c.is_ascii_digit()));
                if boundary {
                    return Some(raw.to_string());
                }
            }
        }
    }
    None
}

fn push(out: &mut Vec<ManifestFinding>, rel: &str, line: usize, reason: impl Into<String>) {
    out.push(ManifestFinding {
        path: rel.to_string(),
        line,
        reason: reason.into(),
    });
}

fn check_table_header(
    rel: &str,
    header: &TomlHeader,
    entries: &[TomlEntry],
    out: &mut Vec<ManifestFinding>,
) {
    if let Some([crate_name, ..]) = dep_table_tail(&header.path) {
        if is_banned_crate(crate_name) {
            let name = normalize_crate_name(crate_name);
            push(out, rel, header.line, format!("banned crate '{name}'"));
        }
    }
    if license_tail(&header.path) == Some(&[]) {
        if header.is_array {
            push(out, rel, header.line, "invalid license table array");
            return;
        }
        let has_workspace_true = entries.iter().any(|entry| {
            entry.path.len() == header.path.len() + 1
                && entry.path[..header.path.len()] == header.path[..]
                && entry.path[header.path.len()] == "workspace"
                && matches!(entry.value, TomlValue::Bool(true))
        });
        if !has_workspace_true {
            push(
                out,
                rel,
                header.line,
                "invalid license table: expected workspace = true",
            );
        }
    }
}

fn check_entry(
    rel: &str,
    path: &[String],
    value: &TomlValue,
    line: usize,
    out: &mut Vec<ManifestFinding>,
) {
    if let TomlValue::InlineTable(entries) = value {
        if entries.is_empty() && license_tail(path) == Some(&[]) {
            return push(out, rel, line, "malformed TOML: empty license table");
        }
        if !entries.is_empty() {
            for (subkey, subval, subline) in entries {
                let mut full = path.to_vec();
                full.extend(subkey.iter().cloned());
                check_entry(rel, &full, subval, *subline, out);
            }
            return;
        }
    }

    if let Some(tail) = dep_table_tail(path) {
        if let Some(crate_name) = tail.first().filter(|n| is_banned_crate(n)) {
            let name = normalize_crate_name(crate_name);
            push(out, rel, line, format!("banned crate '{name}'"));
        }
        if let ([alias, pkg], TomlValue::Str(pkg_name)) = (tail, value) {
            if pkg == "package" && is_banned_crate(pkg_name) {
                let name = normalize_crate_name(pkg_name);
                let msg = format!("banned crate '{name}' via renamed dependency '{alias}'");
                push(out, rel, line, msg);
            }
        }
    }

    match license_tail(path) {
        Some([]) => match value {
            TomlValue::Str(expr) => {
                if let Some(token) = find_copyleft_license(expr) {
                    push(out, rel, line, format!("copyleft license '{token}'"));
                }
            }
            TomlValue::Bool(_) | TomlValue::Scalar | TomlValue::Array => {
                push(out, rel, line, "malformed TOML: invalid license value");
            }
            TomlValue::InlineTable(_) => {}
        },
        Some([sub]) if sub == "workspace" && matches!(value, TomlValue::Bool(true)) => {}
        Some(_) => {
            push(
                out,
                rel,
                line,
                "malformed TOML: invalid license workspace field",
            );
        }
        None => {}
    }
}

/// Checks raw `Cargo.toml` bytes for banned crates, copyleft licenses, and malformed TOML.
pub(crate) fn check_manifest_bytes(rel_path: &str, bytes: &[u8]) -> Vec<ManifestFinding> {
    let parsed = parse_toml(bytes);
    let mut findings = Vec::new();
    for header in &parsed.headers {
        check_table_header(rel_path, header, &parsed.entries, &mut findings);
    }
    for entry in &parsed.entries {
        check_entry(
            rel_path,
            &entry.path,
            &entry.value,
            entry.line,
            &mut findings,
        );
    }
    if let Some((line, msg)) = parsed.error {
        push(
            &mut findings,
            rel_path,
            line,
            format!("malformed TOML: {msg}"),
        );
    }
    findings.sort();
    findings.dedup();
    findings
}

fn inspect_opt(path: &Path, label: &str) -> Result<Option<fs::Metadata>, String> {
    match fs::symlink_metadata(path) {
        Ok(meta) => Ok(Some(meta)),
        Err(err) if err.kind() == io::ErrorKind::NotFound => Ok(None),
        Err(err) => Err(format!("cannot inspect {label} {}: {err}", path.display())),
    }
}

fn check_real_dir(path: &Path, label: &str) -> Result<bool, String> {
    let Some(meta) = inspect_opt(path, label)? else {
        return Ok(false);
    };
    if meta.file_type().is_symlink() || !meta.file_type().is_dir() {
        return Err(format!(
            "refusing non-directory {label}: {}",
            path.display()
        ));
    }
    Ok(true)
}

fn read_regular_manifest(path: &Path) -> Result<Option<Vec<u8>>, String> {
    let Some(meta) = inspect_opt(path, "manifest")? else {
        return Ok(None);
    };
    if meta.file_type().is_symlink() || !meta.file_type().is_file() {
        return Err(format!("refusing non-regular manifest: {}", path.display()));
    }
    fs::read(path)
        .map(Some)
        .map_err(|err| format!("cannot read {}: {err}", path.display()))
}

/// Checks `<root>/Cargo.toml` (if present) and every `<root>/crates/*/Cargo.toml`.
pub(crate) fn check_workspace_manifests(root: &Path) -> Result<Vec<ManifestFinding>, String> {
    if !check_real_dir(root, "workspace root")? {
        return Err(format!("workspace root does not exist: {}", root.display()));
    }
    let mut findings = Vec::new();
    if let Some(bytes) = read_regular_manifest(&root.join("Cargo.toml"))? {
        findings.extend(check_manifest_bytes("Cargo.toml", &bytes));
    }

    let crates_dir = root.join("crates");
    if !check_real_dir(&crates_dir, "crates directory")? {
        findings.sort();
        findings.dedup();
        return Ok(findings);
    }

    let mut entries = fs::read_dir(&crates_dir)
        .map_err(|err| format!("cannot list {}: {err}", crates_dir.display()))?
        .map(|entry| {
            entry
                .map(|item| item.path())
                .map_err(|err| format!("cannot read crates entry: {err}"))
        })
        .collect::<Result<Vec<_>, _>>()?;
    entries.sort();

    for crate_path in entries {
        let Some(meta) = inspect_opt(&crate_path, "crate entry")? else {
            continue;
        };
        if meta.file_type().is_symlink() {
            return Err(format!(
                "refusing symlink in crates/: {}",
                crate_path.display()
            ));
        }
        if !meta.file_type().is_dir() {
            continue;
        }
        let dir_name = crate_path
            .file_name()
            .and_then(|name| name.to_str())
            .ok_or_else(|| format!("non-UTF-8 crate directory: {}", crate_path.display()))?;
        let rel = format!("crates/{dir_name}/Cargo.toml");
        if let Some(bytes) = read_regular_manifest(&crate_path.join("Cargo.toml"))? {
            findings.extend(check_manifest_bytes(&rel, &bytes));
        }
    }

    findings.sort();
    findings.dedup();
    Ok(findings)
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::path::PathBuf;
    use std::time::{SystemTime, UNIX_EPOCH};

    struct TempDir(PathBuf);

    impl TempDir {
        fn new(label: &str) -> Self {
            let stamp = SystemTime::now()
                .duration_since(UNIX_EPOCH)
                .expect("clock")
                .as_nanos();
            let path = std::env::temp_dir().join(format!(
                "hp-manifest-{label}-{}-{stamp}",
                std::process::id()
            ));
            fs::create_dir_all(&path).expect("mkdir");
            Self(path)
        }
    }

    impl Drop for TempDir {
        fn drop(&mut self) {
            let _ = fs::remove_dir_all(&self.0);
        }
    }

    fn assert_finding(bytes: &[u8], expected: &str) {
        let findings = check_manifest_bytes("Cargo.toml", bytes);
        assert!(
            findings.iter().any(|f| f.reason.contains(expected)),
            "expected '{expected}' in {findings:?} for:\n{}",
            String::from_utf8_lossy(bytes)
        );
    }

    #[test]
    fn real_workspace_manifests_are_clean() {
        let root = Path::new(env!("CARGO_MANIFEST_DIR")).parent().unwrap();
        assert!(check_workspace_manifests(root).unwrap().is_empty());
        assert_eq!(
            BANNED_CRATES,
            ["reqwest", "ureq", "hyper-client", "isahc", "surf"]
        );
        assert_eq!(COPYLEFT_PREFIXES.len(), 13);
    }

    #[test]
    fn detects_all_banned_crate_forms() {
        let cases = [
            ("[dependencies]\nreqwest = \"0.12\"", "reqwest"),
            ("[dependencies]\nreqwest.workspace = true", "reqwest"),
            ("[dependencies]\n\"reqwest\" = \"0.1\"", "reqwest"),
            ("[dependencies]\nhttp = { package = \"reqwest\" }", "reqwest"),
            ("[dependencies]\nhttp.package = \"reqwest\"", "reqwest"),
            ("[dependencies.http]\npackage = \"reqwest\"", "reqwest"),
            ("[build-dependencies]\nureq = \"2\"", "ureq"),
            ("[build_dependencies]\nureq = \"2\"", "ureq"),
            ("[dev_dependencies]\nreqwest = \"0.12\"", "reqwest"),
            ("[target.'cfg(unix)'.build-dependencies]\nhyper_client = \"0.1\"", "hyper-client"),
            ("[workspace.dependencies]\nisahc = \"1\"", "isahc"),
            ("[dependencies.surf]\n", "surf"),
            ("[dependencies]\nsurf = {}", "surf"),
            ("dependencies.reqwest = \"0.12\"", "reqwest"),
            ("workspace.dependencies.reqwest = \"0.12\"", "reqwest"),
            ("dependencies = { http = { package = \"reqwest\" } }", "reqwest"),
            ("[target.\"cfg(target_os = \\\"linux\\\")\".build-dependencies.http]\npackage = \"REQWEST\"", "reqwest"),
        ];
        for (raw, expected) in cases {
            assert_finding(raw.as_bytes(), expected);
        }
    }

    #[test]
    fn detects_copyleft_invalid_license_headers_and_allows_permissive() {
        let bad = [
            ("[package]\nlicense = \"GPL-3.0\"", "GPL-3.0"),
            ("[project]\nlicense = \"GPL-3.0-only\"", "GPL-3.0-only"),
            ("[package]\nlicense = \"MIT OR AGPL-3.0\"", "AGPL-3.0"),
            ("[package]\nlicense = \"LGPL-2.1\"", "LGPL-2.1"),
            ("[package]\nlicense = \"MPL-2.0\"", "MPL-2.0"),
            ("package.license = \"GPL-2.0\"", "GPL-2.0"),
            ("[workspace.package]\nlicense = \"GPL-3.0\"", "GPL-3.0"),
            ("package = { license = \"GPL-3.0\" }", "GPL-3.0"),
            ("[package]\nlicense = \"MIT/CC-BY-SA-4.0\"", "CC-BY-SA-4.0"),
            ("[package.license]\n", "invalid license table"),
            (
                "[[package.license]]\nworkspace = true\n",
                "invalid license table array",
            ),
            ("[package]\nlicense = 123\n", "invalid license value"),
            ("[package]\nlicense = {}\n", "empty license table"),
            (
                "[package]\nlicense = { other = true }\n",
                "invalid license workspace field",
            ),
            (
                "[package]\nlicense.workspace = false\n",
                "invalid license workspace field",
            ),
            (
                "[package]\nlicense.workspace = \"GPL\"\n",
                "invalid license workspace field",
            ),
            (
                "[package]\nlicense.workspace.x = true\n",
                "invalid license workspace field",
            ),
            (
                "[package]\nlicense = { workspace = false }\n",
                "invalid license workspace field",
            ),
        ];
        for (raw, expected) in bad {
            assert_finding(raw.as_bytes(), expected);
        }
        let clean: &[&[u8]] = &[
            b"[package]\nname = \"c\"\nlicense = \"MIT OR Apache-2.0\"\nlicense-file = \"LICENSE\"\n[workspace.package]\nlicense = \"BSD-3-Clause\"\n",
            b"[package]\nlicense.workspace = true\n",
            b"[package]\nlicense = { workspace = true }\n",
            b"[package.license]\nworkspace = true\n",
            b"[package]\ndescription = \"\"\"\n[dependencies]\nreqwest = \"0.1\"\n\"\"\"\n[dependencies]\n# reqwest = \"0.1\"\n",
        ];
        for bytes in clean {
            assert!(check_manifest_bytes("Cargo.toml", bytes).is_empty());
        }
        assert_finding(b"[dependencies]\nreqwest = \"0.1\" # comment\n", "reqwest");
        assert_finding(b"[dependencies]\nreqwest = \"0.1\"\n\xff\xfe\n", "reqwest");
        assert_finding(
            b"[dependencies]\nreqwest = \"0.1\"\n\xff\xfe\n",
            "invalid UTF-8",
        );
        assert_finding(
            b"[dependencies]\nhttp = { package = reqwest }\n",
            "malformed TOML",
        );
        assert_finding(b"[package]\nname = \"a\"\nname = \"b\"\n", "duplicate key");
        assert_finding(
            b"[package]\nname = \"a\"\n[package]\nv = \"1\"\n",
            "duplicate table",
        );
        let large = format!(
            "[dependencies]\n{}serde = \"1\"\n",
            "# benign\n".repeat(10_000)
        );
        assert!(check_manifest_bytes("Cargo.toml", large.as_bytes()).is_empty());
    }

    #[cfg(unix)]
    #[test]
    fn workspace_scan_refuses_symlinks_and_missing_root() {
        use std::os::unix::fs::symlink;

        let dir = TempDir::new("ws");
        let ok = b"[package]\nname = \"ok\"\n";
        assert!(check_workspace_manifests(&dir.0.join("missing")).is_err());

        let outside = dir.0.join("outside.toml");
        fs::write(&outside, ok).unwrap();
        let sym_file = dir.0.join("sym-file");
        fs::create_dir_all(sym_file.join("crates/evil")).unwrap();
        symlink(&outside, sym_file.join("crates/evil/Cargo.toml")).unwrap();
        assert!(check_workspace_manifests(&sym_file).is_err());

        let outside_dir = dir.0.join("outside-crate");
        fs::create_dir_all(&outside_dir).unwrap();
        fs::write(outside_dir.join("Cargo.toml"), ok).unwrap();
        let sym_dir = dir.0.join("sym-dir");
        fs::create_dir_all(sym_dir.join("crates")).unwrap();
        symlink(&outside_dir, sym_dir.join("crates/evil")).unwrap();
        assert!(check_workspace_manifests(&sym_dir).is_err());
    }
}
