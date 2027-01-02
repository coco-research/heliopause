// SPDX-License-Identifier: Apache-2.0
// Zero-dep POSIX openat/O_NOFOLLOW syscall layer for heliopause-fs.
// ponytail: ceiling = macOS + Linux (x86_64/aarch64) zero-dep POSIX shim; upgrade path = add audited libc crate in NOTICE/THIRD-PARTY-NOTICES when widening OS targets.

#[cfg(not(unix))]
compile_error!("heliopause-fs requires a Unix target with POSIX openat and O_NOFOLLOW");

use std::ffi::{c_char, c_int, c_uint, CString};
use std::fs::{File, Permissions};
use std::io;
use std::os::unix::ffi::OsStrExt;
use std::os::unix::fs::PermissionsExt;
use std::os::unix::io::{FromRawFd, RawFd};
use std::path::Path;

pub(crate) const O_RDONLY: c_int = 0;
pub(crate) const O_WRONLY: c_int = 1;
pub(crate) const ENOTDIR: i32 = 20;

#[cfg(target_os = "macos")]
mod os {
    use std::ffi::c_int;
    pub(crate) const O_NONBLOCK: c_int = 0x0004;
    pub(crate) const O_APPEND: c_int = 0x0008;
    pub(crate) const O_NOFOLLOW: c_int = 0x0100;
    pub(crate) const O_CREAT: c_int = 0x0200;
    pub(crate) const O_EXCL: c_int = 0x0800;
    pub(crate) const O_DIRECTORY: c_int = 0x0010_0000;
    pub(crate) const O_CLOEXEC: c_int = 0x0100_0000;
    pub(crate) const AT_REMOVEDIR: c_int = 0x0080;
    pub(crate) const ELOOP: i32 = 62;
    pub(crate) const NO_LINK: &[i32] = &[1, 18, 31, 45, 78];
}

#[cfg(target_os = "linux")]
mod os {
    use std::ffi::c_int;
    pub(crate) const O_CREAT: c_int = 0o100;
    pub(crate) const O_EXCL: c_int = 0o200;
    pub(crate) const O_APPEND: c_int = 0o2000;
    pub(crate) const O_NONBLOCK: c_int = 0o4000;
    pub(crate) const O_CLOEXEC: c_int = 0o2000000;
    pub(crate) const AT_REMOVEDIR: c_int = 0x0200;
    pub(crate) const ELOOP: i32 = 40;
    pub(crate) const NO_LINK: &[i32] = &[1, 18, 31, 38, 95];
    #[cfg(target_arch = "x86_64")]
    pub(crate) const O_DIRECTORY: c_int = 0o200000;
    #[cfg(target_arch = "x86_64")]
    pub(crate) const O_NOFOLLOW: c_int = 0o400000;
    // Linux arch/arm64/include/uapi/asm/fcntl.h (intentionally != asm-generic/x86_64):
    // O_DIRECTORY is 040000 (not 0200000) and O_NOFOLLOW is 0100000 (not 0400000).
    #[cfg(target_arch = "aarch64")]
    pub(crate) const O_DIRECTORY: c_int = 0o40000;
    #[cfg(target_arch = "aarch64")]
    pub(crate) const O_NOFOLLOW: c_int = 0o100000;
}

pub(crate) use os::*;

extern "C" {
    fn open(path: *const c_char, oflag: c_int, ...) -> c_int;
    fn openat(dirfd: c_int, path: *const c_char, oflag: c_int, ...) -> c_int;
    fn mkdirat(dirfd: c_int, path: *const c_char, mode: c_uint) -> c_int;
    fn unlinkat(dirfd: c_int, path: *const c_char, flags: c_int) -> c_int;
    fn renameat(od: c_int, op: *const c_char, nd: c_int, np: *const c_char) -> c_int;
    fn linkat(od: c_int, op: *const c_char, nd: c_int, np: *const c_char, flags: c_int) -> c_int;
    fn fchmod(fd: c_int, mode: c_uint) -> c_int;
    fn close(fd: c_int) -> c_int;
}

pub(crate) struct OwnedDirFd(RawFd);
impl OwnedDirFd {
    pub(crate) fn fchmod(&self, mode: u32) -> io::Result<()> {
        // SAFETY: self.0 is a live, exclusively owned directory fd.
        ok(unsafe { fchmod(self.0, mode as c_uint) }).map(|_| ())
    }
}
impl Drop for OwnedDirFd {
    fn drop(&mut self) {
        // SAFETY: self.0 is uniquely owned by this value and closed exactly once on drop.
        unsafe { close(self.0) };
    }
}

