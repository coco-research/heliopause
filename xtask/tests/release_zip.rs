// SPDX-License-Identifier: Apache-2.0
//! Differential and adversarial tests for `release-zip-check`.

use std::env;
use std::ffi::OsStr;
use std::fs;
use std::io::{Read, Write};
#[cfg(unix)]
use std::os::unix::fs::symlink;
use std::path::{Path, PathBuf};
use std::process::{Command, Output, Stdio};
use std::sync::atomic::{AtomicU64, Ordering};
use std::time::{SystemTime, UNIX_EPOCH};

const XTASK: &str = env!("CARGO_BIN_EXE_xtask");
static NEXT_ID: AtomicU64 = AtomicU64::new(0);

struct TempDir(PathBuf);

impl TempDir {
    fn new(prefix: &str) -> Self {
        let nanos = SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .expect("clock")
            .as_nanos();
        let seq = NEXT_ID.fetch_add(1, Ordering::Relaxed);
        let dir = env::temp_dir().join(format!("{prefix}-{}-{nanos}-{seq}", std::process::id()));
        fs::create_dir_all(&dir).expect("mkdir tmp");
        Self(dir)
    }
}

impl Drop for TempDir {
    fn drop(&mut self) {
        let _ = fs::remove_dir_all(&self.0);
    }
}

struct SshAgent {
    sock_dir: PathBuf,
    sock: String,
    pid: String,
}

impl SshAgent {
    fn start(key: &Path) -> Self {
        // Keep socket path under macOS's 104-byte Unix domain socket limit.
        let seq = NEXT_ID.fetch_add(1, Ordering::Relaxed);
        let sock_dir = PathBuf::from(format!("/tmp/hp-rel-{}-{seq}", std::process::id()));
        fs::create_dir(&sock_dir).expect("mkdir sock_dir");
        let out = Command::new("/usr/bin/ssh-agent")
            .args(["-s", "-a"])
            .arg(sock_dir.join("s"))
            .output()
            .expect("ssh-agent");
        assert!(out.status.success(), "ssh-agent failed");
        let text = String::from_utf8_lossy(&out.stdout);
        let get = |k: &str| {
            text.lines()
                .find_map(|l| l.split(';').next()?.trim().strip_prefix(k))
                .expect("agent var")
                .to_owned()
        };
        let agent = Self {
            sock_dir,
            sock: get("SSH_AUTH_SOCK="),
            pid: get("SSH_AGENT_PID="),
        };
        let add = Command::new("/usr/bin/ssh-add")
            .arg(key)
            .env("SSH_AUTH_SOCK", &agent.sock)
            .env("SSH_AGENT_PID", &agent.pid)
            .output()
            .expect("ssh-add");
        assert!(add.status.success(), "ssh-add failed");
        agent
    }
}

impl Drop for SshAgent {
    fn drop(&mut self) {
        let _ = Command::new("/usr/bin/ssh-agent")
            .arg("-k")
            .env("SSH_AUTH_SOCK", &self.sock)
            .env("SSH_AGENT_PID", &self.pid)
            .output();
        let _ = fs::remove_dir_all(&self.sock_dir);
    }
}

fn repo_root() -> PathBuf {
    PathBuf::from(env!("CARGO_MANIFEST_DIR"))
        .parent()
        .expect("root")
        .to_path_buf()
}

fn xtask<I, S>(args: I) -> Output
where
    I: IntoIterator<Item = S>,
    S: AsRef<OsStr>,
{
    Command::new(XTASK).args(args).output().expect("run xtask")
}

fn write_file(path: &Path, content: &[u8]) {
    if let Some(parent) = path.parent() {
        fs::create_dir_all(parent).expect("mkdir parent");
    }
    fs::write(path, content).expect("write file");
}

