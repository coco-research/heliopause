// SPDX-License-Identifier: Apache-2.0
//! Isolated `HOME` tree snapshotter and diff tool.
//!
//! Replaces the `HOME` snapshot and diff step of `scripts/stranger-test.sh`.
//! The shell copy stays until the Rust rewrite reaches full parity and
//! legacy scripts are retired.

use std::collections::BTreeMap;
use std::env;
use std::ffi::{OsStr, OsString};
use std::fmt::Write as _;
use std::fs::{self, File};
use std::io::{self, Read};
#[cfg(unix)]
use std::os::unix::fs::MetadataExt;
use std::path::{Component, Path, PathBuf};
use std::process::ExitCode;

use crate::{path_bytes, write_stderr, write_stdout_bytes};

const HELP_TEXT: &str = "\
usage:
  cargo xtask stranger-snapshot <home_dir> [--exclude-dir <name>]
  cargo xtask stranger-snapshot --diff <snap1> <snap2>

Replaces the HOME snapshot and diff step of scripts/stranger-test.sh.
The shell copy stays until the Rust rewrite reaches full parity and
legacy scripts are retired.

options:
  --exclude-dir <name>  Direct child directory to skip (default: atlas).
  --diff <s1> <s2>      Compare two snapshots; exit 0 if identical, 1 if changed.
  -h, --help            Show this help text.
";

#[rustfmt::skip]
const SHA256_K: [u32; 64] = [
    0x428a2f98, 0x71374491, 0xb5c0fbcf, 0xe9b5dba5, 0x3956c25b, 0x59f111f1, 0x923f82a4, 0xab1c5ed5,
    0xd807aa98, 0x12835b01, 0x243185be, 0x550c7dc3, 0x72be5d74, 0x80deb1fe, 0x9bdc06a7, 0xc19bf174,
    0xe49b69c1, 0xefbe4786, 0x0fc19dc6, 0x240ca1cc, 0x2de92c6f, 0x4a7484aa, 0x5cb0a9dc, 0x76f988da,
    0x983e5152, 0xa831c66d, 0xb00327c8, 0xbf597fc7, 0xc6e00bf3, 0xd5a79147, 0x06ca6351, 0x14292967,
    0x27b70a85, 0x2e1b2138, 0x4d2c6dfc, 0x53380d13, 0x650a7354, 0x766a0abb, 0x81c2c92e, 0x92722c85,
    0xa2bfe8a1, 0xa81a664b, 0xc24b8b70, 0xc76c51a3, 0xd192e819, 0xd6990624, 0xf40e3585, 0x106aa070,
    0x19a4c116, 0x1e376c08, 0x2748774c, 0x34b0bcb5, 0x391c0cb3, 0x4ed8aa4a, 0x5b9cca4f, 0x682e6ff3,
    0x748f82ee, 0x78a5636f, 0x84c87814, 0x8cc70208, 0x90befffa, 0xa4506ceb, 0xbef9a3f7, 0xc67178f2,
];

/// Streaming FIPS 180-4 SHA-256 hasher (zero external crates).
struct Sha256 {
    state: [u32; 8],
    buf: [u8; 64],
    buf_len: usize,
    total_len: u64,
}

impl Sha256 {
    fn new() -> Self {
        Self {
            state: [
                0x6a09e667, 0xbb67ae85, 0x3c6ef372, 0xa54ff53a, 0x510e527f, 0x9b05688c, 0x1f83d9ab,
                0x5be0cd19,
            ],
            buf: [0u8; 64],
            buf_len: 0,
            total_len: 0,
        }
    }

