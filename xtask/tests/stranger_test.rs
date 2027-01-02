// SPDX-License-Identifier: Apache-2.0
//! Differential and adversarial tests for `stranger-snapshot`.

use std::env;
use std::ffi::OsStr;
use std::fs;
use std::io::Read;
#[cfg(unix)]
use std::os::unix::ffi::OsStrExt;
#[cfg(unix)]
use std::os::unix::fs::{symlink, PermissionsExt};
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

fn python_bin() -> &'static str {
    if Path::new("/usr/bin/python3").exists() {
        "/usr/bin/python3"
    } else {
        "python3"
    }
}

fn extract_snapshot_python() -> String {
    let script = fs::read_to_string(repo_root().join("scripts/stranger-test.sh")).expect("read");
    let start = script.find("\"$PY\" -B -c '\n").expect("python start");
    let body = script[start..].find('\'').expect("open quote") + start + 1;
    let end = script[body..].find('\'').expect("close quote") + body;
    script[body..end].to_owned()
}

fn py_sha256(path: &Path) -> String {
    let code =
        "import hashlib,sys;print(hashlib.sha256(open(sys.argv[1],'rb').read()).hexdigest())";
    let out = Command::new(python_bin())
        .args(["-B", "-c", code])
        .arg(path)
        .output()
        .expect("py");
    assert!(out.status.success());
    String::from_utf8(out.stdout)
        .expect("utf8")
        .trim()
        .to_owned()
}

#[test]
fn help_text_names_replaced_script_and_retirement() {
    let top = String::from_utf8_lossy(&xtask(["--help"]).stdout).into_owned();
    assert!(top.contains("stranger-snapshot"), "{top}");
    let snap = String::from_utf8_lossy(&xtask(["stranger-snapshot", "--help"]).stdout).into_owned();
    assert!(
        snap.contains("scripts/stranger-test.sh") && snap.contains("full parity"),
        "{snap}"
    );
}

#[test]
fn stranger_snapshot_matches_script_byte_for_byte() {
    let tmp = TempDir::new("hp-snap-eq");
    let home = tmp.0.join("home");
    write_file(&home.join("empty.bin"), b"");
    write_file(&home.join("abc.txt"), b"abc");
    write_file(&home.join("pad55.bin"), &[b'a'; 55]);
    write_file(&home.join("pad56.bin"), &[b'b'; 56]);
    write_file(&home.join("pad64.bin"), &[b'c'; 64]);
    write_file(&home.join("pad65.bin"), &[b'd'; 65]);
    write_file(&home.join("bad.bin"), &[0xff, 0xfe, 0x00, 0x80, 0xc3, 0x28]);
    write_file(&home.join("sub/atlas/keep.txt"), b"nested stays\n");
    write_file(&home.join("atlas/ignored.txt"), b"excluded\n");
    #[cfg(unix)]
    {
        fs::set_permissions(home.join("abc.txt"), fs::Permissions::from_mode(0o600))
            .expect("chmod");
        fs::set_permissions(home.join("sub"), fs::Permissions::from_mode(0o750)).expect("chmod");
    }

    let old = Command::new(python_bin())
        .args(["-B", "-c", &extract_snapshot_python()])
        .arg(&home)
        .output()
        .expect("py");
    let new = xtask([OsStr::new("stranger-snapshot"), home.as_os_str()]);
    assert_eq!((old.status.code(), new.status.code()), (Some(0), Some(0)));
    assert_eq!(new.stdout, old.stdout);

    let custom = xtask([
        OsStr::new("stranger-snapshot"),
        home.as_os_str(),
        OsStr::new("--exclude-dir"),
        OsStr::new("sub"),
    ]);
    let ct = String::from_utf8_lossy(&custom.stdout);
    assert!(
        ct.contains("atlas/ignored.txt") && !ct.contains("sub/atlas/keep.txt"),
        "{ct}"
    );

    #[cfg(unix)]
    {
        // Unlike Python os.walk, stranger-snapshot fails closed on unreadable dirs.
        let locked = home.join("locked");
        fs::create_dir(&locked).expect("mkdir locked");
        fs::set_permissions(&locked, fs::Permissions::from_mode(0o075)).expect("chmod 0o075");
        let denied = xtask([OsStr::new("stranger-snapshot"), home.as_os_str()]);
        fs::set_permissions(&locked, fs::Permissions::from_mode(0o755)).expect("restore");
        assert_eq!(denied.status.code(), Some(1));
        assert!(String::from_utf8_lossy(&denied.stderr).contains("Permission denied"));
    }
}

