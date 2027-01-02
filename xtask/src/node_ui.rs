// SPDX-License-Identifier: Apache-2.0
//! Fail-closed Node UI asset check and stdin runner (`cargo xtask node-ui`).
//!
//! Replaces `tests/node_run.py` and the Python-wrapped Node UI harness runners;
//! the Python copy stays until the Rust rewrite reaches full parity and legacy
//! scripts are retired.

use std::collections::BTreeSet;
use std::env;
use std::ffi::OsString;
use std::fs;
use std::io::{self, Write};
use std::path::{Path, PathBuf};
use std::process::{Command, ExitCode, Output, Stdio};

pub const HELP_TEXT: &str = "\
usage: cargo xtask node-ui <tree> [--list]

Checks every .js file under <tree>/atlas/static for valid UTF-8 and Node syntax,
then verifies stdin JSON execution above Linux's 128 KB argv limit.
Replaces tests/node_run.py and the Python-wrapped Node UI harness runners;
the Python copy stays until the Rust rewrite reaches full parity and legacy
scripts are retired. Prefix a <tree> path starting with '-' as './-name'.

options:
  --list        Print sorted relative .js paths under <tree>/atlas/static and exit 0.
  -h, --help    Show this help text.

environment:
  HELIOPAUSE_NODE  Optional explicit path to the node executable.

exit codes:
  0  All checks passed (or --list / --help succeeded).
  1  Validation, syntax, symlink, UTF-8, or node execution check failed.
  2  Bad arguments, missing <tree>, or missing <tree>/atlas/static.
  3  node is missing, not executable, or failed to spawn.
";

const STOP_NODE_MSG: &str = "STOP: node is required for xtask node-ui";
const NODE_BOOT: &str = r#"const __nodeRunInput = JSON.parse(require("fs").readFileSync(0, "utf8"));process.argv.push(...__nodeRunInput.args);eval(__nodeRunInput.script);"#;
const LARGE_ARG_LEN: usize = 200_000;

#[derive(Debug)]
enum Fail {
    Usage(String),
    NoNode(String),
    Check(String),
}

impl Fail {
    fn exit_code(&self) -> ExitCode {
        match self {
            Self::Usage(_) => ExitCode::from(2),
            Self::NoNode(_) => ExitCode::from(3),
            Self::Check(_) => ExitCode::from(1),
        }
    }

    fn message(&self) -> &str {
        match self {
            Self::Usage(msg) | Self::NoNode(msg) | Self::Check(msg) => msg,
        }
    }
}

enum ParsedArgs {
    Help,
    Run { tree: PathBuf, list_only: bool },
}

fn write_path_line(path: &Path) {
    let mut out = io::stdout().lock();
    #[cfg(unix)]
    {
        use std::os::unix::ffi::OsStrExt;
        let _ = out.write_all(path.as_os_str().as_bytes());
        let _ = out.write_all(b"\n");
    }
    #[cfg(not(unix))]
    {
        let _ = writeln!(out, "{}", path.display());
    }
}

fn path_bytes(path: &Path) -> Vec<u8> {
    #[cfg(unix)]
    {
        use std::os::unix::ffi::OsStrExt;
        path.as_os_str().as_bytes().to_vec()
    }
    #[cfg(not(unix))]
    {
        path.as_os_str().as_encoded_bytes().to_vec()
    }
}

fn is_js_path(path: &Path) -> bool {
    path_bytes(path).ends_with(b".js")
}

fn node_binary_name() -> &'static str {
    if cfg!(windows) {
        "node.exe"
    } else {
        "node"
    }
}

fn is_executable_file(path: &Path) -> bool {
    let Ok(meta) = fs::metadata(path) else {
        return false;
    };
    if !meta.is_file() {
        return false;
    }
    #[cfg(unix)]
    {
        use std::os::unix::fs::PermissionsExt;
        meta.permissions().mode() & 0o111 != 0
    }
    #[cfg(not(unix))]
    {
        true
    }
}

