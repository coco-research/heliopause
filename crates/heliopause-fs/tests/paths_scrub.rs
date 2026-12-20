// SPDX-License-Identifier: Apache-2.0
use heliopause_fs::paths::{
    config_dir_with_env, config_rel_with_env, default_lab, pointer_lab_with_env,
    resolve_lab_with_env, PathEnv, CONFIG, LAB, LEGACY_CONFIG, LEGACY_LAB,
};
use heliopause_fs::scrub::{find_personal_home_paths, redact_secrets};
use std::env;
use std::fs;
use std::path::PathBuf;
use std::sync::atomic::{AtomicU64, Ordering};

static TEST_SEQ: AtomicU64 = AtomicU64::new(0);

struct TempDir(PathBuf);

impl TempDir {
    fn new(label: &str) -> Self {
        let n = TEST_SEQ.fetch_add(1, Ordering::Relaxed);
        let path = env::temp_dir().join(format!("hp-ps-{label}-{}-{n}", std::process::id()));
        let _ = fs::remove_dir_all(&path);
        fs::create_dir_all(&path).expect("create tempdir");
        Self(path)
    }
}

impl Drop for TempDir {
    fn drop(&mut self) {
        let _ = fs::remove_dir_all(&self.0);
    }
}

#[test]
fn paths_preserve_legacy_layout_read_only_and_honor_env_precedence() {
    let td = TempDir::new("paths");
    let (home, empty) = (&td.0, PathEnv::default());

    assert_eq!(config_dir_with_env(home, &empty), home.join(CONFIG));
    assert_eq!(config_rel_with_env(home, &empty), CONFIG);
    assert_eq!(default_lab(home), home.join(LAB));

    fs::create_dir_all(home.join(LEGACY_CONFIG)).unwrap();
    fs::create_dir_all(home.join(LEGACY_LAB)).unwrap();
    fs::write(home.join(LEGACY_CONFIG).join("lab"), "~/custom-lab\n").unwrap();
    assert_eq!(config_dir_with_env(home, &empty), home.join(LEGACY_CONFIG));
    assert_eq!(config_rel_with_env(home, &empty), LEGACY_CONFIG);
    assert_eq!(default_lab(home), home.join(LEGACY_LAB));
    assert_eq!(
        pointer_lab_with_env(home, &empty).as_deref(),
        Some("~/custom-lab")
    );
    assert_eq!(
        resolve_lab_with_env(home, None, &empty),
        home.join("custom-lab")
    );
    assert!(!home.join(CONFIG).exists());

    let env_both = PathEnv {
        heliopause_home: Some("~/hp-cfg".into()),
        atlas_home: Some("~/at-cfg".into()),
        heliopause_lab: Some("~/hp-lab".into()),
        atlas_lab: Some("~/at-lab".into()),
    };
    assert_eq!(config_dir_with_env(home, &env_both), home.join("hp-cfg"));
    assert_eq!(
        resolve_lab_with_env(home, None, &env_both),
        home.join("hp-lab")
    );
    assert_eq!(
        resolve_lab_with_env(home, Some("~/flag-lab"), &env_both),
        home.join("flag-lab")
    );
}

#[test]
fn scrub_redacts_tokens_and_detects_personal_home_paths() {
    let tok_sk = concat!("sk", "-1234567890abcdef");
    let tok_ghp = concat!("ghp", "_ABCDEFGHIJ123456");
    let tok_akia = concat!("AKIA", "0123456789ABCDEF");
    let pem = concat!("-----", "BEGIN PRIVATE KEY-----\nbody");
    let cleaned = redact_secrets(&format!("a={tok_sk} b={tok_ghp} c={tok_akia}\n{pem}"));
    for raw in [tok_sk, tok_ghp, tok_akia, "BEGIN PRIVATE KEY"] {
        assert!(!cleaned.contains(raw));
    }
    assert_eq!(cleaned.matches("[REDACTED]").count(), 4);
    assert_eq!(
        redact_secrets("plain text sk-short ok"),
        "plain text sk-short ok"
    );
    assert!(find_personal_home_paths("path /Users/<name>/proj ok").is_empty());
    let leaked = concat!("/Us", "ers/alice/proj and /ho", "me/bob/work");
    assert_eq!(
        find_personal_home_paths(leaked),
        vec![concat!("/Us", "ers/alice"), concat!("/ho", "me/bob")]
    );
}

fn pem_header(label: &str) -> String {
    format!("{} {label}-----", concat!("-----", "BEGIN"))
}

fn pem_footer(label: &str) -> String {
    format!("{} {label}-----", concat!("-----", "END"))
}

#[test]
fn scrub_redacts_full_pem_blocks_and_fails_closed() {
    let hdr = pem_header("RSA PRIVATE KEY");
    let ftr = pem_footer("RSA PRIVATE KEY");
    let full = format!("prefix\n{hdr}\nline-one-secret\nline-two-secret\n{ftr}\nsuffix");
    assert_eq!(redact_secrets(&full), "prefix\n[REDACTED]\nsuffix");

    let crlf = format!("pre\r\n{hdr}\r\nbody-one\r\nbody-two\r\n{ftr}\r\npost");
    assert_eq!(redact_secrets(&crlf), "pre\r\n[REDACTED]\r\npost");

    let inline = format!("pre {hdr} body-inline {ftr} post");
    assert_eq!(redact_secrets(&inline), "pre [REDACTED] post");

    let open_hdr = pem_header("OPENSSH PRIVATE KEY");
    let truncated = format!("keep\n{open_hdr}\ntrunc-line-1\ntrunc-line-2");
    assert_eq!(redact_secrets(&truncated), "keep\n[REDACTED]");

    let wrong_end = pem_footer("CERTIFICATE");
    let mismatched = format!("keep\n{hdr}\nstill-secret\n{wrong_end}\ntrailing-secret");
    assert_eq!(redact_secrets(&mismatched), "keep\n[REDACTED]");

    let pgp_hdr = pem_header("PGP PRIVATE KEY BLOCK");
    let pgp_ftr = pem_footer("PGP PRIVATE KEY BLOCK");
    let two = format!(
        "start\n{hdr}\nkey-a\n{ftr}\nmiddle ok\n{pgp_hdr}\nVersion: test\n\nkey-b\n{pgp_ftr}\nend"
    );
    assert_eq!(
        redact_secrets(&two),
        "start\n[REDACTED]\nmiddle ok\n[REDACTED]\nend"
    );

    let cert_hdr = pem_header("CERTIFICATE");
    let cert_ftr = pem_footer("CERTIFICATE");
    let cert = format!("a\n{cert_hdr}\ncert-body\n{cert_ftr}\nb");
    assert_eq!(redact_secrets(&cert), "a\n[REDACTED]\nb");

    let bare = format!("x {} note\nsafe line", concat!("-----", "BEGIN"));
    assert_eq!(redact_secrets(&bare), "x [REDACTED]\nsafe line");
}
