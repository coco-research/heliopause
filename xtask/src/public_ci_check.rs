// SPDX-License-Identifier: Apache-2.0
//! Pure-Rust parity port of `scripts/public-ci-check.sh` (kept until full parity retires legacy scripts).
//! ponytail: exact full-label allowlist; line/indent-based, not a full YAML parser
//! (unsupported flow/multiline/dynamic runner forms fail closed).

use std::ffi::OsString;
use std::fs::{self, File};
use std::io::{self, BufRead, BufReader, ErrorKind, Read};
use std::path::{Path, PathBuf};
use std::process::ExitCode;

use crate::{write_stderr, write_stdout};

const HELP_TEXT: &str = "\
usage: public-ci-check <tree>
Verify workflows under <tree>/.github use GitHub-hosted runners only.
Replaces scripts/public-ci-check.sh (kept until full Rust parity retires legacy scripts).
exit codes: 0 hosted only, 2 usage/missing dir, 3 violation or unreadable input
";

const HOSTED_LABELS: &str = "\
ubuntu-latest ubuntu-24.04 ubuntu-22.04 ubuntu-24.04-arm ubuntu-22.04-arm \
macos-latest macos-15 macos-14 macos-13 macos-15-large macos-14-large macos-13-large \
windows-latest windows-2025 windows-2022 windows-11-arm";

const SELF_HOSTED_NEEDLE: &[u8] = b"self-hosted";
const SCAN_BUFFER_BYTES: usize = 64 * 1024;

struct ParsedLine<'a> {
    indent: usize,
    key_indent: usize,
    has_list_marker: bool,
    key: &'a str,
    value: &'a str,
}

#[derive(Default)]
struct WorkflowState {
    root_indent: Option<usize>,
    block_scalar_parent_indent: Option<usize>,
    saw_root_jobs: bool,
    jobs_active: bool,
    job_indent: Option<usize>,
    job_prop_indent: Option<usize>,
    job_name: Option<String>,
    uses_matrix_os: bool,
    has_static_matrix_os: bool,
    has_other_matrix_axis: bool,
    matrix_os_err: Option<String>,
    strategy_indent: Option<usize>,
    matrix_indent: Option<usize>,
    matrix_key_indent: Option<usize>,
    include_indent: Option<usize>,
    include_item_indent: Option<usize>,
    include_item_count: usize,
    include_item_has_os: bool,
    include_missing_os: bool,
    pending_runner_indent: Option<usize>,
    invalid_matrix: bool,
}

fn stop(reason: &str, path: &str) -> String {
    format!("STOP: {reason} ({path})")
}

fn bad_runner(value: &str, path: &str) -> String {
    stop(
        &format!("runs-on value not a GitHub-hosted label: {value}"),
        path,
    )
}

impl WorkflowState {
    fn start_include_item(&mut self) {
        if self.include_item_count > 0 && !self.include_item_has_os {
            self.include_missing_os = true;
        }
        self.include_item_count += 1;
        self.include_item_has_os = false;
    }

    fn clear_include(&mut self) {
        if self.include_indent.is_some() && self.include_item_count > 0 && !self.include_item_has_os
        {
            self.include_missing_os = true;
        }
        self.include_indent = None;
        self.include_item_indent = None;
    }

    fn clear_matrix(&mut self) {
        self.matrix_indent = None;
        self.matrix_key_indent = None;
        self.clear_include();
    }

    fn finish_job(&mut self, display_path: &str) -> Result<(), String> {
        self.clear_include();
        if let Some(name) = self.job_name.take() {
            if self.uses_matrix_os {
                if let Some(err) = self.matrix_os_err.take() {
                    return Err(err);
                }
                let has_os = self.has_static_matrix_os
                    || (self.include_item_count > 0
                        && !self.include_missing_os
                        && !self.has_other_matrix_axis);
                if !has_os || self.invalid_matrix {
                    return Err(stop(
                        &format!(
                            "runs-on uses matrix.os without a static hosted matrix.os in job {name}"
                        ),
                        display_path,
                    ));
                }
            }
        }
        self.uses_matrix_os = false;
        self.has_static_matrix_os = false;
        self.has_other_matrix_axis = false;
        self.invalid_matrix = false;
        self.matrix_os_err = None;
        self.include_item_count = 0;
        self.include_item_has_os = false;
        self.include_missing_os = false;
        self.job_prop_indent = None;
        self.strategy_indent = None;
        self.clear_matrix();
        Ok(())
    }

