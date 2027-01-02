<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/brand/heliopause-wordmark-dark.svg">
    <img src="docs/brand/heliopause-wordmark.svg" alt="Heliopause" width="320">
  </picture>
  <br>
  <sub>by Coco Research</sub>
</p>

<p align="center">
  Heliopause organizes your AI tools like a small company, on your own machine.<br>
  See which role is working, what needs you, and what broke.
</p>

<p align="center">
  <img alt="Early preview" src="https://img.shields.io/badge/status-early%20preview-5F5F58?style=flat-square">
  <a href="LICENSE"><img alt="Licence: Apache-2.0" src="https://img.shields.io/badge/licence-Apache--2.0-5F5F58?style=flat-square"></a>
  <img alt="Python 3.9 or newer" src="https://img.shields.io/badge/python-3.9%2B-5F5F58?style=flat-square">
  <img alt="Runs locally" src="https://img.shields.io/badge/runs-127.0.0.1%20only-5F5F58?style=flat-square">
</p>

---

### Install with your agent

On a managed computer? Check its rules before you install, and read INSTALL.md first.

Paste this into Claude Code, Codex, or any coding agent:

```text
Install Heliopause v1.0.1 from https://github.com/coco-research/heliopause by following its INSTALL.md at the v1.0.1 tag.
```

[INSTALL.md](INSTALL.md) tells your agent to show you each step and wait for your yes before it changes anything outside `~/heliopause-lab`.

<picture><source media="(prefers-color-scheme: dark)" srcset="docs/readme/hero-dark.webp"><img src="docs/readme/hero.webp" alt="A transit-style map: ink lines and evenly spaced square stations, with blue dots marking stops"></picture>

<sub>A sample company, not real data. This is an early preview: expect rough edges.</sub>

## What it is

Heliopause by Coco Research gives your AI tools a Lead and roles, like a small company, and one page that shows what they're doing. It runs on your machine and serves `http://127.0.0.1:4300`.

- **Now:** what is waiting on you, what is moving now, and role cards for `HQ`, `Lab`, and `Factory`.
- **Messages:** recent messages and activity across roles.
- **Today:** today's timeline and completed items.
- **Repos:** read-only repository PR and check status when GitHub is enabled in `atlas.json`.
- **A sample company** to explore before pointing Heliopause at your own folders.

## What it isn't

- **Not a cloud service.** There is no account and no Heliopause server. The page is served on `127.0.0.1` only. Heliopause itself makes no network calls except the optional read-only GitHub lookups under Privacy; the AI tools it starts have their own network traffic.
- **Not finished.** This is an early preview. The command is still called `atlas` in this version, and the Python package folder is `atlas/`.

## Quick start

