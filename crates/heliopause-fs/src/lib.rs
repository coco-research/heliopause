// SPDX-License-Identifier: Apache-2.0
//! Audited filesystem boundary for Heliopause (`labfs`, `paths`, and `scrub` Rust port).
//!
//! Folders open step-by-step via `O_DIRECTORY | O_NOFOLLOW | O_CLOEXEC`. Regular files open
//! with `O_NOFOLLOW` and fail closed on symlinks, non-regular entries, or `st_nlink > 1`.
//! New files default to `0600`; created folders default to exact `0700`.

pub mod paths;
pub mod scrub;
mod sys;

use std::fmt;
use std::fs::{self, File, Metadata};
use std::io::{self, Read, Write};
use std::os::unix::fs::MetadataExt;
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicU64, Ordering};
use std::time::{SystemTime, UNIX_EPOCH};

pub const DEFAULT_FILE_MODE: u32 = 0o600;
pub const DEFAULT_DIR_MODE: u32 = 0o700;
pub const DEFAULT_READ_CAP: u64 = 64 << 20;

static TMP_SEQ: AtomicU64 = AtomicU64::new(0);

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum WriteOutcome {
    Created,
    Replaced,
}

#[derive(Debug)]
pub enum FsError {
    Refused { path: String, why: String },
    Io { path: String, source: io::Error },
}

impl FsError {
    pub fn refused(path: impl Into<String>, why: impl Into<String>) -> Self {
        Self::Refused {
            path: path.into(),
            why: why.into(),
        }
    }
    pub fn io(path: impl Into<String>, source: io::Error) -> Self {
        Self::Io {
            path: path.into(),
            source,
        }
    }
    pub fn is_refused(&self) -> bool {
        matches!(self, Self::Refused { .. })
    }
    pub fn io_kind(&self) -> Option<io::ErrorKind> {
        match self {
            Self::Io { source, .. } => Some(source.kind()),
            Self::Refused { .. } => None,
        }
    }
}

impl fmt::Display for FsError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            Self::Refused { path, why } => write!(f, "refusing {path}: {why}"),
            Self::Io { path, source } => write!(f, "{path}: {source}"),
        }
    }
}
impl std::error::Error for FsError {
    fn source(&self) -> Option<&(dyn std::error::Error + 'static)> {
        match self {
            Self::Io { source, .. } => Some(source),
            Self::Refused { .. } => None,
        }
    }
}

trait IoAt<T> {
    fn at(self, path: &str) -> Result<T, FsError>;
}
impl<T> IoAt<T> for io::Result<T> {
    fn at(self, path: &str) -> Result<T, FsError> {
        self.map_err(|e| FsError::io(path, e))
    }
}

struct TmpCleanup<'a> {
    dfd: &'a sys::OwnedDirFd,
    name: String,
    active: bool,
}
impl Drop for TmpCleanup<'_> {
    fn drop(&mut self) {
        if self.active {
            let _ = sys::unlinkat_e(self.dfd, &self.name, false);
        }
    }
}

/// Validate and split a relative path inside `root` (refuses empty, absolute, `.`, `..`, `\`, NUL).
pub fn parts_of(rel: &str) -> Result<Vec<&str>, FsError> {
    if rel.is_empty() || rel.starts_with('/') || rel.contains('\\') || rel.contains('\0') {
        return Err(FsError::refused(rel, "not a path inside the root"));
    }
    let parts: Vec<&str> = rel.split('/').collect();
    if parts
        .iter()
        .any(|p| p.is_empty() || *p == "." || *p == "..")
    {
        return Err(FsError::refused(rel, "not a plain path inside the root"));
    }
    Ok(parts)
}

fn kind_err(shown: &str, kind: io::ErrorKind, msg: &str) -> FsError {
    FsError::io(shown, io::Error::new(kind, msg))
}