    fn update_scope(&mut self, line: &ParsedLine<'_>, display_path: &str) -> Result<(), String> {
        let inline = stripped_value(line.value);
        let root_indent = *self.root_indent.get_or_insert(line.indent);
        if line.indent < root_indent {
            return Err(stop("inconsistent root indentation", display_path));
        }
        if line.indent == root_indent && !line.has_list_marker {
            self.finish_job(display_path)?;
            self.job_indent = None;
            let is_jobs = line.key.eq_ignore_ascii_case("jobs");
            if is_jobs {
                if self.saw_root_jobs {
                    return Err(stop("duplicate jobs mapping", display_path));
                }
                if !inline.is_empty() {
                    return Err(stop("unsupported inline jobs declaration", display_path));
                }
                self.saw_root_jobs = true;
            } else if self.saw_root_jobs && line.key.eq_ignore_ascii_case("on") {
                return Err(stop("unexpected on mapping after jobs", display_path));
            }
            self.jobs_active = is_jobs;
            return Ok(());
        }
        if !self.jobs_active {
            return Ok(());
        }

        let Some(job_indent) = self.job_indent else {
            if !line.has_list_marker {
                self.job_indent = Some(line.indent);
                self.start_job(line, inline, display_path)?;
            }
            return Ok(());
        };
        if line.indent < job_indent {
            self.finish_job(display_path)?;
            self.jobs_active = false;
            self.job_indent = None;
            return Ok(());
        }
        if line.indent == job_indent && !line.has_list_marker {
            self.finish_job(display_path)?;
            self.start_job(line, inline, display_path)?;
            return Ok(());
        }

        if let Some(prop_indent) = self.job_prop_indent {
            if line.indent < prop_indent {
                return Err(stop("inconsistent job indentation", display_path));
            }
        } else if line.has_list_marker {
            return Err(stop("unsupported job mapping declaration", display_path));
        } else {
            self.job_prop_indent = Some(line.indent);
        }

        if self.include_indent == Some(line.indent) && line.has_list_marker {
            return Err(stop("unsupported indentless matrix include", display_path));
        }
        if self.include_indent.is_some_and(|ii| line.indent <= ii) {
            self.clear_include();
        }
        if self.matrix_indent.is_some_and(|mi| line.indent <= mi) {
            self.clear_matrix();
        } else if self.matrix_indent.is_some()
            && self.matrix_key_indent.is_none()
            && !line.has_list_marker
        {
            self.matrix_key_indent = Some(line.indent);
        }
        if self.strategy_indent.is_some_and(|si| line.indent <= si) {
            self.strategy_indent = None;
            self.clear_matrix();
        }
        if self.include_indent.is_some_and(|ii| line.indent > ii) {
            if line.has_list_marker
                && self
                    .include_item_indent
                    .is_none_or(|item| line.indent < item)
            {
                self.include_item_indent = None;
                self.start_include_item();
            }
            if self.include_item_indent.is_none() {
                self.include_item_indent = Some(line.key_indent);
            }
        }
        if line.has_list_marker {
            return Ok(());
        }
        if self.job_prop_indent == Some(line.indent) && line.key.eq_ignore_ascii_case("strategy") {
            self.set_block_indent(line, inline, false);
        } else if self.strategy_indent.is_some() {
            if line.key.eq_ignore_ascii_case("matrix") {
                self.set_block_indent(line, inline, true);
            } else if self.matrix_key_indent == Some(line.indent)
                && !line.has_list_marker
                && line.key.eq_ignore_ascii_case("include")
            {
                if !inline.is_empty() {
                    return Err(stop("unsupported inline matrix include", display_path));
                }
                self.include_indent = Some(line.indent);
            } else if self.matrix_key_indent == Some(line.indent)
                && !line.has_list_marker
                && !line.key.eq_ignore_ascii_case("os")
                && !line.key.eq_ignore_ascii_case("exclude")
            {
                self.has_other_matrix_axis = true;
            }
        }
        Ok(())
    }

