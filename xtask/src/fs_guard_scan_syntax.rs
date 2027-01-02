// SPDX-License-Identifier: Apache-2.0
//! Attribute, `impl`-header, and qualified-path syntax helpers for the
//! filesystem-guard text check.

use crate::fs_guard_lex::{tok_at, Tok, Token};
use crate::fs_guard_parse::{push_path_tail, read_path, skip_angles, Seg};

pub(crate) struct QualifiedPath {
    pub(crate) leading: bool,
    pub(crate) line: usize,
    pub(crate) segs: Vec<Seg>,
    pub(crate) tail_segs: Vec<Seg>,
    pub(crate) self_assoc_only: bool,
    pub(crate) end: usize,
}

pub(crate) fn parse_outer_attr_is_cfg(
    tokens: &[Token<'_>],
    i: usize,
    end: usize,
) -> Option<(usize, bool)> {
    if tok_at(tokens, i) != Some(Tok::Hash) || tok_at(tokens, i + 1) != Some(Tok::LBracket) {
        return None;
    }
    let (mut j, mut depth) = (i + 2, 1usize);
    let (mut in_path, mut last_seg) = (true, None);
    while j < end && depth > 0 {
        match tokens[j].0 {
            Tok::LBracket | Tok::LParen | Tok::LBrace => {
                if depth == 1 {
                    in_path = false;
                }
                depth += 1;
            }
            Tok::RBracket | Tok::RParen | Tok::RBrace => depth -= 1,
            Tok::Eq if depth == 1 => in_path = false,
            tok if in_path && depth == 1 => {
                if let Some(name) = tok.ident_bytes() {
                    last_seg = Some(name);
                }
            }
            _ => {}
        }
        j += 1;
    }
    let is_cfg = matches!(last_seg, Some(b"cfg" | b"cfg_attr"));
    Some((j, is_cfg))
}

pub(crate) fn find_matching_rangle(tokens: &[Token<'_>], mut j: usize) -> Option<usize> {
    let (mut angle, mut delim, mut brace) = (0usize, 0usize, 0usize);
    while let Some(tok) = tok_at(tokens, j) {
        match tok {
            Tok::LBrace => brace += 1,
            Tok::RBrace if brace > 0 => brace -= 1,
            Tok::RBrace => return None,
            Tok::LParen | Tok::LBracket if brace == 0 => delim += 1,
            Tok::RParen | Tok::RBracket if brace == 0 => delim = delim.saturating_sub(1),
            Tok::LAngle if brace == 0 && delim == 0 => angle += 1,
            Tok::RAngle if brace == 0 && delim == 0 => {
                if angle == 0 {
                    return Some(j);
                }
                angle -= 1;
            }
            Tok::Semi if brace == 0 && delim == 0 => return None,
            _ => {}
        }
        j += 1;
    }
    None
}

pub(crate) fn parse_impl_target(tokens: &[Token<'_>], i: usize) -> Option<(bool, Vec<Seg>)> {
    let mut j = i + 1;
    if tok_at(tokens, j) == Some(Tok::LAngle) && !skip_angles(tokens, &mut j) {
        return None;
    }
    let (target_start, mut for_target) = (j, None);
    let (mut angle, mut delim, mut brace) = (0usize, 0usize, 0usize);
    while let Some(tok) = tok_at(tokens, j) {
        let top = angle == 0 && delim == 0 && brace == 0;
        match tok {
            Tok::LBrace if top => break,
            Tok::LBrace => brace += 1,
            Tok::RBrace if brace > 0 => brace -= 1,
            Tok::RBrace => return None,
            Tok::LParen | Tok::LBracket if brace == 0 => delim += 1,
            Tok::RParen | Tok::RBracket if brace == 0 => delim = delim.saturating_sub(1),
            Tok::LAngle if brace == 0 && delim == 0 => angle += 1,
            Tok::RAngle if brace == 0 && delim == 0 => angle = angle.saturating_sub(1),
            Tok::Semi if top => return None,
            Tok::Ident(b"where") if top => break,
            Tok::Ident(b"for") if top && tok_at(tokens, j + 1) != Some(Tok::LAngle) => {
                for_target = Some(j + 1);
            }
            _ => {}
        }
        j += 1;
    }
    let mut k = for_target.unwrap_or(target_start);
    let (leading, _, segs) = read_path(tokens, &mut k, &mut Vec::new())?;
    Some((leading, segs))
}

pub(crate) fn parse_qualified_path(
    tokens: &[Token<'_>],
    i: usize,
    angle_ranges: &mut Vec<(usize, usize)>,
) -> Option<QualifiedPath> {
    let line = tokens[i].1;
    let mut outer_tail = Vec::new();
    let (mut k, limit, nested_end) = if tok_at(tokens, i + 1) == Some(Tok::LAngle) {
        let outer_rangle = find_matching_rangle(tokens, i + 1)?;
        let mut j = outer_rangle + 1;
        if tok_at(tokens, j) != Some(Tok::Colons) {
            return None;
        }
        push_path_tail(tokens, &mut j, &mut outer_tail, angle_ranges);
        let (mut inner_k, mut inner_lim) = (i + 1, outer_rangle);
        while inner_k < inner_lim && tok_at(tokens, inner_k + 1) == Some(Tok::LAngle) {
            if inner_lim >= 2 && find_matching_rangle(tokens, inner_k + 2) == Some(inner_lim - 2) {
                inner_k += 1;
                inner_lim -= 1;
            } else {
                break;
            }
        }
        (inner_k, inner_lim, Some(j))
    } else {
        (i, tokens.len(), None)
    };
    k += 1;
    let (leading, _, mut segs) = read_path(tokens, &mut k, angle_ranges)?;
    if tok_at(tokens, k) == Some(Tok::LAngle) {
        let angle_start = k;
        if !skip_angles(tokens, &mut k) || (nested_end.is_some() && k > limit) {
            return None;
        }
        angle_ranges.push((angle_start + 1, k - 1));
    }
    let (mut tail_segs, mut self_assoc_only) = (Vec::new(), false);
    let end = if tok_at(tokens, k) == Some(Tok::Ident(b"as")) {
        let as_start = k + 1;
        let r = find_matching_rangle(tokens, as_start)?;
        if nested_end.is_some() && r >= limit {
            return None;
        }
        angle_ranges.push((as_start, r));
        k = r + 1;
        let mut mid_tail = Vec::new();
        if tok_at(tokens, k) == Some(Tok::Colons) {
            push_path_tail(tokens, &mut k, &mut mid_tail, angle_ranges);
        }
        if nested_end.is_some() && k < limit {
            angle_ranges.push((k, limit));
        }
        if !leading && segs.len() == 1 && segs[0].as_slice() == b"Self" {
            segs.extend(mid_tail);
            segs.extend(outer_tail);
            self_assoc_only = true;
        } else {
            tail_segs.extend(mid_tail);
            tail_segs.extend(outer_tail);
        }
        nested_end.unwrap_or(k)
    } else if tok_at(tokens, k) == Some(Tok::RAngle)
        && (nested_end.is_some() || tok_at(tokens, k + 1) == Some(Tok::Colons))
    {
        k += 1;
        if (nested_end.is_none() || k < limit) && tok_at(tokens, k) == Some(Tok::Colons) {
            push_path_tail(tokens, &mut k, &mut segs, angle_ranges);
        }
        segs.extend(outer_tail);
        nested_end.unwrap_or(k)
    } else {
        return None;
    };
    Some(QualifiedPath {
        leading,
        line,
        segs,
        tail_segs,
        self_assoc_only,
        end,
    })
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::fs_guard_lex::tokenize;

    fn seg_strs(items: &[Seg]) -> Vec<&str> {
        items
            .iter()
            .map(|s| std::str::from_utf8(s).unwrap())
            .collect()
    }

    #[test]
    fn classifies_outer_cfg_attributes_and_ignores_inner_attributes() {
        let cases: [(&[u8], Option<bool>); 5] = [
            (b"#[cfg(a)] struct S;", Some(true)),
            (b"#[cfg_attr(a, doc = \"x\")] mod m {}", Some(true)),
            (b"#[core::cfg(a)] fn f() {}", Some(true)),
            (b"#[allow(unused)] fn f() {}", Some(false)),
            (b"#![cfg(a)]", None),
        ];
        for (src, expected) in cases {
            let tokens = tokenize(src);
            let got = parse_outer_attr_is_cfg(&tokens, 0, tokens.len()).map(|(_, is_cfg)| is_cfg);
            assert_eq!(got, expected, "src={}", String::from_utf8_lossy(src));
        }
    }

    #[test]
    fn parses_impl_targets_and_rejects_truncated_headers() {
        let ok_cases: [(&[u8], bool, &[&str]); 3] = [
            (
                b"impl Make for std::fs::File {}",
                false,
                &["std", "fs", "File"],
            ),
            (b"impl std::fs::File {}", false, &["std", "fs", "File"]),
            (
                b"impl for<'a> Trait<'a> for ::std::fs::File {}",
                true,
                &["std", "fs", "File"],
            ),
        ];
        for (src, lead, expected) in ok_cases {
            let tokens = tokenize(src);
            let (got_lead, got_segs) = parse_impl_target(&tokens, 0).unwrap();
            assert_eq!(got_lead, lead);
            assert_eq!(seg_strs(&got_segs), expected);
        }
        assert!(parse_impl_target(&tokenize(b"impl T for [u8; 1] {}"), 0).is_none());
        assert!(parse_impl_target(&tokenize(b"impl T for [u8;"), 0).is_none());
    }

    #[test]
    fn parses_single_nested_and_malformed_qualified_paths() {
        let mut ranges = Vec::new();
        let t1 = tokenize(b"<S as T>::Handle::create");
        let q1 = parse_qualified_path(&t1, 0, &mut ranges).unwrap();
        assert_eq!(seg_strs(&q1.segs), ["S"]);
        assert_eq!(seg_strs(&q1.tail_segs), ["Handle", "create"]);
        assert!(!q1.self_assoc_only);

        let t2 = tokenize(b"<<S as T>::Handle>::create");
        let q2 = parse_qualified_path(&t2, 0, &mut ranges).unwrap();
        assert_eq!(seg_strs(&q2.segs), ["S"]);
        assert_eq!(seg_strs(&q2.tail_segs), ["Handle", "create"]);

        let t3 = tokenize(b"<<<F<0>>>>::create");
        let q3 = parse_qualified_path(&t3, 0, &mut ranges).unwrap();
        assert_eq!(seg_strs(&q3.segs), ["F", "create"]);
        assert!(q3.tail_segs.is_empty());

        let t3_unbal = tokenize(b"<<<F<0>>>::create");
        assert!(parse_qualified_path(&t3_unbal, 0, &mut Vec::new()).is_none());

        let t4 = tokenize(b"<Self as T<u8>>::Handle::create");
        let q4 = parse_qualified_path(&t4, 0, &mut ranges).unwrap();
        assert_eq!(seg_strs(&q4.segs), ["Self", "Handle", "create"]);
        assert!(q4.self_assoc_only);

        let t5 = tokenize(b"<Self as Factory>::create");
        let q5 = parse_qualified_path(&t5, 0, &mut ranges).unwrap();
        assert_eq!(seg_strs(&q5.segs), ["Self", "create"]);
        assert!(q5.self_assoc_only);

        let t6 = tokenize(b"<std::fs::OpenOptions as Clone>::clone");
        let q6 = parse_qualified_path(&t6, 0, &mut ranges).unwrap();
        assert_eq!(seg_strs(&q6.segs), ["std", "fs", "OpenOptions"]);
        assert_eq!(seg_strs(&q6.tail_segs), ["clone"]);

        assert!(parse_qualified_path(&tokenize(b"<Self as T"), 0, &mut Vec::new()).is_none());
        assert!(parse_qualified_path(&tokenize(b"<<>"), 0, &mut Vec::new()).is_none());
        assert!(parse_qualified_path(&tokenize(b"<<<<<<<<<<x;"), 0, &mut Vec::new()).is_none());
    }
}
