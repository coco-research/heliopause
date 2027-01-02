// SPDX-License-Identifier: Apache-2.0
//! Workspace maintenance commands for Heliopause (`xtask`).
//!
//! Each subcommand lives in its own module so follow-up slices add commands
//! beside existing shell scripts until the Rust rewrite reaches full parity
//! and legacy scripts are retired.

use std::env;
use std::ffi::OsString;
use std::io::{self, Write};
use std::process::ExitCode;

mod node_ui;

const HELP_TEXT: &str = "\
usage: cargo xtask <command> [args...]

commands:
  node-ui <tree> [--list]  Check JS syntax and stdin runner under <tree>/atlas/static.
                           Replaces tests/node_run.py and the Python-wrapped Node UI
                           harness runners; the Python copy stays until the Rust rewrite
                           reaches full parity and legacy scripts are retired.

options:
  -h, --help               Show this help text.
";

pub(crate) fn write_stdout(message: &str) {
    let mut out = io::stdout().lock();
    let _ = writeln!(out, "{message}");
}

pub(crate) fn write_stderr(message: &str) {
    let mut err = io::stderr().lock();
    let _ = writeln!(err, "{message}");
}

fn dispatch(args: &[OsString]) -> ExitCode {
    match args.first().and_then(|arg| arg.to_str()) {
        Some("node-ui") => node_ui::run(&args[1..]),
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