fn locate_node() -> Result<PathBuf, Fail> {
    if let Some(raw) = env::var_os("HELIOPAUSE_NODE") {
        let candidate = PathBuf::from(&raw);
        if !raw.is_empty() && is_executable_file(&candidate) {
            return Ok(candidate);
        }
        return Err(Fail::NoNode(STOP_NODE_MSG.to_string()));
    }
    if let Some(path_var) = env::var_os("PATH") {
        for dir in env::split_paths(&path_var) {
            if dir.as_os_str().is_empty() {
                continue;
            }
            let candidate = dir.join(node_binary_name());
            if is_executable_file(&candidate) {
                return Ok(candidate);
            }
        }
    }
    Err(Fail::NoNode(STOP_NODE_MSG.to_string()))
}

fn parse_args(args: &[OsString]) -> Result<ParsedArgs, Fail> {
    let mut tree: Option<PathBuf> = None;
    let mut list_only = false;

    for arg in args {
        if arg == "--help" || arg == "-h" {
            return Ok(ParsedArgs::Help);
        }
        if arg == "--list" {
            list_only = true;
            continue;
        }
        if arg.as_encoded_bytes().starts_with(b"-") {
            return Err(Fail::Usage(format!(
                "unknown option: {}",
                arg.to_string_lossy()
            )));
        }
        if tree.is_some() {
            return Err(Fail::Usage(format!(
                "unexpected argument: {}",
                arg.to_string_lossy()
            )));
        }
        tree = Some(PathBuf::from(arg));
    }

    match tree {
        Some(tree) => Ok(ParsedArgs::Run { tree, list_only }),
        None => Err(Fail::Usage("missing <tree> argument".to_string())),
    }
}

fn visit_subdir(
    canon_sub: PathBuf,
    rel: &Path,
    canon_static: &Path,
    active: &mut BTreeSet<PathBuf>,
    out: &mut Vec<(PathBuf, PathBuf)>,
) -> Result<(), Fail> {
    if !canon_sub.starts_with(canon_static) {
        return Err(Fail::Check(format!(
            "directory escapes atlas/static: {}",
            rel.display()
        )));
    }
    if !active.insert(canon_sub.clone()) {
        return Err(Fail::Check(format!("cycle detected: {}", rel.display())));
    }
    walk_dir(&canon_sub, rel, canon_static, active, out)?;
    active.remove(&canon_sub);
    Ok(())
}

fn push_js_entry(
    is_file: bool,
    rel: PathBuf,
    abs: PathBuf,
    out: &mut Vec<(PathBuf, PathBuf)>,
) -> Result<(), Fail> {
    if !is_file {
        return Err(Fail::Check(format!(
            "js entry is not a regular file: {}",
            rel.display()
        )));
    }
    out.push((rel, abs));
    Ok(())
}

fn walk_dir(
    dir: &Path,
    rel_prefix: &Path,
    canon_static: &Path,
    active: &mut BTreeSet<PathBuf>,
    out: &mut Vec<(PathBuf, PathBuf)>,
) -> Result<(), Fail> {
    let iter = fs::read_dir(dir).map_err(|err| {
        Fail::Check(format!(
            "cannot read directory {}: {err}",
            rel_prefix.display()
        ))
    })?;
    let mut entries = Vec::new();
    for item in iter {
        let entry = item.map_err(|err| {
            Fail::Check(format!(
                "cannot read directory entry in {}: {err}",
                rel_prefix.display()
            ))
        })?;
        entries.push(entry);
    }
    entries.sort_by_key(|entry| path_bytes(Path::new(&entry.file_name())));

    for entry in entries {
        let path = entry.path();
        let rel = rel_prefix.join(entry.file_name());
        let ft = entry
            .file_type()
            .map_err(|err| Fail::Check(format!("cannot inspect {}: {err}", rel.display())))?;
        if ft.is_symlink() {
            let target = fs::canonicalize(&path)
                .map_err(|err| Fail::Check(format!("broken symlink {}: {err}", rel.display())))?;
            if !target.starts_with(canon_static) {
                return Err(Fail::Check(format!(
                    "symlink escapes atlas/static: {}",
                    rel.display()
                )));
            }
            let target_meta = fs::metadata(&target).map_err(|err| {
                Fail::Check(format!(
                    "cannot stat symlink target {}: {err}",
                    rel.display()
                ))
            })?;
            if target_meta.is_dir() {
                visit_subdir(target, &rel, canon_static, active, out)?;
            } else if is_js_path(&rel) {
                push_js_entry(target_meta.is_file(), rel, target, out)?;
            }
        } else if ft.is_dir() {
            let canon_sub = fs::canonicalize(&path).map_err(|err| {
                Fail::Check(format!("cannot resolve directory {}: {err}", rel.display()))
            })?;
            visit_subdir(canon_sub, &rel, canon_static, active, out)?;
        } else if is_js_path(&rel) {
            push_js_entry(ft.is_file(), rel, path, out)?;
        }
    }
    Ok(())
}

