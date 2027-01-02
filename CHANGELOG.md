# Changelog

All notable changes to Heliopause are documented in this file.

## [Unreleased]

## 1.0.1

- Ship `scripts/demo_serve.py` inside the release zip so Sample Company works when installed from a release archive.
- Validate `--port` (`0`–`65535`) before creating the lab folder and print the root page URL (`http://127.0.0.1:<port>/`) on startup.
- Include the target path in `adopt` filesystem error messages.
- Make `install.sh` finish messaging OS-neutral and resolve `shellcheck` warnings.
- Update README and INSTALL status badge (`early preview`), pre-publish download instructions, and privacy/network wording.
- Add `heliopause loop` (`init`, `seal`, `score`, `found`, `run`) local held-out scoring and evidence commands.
- Add initial zero-dependency Rust `crates/heliopause-fs` workspace crate (fail-closed `openat`/`O_NOFOLLOW` filesystem boundary, path resolution, and credential scrubbing) alongside the Python runtime.
- Distinguish a running server with no attached lab folder from a stopped server on the Now view, require check-in cards for seat status (`No check-in yet`), and support optional read-only message snapshots.
- Use exact `"Nothing connected yet"` empty-state copy with a `"Connect a tool"` action on the Now view.
- Correct documented lab and config paths (`~/heliopause-lab`, `~/.heliopause`), current view names, install confirmation notes, and non-clobbering managed-machine profile setup (`set -C`).
- Clarify that `plugin install --host claude` writes nothing before confirmation.
- Keep tightening remaining lab and project folder permissions even when one entry fails.
- Share the start-command builder across views with quoted folder paths.
- Refine status counts and controls for a calmer layout.
- Exclude Rust workspace files from Python release zips.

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
