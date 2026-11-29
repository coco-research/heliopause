# Changelog

All notable changes to Heliopause are documented in this file.

## [Unreleased]

- Relicensed from MIT to Apache-2.0.
- One-command POSIX installer (`install.sh`) with tag-pinned clone, Xcode Command Line Tools checks, and `heliopause` / `atlas` launchers.
- `heliopause --version` / `-V` (and `atlas --version` / `-V`).
- `heliopause up` initializes an absent or empty lab folder (`0700`) on first run and runs the echo check once, while leaving existing labs and non-empty foreign folders untouched.
- Package renamed to `heliopause` in `pyproject.toml`, exposing both `heliopause` and `atlas` console scripts.
- Added contributor guide, bug report template, and test instructions.

## [0.7.3]

- Signed release archive.