fn resolve_root(
    root: &Path,
    create: bool,
    mode: u32,
) -> Result<(PathBuf, sys::OwnedDirFd), FsError> {
    let lbl = root.display().to_string();
    let created = create && !root.is_dir();
    if created {
        fs::create_dir_all(root).at(&lbl)?;
    }
    let base = fs::canonicalize(root).at(&lbl)?;
    let fd = sys::open_root(&base).at(&lbl)?;
    if created {
        fd.fchmod(mode & 0o777).at(&lbl)?;
    }
    Ok((base, fd))
}

fn shown_path(base: &Path, parts: &[&str]) -> String {
    parts
        .iter()
        .fold(base.to_path_buf(), |mut p, s| {
            p.push(s);
            p
        })
        .display()
        .to_string()
}

fn map_dir_err(err: io::Error, shown: &str, part: &str) -> FsError {
    match err.raw_os_error() {
        Some(sys::ELOOP) => FsError::refused(shown, format!("{part}/ is a symlink")),
        Some(sys::ENOTDIR) => FsError::refused(shown, format!("{part} is not a folder")),
        _ => FsError::io(shown, err),
    }
}

fn map_file_err(err: io::Error, shown: &str) -> FsError {
    if err.raw_os_error() == Some(sys::ELOOP) {
        FsError::refused(shown, "it is a symlink")
    } else {
        FsError::io(shown, err)
    }
}

fn open_dirs(
    mut fd: sys::OwnedDirFd,
    parts: &[&str],
    create: bool,
    shown: &str,
    mode: u32,
    mut made: Option<&mut Vec<String>>,
) -> Result<sys::OwnedDirFd, FsError> {
    for (i, part) in parts.iter().enumerate() {
        let mut fresh = false;
        fd = match sys::openat_dir(&fd, part) {
            Ok(nfd) => nfd,
            Err(err) if err.kind() == io::ErrorKind::NotFound && create => {
                match sys::mkdirat_dir(&fd, part, mode) {
                    Ok(()) => fresh = true,
                    Err(e) if e.kind() == io::ErrorKind::AlreadyExists => {}
                    Err(e) => return Err(FsError::io(shown, e)),
                }
                sys::openat_dir(&fd, part).map_err(|e| map_dir_err(e, shown, part))?
            }
            Err(err) => return Err(map_dir_err(err, shown, part)),
        };
        if fresh {
            if (mode & 0o077) == 0 {
                fd.fchmod(mode).at(shown)?;
            }
            if let Some(ref mut log) = made {
                log.push(parts[..=i].join("/"));
            }
        }
    }
    Ok(fd)
}

fn open_parent<'a>(
    root: &Path,
    parts: &[&'a str],
    create: bool,
) -> Result<(sys::OwnedDirFd, &'a str, String), FsError> {
    let (base, root_fd) = resolve_root(root, create, DEFAULT_DIR_MODE)?;
    let shown = shown_path(&base, parts);
    let dfd = open_dirs(
        root_fd,
        &parts[..parts.len() - 1],
        create,
        &shown,
        DEFAULT_DIR_MODE,
        None,
    )?;
    Ok((dfd, parts[parts.len() - 1], shown))
}

fn check_regular(meta: &Metadata, shown: &str) -> Result<(), FsError> {
    if meta.file_type().is_symlink() {
        Err(FsError::refused(shown, "it is a symlink"))
    } else if !meta.file_type().is_file() {
        Err(FsError::refused(shown, "it is not a regular file"))
    } else if meta.nlink() > 1 {
        Err(FsError::refused(
            shown,
            format!("it has {} hard links", meta.nlink()),
        ))
    } else {
        Ok(())
    }
}