fn discover_js_files(tree: &Path) -> Result<Vec<(PathBuf, PathBuf)>, Fail> {
    let tree_meta = fs::metadata(tree).map_err(|err| {
        Fail::Usage(format!(
            "tree does not exist or cannot be read ({}): {err}",
            tree.display()
        ))
    })?;
    if !tree_meta.is_dir() {
        return Err(Fail::Usage(format!(
            "tree is not a directory: {}",
            tree.display()
        )));
    }
    let canon_root = fs::canonicalize(tree)
        .map_err(|err| Fail::Usage(format!("cannot resolve tree ({}): {err}", tree.display())))?;

    let static_dir = tree.join("atlas").join("static");
    if let Err(err) = fs::symlink_metadata(&static_dir) {
        return Err(Fail::Usage(format!(
            "missing atlas/static directory under {}: {err}",
            tree.display()
        )));
    }
    let canon_static = fs::canonicalize(&static_dir)
        .map_err(|err| Fail::Check(format!("broken atlas/static path: {err}")))?;
    if !canon_static.starts_with(&canon_root) {
        return Err(Fail::Check("atlas/static symlink escapes tree".to_string()));
    }
    let static_meta = fs::metadata(&canon_static)
        .map_err(|err| Fail::Usage(format!("cannot inspect atlas/static directory: {err}")))?;
    if !static_meta.is_dir() {
        return Err(Fail::Usage(format!(
            "atlas/static is not a directory under {}",
            tree.display()
        )));
    }

    let mut active = BTreeSet::new();
    active.insert(canon_static.clone());
    let mut files = Vec::new();
    walk_dir(
        &canon_static,
        Path::new("atlas/static"),
        &canon_static,
        &mut active,
        &mut files,
    )?;
    files.sort_by_key(|(rel, _)| path_bytes(rel));
    if files.is_empty() {
        return Err(Fail::Check(
            "no .js files found under atlas/static".to_string(),
        ));
    }
    Ok(files)
}

fn push_json_string(out: &mut String, value: &str) {
    out.push('"');
    for ch in value.chars() {
        match ch {
            '"' => out.push_str("\\\""),
            '\\' => out.push_str("\\\\"),
            '\u{08}' => out.push_str("\\b"),
            '\u{0c}' => out.push_str("\\f"),
            '\n' => out.push_str("\\n"),
            '\r' => out.push_str("\\r"),
            '\t' => out.push_str("\\t"),
            '\u{2028}' => out.push_str("\\u2028"),
            '\u{2029}' => out.push_str("\\u2029"),
            c if (c as u32) < 0x20 => {
                let code = c as u32;
                out.push_str(&format!("\\u{code:04x}"));
            }
            c => out.push(c),
        }
    }
    out.push('"');
}

fn encode_node_run_payload(script: &str, args: &[&str]) -> String {
    let mut out = String::with_capacity(script.len() + 32);
    out.push_str("{\"script\":");
    push_json_string(&mut out, script);
    out.push_str(",\"args\":[");
    for (idx, arg) in args.iter().enumerate() {
        if idx > 0 {
            out.push(',');
        }
        push_json_string(&mut out, arg);
    }
    out.push_str("]}");
    out
}