fn ok(rc: c_int) -> io::Result<c_int> {
    if rc < 0 {
        Err(io::Error::last_os_error())
    } else {
        Ok(rc)
    }
}

fn cstr(b: &[u8]) -> io::Result<CString> {
    CString::new(b).map_err(|_| io::Error::new(io::ErrorKind::InvalidInput, "NUL in path"))
}

fn validate_component(name: &str) -> io::Result<CString> {
    if name.is_empty() || name == "." || name == ".." || name.contains('/') || name.contains('\0') {
        return Err(io::Error::new(
            io::ErrorKind::InvalidInput,
            "invalid path component",
        ));
    }
    cstr(name.as_bytes())
}

pub(crate) fn open_root(path: &Path) -> io::Result<OwnedDirFd> {
    let p = cstr(path.as_os_str().as_bytes())?;
    // SAFETY: p is a valid NUL-terminated CString and O_CREAT is not set.
    ok(unsafe { open(p.as_ptr(), O_RDONLY | O_DIRECTORY | O_CLOEXEC) }).map(OwnedDirFd)
}

fn openat_nf(dir: &OwnedDirFd, name: &str, flags: c_int, mode: Option<u32>) -> io::Result<RawFd> {
    let n = validate_component(name)?;
    if (flags & O_CREAT) != 0 && mode.is_none() {
        return Err(io::Error::new(
            io::ErrorKind::InvalidInput,
            "openat with O_CREAT requires mode",
        ));
    }
    let fl = flags | O_NOFOLLOW | O_CLOEXEC;
    ok(match mode {
        // SAFETY: dir.0 is live, n is NUL-terminated, and mode is passed as c_uint.
        Some(m) => unsafe { openat(dir.0, n.as_ptr(), fl, m as c_uint) },
        // SAFETY: dir.0 is live, n is NUL-terminated, and O_CREAT is absent (checked above).
        None => unsafe { openat(dir.0, n.as_ptr(), fl) },
    })
}

pub(crate) fn openat_dir(dir: &OwnedDirFd, name: &str) -> io::Result<OwnedDirFd> {
    openat_nf(dir, name, O_RDONLY | O_DIRECTORY, None).map(OwnedDirFd)
}

pub(crate) fn openat_file(
    dir: &OwnedDirFd,
    name: &str,
    flags: c_int,
    mode: Option<u32>,
) -> io::Result<File> {
    // SAFETY: openat_nf returned a freshly opened, exclusively owned fd from the kernel.
    openat_nf(dir, name, flags, mode).map(|fd| unsafe { File::from_raw_fd(fd) })
}

pub(crate) fn mkdirat_dir(dir: &OwnedDirFd, name: &str, mode: u32) -> io::Result<()> {
    let n = validate_component(name)?;
    // SAFETY: dir.0 is a live owned fd and n is a valid NUL-terminated CString.
    ok(unsafe { mkdirat(dir.0, n.as_ptr(), mode as c_uint) }).map(|_| ())
}

pub(crate) fn fchmod_file(file: &File, mode: u32) -> io::Result<()> {
    file.set_permissions(Permissions::from_mode(mode))
}

pub(crate) fn linkat_nf(od: &OwnedDirFd, on: &str, nd: &OwnedDirFd, nn: &str) -> io::Result<()> {
    let (co, cn) = (validate_component(on)?, validate_component(nn)?);
    // SAFETY: od.0/nd.0 are live owned fds and co/cn are valid NUL-terminated CStrings.
    ok(unsafe { linkat(od.0, co.as_ptr(), nd.0, cn.as_ptr(), 0) }).map(|_| ())
}

pub(crate) fn renameat_e(od: &OwnedDirFd, on: &str, nd: &OwnedDirFd, nn: &str) -> io::Result<()> {
    let (co, cn) = (validate_component(on)?, validate_component(nn)?);
    // SAFETY: od.0/nd.0 are live owned fds and co/cn are valid NUL-terminated CStrings.
    ok(unsafe { renameat(od.0, co.as_ptr(), nd.0, cn.as_ptr()) }).map(|_| ())
}

pub(crate) fn unlinkat_e(dir: &OwnedDirFd, name: &str, is_dir: bool) -> io::Result<()> {
    let n = validate_component(name)?;
    // SAFETY: dir.0 is a live owned fd and n is a valid NUL-terminated CString.
    ok(unsafe { unlinkat(dir.0, n.as_ptr(), if is_dir { AT_REMOVEDIR } else { 0 }) }).map(|_| ())
}

