from __future__ import annotations

import argparse, atexit, copy, errno, http.client, importlib.util, json, os, shutil, signal, socket, stat, sys
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from atlas import labfs, paths

_NEED = 200 * 1024 * 1024
_SAMPLE_CLEANUP_PATHS: list[Path] = []
_SKIP_SAMPLE_CLEANUP = False
_ORIG_EXEC: tuple[list[str], str | None] | None = None
_TIGHTEN_MARKER = ".atlas/modes-tightened"
_TIGHTEN_ROOT_FILES = (
    "atlas.json",
    "CLAUDE.md",
    "START-HERE.md",
    "BUS.md",
    "board.md",
    "feed.md",
    "AGENTS-snippet.md",
    "claude-hooks.json",
)
_TIGHTEN_DIRS = (
    ("bin", 0o700),
    (".atlas", 0o600),
    (".heliopause", 0o600),
    ("inbox", 0o600),
    ("outbox", 0o600),
    ("done", 0o600),
    ("queue", 0o600),
    ("nodes", 0o600),
    ("decisions", 0o600),
    ("briefs", 0o600),
    ("backups", 0o600),
    ("logs", 0o600),
)


def tighten_old_lab(lab: Path) -> bool:
    """Tighten Heliopause-created paths in an existing lab once to owner-only modes (0600/0700)."""
    try:
        st = labfs.lstat(lab, _TIGHTEN_MARKER)
        if st is not None and stat.S_ISREG(st.st_mode) and st.st_nlink == 1:
            return False
    except labfs.Refused:
        return labfs.tighten_lab(lab, _TIGHTEN_ROOT_FILES, _TIGHTEN_DIRS) > 0
    changed = labfs.tighten_lab(lab, _TIGHTEN_ROOT_FILES, _TIGHTEN_DIRS)
    if changed:
        try:
            labfs.write(lab, _TIGHTEN_MARKER, b"1\n", 0o600)
        except OSError:
            pass
    return changed > 0


def set_orig_exec(argv: list[str], atlas_lab: str | None) -> None:
    global _ORIG_EXEC
    if _ORIG_EXEC is None:
        _ORIG_EXEC = (list(argv), atlas_lab)

def get_orig_exec() -> tuple[list[str], str | None] | None:
    return _ORIG_EXEC

def prepare_sample_dir() -> Path:
    """Create a throwaway heliopause-sample-* folder and fill it with demo/acme."""
    path = Path(__file__).resolve().parent.parent / "scripts" / "demo_serve.py"
    spec = importlib.util.spec_from_file_location("atlas_demo_serve", path)
    if spec is None or spec.loader is None:
        raise OSError(errno.ENOENT, "demo_serve.py not found", str(path))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    sample_dir = labfs.make_sample_dir()
    try:
        mod.prepare(sample_dir)
        labfs.write(sample_dir, ".heliopause-sample", b"1\n", 0o600)
    except (OSError, SystemExit):
        try:
            labfs.remove_sample_dir(sample_dir)
        except OSError:
            pass
        raise
    return sample_dir

def skip_sample_cleanup() -> None:
    global _SKIP_SAMPLE_CLEANUP
    _SKIP_SAMPLE_CLEANUP = True

def _cleanup_samples() -> None:
    if _SKIP_SAMPLE_CLEANUP:
        return
    for folder in list(_SAMPLE_CLEANUP_PATHS):
        try:
            labfs.remove_sample_dir(folder)
        except OSError:
            pass
    _SAMPLE_CLEANUP_PATHS.clear()

def _register_sample_cleanup(sample_dir: Path) -> None:
    if not _SAMPLE_CLEANUP_PATHS:
        atexit.register(_cleanup_samples)
        for sig in (signal.SIGTERM, signal.SIGINT):
            try:
                signal.signal(sig, lambda s, _f: (_cleanup_samples(), sys.exit(128 + s)))
            except (OSError, ValueError):
                pass
    if sample_dir not in _SAMPLE_CLEANUP_PATHS:
        _SAMPLE_CLEANUP_PATHS.append(sample_dir)

def _lab_dir(raw: str | None, prog: str = "atlas") -> Path:
    path = paths.lab_dir(raw)
    path = path if path.is_absolute() else path.resolve()
    labfs.refuse_lab(path, prog)
    return path