fn run_node_stdin(node_bin: &Path, script: &str, args: &[&str]) -> Result<Output, Fail> {
    let payload = encode_node_run_payload(script, args);
    let mut child = Command::new(node_bin)
        .args(["-e", NODE_BOOT])
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped())
        .spawn()
        .map_err(|err| {
            Fail::NoNode(format!("STOP: failed to run {}: {err}", node_bin.display()))
        })?;

    let mut stdin = child
        .stdin
        .take()
        .ok_or_else(|| Fail::Check("failed to open stdin pipe for node".to_string()))?;
    let bytes = payload.into_bytes();

    // Feed stdin on a scoped thread so payloads larger than the pipe buffer cannot deadlock
    // against child stdout/stderr writes.
    let (write_res, output_res) = std::thread::scope(|scope| {
        let writer = scope.spawn(move || {
            let res = stdin.write_all(&bytes);
            drop(stdin);
            res
        });
        let out = child.wait_with_output();
        let write = writer
            .join()
            .unwrap_or_else(|_| Err(io::Error::other("node stdin writer thread panicked")));
        (write, out)
    });

    let output =
        output_res.map_err(|err| Fail::Check(format!("failed waiting for node process: {err}")))?;
    if let Err(err) = write_res {
        if err.kind() != io::ErrorKind::BrokenPipe && output.status.success() {
            return Err(Fail::Check(format!("failed writing node stdin: {err}")));
        }
    }
    Ok(output)
}

fn ensure_success(output: &Output, context: &str) -> Result<(), Fail> {
    if output.status.success() {
        return Ok(());
    }
    let headline = match output.status.code() {
        Some(code) => format!("node exited with status {code} while {context}"),
        None => {
            #[cfg(unix)]
            {
                use std::os::unix::process::ExitStatusExt;
                match output.status.signal() {
                    Some(sig) => format!("node killed by signal {sig} while {context}"),
                    None => format!("node terminated abnormally while {context}"),
                }
            }
            #[cfg(not(unix))]
            {
                format!("node terminated abnormally while {context}")
            }
        }
    };
    let stderr = String::from_utf8_lossy(&output.stderr);
    let stdout = String::from_utf8_lossy(&output.stdout);
    let detail = if !stderr.trim().is_empty() {
        stderr.trim()
    } else {
        stdout.trim()
    };
    if detail.is_empty() {
        Err(Fail::Check(headline))
    } else {
        Err(Fail::Check(format!("{headline}\n{detail}")))
    }
}

fn check_js_file(node_bin: &Path, rel: &Path, abs: &Path) -> Result<(), Fail> {
    let bytes = fs::read(abs)
        .map_err(|err| Fail::Check(format!("cannot read {}: {err}", rel.display())))?;
    if let Err(err) = std::str::from_utf8(&bytes) {
        return Err(Fail::Check(format!(
            "invalid UTF-8 at byte {} in {}",
            err.valid_up_to(),
            rel.display()
        )));
    }
    let output = Command::new(node_bin)
        .arg("--check")
        .arg(abs)
        .output()
        .map_err(|err| {
            Fail::NoNode(format!("STOP: failed to run {}: {err}", node_bin.display()))
        })?;
    ensure_success(&output, &format!("checking {}", rel.display()))
}

fn check_stdin_runner(node_bin: &Path) -> Result<(), Fail> {
    let large_arg = "x".repeat(LARGE_ARG_LEN);
    let script =
        "console.log(JSON.stringify([process.argv.length, process.argv[1].length, process.argv[2]]));";
    let output = run_node_stdin(node_bin, script, &[&large_arg, "two"])?;
    ensure_success(&output, "running stdin harness check")?;
    let got = String::from_utf8_lossy(&output.stdout);
    let expected = format!("[3,{LARGE_ARG_LEN},\"two\"]");
    if got.trim() != expected {
        return Err(Fail::Check(format!(
            "stdin harness mismatch: expected {expected}, got {}",
            got.trim()
        )));
    }
    Ok(())
}