fn git_cmd(repo: &Path, args: &[&str], stdin_data: Option<&[u8]>) -> String {
    let mut cmd = Command::new("git");
    cmd.arg("-C")
        .arg(repo)
        .args(args)
        .env("GIT_CONFIG_GLOBAL", "/dev/null")
        .env("GIT_CONFIG_NOSYSTEM", "1")
        .env("GIT_AUTHOR_NAME", "Test User")
        .env("GIT_AUTHOR_EMAIL", "test@example.com")
        .env("GIT_COMMITTER_NAME", "Test User")
        .env("GIT_COMMITTER_EMAIL", "test@example.com")
        .stdout(Stdio::piped())
        .stderr(Stdio::piped());
    if stdin_data.is_some() {
        cmd.stdin(Stdio::piped());
    }
    let mut child = cmd.spawn().expect("spawn git");
    if let Some(data) = stdin_data {
        child
            .stdin
            .take()
            .expect("stdin")
            .write_all(data)
            .expect("write stdin");
    }
    let out = child.wait_with_output().expect("wait git");
    assert!(
        out.status.success(),
        "git {args:?}: {}",
        String::from_utf8_lossy(&out.stderr)
    );
    String::from_utf8(out.stdout)
        .expect("utf8")
        .trim()
        .to_owned()
}

fn plant_release_script(repo: &Path, exclude: &str) {
    let dest = repo.join("scripts/release-zip.sh");
    fs::create_dir_all(dest.parent().expect("scripts")).expect("mkdir");
    fs::copy(repo_root().join("scripts/release-zip.sh"), dest).expect("copy script");
    write_file(&repo.join(".public-exclude"), exclude.as_bytes());
}

fn run_release_script(tmp: &Path, repo: &Path, out_dir: &Path) -> Output {
    let key = tmp.join("release-key");
    let kg = Command::new("/usr/bin/ssh-keygen")
        .args(["-t", "ed25519", "-N", "", "-q", "-f"])
        .arg(&key)
        .args(["-C", "test-release"])
        .output()
        .expect("ssh-keygen");
    assert!(kg.status.success());
    let agent = SshAgent::start(&key);
    let mut pubkey = key.into_os_string();
    pubkey.push(".pub");
    Command::new("bash")
        .arg(repo.join("scripts/release-zip.sh"))
        .args(["v1"])
        .arg(out_dir)
        .current_dir(repo)
        .env("SSH_AUTH_SOCK", &agent.sock)
        .env("SSH_AGENT_PID", &agent.pid)
        .env("ATLAS_SIGNING_PUBKEY", pubkey)
        .env_remove("ATLAS_SIGNING_KEY")
        .output()
        .expect("run release-zip.sh")
}

#[test]
fn help_text_names_replaced_script_and_retirement() {
    let top = String::from_utf8_lossy(&xtask(["--help"]).stdout).into_owned();
    assert!(top.contains("release-zip-check"), "{top}");
    let rel = String::from_utf8_lossy(&xtask(["release-zip-check", "--help"]).stdout).into_owned();
    assert!(
        rel.contains("scripts/release-zip.sh") && rel.contains("full parity"),
        "{rel}"
    );
}

