// SPDX-License-Identifier: Apache-2.0
//! Raw-byte text lexer for the filesystem-guard check (not a full Rust AST).
//!
//! Skips comments, string literals (normal, raw, byte-raw, c-raw), char
//! literals, and Rust `Pattern_White_Space` while preserving line numbers and
//! keeping Rust lifetimes intact. Invalid UTF-8 bytes emit `Tok::Other` so a
//! bad byte never silences scanning.
//!
//! Known limit: identifiers are matched with `char::is_alphabetic` /
//! `char::is_alphanumeric` plus a short list of combining marks rather than
//! full Unicode XID (for example, a name containing `U+2118` or an Indic
//! virama is split), so do not treat this as a full Rust lexer.

const PATH_KEYWORDS: &str = "return break continue yield in if else match loop while for let mut ref const static fn pub type where as move async unsafe extern impl trait struct enum mod use box dyn";

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub(crate) enum Tok<'a> {
    Ident(&'a [u8]),
    RawIdent(&'a [u8]),
    Colons,
    Semi,
    Comma,
    LBrace,
    RBrace,
    LAngle,
    RAngle,
    LParen,
    RParen,
    LBracket,
    RBracket,
    Hash,
    Arrow,
    Eq,
    Star,
    Other,
}

impl<'a> Tok<'a> {
    pub(crate) fn ident_bytes(self) -> Option<&'a [u8]> {
        match self {
            Tok::Ident(bytes) | Tok::RawIdent(bytes) => Some(bytes),
            _ => None,
        }
    }

    pub(crate) fn path_start_bytes(self) -> Option<&'a [u8]> {
        match self {
            Tok::RawIdent(bytes) => Some(bytes),
            Tok::Ident(bytes) if !PATH_KEYWORDS.split(' ').any(|kw| kw.as_bytes() == bytes) => {
                Some(bytes)
            }
            _ => None,
        }
    }
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub(crate) struct Token<'a>(pub(crate) Tok<'a>, pub(crate) usize);

pub(crate) fn tok_at<'a>(tokens: &[Token<'a>], idx: usize) -> Option<Tok<'a>> {
    tokens.get(idx).map(|t| t.0)
}

fn decode_utf8_char(bytes: &[u8]) -> Option<(char, usize)> {
    let s = match std::str::from_utf8(&bytes[..bytes.len().min(4)]) {
        Ok(s) => s,
        Err(e) if e.valid_up_to() > 0 => std::str::from_utf8(&bytes[..e.valid_up_to()]).ok()?,
        Err(_) => return None,
    };
    s.chars().next().map(|ch| (ch, ch.len_utf8()))
}

fn is_ident_extra(c: char) -> bool {
    let u = c as u32;
    matches!(u, 0x0300..=0x036f | 0x1ab0..=0x1aff | 0x1dc0..=0x1dff | 0x20d0..=0x20ff)
        || matches!(u, 0xfe20..=0xfe2f | 0x200c | 0x200d)
}

fn ident_char_len(src: &[u8], i: usize, start: bool) -> Option<usize> {
    let b = *src.get(i)?;
    if b.is_ascii_alphabetic() || b == b'_' || (!start && b.is_ascii_digit()) {
        return Some(1);
    }
    (b >= 0x80)
        .then(|| decode_utf8_char(&src[i..]))
        .flatten()
        .and_then(|(c, len)| {
            let ok = if start {
                c.is_alphabetic()
            } else {
                c.is_alphanumeric() || is_ident_extra(c)
            };
            ok.then_some(len)
        })
}

fn read_ident_end(src: &[u8], mut end: usize) -> usize {
    while let Some(len) = ident_char_len(src, end, false) {
        end += len;
    }
    end
}

fn raw_string_hashes(src: &[u8], start: usize) -> Option<usize> {
    let prev = start.checked_sub(1).map_or(b' ', |i| src[i]);
    let prev_ident = prev.is_ascii_alphanumeric() || prev == b'_';
    let mut pos = match (src[start], src.get(start + 1)) {
        (b'r', _) if !prev_ident => start + 1,
        (b'b' | b'c', Some(&b'r')) if !prev_ident => start + 2,
        _ => return None,
    };
    let mut hashes = 0;
    while src.get(pos) == Some(&b'#') {
        hashes += 1;
        pos += 1;
    }
    (src.get(pos) == Some(&b'"')).then_some(hashes)
}

fn char_literal_len(src: &[u8], start: usize) -> Option<usize> {
    let next = *src.get(start + 1)?;
    if matches!(next, b'\n' | b'\'') {
        return None;
    }
    if next == b'\\' {
        let limit = (start + 14).min(src.len());
        let mut i = start + 2;
        while i < limit && src[i] != b'\n' {
            if src[i] == b'\'' && i > start + 2 {
                return Some(i + 1 - start);
            }
            i += 1;
        }
        return None;
    }
    if next < 0x80 {
        return (src.get(start + 2) == Some(&b'\'')).then_some(3);
    }
    let (_, w) = decode_utf8_char(&src[start + 1..])?;
    (src.get(start + 1 + w) == Some(&b'\'')).then_some(w + 2)
}