    fn compress(&mut self, block: &[u8; 64]) {
        let mut w = [0u32; 64];
        for (slot, c) in w.iter_mut().zip(block.chunks_exact(4)) {
            *slot = u32::from_be_bytes([c[0], c[1], c[2], c[3]]);
        }
        for i in 16..64 {
            let s0 = w[i - 15].rotate_right(7) ^ w[i - 15].rotate_right(18) ^ (w[i - 15] >> 3);
            let s1 = w[i - 2].rotate_right(17) ^ w[i - 2].rotate_right(19) ^ (w[i - 2] >> 10);
            w[i] = w[i - 16]
                .wrapping_add(s0)
                .wrapping_add(w[i - 7])
                .wrapping_add(s1);
        }
        let [mut a, mut b, mut c, mut d, mut e, mut f, mut g, mut h] = self.state;
        for i in 0..64 {
            let s1 = e.rotate_right(6) ^ e.rotate_right(11) ^ e.rotate_right(25);
            let ch = (e & f) ^ ((!e) & g);
            let t1 = h
                .wrapping_add(s1)
                .wrapping_add(ch)
                .wrapping_add(SHA256_K[i])
                .wrapping_add(w[i]);
            let s0 = a.rotate_right(2) ^ a.rotate_right(13) ^ a.rotate_right(22);
            let maj = (a & b) ^ (a & c) ^ (b & c);
            let t2 = s0.wrapping_add(maj);
            (h, g, f, e, d, c, b, a) = (g, f, e, d.wrapping_add(t1), c, b, a, t1.wrapping_add(t2));
        }
        for (slot, delta) in self.state.iter_mut().zip([a, b, c, d, e, f, g, h]) {
            *slot = slot.wrapping_add(delta);
        }
    }

    fn update(&mut self, mut data: &[u8]) {
        self.total_len = self.total_len.wrapping_add(data.len() as u64);
        while !data.is_empty() {
            let take = (64 - self.buf_len).min(data.len());
            self.buf[self.buf_len..self.buf_len + take].copy_from_slice(&data[..take]);
            self.buf_len += take;
            data = &data[take..];
            if self.buf_len == 64 {
                let block = self.buf;
                self.compress(&block);
                self.buf_len = 0;
            }
        }
    }

    fn finalize_hex(mut self) -> String {
        let bit_len = self.total_len.wrapping_mul(8);
        self.buf[self.buf_len] = 0x80;
        self.buf_len += 1;
        if self.buf_len > 56 {
            self.buf[self.buf_len..].fill(0);
            let block = self.buf;
            self.compress(&block);
            self.buf_len = 0;
        }
        self.buf[self.buf_len..56].fill(0);
        self.buf[56..64].copy_from_slice(&bit_len.to_be_bytes());
        let block = self.buf;
        self.compress(&block);
        let mut hex = String::with_capacity(64);
        for word in self.state {
            let _ = write!(hex, "{word:08x}");
        }
        hex
    }
}

fn sha256_file(path: &Path) -> io::Result<String> {
    let mut file = File::open(path)?;
    let mut hasher = Sha256::new();
    let mut chunk = [0u8; 64 * 1024];
    loop {
        match file.read(&mut chunk) {
            Ok(0) => return Ok(hasher.finalize_hex()),
            Ok(n) => hasher.update(&chunk[..n]),
            Err(err) if err.kind() == io::ErrorKind::Interrupted => continue,
            Err(err) => return Err(err),
        }
    }
}

fn abspath(path: &Path) -> io::Result<PathBuf> {
    let joined = if path.is_absolute() {
        path.to_path_buf()
    } else {
        env::current_dir()?.join(path)
    };
    let mut out = PathBuf::new();
    for comp in joined.components() {
        match comp {
            Component::CurDir => {}
            Component::ParentDir => {
                out.pop();
            }
            other => out.push(other.as_os_str()),
        }
    }
    Ok(out)
}

fn file_mode(meta: &fs::Metadata) -> u32 {
    #[cfg(unix)]
    {
        meta.mode() & 0o777
    }
    #[cfg(not(unix))]
    {
        let _ = meta;
        0
    }
}

