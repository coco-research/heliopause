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
        ok(unsafe { fchmod(self.0, mode as c_uint) }).map(|_| ())
    }
}
impl Drop for OwnedDirFd {
    fn drop(&mut self) {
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

pub(crate) fn open_root(path: &Path) -> io::Result<OwnedDirFd> {
    let p = cstr(path.as_os_str().as_bytes())?;
    ok(unsafe { open(p.as_ptr(), O_RDONLY | O_DIRECTORY | O_CLOEXEC) }).map(OwnedDirFd)
}

fn openat_nf(dir: &OwnedDirFd, name: &str, flags: c_int, mode: Option<u32>) -> io::Result<RawFd> {
    let n = cstr(name.as_bytes())?;
    let fl = flags | O_NOFOLLOW | O_CLOEXEC;
    ok(match mode {
        Some(m) => unsafe { openat(dir.0, n.as_ptr(), fl, m as c_uint) },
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
    openat_nf(dir, name, flags, mode).map(|fd| unsafe { File::from_raw_fd(fd) })
}

pub(crate) fn mkdirat_dir(dir: &OwnedDirFd, name: &str, mode: u32) -> io::Result<()> {
    let n = cstr(name.as_bytes())?;
    ok(unsafe { mkdirat(dir.0, n.as_ptr(), mode as c_uint) }).map(|_| ())
}

pub(crate) fn fchmod_file(file: &File, mode: u32) -> io::Result<()> {
    file.set_permissions(Permissions::from_mode(mode))
}

pub(crate) fn linkat_nf(od: &OwnedDirFd, on: &str, nd: &OwnedDirFd, nn: &str) -> io::Result<()> {
    let (co, cn) = (cstr(on.as_bytes())?, cstr(nn.as_bytes())?);
    ok(unsafe { linkat(od.0, co.as_ptr(), nd.0, cn.as_ptr(), 0) }).map(|_| ())
}

pub(crate) fn renameat_e(od: &OwnedDirFd, on: &str, nd: &OwnedDirFd, nn: &str) -> io::Result<()> {
    let (co, cn) = (cstr(on.as_bytes())?, cstr(nn.as_bytes())?);
    ok(unsafe { renameat(od.0, co.as_ptr(), nd.0, cn.as_ptr()) }).map(|_| ())
}

pub(crate) fn unlinkat_e(dir: &OwnedDirFd, name: &str, is_dir: bool) -> io::Result<()> {
    let n = cstr(name.as_bytes())?;
    ok(unsafe { unlinkat(dir.0, n.as_ptr(), if is_dir { AT_REMOVEDIR } else { 0 }) }).map(|_| ())
}

pub(crate) fn is_no_link(err: &io::Error) -> bool {
    err.raw_os_error().is_some_and(|c| NO_LINK.contains(&c))
}