#[test]
fn stranger_snapshot_diff_detects_added_removed_changed() {
    let tmp = TempDir::new("hp-snap-diff");
    let home = tmp.0.join("home");
    write_file(&home.join("keep.txt"), b"same\n");
    write_file(&home.join("drop.txt"), b"bye\n");
    write_file(&home.join("edit.txt"), b"v1\n");

    let s1 = tmp.0.join("s1.txt");
    write_file(
        &s1,
        &xtask([OsStr::new("stranger-snapshot"), home.as_os_str()]).stdout,
    );
    let same = xtask([
        OsStr::new("stranger-snapshot"),
        OsStr::new("--diff"),
        s1.as_os_str(),
        s1.as_os_str(),
    ]);
    assert_eq!(same.status.code(), Some(0));
    assert!(same.stdout.is_empty());

    fs::remove_file(home.join("drop.txt")).expect("rm");
    write_file(&home.join("edit.txt"), b"v2\n");
    write_file(&home.join("added.txt"), b"new\n");
    let s2 = tmp.0.join("s2.txt");
    write_file(
        &s2,
        &xtask([OsStr::new("stranger-snapshot"), home.as_os_str()]).stdout,
    );
    let diff = xtask([
        OsStr::new("stranger-snapshot"),
        OsStr::new("--diff"),
        s1.as_os_str(),
        s2.as_os_str(),
    ]);
    assert_eq!(diff.status.code(), Some(1));
    let dt = String::from_utf8_lossy(&diff.stdout);
    assert!(dt.contains("removed:") && dt.contains("drop.txt"), "{dt}");
    assert!(dt.contains("added:") && dt.contains("added.txt"), "{dt}");
    assert!(dt.contains("changed:") && dt.contains("edit.txt"), "{dt}");
}

#[test]
fn stranger_snapshot_adversarial_huge_bad_bytes_and_symlink() {
    let tmp = TempDir::new("hp-snap-adv");
    let home = tmp.0.join("home");
    let secret = tmp.0.join("secret.txt");
    write_file(&secret, b"TOP_SECRET_VALUE");
    let secret_hash = py_sha256(&secret);

    let mut data = vec![0u8; 2 * 1024 * 1024 + 137];
    let mut state: u64 = 0x1234_5678_9abc_def0;
    for b in &mut data {
        state = state.wrapping_mul(6364136223846793005).wrapping_add(1);
        *b = (state >> 56) as u8;
    }
    let huge = home.join("huge.bin");
    write_file(&huge, &data);
    let huge_hash = py_sha256(&huge);
    let bad = home.join("bad-content.bin");
    write_file(&bad, &[0xfe, 0xff, 0x00, 0x80, 0xc3, 0x28]);
    let bad_hash = py_sha256(&bad);

    #[cfg(unix)]
    let created_bad_name = {
        // macOS APFS rejects non-UTF-8 filenames with EILSEQ (92); Linux ext4/tmpfs accepts them.
        let ok = match fs::write(
            home.join(OsStr::from_bytes(b"bad-\xff-\xfe.bin")),
            [0xfe, 0xff],
        ) {
            Ok(()) => true,
            Err(e) if e.raw_os_error() == Some(92) => false,
            Err(e) => panic!("bad name fixture: {e}"),
        };
        symlink(&secret, home.join("escape-link")).expect("symlink");
        ok
    };
    #[cfg(not(unix))]
    let created_bad_name = false;

    let out = xtask([OsStr::new("stranger-snapshot"), home.as_os_str()]);
    assert_eq!(
        out.status.code(),
        Some(0),
        "{}",
        String::from_utf8_lossy(&out.stderr)
    );
    let text = String::from_utf8_lossy(&out.stdout);
    assert!(
        text.contains(&huge_hash) && text.contains(&bad_hash),
        "{text}"
    );
    assert!(!text.contains(&secret_hash), "symlink target read!\n{text}");
    #[cfg(unix)]
    assert!(text.contains("escape-link symlink"), "{text}");
    if created_bad_name {
        assert!(out.stdout.windows(4).any(|w| w == b"\xff-\xfe."));
    }
}

#[test]
fn broken_pipe_and_missing_paths_exit_cleanly() {
    let tmp = TempDir::new("hp-snap-pipe");
    let tree = tmp.0.join("many");
    for i in 0..1200 {
        write_file(
            &tree.join(format!(
                "subdir-{i:04}-padding-to-overflow-pipe-cleanly/f-{i:04}.txt"
            )),
            b"x\n",
        );
    }
    let mut child = Command::new(XTASK)
        .arg("stranger-snapshot")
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
    let miss_snap = xtask([OsStr::new("stranger-snapshot"), missing.as_os_str()]);
    assert_eq!(miss_snap.status.code(), Some(2));
    assert!(String::from_utf8_lossy(&miss_snap.stderr).contains("cannot access"));
    let miss_diff = xtask([
        OsStr::new("stranger-snapshot"),
        OsStr::new("--diff"),
        missing.as_os_str(),
        missing.as_os_str(),
    ]);
    assert_eq!(miss_diff.status.code(), Some(2));
    assert!(String::from_utf8_lossy(&miss_diff.stderr).contains("cannot read"));

    let empty = xtask(["stranger-snapshot", ""]);
    assert_eq!(empty.status.code(), Some(2));
    assert!(String::from_utf8_lossy(&empty.stderr).contains("empty home path"));

    let nl_home = tmp.0.join("nl-home");
    write_file(&nl_home.join("bad\nname"), b"x\n");
    let nl = xtask([OsStr::new("stranger-snapshot"), nl_home.as_os_str()]);
    assert_eq!(nl.status.code(), Some(1));
    assert!(String::from_utf8_lossy(&nl.stderr).contains("newline"));
}