fn push_line(lines: &mut Vec<Vec<u8>>, path: &Path, suffix: &str) {
    let pb = path_bytes(path.as_os_str());
    let mut line = Vec::with_capacity(pb.len() + suffix.len());
    line.extend_from_slice(pb);
    line.extend_from_slice(suffix.as_bytes());
    lines.push(line);
}

fn walk_home(
    dir: &Path,
    depth: usize,
    excl: &[u8],
    lines: &mut Vec<Vec<u8>>,
) -> Result<(), String> {
    let reader = fs::read_dir(dir)
        .map_err(|e| format!("stranger-snapshot: cannot read {}: {e}", dir.display()))?;
    for item in reader {
        let entry =
            item.map_err(|e| format!("stranger-snapshot: entry in {}: {e}", dir.display()))?;
        let path = entry.path();
        if path_bytes(path.as_os_str()).contains(&b'\n') {
            return Err("stranger-snapshot: refusing a path that contains a newline".to_owned());
        }
        let meta = match fs::symlink_metadata(&path) {
            Ok(meta) => meta,
            Err(e) if e.kind() == io::ErrorKind::NotFound => continue,
            Err(e) => return Err(format!("stranger-snapshot: stat {}: {e}", path.display())),
        };
        let ft = meta.file_type();
        let mode = file_mode(&meta);
        if ft.is_dir() {
            if depth == 0 && path_bytes(entry.file_name().as_os_str()) == excl {
                continue;
            }
            push_line(lines, &path, &format!(" dir 0o{mode:o}"));
            walk_home(&path, depth + 1, excl, lines)?;
        } else if ft.is_symlink() {
            let target = fs::read_link(&path)
                .map_err(|e| format!("stranger-snapshot: readlink {}: {e}", path.display()))?;
            let tb = path_bytes(target.as_os_str());
            if tb.contains(&b'\n') {
                return Err(
                    "stranger-snapshot: refusing a symlink target that contains a newline"
                        .to_owned(),
                );
            }
            let pb = path_bytes(path.as_os_str());
            let head = format!(" symlink 0o{mode:o} -> ");
            let tail = format!(" (len={})", tb.len());
            let mut line = Vec::with_capacity(pb.len() + head.len() + tb.len() + tail.len());
            line.extend_from_slice(pb);
            line.extend_from_slice(head.as_bytes());
            line.extend_from_slice(tb);
            line.extend_from_slice(tail.as_bytes());
            lines.push(line);
        } else if ft.is_file() {
            let digest = sha256_file(&path)
                .map_err(|e| format!("stranger-snapshot: hash {}: {e}", path.display()))?;
            push_line(
                lines,
                &path,
                &format!(" {} 0o{mode:o} {digest}", meta.len()),
            );
        } else {
            push_line(lines, &path, &format!(" other 0o{mode:o}"));
        }
    }
    Ok(())
}

fn split_lines(raw: &[u8]) -> Vec<&[u8]> {
    if raw.is_empty() {
        return Vec::new();
    }
    raw.strip_suffix(b"\n")
        .unwrap_or(raw)
        .split(|&b| b == b'\n')
        .collect()
}

fn is_octal(tok: &[u8]) -> bool {
    tok.strip_prefix(b"0o")
        .is_some_and(|r| !r.is_empty() && r.iter().all(|b| (b'0'..=b'7').contains(b)))
}

fn symlink_entry_key(line: &[u8]) -> Option<&[u8]> {
    let without_paren = line.strip_suffix(b")")?;
    let marker = without_paren.windows(6).rposition(|w| w == b" (len=")?;
    let digits = &without_paren[marker + 6..];
    if digits.is_empty() || !digits.iter().all(u8::is_ascii_digit) {
        return None;
    }
    let target_len: usize = std::str::from_utf8(digits).ok()?.parse().ok()?;
    let before_len = &without_paren[..marker];
    let target_start = before_len.len().checked_sub(target_len)?;
    let before_target = before_len[..target_start].strip_suffix(b" -> ")?;
    let mut parts = before_target.rsplit(|&b| b == b' ');
    let mode = parts.next()?;
    let kind = parts.next()?;
    if kind != b"symlink" || !is_octal(mode) {
        return None;
    }
    Some(
        &before_target[..before_target
            .len()
            .saturating_sub(kind.len() + mode.len() + 2)],
    )
}

