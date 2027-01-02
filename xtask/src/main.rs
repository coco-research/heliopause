// SPDX-License-Identifier: Apache-2.0
//! Workspace maintenance commands for Heliopause (`xtask`).
//!
//! Each subcommand lives in its own module beside the existing scripts until
//! the Rust rewrite reaches full parity and the legacy scripts are retired.

// Lexer, syntax helpers, and scope-graph resolver for the filesystem-guard
// text check; wired into the scanner and subcommand in follow-up changes.
#[allow(dead_code)]
pub(crate) mod fs_guard_lex;
#[allow(dead_code)]
pub(crate) mod fs_guard_parse;
#[allow(dead_code)]
pub(crate) mod fs_guard_scan_syntax;
#[allow(dead_code)]
pub(crate) mod fs_guard_scope;

use std::env;
use std::ffi::OsString;
use std::io::{self, Write};
use std::process::ExitCode;

const HELP_TEXT: &str = "\
usage: cargo xtask <command> [args...]

options:
  -h, --help    Show this help text.
";

fn write_stdout(message: &str) {
    let mut out = io::stdout().lock();
    let _ = writeln!(out, "{message}");
}

fn write_stderr(message: &str) {
    let mut err = io::stderr().lock();
    let _ = writeln!(err, "{message}");
}

fn dispatch(args: &[OsString]) -> ExitCode {
    match args.first().and_then(|arg| arg.to_str()) {
        Some("--help") | Some("-h") => {
            write_stdout(HELP_TEXT.trim_end());
            ExitCode::SUCCESS
        }
        None | Some(_) => {
            write_stderr(HELP_TEXT.trim_end());
            ExitCode::from(2)
        }
    }
}

fn main() -> ExitCode {
    let args: Vec<OsString> = env::args_os().skip(1).collect();
    dispatch(&args)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn help_flags_succeed() {
        assert_eq!(dispatch(&[OsString::from("--help")]), ExitCode::SUCCESS);
        assert_eq!(dispatch(&[OsString::from("-h")]), ExitCode::SUCCESS);
    }

    #[test]
    fn missing_or_unknown_command_exits_2() {
        assert_eq!(dispatch(&[]), ExitCode::from(2));
        assert_eq!(dispatch(&[OsString::from("unknown")]), ExitCode::from(2));
    }

    #[cfg(unix)]
    #[test]
    fn non_utf8_command_exits_2_without_panicking() {
        use std::os::unix::ffi::OsStringExt;

        let bad = OsString::from_vec(vec![0xff, 0xfe]);
        assert_eq!(dispatch(&[bad]), ExitCode::from(2));
    }
}