def _commands(lab: Path) -> set:
    """This lab's hook commands in settings.json (the scripts live in ~/.atlas/hooks, not in the lab)."""
    from atlas.hooks import hook_commands

    return set(hook_commands(lab))

def _all_commands(lab: Path) -> set:
    """Current and pre-move (DIR/bin/...) commands: uninstall removes both."""
    from atlas.hooks import old_commands

    return _commands(lab) | old_commands(lab)

def _kept(lab: Path) -> Path:
    return Path(str(lab) + ".decisions-kept")

def _has_decisions(lab: Path) -> bool:
    folder = lab / "decisions"
    return folder.is_dir() and any(folder.iterdir())

def _stamp(lab: Path) -> str:
    try:
        data = json.loads((lab / "atlas.json").read_text(encoding="utf-8"))
        now = datetime.now(ZoneInfo(data["tz"]))
    except (OSError, UnicodeError, json.JSONDecodeError, KeyError, ValueError, TypeError):
        now = datetime.now().astimezone()
    return now.strftime("%Y-%m-%d %H:%M")

def _board(lab: Path, line: str) -> None:
    # labfs: a board.md that is a symlink or hard link (planted by an agent) is refused, never appended through.
    labfs.append(lab, "board.md", (line + "\n").encode("utf-8"), 0o600, make_dirs=False)

def board_line(lab: Path, text: str) -> None:
    """Append "<stamp> · text" to DIR/board.md (one line, at most 4000 characters)."""
    one = " ".join(str(text).splitlines())[:4000]
    _board(lab, f"{_stamp(lab)} · {one}")

def echo_job(lab: Path) -> bool:
    from atlas import roles

    if roles.echo_once(lab, "factory", roles.ECHO_SUMMARY) is None:
        return False
    stamp = _stamp(lab)
    _board(lab, f"{stamp} · Worker · working · Echo job started")
    _board(lab, f"{stamp} · Worker · done · Echo job delivered")
    return True

def _port_arg(value: str) -> int:
    try:
        port = int(value)
    except ValueError:
        raise argparse.ArgumentTypeError(f"port must be an integer between 0 and 65535, got {value!r}") from None
    if not 0 <= port <= 65535:
        raise argparse.ArgumentTypeError(f"port must be between 0 and 65535, got {port}")
    return port

def _parser(prog: str, port: bool = False, removing: bool = False, demo: bool = False) -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog=prog)
    parser.add_argument("--lab", default=None, help="lab folder (default: ~/heliopause-lab, or an existing ~/atlas-lab)")
    if port:
        parser.add_argument("--port", type=_port_arg, default=4300)
    if demo:
        parser.add_argument("--demo", action="store_true", help="open the Acme Studio sample company in a throwaway folder")
        parser.add_argument("--sample-dir", default=None, help=argparse.SUPPRESS)
    if removing:
        parser.add_argument("--yes", action="store_true")
        parser.add_argument("--delete-decisions", action="store_true")
    return parser