    fn start_job(
        &mut self,
        line: &ParsedLine<'_>,
        inline: &str,
        display_path: &str,
    ) -> Result<(), String> {
        if !inline.is_empty() {
            return Err(format!(
                "STOP: unsupported inline job declaration for {} ({display_path})",
                line.key
            ));
        }
        self.job_name = Some(line.key.to_string());
        Ok(())
    }

    fn set_block_indent(&mut self, line: &ParsedLine<'_>, inline: &str, is_matrix: bool) {
        let slot = if is_matrix {
            &mut self.matrix_indent
        } else {
            &mut self.strategy_indent
        };
        if !inline.is_empty() || slot.is_some() {
            self.invalid_matrix = true;
        } else {
            *slot = Some(line.indent);
        }
    }
}

fn io_stop(action: &str, path: &Path, err: io::Error) -> String {
    format!("STOP: cannot {action} {}: {err}", path.display())
}

fn usage_exit() -> ExitCode {
    write_stderr("usage: public-ci-check <tree>");
    ExitCode::from(2)
}

fn stop_exit(msg: &str) -> ExitCode {
    write_stderr(msg);
    ExitCode::from(3)
}

pub fn run(args: &[OsString]) -> ExitCode {
    if args.len() == 1 && (args[0] == "--help" || args[0] == "-h") {
        write_stdout(HELP_TEXT.trim_end());
        return ExitCode::SUCCESS;
    }
    if args.len() != 1 {
        return usage_exit();
    }
    let tree = Path::new(&args[0]);
    match fs::metadata(tree) {
        Ok(meta) if !meta.is_dir() => return usage_exit(),
        Err(err) if err.kind() == ErrorKind::NotFound => return usage_exit(),
        Err(err) => return stop_exit(&io_stop("inspect", tree, err)),
        Ok(_) => {}
    }
    match check_tree(tree) {
        Ok(()) => {
            write_stdout("public CI: hosted runners only");
            ExitCode::SUCCESS
        }
        Err(msg) => stop_exit(&msg),
    }
}

fn require_regular_dir(path: &Path) -> Result<(), String> {
    let meta = match fs::symlink_metadata(path) {
        Ok(meta) => meta,
        Err(err) if err.kind() == ErrorKind::NotFound => {
            return Err("STOP: no public ci.yml in the export".to_string());
        }
        Err(err) => return Err(io_stop("inspect", path, err)),
    };
    if meta.file_type().is_symlink() || !meta.is_dir() {
        return Err(format!(
            "STOP: refusing symlinked or non-directory path in public workflows: {}",
            path.display()
        ));
    }
    Ok(())
}

fn check_tree(tree: &Path) -> Result<(), String> {
    let github_dir = tree.join(".github");
    require_regular_dir(&github_dir)?;

    let workflows_dir = github_dir.join("workflows");
    require_regular_dir(&workflows_dir)?;

    let ci_yml = workflows_dir.join("ci.yml");
    let ci_ok = match fs::symlink_metadata(&ci_yml) {
        Ok(meta) if meta.file_type().is_symlink() => {
            return Err(stop("symlink refused", &ci_yml.display().to_string()));
        }
        Ok(meta) => meta.is_file() && meta.len() > 0,
        Err(err) if err.kind() == ErrorKind::NotFound => false,
        Err(err) => return Err(io_stop("inspect", &ci_yml, err)),
    };
    if !ci_ok {
        return Err("STOP: no public ci.yml in the export".to_string());
    }

    scan_dir_for_self_hosted(&github_dir)?;
    check_workflows(&workflows_dir)?;
    Ok(())
}