#[cfg(unix)]
#[test]
fn stranger_snapshot_tracks_symlink_targets_and_rejects_target_newlines() {
    let tmp = TempDir::new("hp-snap-sym");
    let home = tmp.0.join("home");
    let t1 = tmp.0.join("t1");
    let t2 = tmp.0.join("t2");
    write_file(&t1, b"one\n");
    write_file(&t2, b"two\n");
    fs::create_dir_all(&home).expect("mkdir home");
    let link = home.join("ptr");
    symlink(&t1, &link).expect("symlink t1");

    let diff_pair = |a: &Path, b: &Path| {
        xtask([
            OsStr::new("stranger-snapshot"),
            OsStr::new("--diff"),
            a.as_os_str(),
            b.as_os_str(),
        ])
    };
    let snap = |name: &str| {
        let out = xtask([OsStr::new("stranger-snapshot"), home.as_os_str()]);
        assert_eq!(
            out.status.code(),
            Some(0),
            "{}",
            String::from_utf8_lossy(&out.stderr)
        );
        let p = tmp.0.join(name);
        write_file(&p, &out.stdout);
        (p, String::from_utf8_lossy(&out.stdout).into_owned())
    };

    // 1. Target changed (t1 -> t2): detected as changed, not removed + added.
    let (s1, txt1) = snap("s1.txt");
    assert!(txt1.contains("ptr symlink "), "{txt1}");
    assert!(txt1.contains("t1"), "{txt1}");
    fs::remove_file(&link).expect("rm link");
    symlink(&t2, &link).expect("symlink t2");
    let (s2, _) = snap("s2.txt");
    let d1 = diff_pair(&s1, &s2);
    let d1_text = String::from_utf8_lossy(&d1.stdout);
    assert_eq!(d1.status.code(), Some(1), "{d1_text}");
    assert!(
        d1_text.contains("changed:")
            && !d1_text.contains("removed:")
            && !d1_text.contains("added:"),
        "{d1_text}"
    );

    // 2. Ambiguous target text with spaces, " symlink 0o755", and fake " -> x (len=1)".
    fs::remove_file(&link).expect("rm link");
    symlink("a symlink 0o755 -> x (len=1) b", &link).expect("symlink tricky 1");
    let (s3, _) = snap("s3.txt");
    fs::remove_file(&link).expect("rm link");
    symlink("c symlink 0o755 -> x (len=1) d", &link).expect("symlink tricky 2");
    let (s4, _) = snap("s4.txt");
    let d2 = diff_pair(&s3, &s4);
    let d2_text = String::from_utf8_lossy(&d2.stdout);
    assert_eq!(d2.status.code(), Some(1), "{d2_text}");
    assert!(
        d2_text.contains("changed:")
            && !d2_text.contains("removed:")
            && !d2_text.contains("added:"),
        "{d2_text}"
    );

    // 3. Dangling symlink target change (nope1 -> nope2).
    fs::remove_file(&link).expect("rm link");
    symlink("nope1", &link).expect("symlink nope1");
    let (s5, txt5) = snap("s5.txt");
    assert!(txt5.contains("nope1"), "{txt5}");
    fs::remove_file(&link).expect("rm link");
    symlink("nope2", &link).expect("symlink nope2");
    let (s6, _) = snap("s6.txt");
    let d3 = diff_pair(&s5, &s6);
    let d3_text = String::from_utf8_lossy(&d3.stdout);
    assert_eq!(d3.status.code(), Some(1), "{d3_text}");
    assert!(
        d3_text.contains("changed:")
            && !d3_text.contains("removed:")
            && !d3_text.contains("added:"),
        "{d3_text}"
    );

    // 4. Symlink to a folder is recorded with target and never walked into.
    let real_dir = tmp.0.join("real-dir");
    write_file(&real_dir.join("inside.txt"), b"hidden\n");
    fs::remove_file(&link).expect("rm link");
    symlink(&real_dir, home.join("dir-link")).expect("symlink dir");
    let (_, txt_dir) = snap("s-dir.txt");
    assert!(txt_dir.contains("dir-link symlink "), "{txt_dir}");
    assert!(txt_dir.contains("real-dir"), "{txt_dir}");
    assert!(!txt_dir.contains("dir-link/inside.txt"), "{txt_dir}");

    // 5. Symlink target containing a newline is refused with exit 1.
    symlink("bad\ntarget", home.join("nl-link")).expect("symlink newline");
    let nl_res = xtask([OsStr::new("stranger-snapshot"), home.as_os_str()]);
    assert_eq!(nl_res.status.code(), Some(1));
    assert!(String::from_utf8_lossy(&nl_res.stderr).contains("newline"));
}