fn run_inner(args: &[OsString]) -> Result<(), Fail> {
    let (tree, list_only) = match parse_args(args)? {
        ParsedArgs::Help => {
            crate::write_stdout(HELP_TEXT.trim_end());
            return Ok(());
        }
        ParsedArgs::Run { tree, list_only } => (tree, list_only),
    };
    let files = discover_js_files(&tree)?;
    if list_only {
        for (rel, _) in files {
            write_path_line(&rel);
        }
        return Ok(());
    }
    let node_bin = locate_node()?;
    for (rel, abs) in &files {
        check_js_file(&node_bin, rel, abs)?;
    }
    check_stdin_runner(&node_bin)
}

pub fn run(args: &[OsString]) -> ExitCode {
    match run_inner(args) {
        Ok(()) => ExitCode::SUCCESS,
        Err(err) => {
            crate::write_stderr(err.message());
            if matches!(err, Fail::Usage(_)) {
                crate::write_stderr(HELP_TEXT.trim_end());
            }
            err.exit_code()
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn json_payload_escapes_control_and_separator_chars() {
        let script = "line1\n\"quoted\"\\slash\t\x08\x0c\r\x00\x1b\u{2028}\u{2029}ok";
        let payload = encode_node_run_payload(script, &["a\"b", "c\\d"]);
        assert_eq!(
            payload,
            "{\"script\":\"line1\\n\\\"quoted\\\"\\\\slash\\t\\b\\f\\r\\u0000\\u001b\\u2028\\u2029ok\",\"args\":[\"a\\\"b\",\"c\\\\d\"]}"
        );
    }

    #[test]
    fn run_node_stdin_handles_large_script_and_large_arg() {
        assert_eq!(LARGE_ARG_LEN, 200_000);
        let node_bin = locate_node().expect("node must be installed for unit test");
        let big_lit = "b".repeat(LARGE_ARG_LEN);
        let script = format!(
            "const s = \"{big_lit}\"; console.log(JSON.stringify([s.length, process.argv.length, process.argv[1].length, process.argv[2]]));"
        );
        let big_arg = "a".repeat(LARGE_ARG_LEN);
        let output =
            run_node_stdin(&node_bin, &script, &[&big_arg, "two"]).expect("run_node_stdin");
        assert!(ensure_success(&output, "unit test").is_ok());
        let got = String::from_utf8_lossy(&output.stdout);
        assert_eq!(got.trim(), "[200000,3,200000,\"two\"]");
    }

    #[test]
    fn ensure_success_reports_nonzero_exit_code() {
        let node_bin = locate_node().expect("node must be installed for unit test");
        let output =
            run_node_stdin(&node_bin, "console.error('boom'); process.exit(7);", &[]).expect("run");
        let err = ensure_success(&output, "checking exit").expect_err("must fail");
        assert!(err.message().contains("status 7"), "msg: {}", err.message());
        assert!(err.message().contains("boom"), "msg: {}", err.message());
    }

    #[cfg(unix)]
    #[test]
    fn run_node_stdin_reports_killed_child_without_hanging() {
        use std::os::unix::fs::PermissionsExt;

        struct RemoveOnDrop(PathBuf);
        impl Drop for RemoveOnDrop {
            fn drop(&mut self) {
                let _ = fs::remove_file(&self.0);
            }
        }

        let tmp = env::temp_dir().join(format!("hp-node-ui-kill-{}", std::process::id()));
        let _ = fs::remove_file(&tmp);
        let _cleanup = RemoveOnDrop(tmp.clone());
        fs::write(&tmp, b"#!/bin/sh\nkill -9 $$\n").expect("write killer");
        let mut perms = fs::metadata(&tmp).expect("stat").permissions();
        perms.set_mode(0o755);
        fs::set_permissions(&tmp, perms).expect("chmod");

        let big = "x".repeat(LARGE_ARG_LEN);
        let output = run_node_stdin(&tmp, "console.log('never');", &[&big])
            .expect("killed child should still return Output");
        let err = ensure_success(&output, "testing signal").expect_err("signal must fail");
        assert!(err.message().contains("signal 9"), "msg: {}", err.message());
    }
}