#[test]
fn release_zip_check_matches_script_on_valid_tree() {
    let tmp = TempDir::new("hp-rel-ok");
    let repo = tmp.0.join("repo");
    let exclude = "# c\r\ndemo/home\r\ndocs/priv.md # note\r\nvendor/sub/\r\n\
atlas/aliases.json => {}\r\natlas/missing.json => {}\r\nmissing/x\r\n\
scripts/release-zip.sh\r\n.public-exclude\r\n";
    plant_release_script(&repo, exclude);
    write_file(&repo.join("README.md"), b"hi\n");
    write_file(&repo.join("demo/home/secret.txt"), b"internal\n");
    write_file(&repo.join("demo/generic/atlas.json"), b"{}\n");
    write_file(&repo.join("docs/priv.md"), b"s\n");
    write_file(&repo.join("docs/pub.md"), b"p\n");
    write_file(&repo.join("vendor/sub/lib.py"), b"x=1\n");
    write_file(&repo.join("atlas/aliases.json"), b"{\"a\":1}\n");
    write_file(&repo.join("atlas/app.py"), b"pass\n");
    write_file(&repo.join("scripts/demo_serve.py"), b"pass\n");
    git_cmd(&repo, &["init", "-q"], None);
    git_cmd(&repo, &["add", "-A"], None);
    git_cmd(
        &repo,
        &["-c", "commit.gpgsign=false", "commit", "-q", "-m", "fx"],
        None,
    );
    git_cmd(&repo, &["-c", "tag.gpgsign=false", "tag", "v1"], None);

    let out_dir = tmp.0.join("out");
    let old = run_release_script(&tmp.0, &repo, &out_dir);
    assert_eq!(
        old.status.code(),
        Some(0),
        "{}",
        String::from_utf8_lossy(&old.stderr)
    );
    let z = Command::new("/usr/bin/unzip")
        .args(["-Z1"])
        .arg(out_dir.join("heliopause-v1.zip"))
        .output()
        .expect("unzip");
    let mut expected: Vec<String> = String::from_utf8(z.stdout)
        .expect("utf8")
        .lines()
        .filter_map(|l| l.strip_prefix("heliopause-v1/"))
        .filter(|r| !r.is_empty() && !r.ends_with('/'))
        .map(str::to_owned)
        .collect();
    expected.sort();

    let new = xtask([
        OsStr::new("release-zip-check"),
        repo.as_os_str(),
        OsStr::new("--list-files"),
    ]);
    assert_eq!(
        new.status.code(),
        Some(0),
        "{}",
        String::from_utf8_lossy(&new.stderr)
    );
    let actual: Vec<String> = String::from_utf8(new.stdout)
        .expect("utf8")
        .lines()
        .map(str::to_owned)
        .collect();
    assert_eq!(actual, expected);
    assert!(!actual
        .iter()
        .any(|p| p.starts_with("vendor/") || p.starts_with("demo/home/")));

    let tagged = xtask([OsStr::new("release-zip-check"), repo.as_os_str()]);
    let tagged_text = String::from_utf8_lossy(&tagged.stdout);
    assert!(tagged_text.lines().any(|l| l == "stub\tatlas/aliases.json"));
    assert!(tagged_text.lines().any(|l| l == "file\tREADME.md"));
}

#[cfg(unix)]
#[test]
fn release_zip_check_matches_script_symlink_refusal() {
    let tmp = TempDir::new("hp-rel-sym");
    let repo = tmp.0.join("repo");
    let secret = tmp.0.join("secret");
    write_file(&secret, b"PRIVATE");
    plant_release_script(&repo, "atlas/link.json => {}\n");
    write_file(&repo.join("README.md"), b"ok\n");
    fs::create_dir_all(repo.join("atlas")).expect("mkdir");
    symlink(&secret, repo.join("atlas/link.json")).expect("symlink");
    git_cmd(&repo, &["init", "-q"], None);
    git_cmd(&repo, &["config", "core.symlinks", "true"], None);
    git_cmd(&repo, &["add", "-A"], None);
    git_cmd(
        &repo,
        &["-c", "commit.gpgsign=false", "commit", "-q", "-m", "sym"],
        None,
    );
    git_cmd(&repo, &["-c", "tag.gpgsign=false", "tag", "v1"], None);

    let old = run_release_script(&tmp.0, &repo, &tmp.0.join("out"));
    let new = xtask([OsStr::new("release-zip-check"), repo.as_os_str()]);
    assert_eq!((old.status.code(), new.status.code()), (Some(1), Some(1)));
    assert!(String::from_utf8_lossy(&old.stderr).contains("symlink"));
    assert!(String::from_utf8_lossy(&new.stderr).contains("symlink"));
    assert_eq!(fs::read(&secret).expect("read"), b"PRIVATE");

    // A symlinked .public-exclude inside the tree must fail the symlink check before fs::read.
    let excl_tree = tmp.0.join("excl-sym");
    write_file(&excl_tree.join("README.md"), b"ok\n");
    symlink(
        tmp.0.join("nonexistent-target"),
        excl_tree.join(".public-exclude"),
    )
    .expect("symlink");
    let excl_sym = xtask([OsStr::new("release-zip-check"), excl_tree.as_os_str()]);
    assert_eq!(excl_sym.status.code(), Some(1));
    assert!(String::from_utf8_lossy(&excl_sym.stderr).contains("symlink"));

    // Trailing "/" or "/." on a symlinked root dir must not bypass symlink_metadata on Unix.
    let real_dir = tmp.0.join("real-dir");
    write_file(&real_dir.join(".public-exclude"), b"# none\n");
    write_file(&real_dir.join("README.md"), b"ok\n");
    let dir_link = tmp.0.join("dir-link");
    symlink(&real_dir, &dir_link).expect("symlink dir");
    for suffix in ["/", "/."] {
        let with_suffix = format!("{}{suffix}", dir_link.display());
        let res = xtask(["release-zip-check", &with_suffix]);
        assert_eq!(res.status.code(), Some(1), "suffix {suffix}");
        assert!(
            String::from_utf8_lossy(&res.stderr).contains("symlink"),
            "suffix {suffix}"
        );
    }
}