fn open_ro(
    dfd: &sys::OwnedDirFd,
    name: &str,
    shown: &str,
) -> Result<Option<(File, Metadata)>, FsError> {
    match sys::openat_file(dfd, name, sys::O_RDONLY | sys::O_NONBLOCK, None) {
        Ok(f) => {
            let meta = f.metadata().at(shown)?;
            Ok(Some((f, meta)))
        }
        Err(e) if e.kind() == io::ErrorKind::NotFound => Ok(None),
        Err(e) => Err(map_file_err(e, shown)),
    }
}

pub fn makedirs(root: &Path, rel: &str, mode: u32) -> Result<Vec<String>, FsError> {
    let parts = parts_of(rel)?;
    let (base, root_fd) = resolve_root(root, true, mode)?;
    let shown = shown_path(&base, &parts);
    let mut made = Vec::new();
    let _ = open_dirs(root_fd, &parts, true, &shown, mode, Some(&mut made))?;
    Ok(made)
}

pub fn check(root: &Path, rel: &str, folder: bool) -> Result<bool, FsError> {
    let parts = parts_of(rel)?;
    let (base, root_fd) = match resolve_root(root, false, DEFAULT_DIR_MODE) {
        Ok(b) => b,
        Err(e) if e.io_kind() == Some(io::ErrorKind::NotFound) => return Ok(false),
        Err(e) => return Err(e),
    };
    let shown = shown_path(&base, &parts);
    let dirs = if folder {
        &parts[..]
    } else {
        &parts[..parts.len() - 1]
    };
    let dfd = match open_dirs(root_fd, dirs, false, &shown, DEFAULT_DIR_MODE, None) {
        Ok(fd) => fd,
        Err(e) if e.io_kind() == Some(io::ErrorKind::NotFound) => return Ok(false),
        Err(e) => return Err(e),
    };
    if folder {
        return Ok(true);
    }
    match open_ro(&dfd, parts[parts.len() - 1], &shown)? {
        None => Ok(false),
        Some((_, meta)) => {
            check_regular(&meta, &shown)?;
            Ok(true)
        }
    }
}

pub fn read(root: &Path, rel: &str, cap: u64) -> Result<Option<Vec<u8>>, FsError> {
    let parts = parts_of(rel)?;
    let (dfd, name, shown) = match open_parent(root, &parts, false) {
        Ok(t) => t,
        Err(e) if e.io_kind() == Some(io::ErrorKind::NotFound) => return Ok(None),
        Err(e) => return Err(e),
    };
    let Some((mut file, meta)) = open_ro(&dfd, name, &shown)? else {
        return Ok(None);
    };
    check_regular(&meta, &shown)?;
    if meta.len() > cap {
        return Err(FsError::refused(
            &shown,
            format!("it is larger than {cap} bytes"),
        ));
    }
    let cap_hint = usize::try_from(meta.len()).unwrap_or(0);
    let (mut out, mut buf, mut total) = (Vec::with_capacity(cap_hint), [0u8; 64 * 1024], 0u64);
    loop {
        let n = file.read(&mut buf).at(&shown)?;
        if n == 0 {
            return Ok(Some(out));
        }
        total = total.saturating_add(n as u64);
        if total > cap {
            return Err(FsError::refused(
                &shown,
                format!("it is larger than {cap} bytes"),
            ));
        }
        out.extend_from_slice(&buf[..n]);
    }
}

fn next_tmp() -> String {
    let ns = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|d| d.as_nanos() as u64)
        .unwrap_or(0);
    format!(
        ".hp-tmp.{}.{ns:x}.{:x}",
        std::process::id(),
        TMP_SEQ.fetch_add(1, Ordering::Relaxed)
    )
}

fn create_direct(
    dfd: &sys::OwnedDirFd,
    name: &str,
    data: &[u8],
    mode: u32,
    shown: &str,
) -> Result<(), FsError> {
    let fl = sys::O_WRONLY | sys::O_CREAT | sys::O_EXCL;
    let mut f = sys::openat_file(dfd, name, fl, Some(DEFAULT_FILE_MODE)).map_err(|e| {
        if e.kind() == io::ErrorKind::AlreadyExists {
            FsError::refused(shown, "something appeared at this path while writing")
        } else {
            FsError::io(shown, e)
        }
    })?;
    let res = f
        .write_all(data)
        .and_then(|_| sys::fchmod_file(&f, mode))
        .and_then(|_| f.sync_all())
        .at(shown);
    if res.is_err() {
        let _ = sys::unlinkat_e(dfd, name, false);
    }
    res
}