(`atlas` is Heliopause's internal module name.)

Runs on macOS and Linux with `git` and `python3` 3.9 or newer. On a fresh Mac without Xcode Command Line Tools, macOS ships stub shims that fail; run `xcode-select --install`, wait for it to finish, then run the command again. The optional plugin step also needs the Claude Code `claude` command on your PATH.

```bash
git clone --branch v1.0.1 --depth 1 https://github.com/coco-research/heliopause ~/Heliopause
cd ~/Heliopause
python3 -B -m atlas adopt --scan
python3 -B -m atlas adopt --apply --lead-name Ada
python3 -B -m atlas plugin install --host claude
python3 -B -m atlas up
```

`adopt --scan` prints what it found and writes one report file. It reads chat file names, sizes and times only; it never opens a chat. `adopt --apply` prints its plan first and waits for your yes before it writes anything: run it once to see the plan, then again with `--yes` when you agree.

Then open <http://127.0.0.1:4300>. Check the setup with:

```bash
python3 -B -m atlas doctor
```

`hooks: not connected` and `memory: not included in this build` are expected in this version. The plugin carries the hook.

On a managed computer, read option 1 in [INSTALL.md](INSTALL.md) first: open <https://github.com/coco-research/heliopause/releases>, and if `v1.0.1` is listed with its four files, verify them with `SECURITY.md` before unzipping into `~/heliopause-v1.0.1/`; if not listed yet, stop and wait.

## What it reads and writes

Everything below happens only when you run the command. The table says how to undo each one.

Three steps write inside `~/heliopause-lab` without asking: the scan report, the optional profile step, and `atlas up`. Everything outside `~/heliopause-lab` waits for your yes.

Existing installs that already have `~/atlas-lab` or `~/.atlas` keep using them until you run `heliopause migrate --apply --yes`.

In this section, `atlas <command>` means `heliopause <command>` if you used the installer, or `cd ~/Heliopause && python3 -B -m atlas <command>` if you cloned.

**What it reads**
- The folders you point it at.
- Your AI tools' hook and settings files, to list your hooks: `~/.claude/settings.json`, `~/.claude/settings.local.json`, `~/.cursor/hooks.json`, `~/.codex/hooks.json` and `~/.grok/hooks/*.json`. From `~/.claude.json`, `~/.cursor/mcp.json` and your other tools' MCP files it reads only the server names.
- `atlas hooks-list` only reads hook metadata from the home directory (tool, file, event, a short name, ours) and writes nothing. `GET /api/hooks` reads those same home files and, in lab mode, the lab's `.cursor/hooks.json`, and writes nothing. The page's local routes include `GET /api/hooks`, and, in lab mode, `GET /api/roles`.
- `atlas plugin install --host cursor` and `atlas plugin uninstall --host cursor` read `~/heliopause-lab/.cursor/hooks.json` to show you the diff before they change anything.
- When setup looks for your tools: each supported tool's command on your PATH, its app in `/Applications` (on macOS), and its settings folder or file in your home folder (`~/.claude`, `~/.cursor`, `~/.codex`, `~/.grok`, `~/.gemini`, `~/.config/opencode`, `~/.aider.conf.yml`, `~/.copilot`). It only checks that they exist. It doesn't open them.
- The names and sizes of `~/.claude/CLAUDE.md`, the files in `~/.cursor/rules/`, and any `CLAUDE.md` or `AGENTS.md` in your project folders. It does not read what is in them.
- If you turn GitHub on in `~/heliopause-lab/atlas.json` (`"github": {"enabled": true}` plus your `org` and `repos`), it reads their open pull requests and checks through your own `gh` command. It only reads.
- Your Claude Code chat transcripts in `~/.claude/projects/`: only their folder names, file sizes and dates. It never opens them, and no setting changes that.
- It never reads key files (`~/keys`), `~/.secrets` or any `.env`.

**What it writes, and how to undo it**

| Command | Writes | Undo |
|---|---|---|
| `atlas adopt --scan` | One report: `~/heliopause-lab/.atlas/adopt-scan.json`. It creates `~/heliopause-lab` if it isn't there. | Delete that file. |
| `atlas adopt --apply` | In `~/heliopause-lab`: `CLAUDE.md`, `START-HERE.md`, `BUS.md`, `board.md`, `feed.md`, `atlas.json`, `.cursor/rules/atlas.mdc`, `bin/`, `nodes/`, empty work folders, and a backup and undo list in `~/heliopause-lab/.atlas/`. Outside the lab it writes `~/.heliopause/lab`, one line naming your lab. All of this happens only after it shows its plan and you run it again with `--yes`. | `atlas adopt --uninstall`. That keeps the scan report, the backup and any file you edited, so delete `~/heliopause-lab` to remove those. |
| `atlas plugin install --host claude` | Before your yes: nothing (it only prints the two `claude plugin` commands it will run). After your yes: the plugin files in `~/Heliopause/marketplace`; then it runs `claude plugin marketplace add` and `claude plugin install` (Claude Code records the plugin in `~/.claude/settings.json` and `~/.claude/plugins/`); on success, it records `claude` in `~/.heliopause/plugin-hosts`. | `atlas plugin uninstall --host claude` |
| `atlas plugin install --host cursor` | After it shows a diff and you answer y: if `~/heliopause-lab/.cursor/hooks.json` already exists, a copy of it at `~/heliopause-lab/.cursor/hooks.json.heliopause-bak-<time>`; one Heliopause entry per Cursor event in that file (other entries are kept); and one file, `~/Heliopause/connectors/runtime`, holding three local paths (mode 0600). | `atlas plugin uninstall --host cursor` removes exactly those entries and the runtime file. It keeps the backup copy and prints where it is, so delete that copy yourself if you don't need it. |
| `atlas up` | Inside `~/heliopause-lab`: on the first run only, a test job message in `.heliopause/done/factory/` (mode 0600, written straight to the done folder; it never enters a queue) and two lines in `board.md`. Its state (access token, alerts, notification log) goes in `~/heliopause-lab/.atlas/`. While it runs, it also writes these, all inside `~/heliopause-lab`: your role picks go to `~/heliopause-lab/atlas.json`; Approve, Decline and marking a job (and a tool reporting a job's result) write message, lease and lock files (all mode 0600) in `~/heliopause-lab/.heliopause/inbox/<role>/` and `~/heliopause-lab/.heliopause/done/<role>/`; the setup check writes one probe file in `~/heliopause-lab/.heliopause/inbox/factory/` and then deletes it. | Stop it with Ctrl-C, then delete `~/heliopause-lab`. |
| `atlas init` | A new `~/heliopause-lab` (or the folder you give `--dir`) with the lab files, after it asks. | `atlas uninstall`. |
| `atlas hooks` | Two hooks in `~/.claude/settings.json` (SessionStart and UserPromptSubmit), after it shows the change and you say yes. It also writes a backup in `~/heliopause-lab/backups/` and two hook scripts in `~/heliopause-lab/bin/`. You don't need this in this version, because the plugin carries the hook. Grok also runs hooks from this file; in a Grok session Heliopause's hooks only log. | `atlas uninstall`. It also deletes `~/heliopause-lab`. |
| `atlas uninstall` | Takes its hooks out of `~/.claude/settings.json`, moves `~/heliopause-lab/decisions` to `~/heliopause-lab.decisions-kept`, and deletes `~/heliopause-lab`. It asks first. | None. To keep nothing, delete `~/heliopause-lab.decisions-kept`. |
| `atlas adopt --mark FOLDER` | `~/heliopause-lab/projects/<name>/START-HERE.md`, plus a line in `~/heliopause-lab/atlas.json`. | `atlas adopt --unmark FOLDER` |
| `atlas brief --edit --role NAME` | `~/heliopause-lab/briefs/NAME.md`. Then it opens your editor. | `atlas brief --reset --role NAME` |
| `atlas export` | `atlas.lock` in the folder you run it from (or the path you give `--out`). | Delete that file. |

In our tests with the Cursor CLI 2026.10.22, hooks ran from the project's `.cursor/hooks.json` and not from `~/.cursor/hooks.json`, so Heliopause writes them in the lab.

**Handing off work.** `python3 -m harness run --name claude|cursor` and `python3 -m atlas.dispatch` start an AI tool you already have, with a task, only when you run them. That tool sends the work to its own service.

Apart from the `gh` lookups above and the AI tools it starts for you, Heliopause makes no network calls. Its page listens only on `127.0.0.1`.

## Privacy

- The page is served on `127.0.0.1:4300`. Heliopause's own code makes no network calls other than the optional GitHub lookups below.
- If you turn GitHub on in `~/heliopause-lab/atlas.json`, it asks GitHub for the open pull requests and checks of the repos listed there, read-only, through your own `gh` command.
- The server rejects other host headers.
- Heliopause adds no analytics or usage reporting and no remote sync. The AI tools you use with it keep their own model providers and policies.
- It never reads key files, `~/.secrets`, or any `.env`.
- Token-shaped strings are redacted before any text reaches the page.
- A few optional commands can hand a task to an agent tool you already have, only when you run them.

## Run the tests

```bash
python3 -m pip install -e ".[dev]"
python3 -m pytest tests -q
```

Private-name hygiene tests skip automatically when no local list is configured. To enable them locally, set `ATLAS_BANNED_NAMES` to a newline-delimited file (`tests/private_names.py`) or `ATLAS_PRIVATE_WORDS` to a comma-separated list (`tests/test_scrub.py`).

## Uninstall

```bash
cd ~/Heliopause && python3 -B -m atlas plugin uninstall --host claude
cd ~/Heliopause && python3 -B -m atlas adopt --uninstall
```

Then delete the three folders it made: `~/Heliopause`, `~/heliopause-lab`, and `~/.heliopause`. `~/heliopause-lab` holds `.atlas/token`, scan and backup state, and may hold your own work, so move anything you want to keep out of it first. The uninstall commands don't touch your files anywhere else. If you upgraded from a legacy install, also check `~/atlas-lab` and `~/.atlas`.

## Licence

Apache-2.0. Copyright 2026 Coco Research.

Relicensed from MIT to Apache-2.0 from this commit. Earlier releases remain under MIT.

Also from Coco Research: [Coco Super Intelligence](https://github.com/coco-research/coco)