def up(argv: list[str] | None = None) -> int:
    args = _parser("atlas up", port=True, demo=True).parse_args(argv)
    if args.demo and (args.lab or args.sample_dir):
        print("atlas up: --demo cannot be combined with --lab or --sample-dir", file=sys.stderr)
        raise SystemExit(2)
    if args.demo or args.sample_dir:
        if args.demo:
            try:
                sample_dir = prepare_sample_dir()
            except (OSError, SystemExit) as err:
                print(f"atlas up: could not prepare sample company: {err}", file=sys.stderr)
                raise SystemExit(1) from None
        else:
            sample_dir = Path(args.sample_dir).expanduser()
            if (
                sample_dir.is_symlink()
                or not sample_dir.is_dir()
                or not sample_dir.name.startswith("heliopause-sample-")
                or not (sample_dir / "atlas.json").is_file()
            ):
                print(f"atlas up: invalid sample folder: {sample_dir}", file=sys.stderr)
                raise SystemExit(2)
        if args.demo or (sample_dir / ".heliopause-sample").is_file():
            _register_sample_cleanup(sample_dir)
        os.environ["ATLAS_LAB"] = str(sample_dir)
        from atlas.__main__ import main

        main(["--lab", str(sample_dir), "--root", str(sample_dir), "--port", str(args.port), "--sample-dir", str(sample_dir)])
        return 0
    lab = _lab_dir(args.lab, "atlas up")
    created = False
    if not (lab / "atlas.json").is_file():
        from atlas import init

        if not init._fresh(lab):
            print(f"atlas up: run atlas init first ({lab / 'atlas.json'} not found)", file=sys.stderr)
            raise SystemExit(2)
        try:
            labfs.makedirs(lab.parent, lab.name, 0o700)
            if not init._fresh(lab):
                print(f"atlas up: run atlas init first ({lab / 'atlas.json'} not found)", file=sys.stderr)
                raise SystemExit(2)
            labfs.chmod(lab.parent, lab.name, 0o700, folder=True)
            init.ensure(lab)
        except OSError as err:
            print(f"atlas up: {lab}: {err}", file=sys.stderr)
            raise SystemExit(1) from None
        print(f"Created {lab}. Nothing outside it changed.", flush=True)
        created = True
    legacy_existing = not created and (
        (lab / ".atlas").exists() or paths.is_legacy_layout()["legacy"]
    )
    if not created:
        tighten_old_lab(lab)
    if not legacy_existing:
        try:
            echo_job(lab)
        except OSError as err:
            # A planted link stops only the demo job; nothing is written through it, and the board still starts.
            print(f"atlas up: echo job skipped: {err}", file=sys.stderr)
    # WHY: collect reads ATLAS_LAB once, at import, so it must be set before atlas.__main__ loads.
    # --root is the lab too, so the write token lives in the lab and nothing lands in ~.
    os.environ["ATLAS_LAB"] = str(lab)
    try:
        from atlas.__main__ import main
    except Exception as err:
        if type(err).__name__ != "LabConfigError":
            raise
        print(err, file=sys.stderr)
        raise SystemExit(2) from None
    main(["--lab", str(lab), "--root", str(lab), "--port", str(args.port)])
    return 0

def _ok(name: str, good: bool, fix: str) -> bool:
    print(f"{name}: ok" if good else f"{name}: FIX: {fix}")
    return good

def _port_ok(port: int) -> bool:
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.settimeout(1)
    try:
        err = sock.connect_ex(("127.0.0.1", port))
    except OSError:
        return False
    finally:
        sock.close()
    if err == errno.ECONNREFUSED:
        return True
    if err != 0:
        return False
    try:
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=1)
        conn.request("GET", "/api/state")
        resp = conn.getresponse()
        good = resp.status == 200
        resp.read()
        conn.close()
        return good
    except (OSError, http.client.HTTPException):
        return False

def _registered() -> set:
    path = Path.home() / ".claude" / "settings.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
    except (OSError, UnicodeError, json.JSONDecodeError):
        return set()
    found, hooks = set(), data.get("hooks") if isinstance(data, dict) else None
    if isinstance(hooks, dict):
        for groups in hooks.values():
            if not isinstance(groups, list):
                continue
            for group in groups:
                if not isinstance(group, dict) or not isinstance(group.get("hooks"), list):
                    continue
                found.update(h.get("command") for h in group["hooks"] if isinstance(h, dict))
    return found

def _hooks_ok(lab: Path) -> bool:
    return _commands(lab) <= _registered()

def _hooks_old(lab: Path) -> bool:
    from atlas.hooks import old_commands

    return bool(old_commands(lab) & _registered())

def _plugin_hosts(lab: Path) -> list[str]:
    from atlas import connect, plugin

    hosts = list(plugin._installed())
    try:
        if lab.is_dir() and connect.is_connected("cursor", lab) and "cursor" not in hosts:
            hosts.append("cursor")
    except (OSError, ValueError, labfs.Refused):
        pass
    return hosts