fn sorted_dir_entries(dir: &Path) -> Result<Vec<(OsString, PathBuf)>, String> {
    let reader = fs::read_dir(dir).map_err(|err| io_stop("read", dir, err))?;
    let mut entries = reader
        .map(|item| item.map(|e| (e.file_name(), e.path())))
        .collect::<io::Result<Vec<_>>>()
        .map_err(|err| io_stop("read entry in", dir, err))?;
    entries.sort_by(|left, right| left.0.cmp(&right.0));
    Ok(entries)
}

fn scan_dir_for_self_hosted(dir: &Path) -> Result<(), String> {
    for (_, path) in sorted_dir_entries(dir)? {
        let meta = fs::symlink_metadata(&path).map_err(|err| io_stop("inspect", &path, err))?;
        if meta.file_type().is_symlink() {
            return Err(stop("symlink refused", &path.display().to_string()));
        }
        if meta.is_dir() {
            scan_dir_for_self_hosted(&path)?;
        } else if meta.is_file() {
            scan_file_for_self_hosted(&path)?;
        }
    }
    Ok(())
}

fn scan_file_for_self_hosted(path: &Path) -> Result<(), String> {
    let file = File::open(path).map_err(|err| io_stop("read", path, err))?;
    match stream_contains_self_hosted(file) {
        Ok(true) => Err("STOP: self-hosted runner in the public workflows".to_string()),
        Ok(false) => Ok(()),
        Err(err) => Err(io_stop("read", path, err)),
    }
}

fn stream_contains_self_hosted(mut reader: impl Read) -> io::Result<bool> {
    let overlap = SELF_HOSTED_NEEDLE.len() - 1;
    let mut buf = [0u8; SCAN_BUFFER_BYTES];
    let mut carry = 0usize;

    loop {
        let bytes_read = match reader.read(&mut buf[carry..]) {
            Ok(n) => n,
            Err(err) if err.kind() == ErrorKind::Interrupted => continue,
            Err(err) => return Err(err),
        };
        if bytes_read == 0 {
            return Ok(false);
        }

        let filled = carry + bytes_read;
        let found = buf[..filled]
            .windows(SELF_HOSTED_NEEDLE.len())
            .any(|window| window.eq_ignore_ascii_case(SELF_HOSTED_NEEDLE));
        if found {
            return Ok(true);
        }
        carry = filled.min(overlap);
        buf.copy_within(filled - carry..filled, 0);
    }
}

fn check_workflows(workflows_dir: &Path) -> Result<(), String> {
    for (name, path) in sorted_dir_entries(workflows_dir)? {
        let bytes = name.as_encoded_bytes();
        if !bytes.ends_with(b".yml") && !bytes.ends_with(b".yaml") {
            continue;
        }
        let meta = fs::symlink_metadata(&path).map_err(|err| io_stop("inspect", &path, err))?;
        if meta.file_type().is_symlink() {
            return Err(stop("symlink refused", &path.display().to_string()));
        }
        if !meta.is_file() {
            continue;
        }
        check_workflow_file(&path)?;
    }
    Ok(())
}

fn check_workflow_file(path: &Path) -> Result<(), String> {
    let file = File::open(path).map_err(|err| io_stop("read", path, err))?;
    let mut reader = BufReader::new(file);
    let mut raw_line = Vec::new();
    let display_path = path.display().to_string();
    let mut state = WorkflowState::default();
    let mut is_first_line = true;

    loop {
        raw_line.clear();
        let bytes_read = reader
            .read_until(b'\n', &mut raw_line)
            .map_err(|err| io_stop("read", path, err))?;
        if bytes_read == 0 {
            break;
        }
        if is_first_line {
            is_first_line = false;
            if raw_line.starts_with(b"\xef\xbb\xbf") {
                raw_line.drain(..3);
            }
        }

        if raw_line.ends_with(b"\n") {
            raw_line.pop();
        }
        if raw_line.ends_with(b"\r") {
            raw_line.pop();
        }
        if raw_line.contains(&b'\r') {
            return Err(stop("unsupported carriage return", &display_path));
        }
        if raw_line.contains(&0) {
            return Err(stop("unsupported NUL byte in workflow", &display_path));
        }

        // Convert invalid UTF-8 bytes lossily per line so one bad byte never silences the check.
        let line = String::from_utf8_lossy(&raw_line);
        if line.contains(['\u{0085}', '\u{2028}', '\u{2029}']) {
            return Err(stop("unsupported line separator", &display_path));
        }
        check_workflow_line(&line, &display_path, &mut state)?;
    }

    state.finish_job(&display_path)
}

