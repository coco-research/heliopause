// SPDX-License-Identifier: Apache-2.0
//! Token/credential redaction and personal-path hygiene scanner for Heliopause.

const REDACTED: &str = "[REDACTED]";

const TOKEN_PREFIXES: &[&str] = &[
    "github_pat_",
    "sk-",
    "ghp_",
    "gho_",
    "xai-",
    "xoxb-",
    "xoxa-",
    "xoxp-",
    "xoxr-",
    "xoxs-",
];

/// Redact credential-shaped tokens and PEM blocks before output reaches logs or UI.
pub fn redact_secrets(input: &str) -> String {
    let bytes = input.as_bytes();
    let mut out = String::with_capacity(input.len());
    let mut i = 0;
    while i < bytes.len() {
        if input[i..].starts_with("-----BEGIN") {
            out.push_str(REDACTED);
            i = skip_pem_block(input, i);
            continue;
        }
        let boundary = i == 0 || !(bytes[i - 1].is_ascii_alphanumeric() || bytes[i - 1] == b'_');
        if boundary {
            if let Some(next_i) = match_prefixed(input, i).or_else(|| match_akia(input, i)) {
                out.push_str(REDACTED);
                i = next_i;
                continue;
            }
        }
        let ch = input[i..].chars().next().unwrap();
        out.push(ch);
        i += ch.len_utf8();
    }
    out
}

fn is_pem_label_byte(b: u8) -> bool {
    b.is_ascii_uppercase() || b.is_ascii_digit() || b == b' ' || b == b'-'
}

fn skip_pem_block(input: &str, start: usize) -> usize {
    let rest = &input[start..];
    let line_end = rest.find('\n').unwrap_or(rest.len());
    let line = rest[..line_end].trim_end_matches('\r');
    let Some(label) = line
        .strip_prefix("-----BEGIN ")
        .and_then(|s| s.find("-----").map(|end| &s[..end]))
        .filter(|label| !label.trim().is_empty() && label.bytes().all(is_pem_label_byte))
    else {
        return start + line_end;
    };
    let after_header = start + "-----BEGIN ".len() + label.len() + "-----".len();
    let end_marker = format!("-----END {label}-----");
    match input[after_header..].find(&end_marker) {
        Some(rel) => after_header + rel + end_marker.len(),
        None => input.len(),
    }
}

fn match_prefixed(input: &str, start: usize) -> Option<usize> {
    let bytes = input.as_bytes();
    for prefix in TOKEN_PREFIXES {
        if input[start..].starts_with(prefix) {
            let body = start + prefix.len();
            let mut end = body;
            while end < bytes.len()
                && (bytes[end].is_ascii_alphanumeric() || bytes[end] == b'_' || bytes[end] == b'-')
            {
                end += 1;
            }
            if end - body >= 8 {
                return Some(end);
            }
        }
    }
    None
}

fn match_akia(input: &str, start: usize) -> Option<usize> {
    if !input[start..].starts_with("AKIA") {
        return None;
    }
    let bytes = input.as_bytes();
    let mut end = start + 4;
    while end < bytes.len() && (bytes[end].is_ascii_uppercase() || bytes[end].is_ascii_digit()) {
        end += 1;
    }
    (end - (start + 4) >= 12).then_some(end)
}

/// Find non-placeholder personal home paths (`/(Users|home)/<name>`) in `input`.
pub fn find_personal_home_paths(input: &str) -> Vec<String> {
    let mut hits = Vec::new();
    for needle in ["/Users/", "/home/"] {
        let mut offset = 0;
        while let Some(pos) = input[offset..].find(needle) {
            let user_start = offset + pos + needle.len();
            let rest = &input[user_start..];
            let len = rest
                .find(|c: char| c == '/' || c.is_whitespace())
                .unwrap_or(rest.len());
            if len > 0 && &rest[..len] != "<name>" {
                hits.push(format!("{needle}{}", &rest[..len]));
            }
            offset = user_start;
        }
    }
    hits
}