#[test]
fn release_zip_check_matches_script_newline_refusal() {
    let tmp = TempDir::new("hp-rel-nl");
    let repo = tmp.0.join("repo");
    fs::create_dir_all(&repo).expect("mkdir");
    git_cmd(&repo, &["init", "-q"], None);
    plant_release_script(&repo, "# none\n");
    let blob = git_cmd(&repo, &["hash-object", "-w", "--stdin"], Some(b"hi\n"));
    let entry = format!("100644 blob {blob}\tbad\nname\0");
    let tree = git_cmd(&repo, &["mktree", "-z"], Some(entry.as_bytes()));
    let commit = git_cmd(
        &repo,
        &[
            "-c",
            "commit.gpgsign=false",
            "commit-tree",
            &tree,
            "-m",
            "nl",
        ],
        None,
    );
    git_cmd(
        &repo,
        &["-c", "tag.gpgsign=false", "tag", "v1", &commit],
        None,
    );

    let old = run_release_script(&tmp.0, &repo, &tmp.0.join("out"));
    let dir = tmp.0.join("tree");
    write_file(&dir.join(".public-exclude"), b"# none\n");
    write_file(&dir.join("bad\nname"), b"hi\n");
    let new = xtask([OsStr::new("release-zip-check"), dir.as_os_str()]);
    assert_eq!((old.status.code(), new.status.code()), (Some(1), Some(1)));
    assert!(String::from_utf8_lossy(&old.stderr).contains("newline"));
    assert!(String::from_utf8_lossy(&new.stderr).contains("newline"));
}

#[test]
fn release_zip_check_rejects_bad_rules_and_survives_bad_bytes() {
    let tmp = TempDir::new("hp-rel-bad");
    let tree = tmp.0.join("tree");
    write_file(&tree.join("keep.txt"), b"ok\n");
    write_file(&tree.join("drop.txt"), b"gone\n");
    write_file(&tree.join("config.json"), b"{\"x\":1}\n");
    write_file(&tree.join("config.json stub"), b"real\n");
    write_file(&tree.join("private/secret.txt"), b"hidden\n");

    let excl = tmp.0.join("rules.excl");
    for bad in [
        ".",
        "./a",
        "/abs",
        "..",
        "../a",
        "a/..",
        "a/../b",
        "config/./secret.json => {}",
        "config//secret.json",
    ] {
        write_file(&excl, format!("{bad}\n").as_bytes());
        let out = xtask([
            OsStr::new("release-zip-check"),
            tree.as_os_str(),
            OsStr::new("--exclude"),
            excl.as_os_str(),
        ]);
        assert_eq!(out.status.code(), Some(1), "rule {bad:?}");
        assert!(String::from_utf8_lossy(&out.stderr).contains("bad exclude path"));
    }

    for dir_stub in ["private/ => {}", "private => {}"] {
        write_file(&excl, format!("{dir_stub}\n").as_bytes());
        let out = xtask([
            OsStr::new("release-zip-check"),
            tree.as_os_str(),
            OsStr::new("--exclude"),
            excl.as_os_str(),
        ]);
        assert_eq!(out.status.code(), Some(1), "rule {dir_stub:?}");
        assert!(
            String::from_utf8_lossy(&out.stderr).contains("directory"),
            "rule {dir_stub:?}: {}",
            String::from_utf8_lossy(&out.stderr)
        );
    }

    let rules =
        b"# bad utf-8: \xff\xfe\nnonexistent/\xff\xfe\ndrop.txt\nprivate/\nconfig.json => {}\n";
    write_file(&excl, rules);
    let out = xtask([
        OsStr::new("release-zip-check"),
        tree.as_os_str(),
        OsStr::new("--exclude"),
        excl.as_os_str(),
        OsStr::new("--list-files"),
    ]);
    assert_eq!(
        out.status.code(),
        Some(0),
        "{}",
        String::from_utf8_lossy(&out.stderr)
    );
    let listed: Vec<_> = String::from_utf8(out.stdout)
        .expect("utf8")
        .lines()
        .map(str::to_owned)
        .collect();
    assert_eq!(listed, vec!["config.json", "config.json stub", "keep.txt"]);

    let tagged = xtask([
        OsStr::new("release-zip-check"),
        tree.as_os_str(),
        OsStr::new("--exclude"),
        excl.as_os_str(),
    ]);
    assert_eq!(tagged.status.code(), Some(0));
    let tagged_lines: Vec<_> = String::from_utf8(tagged.stdout)
        .expect("utf8")
        .lines()
        .map(str::to_owned)
        .collect();
    assert_eq!(
        tagged_lines,
        vec![
            "stub\tconfig.json",
            "file\tconfig.json stub",
            "file\tkeep.txt",
        ]
    );
}