fn check_workflow_line(
    raw_line: &str,
    display_path: &str,
    state: &mut WorkflowState,
) -> Result<(), String> {
    let indent = raw_line
        .bytes()
        .take_while(|&b| b == b' ' || b == b'\t')
        .count();
    let rest = &raw_line[indent..];
    if rest.is_empty() || rest.starts_with('#') {
        return Ok(());
    }
    if let Some(parent_indent) = state.block_scalar_parent_indent {
        if indent > parent_indent {
            return Ok(());
        }
        state.block_scalar_parent_indent = None;
    }
    if state
        .pending_runner_indent
        .is_some_and(|ri| indent > ri || (indent == ri && strip_list_marker(rest).1))
    {
        return Err(stop("unsupported multiline runner value", display_path));
    }
    state.pending_runner_indent = None;
    if raw_line[..indent].contains('\t') {
        return Err(stop("unsupported tab indentation", display_path));
    }
    let doc = rest
        .strip_prefix("---")
        .or_else(|| rest.strip_prefix("..."));
    if indent == 0 && doc.is_some_and(|after| after.is_empty() || after.starts_with([' ', '\t'])) {
        if !matches!(stripped_value(rest), "---" | "...") {
            return Err(stop("unsupported inline YAML document", display_path));
        }
        state.finish_job(display_path)?;
        *state = WorkflowState::default();
        return Ok(());
    }
    check_single_line_balanced(rest, display_path)?;
    if (state.jobs_active || state.strategy_indent.is_some())
        && strip_list_marker(rest).0.starts_with(['[', '{'])
    {
        return Err(stop(
            "unsupported flow collection inside jobs",
            display_path,
        ));
    }
    if state.matrix_indent.is_some_and(|mi| indent > mi) && stripped_value(rest).contains("${{") {
        state.invalid_matrix = true;
    }
    let Some(parsed) = parse_yaml_mapping_line(raw_line, indent, rest, display_path)? else {
        let (after_dash, is_list) = strip_list_marker(rest);
        if state.include_indent == Some(indent) && is_list {
            return Err(stop("unsupported indentless matrix include", display_path));
        }
        if state.include_indent.is_some_and(|ii| indent > ii) {
            if !is_list || !stripped_value(after_dash).is_empty() {
                state.invalid_matrix = true;
            } else if state.include_item_indent.is_none_or(|item| indent < item) {
                state.include_item_indent = None;
                state.start_include_item();
            }
        } else if state.matrix_indent.is_some_and(|mi| indent > mi)
            && state.matrix_key_indent.is_none_or(|ki| indent == ki)
            && !stripped_value(rest).is_empty()
        {
            state.invalid_matrix = true;
        } else if is_list && is_block_scalar_header(stripped_value(after_dash)) {
            state.block_scalar_parent_indent = Some(indent);
        }
        return Ok(());
    };
    state.update_scope(&parsed, display_path)?;

    let value = stripped_value(parsed.value);
    let anchor_block = value.starts_with(['&', '*', '!'])
        && value
            .split_whitespace()
            .last()
            .is_some_and(is_block_scalar_header);
    if (is_checked_keyword(parsed.key) && value.starts_with(['&', '*', '!'])) || anchor_block {
        return Err(stop("unsupported YAML node property", display_path));
    }
    let is_direct_job_prop = state.jobs_active
        && state.job_indent.is_some_and(|ji| parsed.indent > ji)
        && state.job_prop_indent == Some(parsed.indent)
        && !parsed.has_list_marker;
    let is_matrix_os = (state.matrix_indent.is_some()
        && state.include_indent.is_none()
        && !parsed.has_list_marker
        && state.matrix_key_indent == Some(parsed.indent))
        || (state.include_indent.is_some() && state.include_item_indent == Some(parsed.key_indent));
    let is_runs_on_key = parsed.key.eq_ignore_ascii_case("runs-on");
    if is_runs_on_key && state.saw_root_jobs && !is_direct_job_prop {
        return Err(stop("unexpected runs-on key after jobs", display_path));
    }
    let is_runs_on = if is_runs_on_key && (is_direct_job_prop || !value.is_empty()) {
        true
    } else if is_matrix_os && parsed.key.eq_ignore_ascii_case("os") {
        false
    } else {
        if is_block_scalar_header(value) {
            state.block_scalar_parent_indent = Some(parsed.key_indent);
        }
        return Ok(());
    };

    if value.is_empty() || value == "[]" {
        let err = bad_runner("(block)", display_path);
        if is_runs_on {
            return Err(err);
        }
        state.matrix_os_err.get_or_insert(err);
        return Ok(());
    }

    let candidates = match parse_runner_values(value) {
        Ok(candidates) => candidates,
        Err(()) if is_runs_on => return Err(bad_runner(value, display_path)),
        Err(()) => {
            state
                .matrix_os_err
                .get_or_insert_with(|| bad_runner(value, display_path));
            return Ok(());
        }
    };
    let mut saw_matrix_os = false;

    for candidate in candidates {
        if is_runs_on && is_matrix_os_expr(candidate) {
            saw_matrix_os = true;
        } else if !is_hosted_label(candidate) {
            if is_runs_on {
                return Err(bad_runner(candidate, display_path));
            }
            state
                .matrix_os_err
                .get_or_insert_with(|| bad_runner(candidate, display_path));
        }
    }

    if is_runs_on && saw_matrix_os {
        if state.job_name.is_none() {
            return Err(bad_runner("${{ matrix.os }}", display_path));
        }
        state.uses_matrix_os = true;
    } else if !is_runs_on && state.include_indent.is_some() {
        state.include_item_has_os = true;
    } else if !is_runs_on
        && state.matrix_indent.is_some()
        && state.matrix_key_indent == Some(parsed.indent)
        && !parsed.has_list_marker
    {
        state.has_static_matrix_os = true;
    }
    state.pending_runner_indent = Some(parsed.key_indent);

    Ok(())
}