pub fn write(
    root: &Path,
    rel: &str,
    data: &[u8],
    mode: Option<u32>,
    new_only: bool,
) -> Result<WriteOutcome, FsError> {
    let parts = parts_of(rel)?;
    let (dfd, name, shown) = open_parent(root, &parts, true)?;
    let (target_mode, replacing) = match open_ro(&dfd, name, &shown)? {
        Some((_, meta)) => {
            check_regular(&meta, &shown)?;
            if new_only {
                return Err(kind_err(
                    &shown,
                    io::ErrorKind::AlreadyExists,
                    "file already exists",
                ));
            }
            (mode.unwrap_or(meta.mode() & 0o777), true)
        }
        None => (mode.unwrap_or(DEFAULT_FILE_MODE), false),
    };
    let fl = sys::O_WRONLY | sys::O_CREAT | sys::O_EXCL;
    let (tmp_name, mut file) = (0..16)
        .find_map(|_| {
            let cand = next_tmp();
            match sys::openat_file(&dfd, &cand, fl, Some(DEFAULT_FILE_MODE)) {
                Ok(f) => Some(Ok((cand, f))),
                Err(e) if e.kind() == io::ErrorKind::AlreadyExists => None,
                Err(e) => Some(Err(FsError::io(&shown, e))),
            }
        })
        .unwrap_or_else(|| {
            Err(kind_err(
                &shown,
                io::ErrorKind::AlreadyExists,
                "temp collision",
            ))
        })?;
    let mut guard = TmpCleanup {
        dfd: &dfd,
        name: tmp_name,
        active: true,
    };
    file.write_all(data).at(&shown)?;
    sys::fchmod_file(&file, target_mode).at(&shown)?;
    file.sync_all().at(&shown)?;
    drop(file);

    if replacing {
        if let Some((_, meta)) = open_ro(&dfd, name, &shown)? {
            check_regular(&meta, &shown)?;
        }
        sys::renameat_e(&dfd, &guard.name, &dfd, name).at(&shown)?;
        guard.active = false;
        Ok(WriteOutcome::Replaced)
    } else {
        match sys::linkat_nf(&dfd, &guard.name, &dfd, name) {
            Ok(()) => Ok(WriteOutcome::Created),
            Err(e) if e.kind() == io::ErrorKind::AlreadyExists => Err(FsError::refused(
                &shown,
                "something appeared at this path while writing",
            )),
            Err(e) if sys::is_no_link(&e) => {
                create_direct(&dfd, name, data, target_mode, &shown)?;
                Ok(WriteOutcome::Created)
            }
            Err(e) => Err(FsError::io(&shown, e)),
        }
    }
}

pub fn append(root: &Path, rel: &str, data: &[u8], mode: u32) -> Result<(), FsError> {
    let parts = parts_of(rel)?;
    let (dfd, name, shown) = open_parent(root, &parts, true)?;
    let fl = sys::O_WRONLY | sys::O_APPEND | sys::O_NONBLOCK;
    let (mut file, created) =
        match sys::openat_file(&dfd, name, fl | sys::O_CREAT | sys::O_EXCL, Some(mode)) {
            Ok(f) => (f, true),
            Err(e) if e.kind() == io::ErrorKind::AlreadyExists => (
                sys::openat_file(&dfd, name, fl, None).map_err(|e| map_file_err(e, &shown))?,
                false,
            ),
            Err(e) => return Err(map_file_err(e, &shown)),
        };
    let meta = file.metadata().at(&shown)?;
    check_regular(&meta, &shown)?;
    if created && (mode & 0o077) == 0 {
        sys::fchmod_file(&file, mode).at(&shown)?;
    }
    file.write_all(data).at(&shown)
}