#[test]
fn broken_pipe_and_missing_folder_exit_cleanly() {
    let tmp = TempDir::new("hp-rel-pipe");
    let tree = tmp.0.join("many");
    for i in 0..1200 {
        write_file(
            &tree.join(format!(
                "subdir-{i:04}-padding-to-overflow-pipe-cleanly/f-{i:04}.txt"
            )),
            b"x\n",
        );
    }
    write_file(&tree.join(".public-exclude"), b"# none\n");
    let mut child = Command::new(XTASK)
        .arg("release-zip-check")
        .arg(&tree)
        .stdout(Stdio::piped())
        .stderr(Stdio::piped())
        .spawn()
        .expect("spawn");
    let mut one = [0u8; 1];
    let mut out = child.stdout.take().expect("stdout");
    assert_eq!(out.read(&mut one).expect("read"), 1);
    drop(out);
    let stderr =
        String::from_utf8_lossy(&child.wait_with_output().expect("wait").stderr).into_owned();
    assert!(
        !stderr.contains("panicked") && !stderr.contains("usage:"),
        "{stderr}"
    );

    let missing = tmp.0.join("missing");
    let miss = xtask([OsStr::new("release-zip-check"), missing.as_os_str()]);
    assert_eq!(miss.status.code(), Some(2));
    assert!(String::from_utf8_lossy(&miss.stderr).contains("cannot access"));

    let empty = xtask(["release-zip-check", ""]);
    assert_eq!(empty.status.code(), Some(2));
    assert!(String::from_utf8_lossy(&empty.stderr).contains("empty tree path"));
}

