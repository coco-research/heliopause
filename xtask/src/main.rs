// SPDX-License-Identifier: Apache-2.0
//! Workspace maintenance commands for Heliopause (`xtask`).
//!
//! Each subcommand lives in its own module so follow-up waves add commands
//! beside existing shell scripts until full parity allows retiring them.

mod public_ci_check;

use std::env;
use std::ffi::OsString;
use std::io::{self, Write};
use std::process::ExitCode;

const HELP_TEXT: &str = "\
usage: cargo xtask <command> [args...]

commands:
  public-ci-check <tree>  Verify workflows use GitHub-hosted runners only.
                          Replaces scripts/public-ci-check.sh once full parity passes.

options:
  -h, --help              Show this help text.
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
        Some("public-ci-check") => public_ci_check::run(&args[1..]),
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