pub fn unlink(root: &Path, rel: &str) -> Result<(), FsError> {
    let parts = parts_of(rel)?;
    let (dfd, name, shown) = open_parent(root, &parts, false)?;
    let (_, meta) = open_ro(&dfd, name, &shown)?
        .ok_or_else(|| kind_err(&shown, io::ErrorKind::NotFound, "not found"))?;
    check_regular(&meta, &shown)?;
    sys::unlinkat_e(&dfd, name, false).at(&shown)
}

pub fn rmdir(root: &Path, rel: &str) -> Result<(), FsError> {
    let parts = parts_of(rel)?;
    let (dfd, name, shown) = open_parent(root, &parts, false)?;
    let _ = sys::openat_dir(&dfd, name).map_err(|e| map_dir_err(e, &shown, name))?;
    sys::unlinkat_e(&dfd, name, true).at(&shown)
}

fn rollback_dst(dfd: &sys::OwnedDirFd, dname: &str, dshown: &str, err: FsError) -> FsError {
    let Some(re) = sys::unlinkat_e(dfd, dname, false).err() else {
        return err;
    };
    let note = format!("rollback unlink of {dshown} failed: {re}");
    match err {
        FsError::Refused { path, why } => FsError::refused(path, format!("{why}; {note}")),
        FsError::Io { path, source } => FsError::io(
            path,
            io::Error::new(source.kind(), format!("{source}; {note}")),
        ),
    }
}

fn finish_noreplace_link(
    src: (&sys::OwnedDirFd, &str, &str, &Metadata),
    dst: (&sys::OwnedDirFd, &str, &str),
) -> Result<(), FsError> {
    let (sfd, sname, sshown, smeta) = src;
    let (dfd, dname, dshown) = dst;
    // POSIX has no portable fd-based non-replace rename, so linkat_nf resolves `sname` by name.
    // Re-open `dname` with O_NOFOLLOW (caller holds `_sfile` open to pin its inode) and confirm
    // it is a regular file with the same `(dev, ino)` and `nlink <= 2` before unlinking `sname`.
    // Remaining window: a local writer racing in these dirs between linkat_nf, this check,
    // rollback unlink, and unlinking `sname` can still swap names by path.
    let changed = || FsError::refused(sshown, "source changed during rename");
    let (_dfile, dm) = match open_ro(dfd, dname, dshown) {
        Ok(Some(pair)) => pair,
        Ok(None) => return Err(changed()),
        Err(FsError::Refused { .. }) => return Err(rollback_dst(dfd, dname, dshown, changed())),
        Err(e) => return Err(rollback_dst(dfd, dname, dshown, e)),
    };
    let same = !dm.file_type().is_symlink()
        && dm.file_type().is_file()
        && (dm.dev(), dm.ino()) == (smeta.dev(), smeta.ino())
        && dm.nlink() <= 2;
    if !same {
        return Err(rollback_dst(dfd, dname, dshown, changed()));
    }
    sys::unlinkat_e(sfd, sname, false)
        .map_err(|e| rollback_dst(dfd, dname, dshown, FsError::io(sshown, e)))
}

