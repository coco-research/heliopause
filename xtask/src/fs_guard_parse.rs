// SPDX-License-Identifier: Apache-2.0
//! Token-to-item syntax helpers for the filesystem-guard text check.
//!
//! Parses balanced angle-bracket groups (including const-generic `{ ... }`
//! blocks), generic type parameter names, qualified paths, `use` trees, and
//! simple `type` aliases without depending on scope resolution.

use crate::fs_guard_lex::{tok_at, Tok, Token};

pub(crate) type Seg = Vec<u8>;

#[derive(Debug, PartialEq, Eq)]
pub(crate) struct ParsedUse {
    pub(crate) segs: Vec<Seg>,
    pub(crate) leading: bool,
    pub(crate) local: Option<Seg>,
    pub(crate) glob: bool,
    pub(crate) line: usize,
}

#[derive(Debug, PartialEq, Eq)]
pub(crate) struct TypeAlias {
    pub(crate) entry: ParsedUse,
    pub(crate) end: usize,
    pub(crate) angle_ranges: Vec<(usize, usize)>,
}

pub(crate) fn skip_angles(tokens: &[Token<'_>], idx: &mut usize) -> bool {
    if tok_at(tokens, *idx) != Some(Tok::LAngle) {
        return false;
    }
    let (mut depth, mut brace_depth, mut delim_depth) = (0usize, 0usize, 0usize);
    while let Some(tok) = tok_at(tokens, *idx) {
        match tok {
            Tok::LBrace => brace_depth += 1,
            Tok::RBrace if brace_depth > 0 => brace_depth -= 1,
            Tok::RBrace => return false,
            Tok::LParen | Tok::LBracket if brace_depth == 0 => delim_depth += 1,
            Tok::RParen | Tok::RBracket if brace_depth == 0 && delim_depth > 0 => delim_depth -= 1,
            Tok::RParen | Tok::RBracket if brace_depth == 0 => return false,
            Tok::Semi if brace_depth == 0 && delim_depth == 0 => return false,
            Tok::LAngle if brace_depth == 0 && delim_depth == 0 => depth += 1,
            Tok::RAngle if brace_depth == 0 && delim_depth == 0 && depth > 0 => depth -= 1,
            _ => {}
        }
        *idx += 1;
        if depth == 0 && brace_depth == 0 && delim_depth == 0 {
            return true;
        }
    }
    false
}

pub(crate) fn parse_generic_params(tokens: &[Token<'_>], start: usize) -> Vec<Seg> {
    let mut j = start;
    if !skip_angles(tokens, &mut j) {
        return Vec::new();
    }
    let (end, mut params, mut i) = (j - 1, Vec::new(), start + 1);
    let (mut depth, mut brace_depth, mut take) = (0usize, 0usize, true);
    while i < end {
        match tokens[i].0 {
            Tok::LBrace => {
                brace_depth += 1;
                take = false;
            }
            Tok::RBrace if brace_depth > 0 => brace_depth -= 1,
            Tok::LAngle if brace_depth == 0 => {
                depth += 1;
                take = false;
            }
            Tok::RAngle if brace_depth == 0 && depth > 0 => depth -= 1,
            Tok::Comma if depth == 0 && brace_depth == 0 => take = true,
            Tok::Ident(b"const") if depth == 0 && brace_depth == 0 && take => take = false,
            Tok::Ident(name) | Tok::RawIdent(name) if depth == 0 && brace_depth == 0 && take => {
                if name != b"_" {
                    params.push(name.to_vec());
                }
                take = false;
            }
            _ if depth == 0 && brace_depth == 0 && take => take = false,
            _ => {}
        }
        i += 1;
    }
    params
}

pub(crate) fn push_path_tail(
    tokens: &[Token<'_>],
    idx: &mut usize,
    segs: &mut Vec<Seg>,
    angle_ranges: &mut Vec<(usize, usize)>,
) {
    while tok_at(tokens, *idx) == Some(Tok::Colons) {
        if let Some(next) = tok_at(tokens, *idx + 1).and_then(Tok::ident_bytes) {
            segs.push(next.to_vec());
            *idx += 2;
        } else if tok_at(tokens, *idx + 1) == Some(Tok::LAngle) {
            let angle_start = *idx + 1;
            let mut j = angle_start;
            if !skip_angles(tokens, &mut j) {
                break;
            }
            angle_ranges.push((angle_start + 1, j - 1));
            *idx = j;
        } else {
            break;
        }
    }
}

pub(crate) fn read_path(
    tokens: &[Token<'_>],
    idx: &mut usize,
    angle_ranges: &mut Vec<(usize, usize)>,
) -> Option<(bool, usize, Vec<Seg>)> {
    let leading = tok_at(tokens, *idx) == Some(Tok::Colons);
    let start = *idx + usize::from(leading);
    let Token(kind, line) = tokens.get(start).copied()?;
    let mut segs = vec![kind.path_start_bytes()?.to_vec()];
    *idx = start + 1;
    push_path_tail(tokens, idx, &mut segs, angle_ranges);
    Some((leading, line, segs))
}

pub(crate) fn parse_use(
    tokens: &[Token<'_>],
    idx: &mut usize,
    prefix: &mut Vec<Seg>,
    leading: bool,
    out: &mut Vec<ParsedUse>,
) {
    let saved = prefix.len();
    while let Some(&Token(kind, line)) = tokens.get(*idx) {
        match kind {
            Tok::Star => {
                *idx += 1;
                out.push(ParsedUse {
                    segs: prefix.clone(),
                    leading,
                    local: None,
                    glob: true,
                    line,
                });
                break;
            }
            Tok::LBrace => {
                *idx += 1;
                while *idx < tokens.len() && tokens[*idx].0 != Tok::RBrace {
                    let abs = prefix.is_empty() && tok_at(tokens, *idx) == Some(Tok::Colons);
                    *idx += usize::from(abs);
                    parse_use(tokens, idx, prefix, leading || abs, out);
                    if tok_at(tokens, *idx) != Some(Tok::Comma) {
                        break;
                    }
                    *idx += 1;
                }
                *idx += usize::from(tok_at(tokens, *idx) == Some(Tok::RBrace));
                break;
            }
            Tok::Ident(seg) | Tok::RawIdent(seg) => {
                let is_self = kind == Tok::Ident(b"self");
                prefix.push(seg.to_vec());
                *idx += 1;
                if tok_at(tokens, *idx) == Some(Tok::Colons) {
                    *idx += 1;
                    continue;
                }
                let local = if tok_at(tokens, *idx) == Some(Tok::Ident(b"as")) {
                    *idx += 1;
                    let a = tok_at(tokens, *idx)
                        .and_then(Tok::ident_bytes)
                        .map(<[u8]>::to_vec);
                    *idx += usize::from(a.is_some());
                    a
                } else if is_self {
                    prefix.iter().rev().nth(1).cloned()
                } else {
                    Some(seg.to_vec())
                };
                let mut segs = prefix.clone();
                if is_self {
                    segs.pop();
                }
                out.push(ParsedUse {
                    segs,
                    leading,
                    local,
                    glob: false,
                    line,
                });
                break;
            }
            _ => break,
        }
    }
    prefix.truncate(saved);
}

pub(crate) fn parse_type_alias(tokens: &[Token<'_>], i: usize) -> Option<TypeAlias> {
    let alias = tok_at(tokens, i + 1).and_then(Tok::ident_bytes)?.to_vec();
    let mut j = i + 2;
    let mut angle_ranges = Vec::new();
    if tok_at(tokens, j) == Some(Tok::LAngle) {
        let angle_start = j;
        if !skip_angles(tokens, &mut j) {
            return None;
        }
        angle_ranges.push((angle_start + 1, j - 1));
    }
    if tok_at(tokens, j) != Some(Tok::Eq) {
        return None;
    }
    j += 1;
    let (leading, _, segs) = read_path(tokens, &mut j, &mut angle_ranges)?;
    if tok_at(tokens, j) == Some(Tok::LAngle) {
        let angle_start = j;
        if !skip_angles(tokens, &mut j) {
            return None;
        }
        angle_ranges.push((angle_start + 1, j - 1));
    }
    (tok_at(tokens, j) == Some(Tok::Semi)).then_some(TypeAlias {
        entry: ParsedUse {
            segs,
            leading,
            local: Some(alias),
            glob: false,
            line: tokens[i].1,
        },
        end: j + 1,
        angle_ranges,
    })
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::fs_guard_lex::tokenize;

    fn b(s: &str) -> Seg {
        s.as_bytes().to_vec()
    }

    #[test]
    fn skip_angles_handles_const_generic_blocks_and_rejects_unbalanced() {
        let ok = tokenize(b"<{ 1 + 1 }>::create");
        let mut idx = 0;
        assert!(skip_angles(&ok, &mut idx));
        assert_eq!(tok_at(&ok, idx), Some(Tok::Colons));

        let nested = tokenize(b"<Option<Vec<{ if a < b { 1 } else { 2 } }>>>;");
        let mut nidx = 0;
        assert!(skip_angles(&nested, &mut nidx));
        assert_eq!(tok_at(&nested, nidx), Some(Tok::Semi));

        let array_fn = tokenize(b"<fn() -> [u8; 1]>::call");
        let mut aidx = 0;
        assert!(skip_angles(&array_fn, &mut aidx));
        assert_eq!(tok_at(&array_fn, aidx), Some(Tok::Colons));

        let bad_cases = [b"<T;>" as &[u8], b"<T }", b"<T", b"T>", b"<T)]>"];
        for src in bad_cases {
            let toks = tokenize(src);
            let mut j = 0;
            assert!(
                !skip_angles(&toks, &mut j),
                "src={}",
                String::from_utf8_lossy(src)
            );
        }
    }

    #[test]
    fn parse_generic_params_and_paths_preserve_ranges() {
        let toks =
            tokenize(b"fn make<'a, const N: usize = { (1, 2).0 }, File: Factory = String, _>() {}");
        assert_eq!(parse_generic_params(&toks, 2), vec![b("File")]);

        let call = tokenize(b"F::<{ 1 + 1 }>::Assoc::<std::fs::OpenOptions>::create()");
        let (mut idx, mut ranges) = (0, Vec::new());
        let (leading, line, segs) = read_path(&call, &mut idx, &mut ranges).expect("path");
        assert!(!leading);
        assert_eq!(line, 1);
        assert_eq!(segs, vec![b("F"), b("Assoc"), b("create")]);
        assert_eq!(ranges.len(), 2);
        assert_eq!(tok_at(&call, ranges[1].0), Some(Tok::Ident(b"std")));

        let abs = tokenize(b"::std::fs::write");
        let (mut aidx, mut aranges) = (0, Vec::new());
        let (alead, _, asegs) = read_path(&abs, &mut aidx, &mut aranges).expect("abs path");
        assert!(alead);
        assert_eq!(asegs, vec![b("std"), b("fs"), b("write")]);
        assert!(aranges.is_empty());
    }

    #[test]
    fn parse_use_handles_grouped_absolute_self_alias_and_glob() {
        let toks = tokenize(b"use {::std::fs as disk};");
        let (mut idx, mut out) = (1, Vec::new());
        parse_use(&toks, &mut idx, &mut Vec::new(), false, &mut out);
        assert_eq!(tok_at(&toks, idx), Some(Tok::Semi));
        assert_eq!(
            out,
            vec![ParsedUse {
                segs: vec![b("std"), b("fs")],
                leading: true,
                local: Some(b("disk")),
                glob: false,
                line: 1,
            }]
        );

        let grouped = tokenize(b"use std::{fs::self, io::*};");
        let (mut gidx, mut gout) = (1, Vec::new());
        parse_use(&grouped, &mut gidx, &mut Vec::new(), false, &mut gout);
        assert_eq!(tok_at(&grouped, gidx), Some(Tok::Semi));
        assert_eq!(
            gout,
            vec![
                ParsedUse {
                    segs: vec![b("std"), b("fs")],
                    leading: false,
                    local: Some(b("fs")),
                    glob: false,
                    line: 1,
                },
                ParsedUse {
                    segs: vec![b("std"), b("io")],
                    leading: false,
                    local: None,
                    glob: true,
                    line: 1,
                },
            ]
        );
    }

    #[test]
    fn parse_type_alias_records_param_default_and_target_arg_ranges() {
        let def = tokenize(b"type Wrapper<T = std::fs::OpenOptions> = Vec<T>;");
        let ta = parse_type_alias(&def, 0).expect("type alias");
        assert_eq!(ta.entry.local, Some(b("Wrapper")));
        assert_eq!(ta.entry.segs, vec![b("Vec")]);
        assert_eq!(ta.angle_ranges.len(), 2);
        assert_eq!(tok_at(&def, ta.angle_ranges[0].0), Some(Tok::Ident(b"T")));
        assert_eq!(tok_at(&def, ta.angle_ranges[1].0), Some(Tok::Ident(b"T")));
        assert_eq!(ta.end, def.len());

        let trailing = tokenize(b"type G = F<0>;");
        let tg = parse_type_alias(&trailing, 0).expect("trailing alias");
        assert_eq!(tg.entry.local, Some(b("G")));
        assert_eq!(tg.entry.segs, vec![b("F")]);
        assert_eq!(tg.angle_ranges.len(), 1);

        assert!(parse_type_alias(&tokenize(b"type File;"), 0).is_none());
        assert!(parse_type_alias(&tokenize(b"type Broken<T = u8;"), 0).is_none());
    }
}