#[test]
fn refuses_case_and_accent_near_matches_and_unicode_equivalents() {
    let tmp = TempDir::new("hp-rel-fold");
    let cases: &[(&str, &str, &str)] = &[
        ("docs/priv.md", "Docs/priv.md\n", "Docs/priv.md"),
        ("docs/priv.md", "docs/Priv.md\n", "docs/Priv.md"),
        ("docs/priv.md", "Docs/\n", "Docs"),
        (
            "config/local.json",
            "Config/Local.json => {}\n",
            "Config/Local.json",
        ),
        (
            "u\u{0308}ber/na\u{0308}me.txt",
            "über/näme.txt\n",
            "über/näme.txt",
        ),
        (
            "über/näme.txt",
            "u\u{0308}ber/na\u{0308}me.txt\n",
            "u\u{0308}ber/na\u{0308}me.txt",
        ),
        ("ḉ.txt", "c\u{0327}\u{0301}.txt\n", "c\u{0327}\u{0301}.txt"),
        ("ḉ.txt", "c\u{0301}\u{0327}.txt\n", "c\u{0301}\u{0327}.txt"),
        ("ος.txt", "ΟΣ.txt\n", "ΟΣ.txt"),
        ("ß.txt", "SS.txt\n", "SS.txt"),
        ("\u{1112}\u{1161}\u{11ab}.txt", "한.txt\n", "한.txt"),
    ];
    for (idx, (file_rel, rule_line, rule_name)) in cases.iter().enumerate() {
        let tree = tmp.0.join(format!("case-{idx}"));
        write_file(&tree.join("keep.txt"), b"ok\n");
        write_file(&tree.join(file_rel), b"secret\n");
        let excl = tmp.0.join(format!("excl-{idx}"));
        write_file(&excl, rule_line.as_bytes());
        let out = xtask([
            OsStr::new("release-zip-check"),
            tree.as_os_str(),
            OsStr::new("--exclude"),
            excl.as_os_str(),
        ]);
        let stderr = String::from_utf8_lossy(&out.stderr);
        assert_eq!(out.status.code(), Some(1), "case {idx}: {stderr}");
        assert!(
            stderr.contains(rule_name),
            "case {idx}: missing rule name in {stderr:?}"
        );
        assert!(
            stderr.contains("mismatch"),
            "case {idx}: missing mismatch explanation in {stderr:?}"
        );
    }

    // --allow-missing must never bypass a case or accent near-match.
    let tree = tmp.0.join("no-bypass");
    write_file(&tree.join("docs/priv.md"), b"secret\n");
    let excl = tmp.0.join("no-bypass.excl");
    write_file(&excl, b"docs/Priv.md\n");
    let out = xtask([
        OsStr::new("release-zip-check"),
        tree.as_os_str(),
        OsStr::new("--exclude"),
        excl.as_os_str(),
        OsStr::new("--strict-rules"),
        OsStr::new("--allow-missing"),
        OsStr::new("docs/Priv.md"),
    ]);
    let stderr = String::from_utf8_lossy(&out.stderr);
    assert_eq!(out.status.code(), Some(1), "{stderr}");
    assert!(
        stderr.contains("docs/Priv.md") && stderr.contains("docs/priv.md"),
        "{stderr}"
    );
}

#[test]
fn strict_rules_and_allow_missing_control_unmatched_rules() {
    let tmp = TempDir::new("hp-rel-strict");
    let tree = tmp.0.join("tree");
    write_file(&tree.join("keep.txt"), b"ok\n");
    let excl = tmp.0.join("rules.excl");
    write_file(&excl, b"missing/a\nmissing/b/\nmissing/stub.json => {}\n");

    let lenient = xtask([
        OsStr::new("release-zip-check"),
        tree.as_os_str(),
        OsStr::new("--exclude"),
        excl.as_os_str(),
    ]);
    assert_eq!(lenient.status.code(), Some(0));

    let strict = xtask([
        OsStr::new("release-zip-check"),
        tree.as_os_str(),
        OsStr::new("--exclude"),
        excl.as_os_str(),
        OsStr::new("--strict-rules"),
    ]);
    assert_eq!(strict.status.code(), Some(1));
    assert!(String::from_utf8_lossy(&strict.stderr).contains("missing/a"));

    let allowed = xtask([
        OsStr::new("release-zip-check"),
        tree.as_os_str(),
        OsStr::new("--exclude"),
        excl.as_os_str(),
        OsStr::new("--strict-rules"),
        OsStr::new("--allow-missing"),
        OsStr::new("missing/a"),
        OsStr::new("--allow-missing"),
        OsStr::new("missing/b/"),
        OsStr::new("--allow-missing"),
        OsStr::new("missing/stub.json"),
    ]);
    assert_eq!(
        allowed.status.code(),
        Some(0),
        "{}",
        String::from_utf8_lossy(&allowed.stderr)
    );

    let bad_allow = xtask([
        OsStr::new("release-zip-check"),
        tree.as_os_str(),
        OsStr::new("--exclude"),
        excl.as_os_str(),
        OsStr::new("--allow-missing"),
        OsStr::new("../escape"),
    ]);
    assert_eq!(bad_allow.status.code(), Some(2));

    let swallowed_flag = xtask([
        OsStr::new("release-zip-check"),
        tree.as_os_str(),
        OsStr::new("--exclude"),
        excl.as_os_str(),
        OsStr::new("--allow-missing"),
        OsStr::new("--strict-rules"),
    ]);
    assert_eq!(swallowed_flag.status.code(), Some(2));
    assert!(
        String::from_utf8_lossy(&swallowed_flag.stderr).contains("--allow-missing=<path>"),
        "{}",
        String::from_utf8_lossy(&swallowed_flag.stderr)
    );

    let leading_excl = tmp.0.join("leading.excl");
    write_file(&leading_excl, b"-leading.txt\n");
    let leading_ok = xtask([
        OsStr::new("release-zip-check"),
        tree.as_os_str(),
        OsStr::new("--exclude"),
        leading_excl.as_os_str(),
        OsStr::new("--strict-rules"),
        OsStr::new("--allow-missing=-leading.txt"),
    ]);
    assert_eq!(
        leading_ok.status.code(),
        Some(0),
        "{}",
        String::from_utf8_lossy(&leading_ok.stderr)
    );

    let empty_eq = xtask([
        OsStr::new("release-zip-check"),
        tree.as_os_str(),
        OsStr::new("--exclude"),
        leading_excl.as_os_str(),
        OsStr::new("--allow-missing="),
    ]);
    assert_eq!(empty_eq.status.code(), Some(2));
}

