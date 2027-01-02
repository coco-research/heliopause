// SPDX-License-Identifier: Apache-2.0
//! Workspace maintenance commands for Heliopause (`xtask`).
//!
//! Each subcommand lives in its own module so new commands sit beside
//! existing shell scripts until the Rust rewrite reaches full parity
//! and legacy scripts are retired.

mod release_zip;
// Used by case- and accent-folding checks in a follow-up change.
#[allow(dead_code)]
pub(crate) mod unicode_fold_data;

use std::env;
use std::ffi::{OsStr, OsString};
use std::io::{self, Write};
use std::process::ExitCode;

const HELP_TEXT: &str = "\
usage: cargo xtask <command> [args...]

commands:
  release-zip-check  Validate a tree against .public-exclude without signing
                     (replaces scripts/release-zip.sh filtering until retired).

options:
  -h, --help         Show this help text.
";

#[cfg(unix)]
pub(crate) fn path_bytes(raw: &OsStr) -> &[u8] {
    use std::os::unix::ffi::OsStrExt;
    raw.as_bytes()
}

#[cfg(not(unix))]
pub(crate) fn path_bytes(raw: &OsStr) -> &[u8] {
    raw.as_encoded_bytes()
}

pub(crate) fn write_stdout_bytes(bytes: &[u8]) -> io::Result<bool> {
    let mut out = io::stdout().lock();
    match out.write_all(bytes) {
        Ok(()) => Ok(true),
        Err(err) if err.kind() == io::ErrorKind::BrokenPipe => Ok(false),
        Err(err) => Err(err),
    }
}

fn write_stdout(message: &str) {
    let mut out = io::stdout().lock();
    let _ = writeln!(out, "{message}");
}

pub(crate) fn write_stderr(message: &str) {
    let mut err = io::stderr().lock();
    let _ = writeln!(err, "{message}");
}

fn dispatch(args: &[OsString]) -> ExitCode {
    match args.first().and_then(|arg| arg.to_str()) {
        Some("--help") | Some("-h") => {
            write_stdout(HELP_TEXT.trim_end());
            ExitCode::SUCCESS
        }
        Some("release-zip-check") => release_zip::run(&args[1..]),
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
