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

pub(crate) fn parse_attr_is_cfg(
    tokens: &[Token<'_>],
    i: usize,
    end: usize,
) -> Option<(bool, bool, usize)> {
    if tok_at(tokens, i) != Some(Tok::Hash) {
        return None;
    }
    let (is_inner, mut j) = if tok_at(tokens, i + 1) == Some(Tok::LBracket) {
        (false, i + 2)
    } else if tok_at(tokens, i + 1) == Some(Tok::Other)
        && tok_at(tokens, i + 2) == Some(Tok::LBracket)
    {
        (true, i + 3)
    } else {
        return None;
    };
    let mut depth = 1usize;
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
    Some((is_inner, matches!(last_seg, Some(b"cfg" | b"cfg_attr")), j))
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

pub(crate) enum ImplTarget {
    Path(Vec<Seg>, bool),
    Assoc(Vec<Seg>),
}

pub(crate) fn parse_impl_target(tokens: &[Token<'_>], i: usize) -> Option<ImplTarget> {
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
            Tok::Ident(b"for") if top => {
                let is_hrtb = tok_at(tokens, j + 1) == Some(Tok::LAngle)
                    && matches!(tok_at(tokens, j + 2), Some(Tok::Other | Tok::RAngle));
                if !is_hrtb {
                    for_target = Some(j + 1);
                }
            }
            _ => {}
        }
        j += 1;
    }
    let mut k = for_target.unwrap_or(target_start);
    while let Some(rp) = matching_paren_no_comma(tokens, k, j) {
        if rp + 1 == j {
            k += 1;
            j = rp;
        } else {
            break;
        }
    }
    if tok_at(tokens, k) == Some(Tok::LAngle) {
        let qp = parse_qualified_path(tokens, k, &mut Vec::new())?;
        return if !qp.tail_segs.is_empty() {
            Some(ImplTarget::Assoc(qp.tail_segs))
        } else if !qp.segs.is_empty() {
            Some(ImplTarget::Path(qp.segs, qp.leading))
        } else {
            None
        };
    }
    let (leading, _, segs) = read_path(tokens, &mut k, &mut Vec::new())?;
    Some(ImplTarget::Path(segs, leading))
}

fn step_depth(tok: Tok<'_>, d: &mut [usize; 4]) {
    match tok {
        Tok::LParen => d[0] += 1,
        Tok::RParen => d[0] = d[0].saturating_sub(1),
        Tok::LBracket => d[1] += 1,
        Tok::RBracket => d[1] = d[1].saturating_sub(1),
        Tok::LBrace => d[2] += 1,
        Tok::RBrace => d[2] = d[2].saturating_sub(1),
        Tok::LAngle if d[0] == 0 && d[1] == 0 && d[2] == 0 => d[3] += 1,
        Tok::RAngle if d[0] == 0 && d[1] == 0 && d[2] == 0 => d[3] = d[3].saturating_sub(1),
        _ => {}
    }
}

fn find_top_as(tokens: &[Token<'_>], mut idx: usize, end: usize) -> Option<usize> {
    let mut d = [0usize; 4];
    while idx < end {
        if d == [0; 4] && tokens[idx].0 == Tok::Ident(b"as") {
            return Some(idx);
        }
        step_depth(tokens[idx].0, &mut d);
        idx += 1;
    }
    None
}

fn matching_paren_no_comma(tokens: &[Token<'_>], start: usize, end: usize) -> Option<usize> {
    if tok_at(tokens, start) != Some(Tok::LParen) {
        return None;
    }
    let (mut idx, mut d) = (start + 1, [0usize; 4]);
    while idx < end {
        if d == [0; 4] {
            match tokens[idx].0 {
                Tok::Comma => return None,
                Tok::RParen => return Some(idx),
                _ => {}
            }
        }
        step_depth(tokens[idx].0, &mut d);
        idx += 1;
    }
    None
}

pub(crate) fn parse_qualified_path(
    tokens: &[Token<'_>],
    i: usize,
    angle_ranges: &mut Vec<(usize, usize)>,
) -> Option<QualifiedPath> {
    let line = tokens[i].1;
    let outer_rangle = find_matching_rangle(tokens, i + 1)?;
    let mut j = outer_rangle + 1;
    if tok_at(tokens, j) != Some(Tok::Colons) {
        return None;
    }
    let mut tail_segs = Vec::new();
    push_path_tail(tokens, &mut j, &mut tail_segs, angle_ranges);
    let (mut k, mut limit, mut saw_as, mut unwrap_as) = (i + 1, outer_rangle, false, false);
    while k < limit {
        if tok_at(tokens, k) == Some(Tok::LParen) {
            if let Some(close_p) = matching_paren_no_comma(tokens, k, limit) {
                if close_p == limit - 1 {
                    k += 1;
                    limit -= 1;
                    continue;
                }
                if tok_at(tokens, close_p + 1) == Some(Tok::Ident(b"as")) {
                    let as_start = close_p + 2;
                    let as_end = find_matching_rangle(tokens, as_start)?;
                    if as_end > limit {
                        return None;
                    }
                    angle_ranges.push((as_start, as_end));
                    if saw_as || unwrap_as {
                        saw_as = true;
                    } else {
                        unwrap_as = true;
                    }
                    k += 1;
                    limit = close_p;
                    continue;
                }
            }
            break;
        }
        if tok_at(tokens, k) != Some(Tok::LAngle) {
            break;
        }
        let inner_r = find_matching_rangle(tokens, k + 1)?;
        if inner_r >= limit {
            return None;
        }
        let mut m = inner_r + 1;
        let mut mid_tail = Vec::new();
        if m < limit && tok_at(tokens, m) == Some(Tok::Colons) {
            push_path_tail(tokens, &mut m, &mut mid_tail, angle_ranges);
        }
        if m < limit && tok_at(tokens, m) == Some(Tok::Ident(b"as")) {
            let as_start = m + 1;
            let as_end = find_matching_rangle(tokens, as_start)?;
            if as_end > limit {
                return None;
            }
            angle_ranges.push((as_start, as_end));
            saw_as = true;
            m = as_end + 1;
        } else if !(saw_as || unwrap_as || mid_tail.is_empty()) {
            mid_tail.extend(tail_segs);
            tail_segs = mid_tail;
        }
        if m < limit {
            angle_ranges.push((m, limit));
        }
        k += 1;
        limit = inner_r;
    }
    let Some((leading, _, mut segs)) = read_path(tokens, &mut k, angle_ranges) else {
        if saw_as || unwrap_as {
            angle_ranges.push((k, limit));
        } else {
            let as_idx = find_top_as(tokens, k, limit)?;
            angle_ranges.push((k, as_idx));
            angle_ranges.push((as_idx + 1, limit));
        }
        return Some(QualifiedPath {
            leading: false,
            line,
            segs: Vec::new(),
            tail_segs,
            self_assoc_only: false,
            end: j,
        });
    };
    if tok_at(tokens, k) == Some(Tok::LAngle) {
        let angle_start = k;
        if !skip_angles(tokens, &mut k) || k > limit {
            return None;
        }
        angle_ranges.push((angle_start + 1, k - 1));
    }
    let mut self_assoc_only = false;
    if tok_at(tokens, k) == Some(Tok::Ident(b"as")) {
        let as_start = k + 1;
        let r = find_matching_rangle(tokens, as_start)?;
        if r > limit {
            return None;
        }
        angle_ranges.push((as_start, r));
        if !(saw_as || unwrap_as || leading) && segs.len() == 1 && segs[0].as_slice() == b"Self" {
            segs.append(&mut tail_segs);
            self_assoc_only = true;
        }
    } else if k == limit {
        if !saw_as && !unwrap_as {
            segs.append(&mut tail_segs);
        } else if !saw_as
            && unwrap_as
            && !leading
            && segs.len() == 1
            && segs[0].as_slice() == b"Self"
        {
            segs.append(&mut tail_segs);
            self_assoc_only = true;
        }
    } else {
        return None;
    }
    Some(QualifiedPath {
        leading,
        line,
        segs,
        tail_segs,
        self_assoc_only,
        end: j,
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
    fn classifies_outer_and_inner_cfg_attributes() {
        let cases: [(&[u8], Option<bool>); 4] = [
            (b"#[cfg(a)] struct S;", Some(true)),
            (b"#[cfg_attr(a, doc = \"x\")] mod m {}", Some(true)),
            (b"#[core::cfg(a)] fn f() {}", Some(true)),
            (b"#[allow(unused)] fn f() {}", Some(false)),
        ];
        let inner = tokenize(b"#![cfg(any())]");
        assert_eq!(
            parse_attr_is_cfg(&inner, 0, inner.len()),
            Some((true, true, inner.len()))
        );
        for (src, expected) in cases {
            let tokens = tokenize(src);
            let got = parse_attr_is_cfg(&tokens, 0, tokens.len())
                .map(|(inner, is_cfg, _)| (inner, is_cfg));
            assert_eq!(
                got,
                expected.map(|is_cfg| (false, is_cfg)),
                "src={}",
                String::from_utf8_lossy(src)
            );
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
            let Some(ImplTarget::Path(got_segs, got_lead)) = parse_impl_target(&tokens, 0) else {
                panic!("expected path target for {}", String::from_utf8_lossy(src));
            };
            assert_eq!(got_lead, lead);
            assert_eq!(seg_strs(&got_segs), expected);
        }
        let Some(ImplTarget::Assoc(assoc_segs)) =
            parse_impl_target(&tokenize(b"impl Make for <S as T>::Handle {}"), 0)
        else {
            panic!("expected assoc target");
        };
        assert_eq!(seg_strs(&assoc_segs), ["Handle"]);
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

        let t2b = tokenize(b"<<<S as A>::B as C>::D>::create");
        let q2b = parse_qualified_path(&t2b, 0, &mut ranges).unwrap();
        assert_eq!(seg_strs(&q2b.segs), ["S"]);
        assert_eq!(seg_strs(&q2b.tail_segs), ["D", "create"]);

        let t2c = tokenize(b"<<T>::B as C>::D::create");
        let q2c = parse_qualified_path(&t2c, 0, &mut ranges).unwrap();
        assert_eq!(seg_strs(&q2c.segs), ["T"]);
        assert_eq!(seg_strs(&q2c.tail_segs), ["D", "create"]);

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

    #[test]
    fn parses_inner_cfg_parenthesized_targets_and_nested_as_chains() {
        let inner = tokenize(b"#![cfg(any())]");
        assert_eq!(
            parse_attr_is_cfg(&inner, 0, inner.len()),
            Some((true, true, inner.len()))
        );

        let assoc_impl = tokenize(b"impl Make for <[u8; (1 < 2) as usize] as T>::Handle {}");
        let Some(ImplTarget::Assoc(assoc_segs)) = parse_impl_target(&assoc_impl, 0) else {
            panic!("expected assoc target for bracketed cast receiver");
        };
        assert_eq!(seg_strs(&assoc_segs), ["Handle"]);

        let mut ranges = Vec::new();
        let paren_q = tokenize(b"<(std::fs::File)>::create");
        let qp = parse_qualified_path(&paren_q, 0, &mut ranges).unwrap();
        assert_eq!(seg_strs(&qp.segs), ["std", "fs", "File", "create"]);
        assert!(qp.tail_segs.is_empty());

        let paren_impl = tokenize(b"impl Make for (std::fs::File) {}");
        let Some(ImplTarget::Path(path_segs, leading)) = parse_impl_target(&paren_impl, 0) else {
            panic!("expected path target for parenthesized impl target");
        };
        assert!(!leading);
        assert_eq!(seg_strs(&path_segs), ["std", "fs", "File"]);

        let nested_as = tokenize(b"<<T>::B as C>::D::create");
        let nested_q = parse_qualified_path(&nested_as, 0, &mut ranges).unwrap();
        assert_eq!(seg_strs(&nested_q.segs), ["T"]);
        assert_eq!(seg_strs(&nested_q.tail_segs), ["D", "create"]);

        let gen_paren = tokenize(b"impl Make for (Result<u8, u16>) {}");
        let Some(ImplTarget::Path(gen_segs, false)) = parse_impl_target(&gen_paren, 0) else {
            panic!("expected generic parenthesized impl target");
        };
        assert_eq!(seg_strs(&gen_segs), ["Result"]);

        let paren_self = tokenize(b"<(Self) as Trait>::Handle::create");
        let ps = parse_qualified_path(&paren_self, 0, &mut ranges).unwrap();
        assert_eq!(seg_strs(&ps.segs), ["Self", "Handle", "create"]);
        assert!(ps.self_assoc_only && ps.tail_segs.is_empty());

        let deep_as = tokenize(b"<<<T>::B>::C as D>::Handle::create");
        let da = parse_qualified_path(&deep_as, 0, &mut ranges).unwrap();
        assert_eq!(seg_strs(&da.tail_segs), ["Handle", "create"]);

        let nested_self = tokenize(b"<<Self as A>::B as C>::Handle::create");
        let ns = parse_qualified_path(&nested_self, 0, &mut ranges).unwrap();
        assert!(!ns.self_assoc_only);
        assert_eq!(seg_strs(&ns.tail_segs), ["Handle", "create"]);

        let paren_arr = tokenize(b"<([u8; 1]) as Trait>::Handle::create");
        let pa = parse_qualified_path(&paren_arr, 0, &mut ranges).unwrap();
        assert_eq!(seg_strs(&pa.tail_segs), ["Handle", "create"]);

        assert!(
            parse_qualified_path(&tokenize(b"<(std::fs::File,)>::x"), 0, &mut Vec::new()).is_none()
        );
        assert!(parse_impl_target(&tokenize(b"impl Make for (std::fs::File,) {}"), 0).is_none());
    }
}