fn check_single_line_balanced(rest: &str, display_path: &str) -> Result<(), String> {
    let mut body = rest;
    loop {
        let (after, is_list) = strip_list_marker(body);
        if is_list {
            body = after;
            continue;
        }
        if let Some(after_q) = body
            .strip_prefix('?')
            .filter(|s| s.is_empty() || s.starts_with([' ', '\t']))
        {
            body = after_q.trim_start_matches([' ', '\t']);
            continue;
        }
        break;
    }
    let bytes = body.as_bytes();
    let mut quote: Option<u8> = None;
    let mut brackets: Vec<u8> = Vec::new();
    let mut at_val_start = true;
    let mut just_closed_quote = false;
    let mut idx = 0;

    while idx < bytes.len() {
        let b = bytes[idx];
        match quote {
            Some(b'"') if b == b'\\' => {
                idx += 2;
                continue;
            }
            Some(b'"') if b == b'"' => {
                quote = None;
                at_val_start = false;
                just_closed_quote = true;
            }
            Some(b'\'') if b == b'\'' => {
                if bytes.get(idx + 1) == Some(&b'\'') {
                    idx += 2;
                    continue;
                }
                quote = None;
                at_val_start = false;
                just_closed_quote = true;
            }
            Some(_) => {}
            None => match b {
                b'#' if idx == 0 || matches!(bytes[idx - 1], b' ' | b'\t') => break,
                b' ' | b'\t' => {}
                b'?' if at_val_start
                    && !brackets.is_empty()
                    && matches!(bytes.get(idx + 1).copied(), None | Some(b' ' | b'\t')) => {}
                b'&' | b'!' if at_val_start => {
                    while idx + 1 < bytes.len()
                        && !matches!(
                            bytes[idx + 1],
                            b' ' | b'\t' | b',' | b'[' | b']' | b'{' | b'}'
                        )
                    {
                        idx += 1;
                    }
                    at_val_start = true;
                    just_closed_quote = false;
                }
                b'"' | b'\'' if at_val_start => {
                    quote = Some(b);
                    just_closed_quote = false;
                }
                b'[' | b'{' => {
                    brackets.push(b);
                    at_val_start = true;
                    just_closed_quote = false;
                }
                b']' | b'}' => {
                    let expected = if b == b']' { b'[' } else { b'{' };
                    if brackets.pop() != Some(expected) {
                        return Err(stop(
                            "unsupported multiline quoted or flow value",
                            display_path,
                        ));
                    }
                    at_val_start = false;
                    just_closed_quote = false;
                }
                b',' if !brackets.is_empty() => {
                    at_val_start = true;
                    just_closed_quote = false;
                }
                b':' => {
                    let next = bytes.get(idx + 1).copied();
                    let sep = if brackets.is_empty() {
                        matches!(next, None | Some(b' ' | b'\t'))
                    } else {
                        matches!(next, None | Some(b' ' | b'\t' | b',' | b']' | b'}'))
                    };
                    at_val_start = just_closed_quote || sep;
                    just_closed_quote = false;
                }
                _ => {
                    at_val_start = false;
                    just_closed_quote = false;
                }
            },
        }
        idx += 1;
    }

    if quote.is_some() || !brackets.is_empty() {
        return Err(stop(
            "unsupported multiline quoted or flow value",
            display_path,
        ));
    }
    Ok(())
}