pub(crate) fn is_no_link(err: &io::Error) -> bool {
    err.raw_os_error().is_some_and(|c| NO_LINK.contains(&c))
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::env;
    use std::fs;
    use std::os::unix::fs::{symlink, MetadataExt};
    use std::path::PathBuf;
    use std::sync::atomic::{AtomicU64, Ordering};

    static SEQ: AtomicU64 = AtomicU64::new(0);

    struct Dir(PathBuf);
    impl Dir {
        fn new(label: &str) -> Self {
            let n = SEQ.fetch_add(1, Ordering::Relaxed);
            let p = env::temp_dir().join(format!("hp-sys-{label}-{}-{n}", std::process::id()));
            let _ = fs::remove_dir_all(&p);
            fs::create_dir_all(&p).expect("create tempdir");
            Self(p)
        }
    }
    impl Drop for Dir {
        fn drop(&mut self) {
            let _ = fs::remove_dir_all(&self.0);
        }
    }

    #[test]
    fn openat_refuses_symlinks_and_enforces_modes() {
        let td = Dir::new("ops");
        let root_path = td.0.join("root");
        let outside = td.0.join("outside.txt");
        fs::create_dir_all(&root_path).unwrap();
        fs::write(&outside, b"outside").unwrap();
        symlink(&outside, root_path.join("sym.txt")).unwrap();
        symlink(&td.0, root_path.join("symdir")).unwrap();

        let root = open_root(&root_path).unwrap();
        root.fchmod(0o700).unwrap();
        assert_eq!(fs::metadata(&root_path).unwrap().mode() & 0o777, 0o700);
        assert_eq!(
            openat_file(&root, "sym.txt", O_RDONLY | O_NONBLOCK, None)
                .unwrap_err()
                .raw_os_error(),
            Some(ELOOP)
        );
        assert!(matches!(
            openat_dir(&root, "symdir")
                .err()
                .and_then(|e| e.raw_os_error()),
            Some(ELOOP | ENOTDIR)
        ));

        mkdirat_dir(&root, "sub", 0o700).unwrap();
        let sub = openat_dir(&root, "sub").unwrap();
        sub.fchmod(0o700).unwrap();
        assert_eq!(
            fs::metadata(root_path.join("sub")).unwrap().mode() & 0o777,
            0o700
        );
        let f = openat_file(&sub, "tmp", O_WRONLY | O_CREAT | O_EXCL, Some(0o600)).unwrap();
        fchmod_file(&f, 0o600).unwrap();
        drop(f);
        assert_eq!(
            fs::metadata(root_path.join("sub/tmp")).unwrap().mode() & 0o777,
            0o600
        );
        linkat_nf(&sub, "tmp", &sub, "linked").unwrap();
        renameat_e(&sub, "linked", &sub, "moved").unwrap();
        unlinkat_e(&sub, "tmp", false).unwrap();
        unlinkat_e(&sub, "moved", false).unwrap();
        unlinkat_e(&root, "sub", true).unwrap();
        assert!(!is_no_link(&io::Error::from_raw_os_error(ELOOP)));
    }

    #[test]
    fn openat_creat_requires_mode() {
        let td = Dir::new("creat-mode");
        let root = open_root(&td.0).unwrap();
        let err = openat_nf(&root, "missing", O_WRONLY | O_CREAT, None).unwrap_err();
        assert_eq!(err.kind(), io::ErrorKind::InvalidInput);
        assert!(!td.0.join("missing").exists());
    }

    #[test]
    fn validate_component_rejects_bad_names() {
        for bad in ["", ".", "..", "a/b", "a\0b"] {
            assert_eq!(
                validate_component(bad).unwrap_err().kind(),
                io::ErrorKind::InvalidInput,
                "expected InvalidInput for {bad:?}"
            );
        }
        assert_eq!(validate_component("ok.txt").unwrap().to_str(), Ok("ok.txt"));
        let td = Dir::new("bad-comp");
        let root = open_root(&td.0).unwrap();
        for res in [
            mkdirat_dir(&root, "..", 0o700),
            linkat_nf(&root, "..", &root, "b"),
            linkat_nf(&root, "a", &root, ".."),
            renameat_e(&root, "..", &root, "b"),
            renameat_e(&root, "a", &root, ".."),
            unlinkat_e(&root, "..", false),
        ] {
            assert_eq!(res.unwrap_err().kind(), io::ErrorKind::InvalidInput);
        }
    }
}
