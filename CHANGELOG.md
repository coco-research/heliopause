# Changelog

All notable changes to Heliopause are documented in this file.

## [Unreleased]

## 1.0.0

- One-command POSIX installer (`install.sh`) with tag-pinned clone, Xcode Command Line Tools checks, and `heliopause` / `atlas` launchers.
- Sample company on first open (`Acme Studio` via the Welcome screen and `heliopause up --demo`) with process-level mode switching, SVG favicon, and no writes to your own setup.
- Working inline Send a test message composer and idempotent first-run echo routed through the role queue so the setup check and Now counts match.
- `heliopause` command and package rename while keeping `atlas` working, `heliopause --version` / `-V` (and `atlas --version` / `-V`), clean-lab initialization on first `heliopause up`, legacy `~/.atlas` compatibility banner, and safe `heliopause migrate`.
- Credential redaction and environment key denylist / newline guard in the harness, and Cursor Builder role-brief isolation so builder-only sessions do not receive lead first-run context.
- Sample-mode and composer reliability follow-ups: preserving composer drafts and role selection across poll redraws, atomic first-run echo and test-message writes, install-safe offline restart command, mode-switch timeout recovery, and marker-checked sample folder cleanup.
- Owner-only permissions (`0600`/`0700`) for Heliopause-created lab files, scripts, and folders while leaving other tools' files untouched, loopback-only CLI requests with redirect blocking, and hardened session-start hooks.
- Relicensed from MIT to Apache-2.0, with contributor guide, bug report template, and test instructions.

## [0.7.3]

- Signed release archive.