fn step_byte(src: &[u8], i: &mut usize, line: &mut usize) {
    *line += usize::from(src[*i] == b'\n');
    *i += 1;
}

fn skip_trivia(src: &[u8], i: &mut usize, line: &mut usize) -> bool {
    let b = src[*i];
    if let Some(h) = raw_string_hashes(src, *i) {
        *i += usize::from(b != b'r') + 2 + h;
        while *i < src.len() {
            let tail = &src[*i + 1..];
            if src[*i] == b'"' && tail.len() >= h && tail[..h].iter().all(|c| *c == b'#') {
                *i += 1 + h;
                break;
            }
            step_byte(src, i, line);
        }
        return true;
    }
    if b == b'/' && src.get(*i + 1) == Some(&b'/') {
        *i += 2;
        while *i < src.len() && src[*i] != b'\n' {
            *i += 1;
        }
    } else if b == b'/' && src.get(*i + 1) == Some(&b'*') {
        let mut depth = 1usize;
        *i += 2;
        while *i < src.len() && depth > 0 {
            match (src[*i], src.get(*i + 1)) {
                (b'/', Some(&b'*')) => (depth, *i) = (depth + 1, *i + 2),
                (b'*', Some(&b'/')) => (depth, *i) = (depth - 1, *i + 2),
                _ => step_byte(src, i, line),
            }
        }
    } else if b == b'"' {
        *i += 1;
        while *i < src.len() {
            if src[*i] == b'\\' {
                *line += usize::from(src.get(*i + 1) == Some(&b'\n'));
                *i = (*i + 2).min(src.len());
            } else {
                let done = src[*i] == b'"';
                step_byte(src, i, line);
                if done {
                    break;
                }
            }
        }
    } else if b == b'\'' {
        let Some(len) = char_literal_len(src, *i) else {
            return false;
        };
        *i += len;
    } else if matches!(b, b'\n' | b' ' | b'\t' | b'\r' | 0x0b | 0x0c) {
        step_byte(src, i, line);
    } else if b >= 0x80 {
        let Some((c, len)) = decode_utf8_char(&src[*i..]) else {
            return false;
        };
        if matches!(
            c,
            '\u{0085}' | '\u{200e}' | '\u{200f}' | '\u{2028}' | '\u{2029}'
        ) {
            *i += len;
        } else {
            return false;
        }
    } else {
        return false;
    }
    true
}

pub(crate) fn tokenize(src: &[u8]) -> Vec<Token<'_>> {
    let (mut tokens, mut i, mut line) = (Vec::new(), 0usize, 1usize);
    while i < src.len() {
        if skip_trivia(src, &mut i, &mut line) {
            continue;
        }
        let b = src[i];
        if b == b':' && src.get(i + 1) == Some(&b':') {
            tokens.push(Token(Tok::Colons, line));
            i += 2;
            continue;
        }
        if matches!(b, b'-' | b'=') && src.get(i + 1) == Some(&b'>') {
            tokens.push(Token(Tok::Arrow, line));
            i += 2;
            continue;
        }
        if b == b'r' && src.get(i + 1) == Some(&b'#') {
            if let Some(len) = ident_char_len(src, i + 2, true) {
                let end = read_ident_end(src, i + 2 + len);
                tokens.push(Token(Tok::RawIdent(&src[i + 2..end]), line));
                i = end;
                continue;
            }
        }
        if let Some(len) = ident_char_len(src, i, true) {
            let end = read_ident_end(src, i + len);
            tokens.push(Token(Tok::Ident(&src[i..end]), line));
            i = end;
            continue;
        }
        let kind = match b {
            b';' => Tok::Semi,
            b',' => Tok::Comma,
            b'{' => Tok::LBrace,
            b'}' => Tok::RBrace,
            b'<' => Tok::LAngle,
            b'>' => Tok::RAngle,
            b'(' => Tok::LParen,
            b')' => Tok::RParen,
            b'[' => Tok::LBracket,
            b']' => Tok::RBracket,
            b'#' => Tok::Hash,
            b'=' => Tok::Eq,
            b'*' => Tok::Star,
            _ => Tok::Other,
        };
        if kind != Tok::Other || tokens.last().map(|t: &Token<'_>| t.0) != Some(Tok::Other) {
            tokens.push(Token(kind, line));
        }
        i += 1;
    }
    tokens
}

#[cfg(test)]
mod tests {
    use super::*;