fn parse_yaml_mapping_line<'a>(
    raw_line: &'a str,
    indent: usize,
    rest: &'a str,
    display_path: &str,
) -> Result<Option<ParsedLine<'a>>, String> {
    let (body, has_list_marker) = strip_list_marker(rest);
    if is_explicit_mapping_indicator(body) {
        return Err(stop("unsupported explicit YAML mapping key", display_path));
    }
    if body.starts_with(['&', '*', '!']) {
        return Err(stop("unsupported YAML node property", display_path));
    }
    if body.starts_with('{') {
        return Err(stop("unsupported flow mapping", display_path));
    }
    let Some((key, value)) = split_mapping_key(body)
        .map_err(|()| stop("refusing escaped YAML mapping key", display_path))?
    else {
        return Ok(None);
    };
    if key == "<<" {
        return Err(stop("unsupported YAML merge key", display_path));
    }
    Ok(Some(ParsedLine {
        indent,
        key_indent: raw_line.len() - body.len(),
        has_list_marker,
        key,
        value,
    }))
}

fn is_checked_keyword(key: &str) -> bool {
    ["jobs", "strategy", "matrix", "runs-on", "os"]
        .iter()
        .any(|kw| key.eq_ignore_ascii_case(kw))
}

fn is_explicit_mapping_indicator(body: &str) -> bool {
    let bytes = body.as_bytes();
    matches!(bytes.first(), Some(b'?' | b':')) && matches!(bytes.get(1), None | Some(b' ' | b'\t'))
}

fn is_block_scalar_header(value: &str) -> bool {
    let mut bytes = value.bytes();
    if !matches!(bytes.next(), Some(b'|' | b'>')) {
        return false;
    }
    let (mut saw_chomp, mut saw_digit) = (false, false);
    for b in bytes {
        match b {
            b'-' | b'+' if !saw_chomp => saw_chomp = true,
            b'1'..=b'9' if !saw_digit => saw_digit = true,
            _ => return false,
        }
    }
    true
}