fn entry_key(line: &[u8]) -> &[u8] {
    if let Some(key) = symlink_entry_key(line) {
        return key;
    }
    let mut parts = line.rsplit(|&b| b == b' ');
    let last = parts.next().unwrap_or(b"");
    if is_octal(last) {
        if let Some(kind @ (b"dir" | b"symlink" | b"other")) = parts.next() {
            return &line[..line.len().saturating_sub(kind.len() + last.len() + 2)];
        }
    } else if last.len() == 64 && last.iter().all(u8::is_ascii_hexdigit) {
        if let (Some(mode), Some(size)) = (parts.next(), parts.next()) {
            if is_octal(mode) && !size.is_empty() && size.iter().all(u8::is_ascii_digit) {
                return &line[..line
                    .len()
                    .saturating_sub(size.len() + mode.len() + last.len() + 3)];
            }
        }
    }
    line
}

fn write_prefixed(prefix: &[u8], line: &[u8]) -> Result<bool, (u8, String)> {
    let mut out = Vec::with_capacity(prefix.len() + line.len() + 1);
    out.extend_from_slice(prefix);
    out.extend_from_slice(line);
    out.push(b'\n');
    write_stdout_bytes(&out).map_err(|e| (1, format!("stranger-snapshot: write stdout: {e}")))
}

fn run_diff(args: &[OsString]) -> Result<ExitCode, (u8, String)> {
    if args.len() != 2 {
        return Err((
            2,
            "stranger-snapshot: --diff requires <snap1> <snap2>".to_owned(),
        ));
    }
    let read_snap = |arg: &OsString| {
        fs::read(arg).map_err(|e| {
            (
                2,
                format!(
                    "stranger-snapshot: cannot read {}: {e}",
                    Path::new(arg).display()
                ),
            )
        })
    };
    let left_raw = read_snap(&args[0])?;
    let right_raw = read_snap(&args[1])?;
    let (left, right) = (split_lines(&left_raw), split_lines(&right_raw));
    if left == right {
        return Ok(ExitCode::SUCCESS);
    }

    let mut left_map: BTreeMap<&[u8], Vec<&[u8]>> = BTreeMap::new();
    let mut right_map: BTreeMap<&[u8], Vec<&[u8]>> = BTreeMap::new();
    for line in left {
        left_map.entry(entry_key(line)).or_default().push(line);
    }
    for line in right {
        right_map.entry(entry_key(line)).or_default().push(line);
    }

    let mut printed = false;
    for (key, lv) in &left_map {
        match right_map.get(key) {
            None => {
                printed = true;
                for v in lv {
                    if !write_prefixed(b"removed: ", v)? {
                        return Ok(ExitCode::from(1));
                    }
                }
            }
            Some(rv) if lv != rv => {
                printed = true;
                for v in lv {
                    if !write_prefixed(b"changed: ", v)? {
                        return Ok(ExitCode::from(1));
                    }
                }
                for v in rv {
                    if !write_prefixed(b"      -> ", v)? {
                        return Ok(ExitCode::from(1));
                    }
                }
            }
            Some(_) => {}
        }
    }
    for (key, rv) in &right_map {
        if !left_map.contains_key(key) {
            printed = true;
            for v in rv {
                if !write_prefixed(b"added:   ", v)? {
                    return Ok(ExitCode::from(1));
                }
            }
        }
    }
    if !printed {
        write_stdout_bytes(b"changed: line order differs\n")
            .map_err(|e| (1, format!("stranger-snapshot: write stdout: {e}")))?;
    }
    Ok(ExitCode::from(1))
}