    fn kinds(src: &[u8]) -> Vec<Tok<'_>> {
        tokenize(src).into_iter().map(|t| t.0).collect()
    }

    #[test]
    fn emits_every_token_kind_and_respects_path_start_keywords() {
        let toks = tokenize(b"use r#use::fs; let a = <F>::create, { * }");
        assert_eq!(
            toks.iter().map(|t| t.0).collect::<Vec<_>>(),
            vec![
                Tok::Ident(b"use"),
                Tok::RawIdent(b"use"),
                Tok::Colons,
                Tok::Ident(b"fs"),
                Tok::Semi,
                Tok::Ident(b"let"),
                Tok::Ident(b"a"),
                Tok::Eq,
                Tok::LAngle,
                Tok::Ident(b"F"),
                Tok::RAngle,
                Tok::Colons,
                Tok::Ident(b"create"),
                Tok::Comma,
                Tok::LBrace,
                Tok::Star,
                Tok::RBrace,
            ]
        );
        assert_eq!(Tok::Ident(b"return").path_start_bytes(), None);
        assert_eq!(Tok::Ident(b"use").path_start_bytes(), None);
        assert_eq!(Tok::RawIdent(b"use").path_start_bytes(), Some(&b"use"[..]));
        assert_eq!(Tok::Ident(b"self").path_start_bytes(), Some(&b"self"[..]));
        assert_eq!(Tok::Ident(b"fs").ident_bytes(), Some(&b"fs"[..]));
        assert_eq!(Tok::Colons.ident_bytes(), None);
        assert_eq!(tok_at(&toks, 0), Some(Tok::Ident(b"use")));
        assert_eq!(tok_at(&toks, 999), None);
        assert_eq!(
            kinds(b"([u8; 1]) -> T"),
            vec![
                Tok::LParen,
                Tok::LBracket,
                Tok::Ident(b"u8"),
                Tok::Semi,
                Tok::Other,
                Tok::RBracket,
                Tok::RParen,
                Tok::Arrow,
                Tok::Ident(b"T"),
            ]
        );
    }

    #[test]
    fn skips_nested_comments_strings_and_char_literals_preserving_lifetimes_and_lines() {
        let src = r###"// ignored line
/* outer /* inner */ still ignored */
fn f<'a>(p: &'a str) {
    let _ = ("std::fs::write", r#"q " std::fs::copy"#, br#"b"#, cr##"c "# d"##);
    let _ = ('"', '/', '\'', '\\', 'δ');
    std::fs::write(p, b"");
}"###
            .as_bytes();
        let toks = tokenize(src);
        let write_tok = toks
            .iter()
            .find(|t| t.0 == Tok::Ident(b"write"))
            .expect("write");
        assert_eq!(write_tok.1, 6);
        assert!(!toks.iter().any(|t| t.0 == Tok::Ident(b"copy")));
        assert!(toks.iter().any(|t| t.0 == Tok::Ident(b"std")));
    }

    #[test]
    fn handles_pattern_whitespace_unicode_combining_marks_and_raw_idents() {
        let src = "std\x0c::fs\x0b::r#write;\u{2028}\u{0085}use std::fs as δ; cafe\u{0301}::ok";
        let ks = kinds(src.as_bytes());
        assert_eq!(
            ks,
            vec![
                Tok::Ident(b"std"),
                Tok::Colons,
                Tok::Ident(b"fs"),
                Tok::Colons,
                Tok::RawIdent(b"write"),
                Tok::Semi,
                Tok::Ident(b"use"),
                Tok::Ident(b"std"),
                Tok::Colons,
                Tok::Ident(b"fs"),
                Tok::Ident(b"as"),
                Tok::Ident("δ".as_bytes()),
                Tok::Semi,
                Tok::Ident("cafe\u{0301}".as_bytes()),
                Tok::Colons,
                Tok::Ident(b"ok"),
            ]
        );
    }

    #[test]
    fn bad_bytes_and_huge_input_never_silence_lexer() {
        let bad = b"\xff\xfe std::fs::write(\"x\", b\"y\");\n";
        let ks = kinds(bad);
        assert_eq!(ks[0], Tok::Other);
        assert!(ks.contains(&Tok::Ident(b"write")));
        assert_ne!(ks.len(), 1);

        let mut huge = b"// padding bytes to exceed two megabytes\n".repeat(54_000);
        huge.extend_from_slice(b"std::fs::File::create(\"x\");\n");
        let tail = tokenize(&huge);
        assert!(tail.iter().any(|t| t.0 == Tok::Ident(b"create")));
        assert_eq!(tail.last().map(|t| t.1), Some(54_001));
    }

    #[test]
    fn emits_parens_brackets_hash_and_both_arrows() {
        let ks = kinds(b"#[cfg(x)] fn f() -> [u8; 4] { match 0 { _ => 1 } }");
        assert_eq!(
            ks,
            vec![
                Tok::Hash,
                Tok::LBracket,
                Tok::Ident(b"cfg"),
                Tok::LParen,
                Tok::Ident(b"x"),
                Tok::RParen,
                Tok::RBracket,
                Tok::Ident(b"fn"),
                Tok::Ident(b"f"),
                Tok::LParen,
                Tok::RParen,
                Tok::Arrow,
                Tok::LBracket,
                Tok::Ident(b"u8"),
                Tok::Semi,
                Tok::Other,
                Tok::RBracket,
                Tok::LBrace,
                Tok::Ident(b"match"),
                Tok::Other,
                Tok::LBrace,
                Tok::Ident(b"_"),
                Tok::Arrow,
                Tok::Other,
                Tok::RBrace,
                Tok::RBrace,
            ]
        );
    }
}
