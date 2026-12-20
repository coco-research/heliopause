// SPDX-License-Identifier: Apache-2.0
//! Audited filesystem boundary for Heliopause (`labfs`, `paths`, and `scrub` Rust port).
//!
//! Folders open step-by-step via `O_DIRECTORY | O_NOFOLLOW | O_CLOEXEC`. Regular files open
//! with `O_NOFOLLOW` and fail closed on symlinks, non-regular entries, or `st_nlink > 1`.
//! New files default to `0600`; created folders default to exact `0700`.

#[allow(dead_code)]
mod sys;