fn strip_list_marker(line: &str) -> (&str, bool) {
    let Some(after_dash) = line.strip_prefix('-') else {
        return (line, false);
    };
    let after_ws = after_dash.trim_start_matches([' ', '\t']);
    if after_dash.is_empty() || after_ws.len() < after_dash.len() {
        let body = if after_ws.starts_with('#') {
            ""
        } else {
            after_ws
        };
        (body, true)
    } else {
        (line, false)
    }
}

fn find_closing_quote(inner: &str, quote: u8) -> Option<(usize, bool)> {
    let bytes = inner.as_bytes();
    let mut idx = 0;
    let mut escaped = false;
    while idx < bytes.len() {
        let b = bytes[idx];
        if quote == b'\'' {
            if b == b'\'' {
                if bytes.get(idx + 1) == Some(&b'\'') {
                    escaped = true;
                    idx += 2;
                    continue;
                }
                return Some((idx, escaped));
            }
        } else if b == b'\\' {
            escaped = true;
            idx += 2;
            continue;
        } else if b == b'"' {
            return Some((idx, escaped));
        }
        idx += 1;
    }
    None
}

fn split_mapping_key(body: &str) -> Result<Option<(&str, &str)>, ()> {
    let Some(first) = body.as_bytes().first().copied() else {
        return Ok(None);
    };
    if first == b'\'' || first == b'"' {
        let inner = &body[1..];
        let Some((close, escaped)) = find_closing_quote(inner, first) else {
            return Ok(None);
        };
        let after_quote = inner[close + 1..].trim_start_matches([' ', '\t']);
        let Some(after_colon) = after_quote.strip_prefix(':') else {
            return Ok(None);
        };
        if !after_colon.is_empty() && !after_colon.starts_with([' ', '\t']) {
            return Ok(None);
        }
        if escaped {
            return Err(());
        }
        return Ok(Some((&inner[..close], after_colon)));
    }

    let Some(colon) = body.find(':') else {
        return Ok(None);
    };
    let key = strip_matching_quotes(body[..colon].trim_end_matches([' ', '\t']))?;
    if key.is_empty() {
        return Ok(None);
    }
    Ok(Some((key, &body[colon + 1..])))
}

fn stripped_value(value: &str) -> &str {
    let mut ws_start = None;
    for (idx, byte) in value.bytes().enumerate() {
        if byte == b' ' || byte == b'\t' {
            ws_start.get_or_insert(idx);
        } else if byte == b'#' && ws_start.is_some() {
            return value[..ws_start.unwrap_or(idx)].trim_matches([' ', '\t']);
        } else {
            ws_start = None;
        }
    }
    value.trim_matches([' ', '\t'])
}

fn parse_runner_values(value: &str) -> Result<Vec<&str>, ()> {
    let list = match value.strip_prefix('[') {
        Some(rest) => rest.strip_suffix(']').ok_or(())?,
        None if value.ends_with(']') => return Err(()),
        None => return Ok(vec![strip_matching_quotes(value)?]),
    };
    list.split(',')
        .map(|part| strip_matching_quotes(part.trim_matches([' ', '\t'])))
        .collect()
}

fn strip_matching_quotes(value: &str) -> Result<&str, ()> {
    for quote in ['"', '\''] {
        if let Some(rest) = value.strip_prefix(quote) {
            return rest.strip_suffix(quote).ok_or(());
        }
    }
    (!value.ends_with(['"', '\''])).then_some(value).ok_or(())
}

fn is_matrix_os_expr(value: &str) -> bool {
    value
        .strip_prefix("${{")
        .and_then(|rest| rest.strip_suffix("}}"))
        .is_some_and(|inner| inner.trim_matches(' ') == "matrix.os")
}

fn is_hosted_label(value: &str) -> bool {
    HOSTED_LABELS
        .split(' ')
        .any(|label| value.eq_ignore_ascii_case(label))
}