pub fn rename(root: &Path, src: &str, dst: &str, replace: bool) -> Result<(), FsError> {
    let (sparts, dparts) = (parts_of(src)?, parts_of(dst)?);
    let (sfd, sname, sshown) = open_parent(root, &sparts, false)?;
    let (dfd, dname, dshown) = open_parent(root, &dparts, false)?;
    let (_sfile, smeta) = open_ro(&sfd, sname, &sshown)?
        .ok_or_else(|| kind_err(&sshown, io::ErrorKind::NotFound, "not found"))?;
    check_regular(&smeta, &sshown)?;
    if !replace {
        sys::linkat_nf(&sfd, sname, &dfd, dname).at(&dshown)?;
        return finish_noreplace_link((&sfd, sname, &sshown, &smeta), (&dfd, dname, &dshown));
    }
    match open_ro(&dfd, dname, &dshown)? {
        None => {}
        Some((_, dm)) if dm.is_dir() => return Err(FsError::refused(&dshown, "it is a folder")),
        Some((_, dm)) => check_regular(&dm, &dshown)?,
    }
    sys::renameat_e(&sfd, sname, &dfd, dname).at(&dshown)
}

pub fn chmod(root: &Path, rel: &str, mode: u32, folder: bool) -> Result<(), FsError> {
    let parts = parts_of(rel)?;
    if folder {
        let (base, root_fd) = resolve_root(root, false, DEFAULT_DIR_MODE)?;
        let shown = shown_path(&base, &parts);
        open_dirs(root_fd, &parts, false, &shown, DEFAULT_DIR_MODE, None)?
            .fchmod(mode)
            .at(&shown)
    } else {
        let (dfd, name, shown) = open_parent(root, &parts, false)?;
        let (file, meta) = open_ro(&dfd, name, &shown)?
            .ok_or_else(|| kind_err(&shown, io::ErrorKind::NotFound, "not found"))?;
        check_regular(&meta, &shown)?;
        sys::fchmod_file(&file, mode).at(&shown)
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::os::unix::fs::symlink;

    #[test]
    fn noreplace_recheck_and_rollback_paths() {
        let p = std::env::temp_dir().join(format!(
            "hp-ren-{}-{}",
            std::process::id(),
            TMP_SEQ.fetch_add(1, Ordering::Relaxed)
        ));
        let _ = fs::remove_dir_all(&p);
        fs::create_dir_all(&p).unwrap();
        struct Guard(PathBuf);
        impl Drop for Guard {
            fn drop(&mut self) {
                let _ = fs::remove_dir_all(&self.0);
            }
        }
        let _g = Guard(p.clone());
        let dfd = sys::open_root(&p).unwrap();
        let (sp, dp, tp) = (p.join("src"), p.join("dst"), p.join("target"));
        fs::write(&sp, b"orig").unwrap();
        fs::write(&tp, b"keep").unwrap();
        let smeta = fs::symlink_metadata(&sp).unwrap();
        let (ss, ds) = (sp.display().to_string(), dp.display().to_string());
        let call = || finish_noreplace_link((&dfd, "src", &ss, &smeta), (&dfd, "dst", &ds));
        for case in ["mismatch", "symlink", "missing", "extra"] {
            let _ = (fs::remove_file(&dp), fs::remove_file(p.join("extra")));
            match case {
                "mismatch" => fs::write(&dp, b"other").unwrap(),
                "symlink" => symlink(&tp, &dp).unwrap(),
                "extra" => {
                    fs::hard_link(&sp, &dp).unwrap();
                    fs::hard_link(&sp, p.join("extra")).unwrap();
                }
                _ => {}
            }
            assert!(call().unwrap_err().is_refused(), "{case}");
            assert_eq!(fs::read(&sp).unwrap(), b"orig", "{case} altered src");
            assert!(fs::symlink_metadata(&dp).is_err(), "{case} kept dst");
        }
        assert_eq!(fs::read(&tp).unwrap(), b"keep");
        fs::create_dir(&dp).unwrap();
        let k = io::ErrorKind::PermissionDenied;
        let err = call().unwrap_err();
        let io_err = rollback_dst(&dfd, "dst", &ds, FsError::io(&ss, k.into()));
        assert!(err.is_refused() && err.to_string().contains("rollback unlink of"));
        assert_eq!(io_err.io_kind(), Some(k));
        assert!(io_err.to_string().contains("rollback unlink of"));
    }
}