fn run_snapshot(args: &[OsString]) -> Result<ExitCode, (u8, String)> {
    let mut home_arg = None;
    let mut excl = b"atlas".to_vec();
    let mut pos_only = false;
    let mut i = 0;

    while i < args.len() {
        let arg: &OsStr = &args[i];
        if !pos_only {
            if arg == "--help" || arg == "-h" {
                write_stdout_bytes(HELP_TEXT.as_bytes())
                    .map_err(|e| (1, format!("stranger-snapshot: write stdout: {e}")))?;
                return Ok(ExitCode::SUCCESS);
            }
            if arg == "--" {
                pos_only = true;
                i += 1;
                continue;
            }
            if arg == "--exclude-dir" {
                let raw = path_bytes(
                    args.get(i + 1)
                        .ok_or((2, "--exclude-dir needs a name".to_owned()))?
                        .as_os_str(),
                );
                if raw.is_empty() || raw == b"." || raw == b".." || raw.contains(&b'/') {
                    return Err((
                        2,
                        "stranger-snapshot: --exclude-dir must be a single name".to_owned(),
                    ));
                }
                excl = raw.to_vec();
                i += 2;
                continue;
            }
            if path_bytes(arg).starts_with(b"-") {
                return Err((
                    2,
                    format!(
                        "stranger-snapshot: unknown option: {}",
                        arg.to_string_lossy()
                    ),
                ));
            }
        }
        if home_arg.is_some() {
            return Err((2, "stranger-snapshot: unexpected extra argument".to_owned()));
        }
        home_arg = Some(PathBuf::from(arg));
        i += 1;
    }

    let home = home_arg.ok_or_else(|| (2, HELP_TEXT.trim_end().to_owned()))?;
    if home.as_os_str().is_empty() {
        return Err((2, "stranger-snapshot: empty home path".to_owned()));
    }
    let abs = abspath(&home).map_err(|e| {
        (
            2,
            format!("stranger-snapshot: cannot resolve {}: {e}", home.display()),
        )
    })?;
    if path_bytes(abs.as_os_str()).contains(&b'\n') {
        return Err((
            1,
            "stranger-snapshot: refusing a path that contains a newline".to_owned(),
        ));
    }
    match fs::metadata(&abs) {
        Ok(meta) if meta.is_dir() => {}
        Ok(_) => {
            return Err((
                2,
                format!("stranger-snapshot: not a directory: {}", abs.display()),
            ));
        }
        Err(e) => {
            return Err((
                2,
                format!("stranger-snapshot: cannot access {}: {e}", abs.display()),
            ));
        }
    }

    let mut lines = Vec::new();
    walk_home(&abs, 0, &excl, &mut lines).map_err(|msg| (1, msg))?;
    lines.sort();
    let mut out = Vec::new();
    for line in lines {
        out.clear();
        out.extend_from_slice(&line);
        out.push(b'\n');
        if !write_stdout_bytes(&out)
            .map_err(|e| (1, format!("stranger-snapshot: write stdout: {e}")))?
        {
            return Ok(ExitCode::SUCCESS);
        }
    }
    Ok(ExitCode::SUCCESS)
}

pub fn run(args: &[OsString]) -> ExitCode {
    let result = if args.first().is_some_and(|a| a == "--help" || a == "-h") {
        write_stdout_bytes(HELP_TEXT.as_bytes())
            .map(|_| ExitCode::SUCCESS)
            .map_err(|e| (1, format!("stranger-snapshot: write stdout: {e}")))
    } else if args.first().is_some_and(|a| a == "--diff") {
        run_diff(&args[1..])
    } else {
        run_snapshot(args)
    };
    match result {
        Ok(code) => code,
        Err((code, msg)) => {
            write_stderr(&msg);
            ExitCode::from(code)
        }
    }
}
