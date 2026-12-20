// SPDX-License-Identifier: Apache-2.0
//! Audited filesystem boundary for Heliopause (`labfs`, `paths`, and `scrub` Rust port).
//!
//! Folders open step-by-step via `O_DIRECTORY | O_NOFOLLOW | O_CLOEXEC`. Regular files open
//! with `O_NOFOLLOW` and fail closed on symlinks, non-regular entries, or `st_nlink > 1`.
//! New files default to `0600`; created folders default to exact `0700`.

#[allow(dead_code)]
mod sys;

use std::fmt;
use std::fs::{self, File, Metadata};
use std::io;
use std::os::unix::fs::MetadataExt;
use std::path::{Path, PathBuf};

pub const DEFAULT_FILE_MODE: u32 = 0o600;
pub const DEFAULT_DIR_MODE: u32 = 0o700;
pub const DEFAULT_READ_CAP: u64 = 64 << 20;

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
