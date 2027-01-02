// SPDX-License-Identifier: Apache-2.0
//! Zero-dependency, fail-closed TOML parser and validator for `xtask`.
//!
//! Preserves all headers and entries parsed before any syntax or schema error
//! so callers can report both earlier findings and malformed-input failures.

use std::collections::HashSet;

pub(crate) const MAX_NESTING_DEPTH: usize = 64;

#[derive(Debug, Clone, PartialEq, Eq)]
pub(crate) enum TomlValue {
    Str(String),
    Bool(bool),
    Scalar,
    Array,
    InlineTable(Vec<(Vec<String>, TomlValue, usize)>),
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub(crate) struct TomlHeader {
    pub(crate) path: Vec<String>,
    pub(crate) is_array: bool,
    pub(crate) line: usize,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub(crate) struct TomlEntry {
    pub(crate) path: Vec<String>,
    pub(crate) value: TomlValue,
    pub(crate) line: usize,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub(crate) struct ParsedToml {
    pub(crate) headers: Vec<TomlHeader>,
    pub(crate) entries: Vec<TomlEntry>,
    pub(crate) error: Option<(usize, String)>,
}

#[derive(Default)]
struct Schema {
    explicit_tables: HashSet<Vec<String>>,
    implicit_tables: HashSet<Vec<String>>,
    dotted_tables: HashSet<Vec<String>>,
    array_tables: HashSet<Vec<String>>,
    leaf_keys: HashSet<Vec<String>>,
}

impl Schema {
    fn open_table(&mut self, path: &[String], is_array: bool) -> Result<(), String> {
        if path.len() > MAX_NESTING_DEPTH {
            return Err("TOML nesting too deep".into());
        }
        let taken = self.leaf_keys.contains(path)
            || self.dotted_tables.contains(path)
            || if is_array {
                self.explicit_tables.contains(path) || self.implicit_tables.contains(path)
            } else {
                self.array_tables.contains(path)
            };
        if taken {
            return Err(format!("conflicting table '{}'", path.join(".")));
        }
        if !is_array && !self.explicit_tables.insert(path.to_vec()) {
            return Err(format!("duplicate table '{}'", path.join(".")));
        }
        self.check_ancestors(0, path)?;
        if is_array && !self.array_tables.insert(path.to_vec()) {
            for set in [
                &mut self.explicit_tables,
                &mut self.implicit_tables,
                &mut self.dotted_tables,
                &mut self.array_tables,
                &mut self.leaf_keys,
            ] {
                set.retain(|k| !k.starts_with(path));
            }
            self.array_tables.insert(path.to_vec());
        }
        Ok(())
    }

    fn check_ancestors(&mut self, table_len: usize, path: &[String]) -> Result<(), String> {
        for i in 1..path.len() {
            let prefix = &path[..i];
            if self.leaf_keys.contains(prefix) {
                return Err(format!("conflicting key '{}'", prefix.join(".")));
            }
            if table_len > 0 && i > table_len {
                if self.explicit_tables.contains(prefix) || self.array_tables.contains(prefix) {
                    return Err(format!("conflicting key '{}'", prefix.join(".")));
                }
                self.dotted_tables.insert(prefix.to_vec());
            } else if table_len == 0
                && !self.explicit_tables.contains(prefix)
                && !self.array_tables.contains(prefix)
                && !self.dotted_tables.contains(prefix)
            {
                self.implicit_tables.insert(prefix.to_vec());
            }
        }
        Ok(())
    }

    fn record_key(&mut self, table_len: usize, path: &[String]) -> Result<(), String> {
        if path.len() > MAX_NESTING_DEPTH {
            return Err("TOML nesting too deep".into());
        }
        let exists = self.leaf_keys.contains(path)
            || self.explicit_tables.contains(path)
            || self.implicit_tables.contains(path)
            || self.dotted_tables.contains(path)
            || self.array_tables.contains(path);
        if exists {
            return Err(format!("duplicate key '{}'", path.join(".")));
        }
        for i in 1..path.len() {
            let prefix = &path[..i];
            if self.leaf_keys.contains(prefix) {
                return Err(format!("conflicting key '{}'", prefix.join(".")));
            }
            if i > table_len {
                if self.explicit_tables.contains(prefix) || self.array_tables.contains(prefix) {
                    return Err(format!("conflicting key '{}'", prefix.join(".")));
                }
                self.dotted_tables.insert(prefix.to_vec());
            }
        }
        self.leaf_keys.insert(path.to_vec());
        Ok(())
    }
}

struct Parser<'a> {
    src: &'a str,
    bytes: &'a [u8],
    pos: usize,
    line: usize,
}

impl<'a> Parser<'a> {
    fn new(src: &'a str) -> Self {
        let pos = usize::from(src.starts_with('\u{feff}')) * '\u{feff}'.len_utf8();
        Self {
            src,
            bytes: src.as_bytes(),
            pos,
            line: 1,
        }
    }

    fn peek(&self) -> Option<u8> {
        self.bytes.get(self.pos).copied()
    }

    fn skip_hws(&mut self) {
        while matches!(self.peek(), Some(b' ' | b'\t')) {
            self.pos += 1;
        }
    }

    fn take_newline(&mut self) -> bool {
        if self.peek() == Some(b'\n') {
            self.pos += 1;
            self.line += 1;
            true
        } else if self.bytes[self.pos..].starts_with(b"\r\n") {
            self.pos += 2;
            self.line += 1;
            true
        } else {
            false
        }
    }

    fn skip_comment(&mut self) {
        while let Some(b) = self.peek() {
            if b == b'\n' || b == b'\r' {
                break;
            }
            self.pos += 1;
        }
    }

    fn skip_ws_and_comments(&mut self) {
        loop {
            self.skip_hws();
            if self.take_newline() {
                continue;
            }
            if self.peek() == Some(b'#') {
                self.skip_comment();
                continue;
            }
            break;
        }
    }

    fn expect_eol(&mut self) -> Result<(), String> {
        self.skip_hws();
        if self.peek() == Some(b'#') {
            self.skip_comment();
        }
        match self.peek() {
            None => Ok(()),
            Some(_) if self.take_newline() => Ok(()),
            Some(b'\r') => Err("bare carriage return".into()),
            Some(b) => Err(format!("unexpected character {:?}", b as char)),
        }
    }

    fn parse_escape(&mut self) -> Result<char, String> {
        let Some(esc) = self.peek() else {
            return Err("unterminated escape sequence".into());
        };
        self.pos += 1;
        match esc {
            b'b' => Ok('\u{0008}'),
            b't' => Ok('\t'),
            b'n' => Ok('\n'),
            b'f' => Ok('\u{000c}'),
            b'r' => Ok('\r'),
            b'"' => Ok('"'),
            b'\\' => Ok('\\'),
            b'u' => self.parse_unicode_escape(4),
            b'U' => self.parse_unicode_escape(8),
            other => Err(format!("invalid escape sequence \\{}", other as char)),
        }
    }

    fn parse_unicode_escape(&mut self, digits: usize) -> Result<char, String> {
        let end = self.pos + digits;
        let slice = self
            .src
            .get(self.pos..end)
            .ok_or_else(|| "truncated unicode escape".to_string())?;
        if !slice.bytes().all(|b| b.is_ascii_hexdigit()) {
            return Err(format!("invalid unicode escape \\u{slice}"));
        }
        self.pos = end;
        let code = u32::from_str_radix(slice, 16)
            .map_err(|_| format!("invalid unicode escape \\u{slice}"))?;
        char::from_u32(code).ok_or_else(|| format!("invalid unicode scalar 0x{code:x}"))
    }

    fn parse_single_string(&mut self, quote: u8, escapes: bool) -> Result<String, String> {
        self.pos += 1;
        let mut out = String::new();
        while let Some(b) = self.peek() {
            if b == quote {
                self.pos += 1;
                return Ok(out);
            }
            if escapes && b == b'\\' {
                self.pos += 1;
                out.push(self.parse_escape()?);
            } else if matches!(b, b'\n' | b'\r') {
                return Err("unterminated string".into());
            } else {
                out.push(self.next_char()?);
            }
        }
        Err("unterminated string".into())
    }

    fn parse_multiline_string(&mut self, quote: u8, escapes: bool) -> Result<String, String> {
        self.pos += 3;
        self.take_newline();
        let mut out = String::new();
        while let Some(b) = self.peek() {
            if b == quote {
                let count = self.bytes[self.pos..]
                    .iter()
                    .take_while(|&&c| c == quote)
                    .count();
                if count >= 6 {
                    return Err("too many closing quotes in multiline string".into());
                }
                self.pos += count;
                if count >= 3 {
                    out.extend(std::iter::repeat_n(quote as char, count - 3));
                    return Ok(out);
                }
                out.extend(std::iter::repeat_n(quote as char, count));
            } else if escapes && b == b'\\' {
                self.pos += 1;
                if !self.skip_line_ending_backslash() {
                    out.push(self.parse_escape()?);
                }
            } else if self.take_newline() {
                out.push('\n');
            } else if b == b'\r' {
                return Err("bare carriage return in multiline string".into());
            } else {
                out.push(self.next_char()?);
            }
        }
        Err("unterminated multiline string".into())
    }

    fn skip_line_ending_backslash(&mut self) -> bool {
        let (saved_pos, saved_line) = (self.pos, self.line);
        self.skip_hws();
        if !self.take_newline() {
            self.pos = saved_pos;
            self.line = saved_line;
            return false;
        }
        loop {
            self.skip_hws();
            if !self.take_newline() {
                break;
            }
        }
        true
    }

    fn next_char(&mut self) -> Result<char, String> {
        let ch = self.src[self.pos..]
            .chars()
            .next()
            .ok_or_else(|| "unexpected end of input".to_string())?;
        if ch.is_ascii_control() && ch != '\t' {
            return Err(format!("unescaped control character U+{:04X}", ch as u32));
        }
        self.pos += ch.len_utf8();
        Ok(ch)
    }

    fn parse_key_part(&mut self) -> Result<String, String> {
        match self.peek() {
            Some(q @ (b'"' | b'\'')) => {
                if self.bytes[self.pos..].starts_with(&[q, q, q]) {
                    return Err("multiline string cannot be used as a key".into());
                }
                self.parse_single_string(q, q == b'"')
            }
            Some(b) if is_bare_key_byte(b) => {
                let start = self.pos;
                while self.peek().is_some_and(is_bare_key_byte) {
                    self.pos += 1;
                }
                Ok(self.src[start..self.pos].to_string())
            }
            Some(b) => Err(format!("invalid key starting with {:?}", b as char)),
            None => Err("expected key".into()),
        }
    }

    fn parse_key_path(&mut self) -> Result<Vec<String>, String> {
        let mut parts = vec![self.parse_key_part()?];
        loop {
            self.skip_hws();
            if self.peek() != Some(b'.') {
                return Ok(parts);
            }
            if parts.len() >= MAX_NESTING_DEPTH {
                return Err("TOML nesting too deep".into());
            }
            self.pos += 1;
            self.skip_hws();
            parts.push(self.parse_key_part()?);
        }
    }

    fn parse_value(&mut self, depth: usize) -> Result<TomlValue, String> {
        if depth > MAX_NESTING_DEPTH {
            return Err("TOML nesting too deep".into());
        }
        self.skip_hws();
        match self.peek() {
            Some(q @ (b'"' | b'\'')) => {
                let escapes = q == b'"';
                let s = if self.bytes[self.pos..].starts_with(&[q, q, q]) {
                    self.parse_multiline_string(q, escapes)?
                } else {
                    self.parse_single_string(q, escapes)?
                };
                Ok(TomlValue::Str(s))
            }
            Some(b'{') if depth >= MAX_NESTING_DEPTH => Err("TOML nesting too deep".into()),
            Some(b'{') => self.parse_inline_table(depth + 1),
            Some(b'[') if depth >= MAX_NESTING_DEPTH => Err("TOML nesting too deep".into()),
            Some(b'[') => self.parse_array(depth + 1),
            Some(b) if is_bare_value_byte(b) => {
                let start = self.pos;
                while self.peek().is_some_and(is_bare_value_byte) {
                    self.pos += 1;
                }
                if is_valid_date(&self.src[start..self.pos])
                    && self.peek() == Some(b' ')
                    && self.bytes.get(self.pos + 1).is_some_and(u8::is_ascii_digit)
                {
                    self.pos += 1;
                    while self.peek().is_some_and(is_bare_value_byte) {
                        self.pos += 1;
                    }
                }
                validate_bare_scalar(&self.src[start..self.pos])
            }
            Some(b) => Err(format!("unexpected value starting with {:?}", b as char)),
            None => Err("expected value".into()),
        }
    }

    fn parse_assignment(&mut self, depth: usize) -> Result<(Vec<String>, TomlValue), String> {
        let key = self.parse_key_path()?;
        self.skip_hws();
        if self.peek() != Some(b'=') {
            return Err("expected '=' after key".into());
        }
        self.pos += 1;
        Ok((key, self.parse_value(depth)?))
    }

    fn finish_item(&mut self, close: u8, kind: &str) -> Result<bool, String> {
        self.skip_ws_and_comments();
        match self.peek() {
            Some(b',') => {
                self.pos += 1;
                self.skip_ws_and_comments();
                Ok(false)
            }
            Some(b) if b == close => Ok(true),
            _ => Err(format!("unterminated {kind}")),
        }
    }

    fn parse_inline_table(&mut self, depth: usize) -> Result<TomlValue, String> {
        self.pos += 1;
        let mut entries = Vec::new();
        let mut local = Schema::default();
        self.skip_ws_and_comments();
        while self.peek() != Some(b'}') {
            let entry_line = self.line;
            let (key, val) = self.parse_assignment(depth)?;
            local.record_key(0, &key)?;
            entries.push((key, val, entry_line));
            if self.finish_item(b'}', "inline table")? {
                break;
            }
        }
        self.pos += 1;
        Ok(TomlValue::InlineTable(entries))
    }

    fn parse_array(&mut self, depth: usize) -> Result<TomlValue, String> {
        self.pos += 1;
        self.skip_ws_and_comments();
        while self.peek() != Some(b']') {
            let _ = self.parse_value(depth)?;
            if self.finish_item(b']', "array")? {
                break;
            }
        }
        self.pos += 1;
        Ok(TomlValue::Array)
    }

    fn parse_table_header(&mut self) -> Result<(Vec<String>, bool), String> {
        self.pos += 1;
        let is_array = self.peek() == Some(b'[');
        self.pos += usize::from(is_array);
        self.skip_hws();
        let path = self.parse_key_path()?;
        self.skip_hws();
        let close = if is_array { b"]]".as_slice() } else { b"]" };
        if !self.bytes[self.pos..].starts_with(close) {
            return Err("unterminated table header".into());
        }
        self.pos += close.len();
        self.expect_eol()?;
        Ok((path, is_array))
    }
}

fn is_bare_key_byte(b: u8) -> bool {
    b.is_ascii_alphanumeric() || matches!(b, b'_' | b'-')
}

fn is_bare_value_byte(b: u8) -> bool {
    b.is_ascii_alphanumeric() || matches!(b, b'_' | b'-' | b'+' | b'.' | b':')
}

fn matches_pattern(s: &str, pat: &str) -> bool {
    s.len() == pat.len()
        && s.bytes()
            .zip(pat.bytes())
            .all(|(b, p)| (p == b'd' && b.is_ascii_digit()) || (p != b'd' && b == p))
}

fn has_valid_digits(s: &str, radix: u32) -> bool {
    !s.is_empty()
        && !s.starts_with('_')
        && !s.ends_with('_')
        && !s.contains("__")
        && s.bytes().all(|b| b == b'_' || (b as char).is_digit(radix))
}

fn has_valid_decimal_int(s: &str) -> bool {
    has_valid_digits(s, 10) && !(s.len() > 1 && s.starts_with('0'))
}

fn is_valid_date(s: &str) -> bool {
    if !matches_pattern(s, "dddd-dd-dd") {
        return false;
    }
    let year: u32 = s[0..4].parse().unwrap_or(0);
    let month: u32 = s[5..7].parse().unwrap_or(0);
    let day: u32 = s[8..10].parse().unwrap_or(0);
    if !(1..=12).contains(&month) {
        return false;
    }
    let leap = (year % 4 == 0 && year % 100 != 0) || year % 400 == 0;
    let max_day = match month {
        2 if leap => 29,
        2 => 28,
        4 | 6 | 9 | 11 => 30,
        _ => 31,
    };
    (1..=max_day).contains(&day)
}

fn is_valid_time(s: &str, allow_offset: bool) -> bool {
    let clock = if let Some(stripped) = s.strip_suffix(['Z', 'z']) {
        if !allow_offset {
            return false;
        }
        stripped
    } else if let Some(pos) = s.rfind(['+', '-']) {
        if !allow_offset {
            return false;
        }
        let off = &s[pos + 1..];
        if !matches_pattern(off, "dd:dd") {
            return false;
        }
        let off_h: u32 = off[0..2].parse().unwrap_or(99);
        let off_m: u32 = off[3..5].parse().unwrap_or(99);
        if off_h > 23 || off_m > 59 {
            return false;
        }
        &s[..pos]
    } else {
        s
    };
    let (hms, frac) = clock
        .split_once('.')
        .map_or((clock, None), |(l, r)| (l, Some(r)));
    let hms_ok =
        matches_pattern(hms, "dd:dd:dd") || (frac.is_none() && matches_pattern(hms, "dd:dd"));
    if !hms_ok || frac.is_some_and(|f| f.is_empty() || !f.bytes().all(|b| b.is_ascii_digit())) {
        return false;
    }
    let hour: u32 = hms[0..2].parse().unwrap_or(99);
    let minute: u32 = hms[3..5].parse().unwrap_or(99);
    let second: u32 = if hms.len() == 8 {
        hms[6..8].parse().unwrap_or(99)
    } else {
        0
    };
    hour <= 23 && minute <= 59 && second <= 60
}

fn is_toml_number(raw: &str) -> bool {
    for (prefix, radix) in [("0x", 16), ("0o", 8), ("0b", 2)] {
        if let Some(rest) = raw.strip_prefix(prefix) {
            return has_valid_digits(rest, radix);
        }
    }
    let unsigned = raw.strip_prefix(['+', '-']).unwrap_or(raw);
    if matches!(unsigned, "inf" | "nan") {
        return true;
    }
    let (mant, exp) = unsigned
        .split_once(['e', 'E'])
        .map_or((unsigned, None), |(m, e)| {
            (m, Some(e.strip_prefix(['+', '-']).unwrap_or(e)))
        });
    let mant_ok = mant.split_once('.').map_or_else(
        || has_valid_decimal_int(mant),
        |(i, f)| has_valid_decimal_int(i) && has_valid_digits(f, 10),
    );
    mant_ok && exp.is_none_or(|e| has_valid_digits(e, 10))
}

fn validate_bare_scalar(raw: &str) -> Result<TomlValue, String> {
    match raw {
        "true" => return Ok(TomlValue::Bool(true)),
        "false" => return Ok(TomlValue::Bool(false)),
        _ => {}
    }
    let is_dt = is_valid_date(raw)
        || is_valid_time(raw, false)
        || raw
            .split_once(['T', 't', ' '])
            .is_some_and(|(d, t)| is_valid_date(d) && is_valid_time(t, true));
    if is_dt || is_toml_number(raw) {
        Ok(TomlValue::Scalar)
    } else {
        Err(format!("invalid bare value '{raw}'"))
    }
}

/// Parses raw TOML bytes, returning parsed items prior to any error along with the first error.
pub(crate) fn parse_toml(bytes: &[u8]) -> ParsedToml {
    let mut out = ParsedToml {
        headers: Vec::new(),
        entries: Vec::new(),
        error: None,
    };
    let utf8_bad = std::str::from_utf8(bytes)
        .err()
        .map(|err| (err.valid_up_to(), "invalid UTF-8"));
    let nul_bad = bytes
        .iter()
        .position(|&b| b == 0)
        .map(|pos| (pos, "NUL byte"));
    let bad = match (utf8_bad, nul_bad) {
        (Some(a), Some(b)) => Some(if a.0 <= b.0 { a } else { b }),
        (a, b) => a.or(b),
    };
    let (src, bad_info) = match bad {
        Some((bad_pos, msg)) => {
            let line_start = bytes[..bad_pos]
                .iter()
                .rposition(|&b| b == b'\n')
                .map_or(0, |idx| idx + 1);
            let line_num = bytes[..bad_pos].iter().filter(|&&b| b == b'\n').count() + 1;
            let prefix = std::str::from_utf8(&bytes[..line_start]).unwrap_or("");
            (prefix, Some((line_num, msg.to_string())))
        }
        None => (std::str::from_utf8(bytes).unwrap_or(""), None),
    };

    let mut parser = Parser::new(src);
    let mut schema = Schema::default();
    let mut current_table: Vec<String> = Vec::new();

    loop {
        parser.skip_ws_and_comments();
        let line = parser.line;
        if parser.peek().is_none() {
            break;
        }
        let step = if parser.peek() == Some(b'[') {
            parser.parse_table_header().and_then(|(header, is_array)| {
                schema.open_table(&header, is_array)?;
                current_table = header.clone();
                out.headers.push(TomlHeader {
                    path: header,
                    is_array,
                    line,
                });
                Ok(())
            })
        } else {
            parser.parse_assignment(0).and_then(|(key, value)| {
                parser.expect_eol()?;
                let mut full = current_table.clone();
                full.extend(key);
                schema.record_key(current_table.len(), &full)?;
                out.entries.push(TomlEntry {
                    path: full,
                    value,
                    line,
                });
                Ok(())
            })
        };
        if let Err(msg) = step {
            out.error = Some((line, msg));
            break;
        }
    }

    if out.error.is_none() {
        out.error = bad_info;
    }
    out
}

#[cfg(test)]
mod tests {
    use super::*;

    fn assert_err(bytes: &[u8], expected: &str) {
        let parsed = parse_toml(bytes);
        let Some((_, msg)) = parsed.error else {
            panic!(
                "expected error '{expected}' for {:?}",
                String::from_utf8_lossy(bytes)
            );
        };
        assert!(msg.contains(expected), "expected '{expected}', got '{msg}'");
    }

    #[test]
    fn parses_valid_toml_constructs_and_preserves_prior_items_on_error() {
        let ok = "\
\u{feff}[package]
name = \"demo\"
desc = \"\"\"
[fake]
x = 1
\"\"\"
notes = '''line1
line2'''
ok = true
num = 0x01
oct = 0o07
bin = 0b01
zero = 0
neg_zero = -0
frac = 0.5
exp = 0e1
leap = 2024-02-29
space_dt = 2027-01-02 10:00:00
tz_dt = 2027-01-02T10:00:00-05:00
leap_sec = 2027-01-02T23:59:60Z
[a.b]
x = 1
[a]
y = 2
[[items]]
[[items.children]]
[[items]]
children = []
";
        let parsed = parse_toml(ok.as_bytes());
        assert_eq!(parsed.error, None);
        assert_eq!(parsed.headers.len(), 6);
        assert!(parsed
            .entries
            .iter()
            .any(|e| e.path == ["package", "ok"] && e.value == TomlValue::Bool(true)));
        assert!(parsed
            .entries
            .iter()
            .any(|e| e.path == ["items", "children"] && e.value == TomlValue::Array));

        let partial = b"[dependencies]\nserde = \"1\"\n[broken\n";
        let parsed = parse_toml(partial);
        assert!(parsed.error.is_some());
        assert_eq!(parsed.entries.len(), 1);
        assert_eq!(parsed.entries[0].path, ["dependencies", "serde"]);

        let partial_utf8 = b"[dependencies]\nserde = \"1\"\n\xff\xfe\n";
        let parsed = parse_toml(partial_utf8);
        assert_eq!(parsed.entries.len(), 1);
        assert_eq!(parsed.error, Some((3, "invalid UTF-8".into())));
    }

    #[test]
    fn enforces_path_depth_array_conflicts_dotted_conflicts_and_inline_schemas() {
        let dotted_101 = format!("{}a = 1\n", "a.".repeat(100));
        let deep_array = format!("items = {}1{}\n", "[".repeat(66), "]".repeat(66));
        let empty_nested = format!("items = {}{}\n", "[".repeat(65), "]".repeat(65));
        assert_err(dotted_101.as_bytes(), "nesting too deep");
        assert_err(deep_array.as_bytes(), "nesting too deep");
        assert_err(empty_nested.as_bytes(), "nesting too deep");
        assert_eq!(MAX_NESTING_DEPTH, 64);

        assert_err(
            b"package.name = \"p\"\n[package]\nversion = \"1.0.0\"\n",
            "conflicting table",
        );
        assert_err(b"[a.b]\nx = 1\n[a]\nb.y = 2\n", "conflicting key");
        assert_err(
            b"items = [{ name = \"a\", name = \"b\" }]\n",
            "duplicate key",
        );
        assert_err(b"items = [{ a.b = 1, a = 2 }]\n", "duplicate key");
        assert_err(
            b"[[items]]\nchildren = []\n[[items.children]]\n",
            "conflicting table",
        );
        assert_err(b"[package]\nname = \"a\"\nname = \"b\"\n", "duplicate key");
        assert_err(
            b"[package]\nname = \"a\"\n[package]\nv = \"1\"\n",
            "duplicate table",
        );
    }

    #[test]
    fn rejects_leading_zeros_invalid_dates_times_and_malformed_bytes() {
        let cases: &[(&[u8], &str)] = &[
            (&[0xff, 0xfe], "invalid UTF-8"),
            (b"a = \"x\0y\"\n", "NUL byte"),
            (b"a = \"unterminated\n", "unterminated string"),
            (b"a = \"\"\"unterminated\n", "unterminated multiline"),
            (b"a = \"\\q\"\n", "invalid escape"),
            (b"a = foo\n", "invalid bare value"),
            (b"a = 01\n", "invalid bare value"),
            (b"a = -00\n", "invalid bare value"),
            (b"a = +01\n", "invalid bare value"),
            (b"a = 01.5\n", "invalid bare value"),
            (b"a = 2027-13-40\n", "invalid bare value"),
            (b"a = 2027-02-29\n", "invalid bare value"),
            (b"a = 1900-02-29\n", "invalid bare value"),
            (b"a = 25:99:99\n", "invalid bare value"),
            (b"a = 2027-01-02T10:00:00+25:00\n", "invalid bare value"),
            (b"a = 2027-01-02T10:00:00+05:60\n", "invalid bare value"),
            (b"a = 2027-01-02T10:00:61\n", "invalid bare value"),
            (b"a = \"\x1b\"\n", "unescaped control"),
            (b"a = \"\x7f\"\n", "unescaped control"),
            (b"t = 12:34:56Z\n", "invalid bare value"),
            (b"t = 12:34:56+05:00\n", "invalid bare value"),
            (b"t = 12:34.5\n", "invalid bare value"),
        ];
        for (bytes, expected) in cases {
            assert_err(bytes, expected);
        }
    }
}