def doctor(argv: list[str] | None = None) -> int:
    from atlas import plugin_install_cmd

    args = _parser("atlas doctor", port=True).parse_args(argv)
    lab = _lab_dir(args.lab)
    bad = not _ok("python", sys.version_info >= (3, 9), "install Python 3.9 or newer")
    try:
        # Importing collect can itself raise LabConfigError when ATLAS_LAB names a broken lab.
        from atlas.collect import load_lab
        load_lab(lab)
        good, fix = True, ""
    except Exception as err:
        if type(err).__name__ != "LabConfigError":
            raise
        good, fix = False, str(err)
    bad += not _ok("lab", good, fix)
    board, feed = lab / "board.md", lab / "bin" / "feed-append"
    bad += not _ok("board", board.is_file() and os.access(board, os.W_OK), f"create a writable {board}")
    bad += not _ok("feed-append", feed.is_file() and os.access(feed, os.X_OK), f"make {feed} executable")
    bad += not _ok("port", _port_ok(args.port), f"free 127.0.0.1:{args.port} or serve GET /api/state there")
    if _hooks_ok(lab):
        print("hooks: ok")
    elif _hooks_old(lab):
        print("hooks: FIX: the hook scripts are still in the lab, where agents can edit them: run atlas hooks to move them")
    else:
        hosts = _plugin_hosts(lab)
        if hosts:
            print(f"hooks: ok (plugin: {', '.join(hosts)})")
        else:
            print(f"hooks: not connected (optional: {plugin_install_cmd('claude')})")
    from atlas.memory import available as _memory_available, installed as _memory_installed

    lite = _memory_installed(lab)

    if lite and _memory_available():
        from atlas.memory import home_tools_ok as _tools_ok, tools_dir as _tools_dir

        if _tools_ok():
            print("memory: ok (lite installed)")
        else:
            print(f"memory: FIX: the recall hook's tools are not in {_tools_dir()} (owner-only): run atlas memory")
    elif lite:
        print("memory: ok (lite installed)")
    elif _memory_available():
        print("memory: not installed (optional: atlas memory)")
    else:
        print("memory: not included in this build")
    target = lab if lab.exists() else lab.parent
    try:
        room = shutil.disk_usage(target).free >= _NEED
    except OSError:
        room = False
    bad += not _ok("disk", room, f"free at least 200 MB under {lab}")
    return 1 if bad else 0

def _strip(data: dict, commands: set) -> dict:
    new = copy.deepcopy(data)
    hooks = new.get("hooks")
    if not isinstance(hooks, dict):
        return new
    for event, groups in list(hooks.items()):
        if not isinstance(groups, list):
            continue
        kept_groups = []
        for group in groups:
            if not isinstance(group, dict) or not isinstance(group.get("hooks"), list):
                kept_groups.append(group)
                continue
            kept = [h for h in group["hooks"] if not (isinstance(h, dict) and h.get("command") in commands)]
            if not kept:
                continue
            if len(kept) != len(group["hooks"]):
                group = dict(group)
                group["hooks"] = kept
            kept_groups.append(group)
        if kept_groups:
            hooks[event] = kept_groups
        else:
            del hooks[event]
    if not hooks:
        new.pop("hooks", None)
    return new

def _unhook(lab: Path) -> bool:
    """Remove our hook entries (current and pre-move). False when settings.json exists but cannot be read safely."""
    settings_path = Path.home() / ".claude" / "settings.json"
    try:
        root, rel = labfs.home(".claude/settings.json", lab=lab)
        raw = labfs.read(root, rel)
    except OSError as err:
        print(f"atlas uninstall: left {settings_path} unchanged ({err})", file=sys.stderr)
        return False
    if raw is None:
        return True
    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeError, json.JSONDecodeError) as err:
        print(f"atlas uninstall: left {settings_path} unchanged ({err})", file=sys.stderr)
        return False
    if not isinstance(data, dict):
        print(f"atlas uninstall: left {settings_path} unchanged (not an object)", file=sys.stderr)
        return False
    new = _strip(data, _all_commands(lab))
    if new == data:
        return True
    text = (json.dumps(new, indent=2) + "\n").encode("utf-8")
    # ponytail: names sort in time order. Backups live in the lab, which agents can write: each is read through
    # labfs (no link, no hard link) and used only as a signal. The bytes written are always ours, at 0600.
    backups = []
    try:
        if labfs.check(lab, "backups", folder=True):
            backups = sorted(path.name for path in (lab / "backups").glob("settings.json.*"))
    except labfs.Refused:
        backups = []
    if backups:
        try:
            saved = json.loads((labfs.read(lab, f"backups/{backups[-1]}") or b"").decode("utf-8"))
        except (OSError, UnicodeError, json.JSONDecodeError):
            saved = None
        if saved == new:
            labfs.write(root, rel, text, 0o600)
            return True
    created = False
    try:
        created = labfs.lstat(lab, "backups/created-settings") is not None
    except labfs.Refused:
        pass
    if new == {} and not backups and rel == ".claude/settings.json":
        labfs.unlink(root, rel)
        if created:
            labfs.rmdir(root, ".claude")
        return True
    labfs.write(root, rel, text)
    return True