#[test]
fn rejects_nul_rule_and_invalid_exclude_targets() {
    let tmp = TempDir::new("hp-rel-excl");
    let tree = tmp.0.join("tree");
    write_file(&tree.join("keep.txt"), b"ok\n");
    let nul_excl = tmp.0.join("nul.excl");
    write_file(&nul_excl, b"bad\0name\n");
    let nul = xtask([
        OsStr::new("release-zip-check"),
        tree.as_os_str(),
        OsStr::new("--exclude"),
        nul_excl.as_os_str(),
    ]);
    assert_eq!(nul.status.code(), Some(1));
    assert!(String::from_utf8_lossy(&nul.stderr).contains("bad exclude path"));

    let empty_excl = xtask([
        OsStr::new("release-zip-check"),
        tree.as_os_str(),
        OsStr::new("--exclude"),
        OsStr::new(""),
    ]);
    assert_eq!(empty_excl.status.code(), Some(2));

    let dir_excl = xtask([
        OsStr::new("release-zip-check"),
        tree.as_os_str(),
        OsStr::new("--exclude"),
        tree.as_os_str(),
    ]);
    assert_eq!(dir_excl.status.code(), Some(2));
    assert!(String::from_utf8_lossy(&dir_excl.stderr).contains("not a regular file"));

    #[cfg(unix)]
    {
        let fifo = tmp.0.join("rules.fifo");
        let status = Command::new("mkfifo").arg(&fifo).status().expect("mkfifo");
        assert!(status.success());
        let fifo_out = xtask([
            OsStr::new("release-zip-check"),
            tree.as_os_str(),
            OsStr::new("--exclude"),
            fifo.as_os_str(),
        ]);
        assert_eq!(fifo_out.status.code(), Some(2));
        assert!(String::from_utf8_lossy(&fifo_out.stderr).contains("not a regular file"));
    }
}

#[test]
fn dropped_file_does_not_trigger_later_near_match() {
    let tmp = TempDir::new("hp-rel-dropped");
    let tree = tmp.0.join("tree");
    write_file(&tree.join("keep.txt"), b"ok\n");
    write_file(&tree.join("docs/priv.md"), b"secret\n");
    let excl = tmp.0.join("rules.excl");
    write_file(&excl, b"docs/priv.md\ndocs/Priv.md\n");
    let out = xtask([
        OsStr::new("release-zip-check"),
        tree.as_os_str(),
        OsStr::new("--exclude"),
        excl.as_os_str(),
    ]);
    assert_eq!(
        out.status.code(),
        Some(0),
        "{}",
        String::from_utf8_lossy(&out.stderr)
    );
}