def _drop_hook_scripts(lab: Path) -> None:
    """Remove this lab's scripts from ~/.atlas/hooks (and the folder when it is left empty)."""
    from atlas.hooks import hook_rels, hooks_dir

    # Both config folders: an install made before a migrate lives in ~/.atlas/hooks.
    cfgs = list(dict.fromkeys((paths.config_rel(), paths.LEGACY_CONFIG, paths.CONFIG)))
    for rel in [r for cfg in cfgs for r in hook_rels(lab, cfg)]:
        try:
            root, name = labfs.home(rel, lab=lab)
            if labfs.unlink(root, name):
                print(f"removed {Path.home() / rel}")
        except OSError as err:
            print(f"atlas uninstall: left {Path.home() / rel} ({err})", file=sys.stderr)
    # Only empty folders go: ~/.atlas also holds the adopt pointer and the plugin copy when those are in use.
    for cfg in cfgs:
        try:
            root, _name = labfs.home(hook_rels(lab, cfg)[0], lab=lab)
        except OSError:
            continue
        if labfs.rmdir(root, hooks_dir(cfg)):
            labfs.rmdir(root, cfg)

def _confirm(yes: bool) -> bool:
    if yes:
        return True
    if not sys.stdin.isatty():
        print("re-run with --yes to uninstall")
        return False
    try:
        answer = input("Uninstall Heliopause? [y/N] ").strip().lower()
    except (EOFError, KeyboardInterrupt):
        return False
    return answer in ("y", "yes")

def uninstall(argv: list[str] | None = None) -> int:
    args = _parser("atlas uninstall", removing=True).parse_args(argv)
    lab = _lab_dir(args.lab); kept = _kept(lab)
    # WHY: uninstall deletes a folder. Only one atlas init made, never home or anything above it.
    home = Path.home().resolve()
    real = lab.resolve()
    if real == home or real in home.parents or not (lab / "atlas.json").is_file() or not (lab / "BUS.md").is_file():
        print(f"atlas uninstall: {lab} is not a Heliopause lab folder (needs atlas.json and BUS.md, and must not be your home or above it)", file=sys.stderr)
        raise SystemExit(2)
    print(f"plan: remove Heliopause hooks for {lab} from {Path.home() / '.claude' / 'settings.json'}")
    from atlas.hooks import hook_rels

    for rel in [r for cfg in (paths.config_rel(), paths.LEGACY_CONFIG) for r in hook_rels(lab, cfg)]:
        if os.path.lexists(Path.home() / rel):
            print(f"plan: delete {Path.home() / rel}")
    if _has_decisions(lab) and not args.delete_decisions:
        print(f"plan: move {lab / 'decisions'} to {kept}")
    print(f"plan: delete {lab}")
    if not _confirm(args.yes):
        return 0
    if _has_decisions(lab) and not args.delete_decisions and kept.exists():
        print(f"atlas uninstall: {kept} already exists", file=sys.stderr)
        raise SystemExit(1)
    if not _unhook(lab):
        print("atlas uninstall: fix or remove the Heliopause hooks in ~/.claude/settings.json first; nothing was deleted", file=sys.stderr)
        raise SystemExit(1)
    _drop_hook_scripts(lab)
    moved = _has_decisions(lab) and not args.delete_decisions
    if moved:
        source = lab / "decisions"
        if not stat.S_ISDIR(os.lstat(source).st_mode):
            print(f"atlas uninstall: {source} is not a real folder (a link?); nothing was moved or deleted. Move it yourself, or re-run with --delete-decisions", file=sys.stderr)
            raise SystemExit(1)
        # A rename moves the folder entry itself and never writes through a link (tests/fs_guard_allow.txt).
        try:
            os.rename(source, kept)
        except OSError as err:
            if err.errno != errno.EXDEV:
                raise
            # Another filesystem: copy with links kept as links (never followed), then remove the original.
            shutil.move(str(source), str(kept))
    if real.is_dir():
        shutil.rmtree(real)
        if lab.is_symlink():
            lab.unlink()
    elif lab.exists():
        print(f"atlas uninstall: {lab} is not a directory", file=sys.stderr)
        raise SystemExit(1)
    if moved:
        print(f"kept decisions at {kept}")
    return 0
