"""Role-scoped SessionStart context: a Builder-only session never gets the Lead's instructions."""

from __future__ import annotations

import io
import json
import os
import shlex
import shutil
import subprocess
import sys
from pathlib import Path

from atlas import labfs, plugin

ROOT = Path(__file__).resolve().parents[1]
PLUGIN = ROOT / "plugin" / "heliopause"
FIXTURES = ROOT / "tests" / "fixtures" / "hooks"


def _lab(
    tmp_path: Path,
    roles: object = None,
    marked: list[str] | None = None,
    name: str = "lab",
) -> Path:
    lab = tmp_path / name
    lab.mkdir(parents=True, exist_ok=True)
    data: dict[str, object] = {
        "v": 1,
        "owner": "Owner",
        "tz": "UTC",
        "lead": "Ada",
        "nodes": [{"id": "lead", "label": "Lead", "role": "lab"}],
    }
    if roles is not None:
        data["roles"] = roles
    if marked is not None:
        data["marked"] = marked
    (lab / "atlas.json").write_text(json.dumps(data), encoding="utf-8")
    return lab


def _env(lab: Path, home: Path) -> dict[str, str]:
    home.mkdir(parents=True, exist_ok=True)
    env = os.environ.copy()
    for key in ("HELIOPAUSE_LAB", "HELIOPAUSE_HOME", "ATLAS_HOME", "GROK_HOOK_EVENT"):
        env.pop(key, None)
    env["ATLAS_LAB"] = str(lab)
    env["HOME"] = str(home)
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env["PYTHONPATH"] = str(ROOT) + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
    return env


def _hook(payload: object, env: dict[str, str], cwd: Path = PLUGIN) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-B", "-m", "atlas", "hook", "session-start"],
        input=payload if isinstance(payload, str) else json.dumps(payload),
        capture_output=True,
        text=True,
        cwd=str(cwd),
        env=env,
    )


def _cursor_payload(folder: str | Path, plugin_root: str | Path = PLUGIN) -> dict:
    raw = (FIXTURES / "cursor-session.json").read_text(encoding="utf-8")
    return json.loads(raw.replace("__FOLDER__", str(folder)).replace("__PLUGIN__", str(plugin_root)))


def _context(proc: subprocess.CompletedProcess[str]) -> str:
    assert proc.returncode == 0, proc.stderr
    data = json.loads(proc.stdout)
    assert set(data) == {"hookSpecificOutput"}
    block = data["hookSpecificOutput"]
    assert set(block) == {"hookEventName", "additionalContext"}
    assert block["hookEventName"] == "SessionStart"
    text = block["additionalContext"]
    assert isinstance(text, str) and len(text) < plugin._CONTEXT_MAX
    return text


def test_ac1_builder_only_cursor_gets_no_context(tmp_path: Path) -> None:
    lab = _lab(tmp_path, roles={"lab": "claude-code", "factory": ["cursor"]})
    env = _env(lab, tmp_path / "home")
    proc = _hook(_cursor_payload(lab), env)
    assert proc.returncode == 0 and proc.stdout == ""


def test_cursor_workspace_roots_without_cursor_version_is_silent(tmp_path: Path) -> None:
    lab = _lab(tmp_path, roles={"lab": "claude-code", "factory": ["cursor"]})
    env = _env(lab, tmp_path / "home")
    payload = {"hook_event_name": "sessionStart", "workspace_roots": [str(lab)]}
    proc = _hook(payload, env)
    assert proc.returncode == 0 and proc.stdout == ""


def test_cursor_version_without_workspace_roots_is_silent(tmp_path: Path) -> None:
    lab = _lab(tmp_path, roles={"lab": "claude-code", "factory": ["cursor"]})
    env = _env(lab, tmp_path / "home")
    payload = {"hook_event_name": "sessionStart", "cursor_version": "0.50.0", "workspace": str(lab)}
    proc = _hook(payload, env)
    assert proc.returncode == 0 and proc.stdout == ""


def test_builder_only_claude_code_caps_long_role_brief_below_context_max(
    tmp_path: Path, monkeypatch, capsys
) -> None:
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setattr(Path, "home", lambda: home)
    for key in ("HELIOPAUSE_LAB", "HELIOPAUSE_HOME", "ATLAS_HOME", "GROK_HOOK_EVENT"):
        monkeypatch.delenv(key, raising=False)
    lab = _lab(tmp_path, roles={"lab": "cursor", "factory": ["claude-code"]})
    monkeypatch.setenv("ATLAS_LAB", str(lab))

    from atlas import role_brief

    monkeypatch.setattr(role_brief, "render", lambda *_args, **_kwargs: "X" * (plugin._CONTEXT_MAX + 500))
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps({"cwd": str(lab)})))
    assert plugin.session_start() == 0
    out = capsys.readouterr().out
    text = json.loads(out)["hookSpecificOutput"]["additionalContext"]
    assert len(text) == plugin._CONTEXT_MAX - 1
    assert text.startswith("Heliopause role brief:\n")


def test_builder_only_claude_code_fails_soft_when_role_brief_raises(
    tmp_path: Path, monkeypatch, capsys
) -> None:
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setattr(Path, "home", lambda: home)
    for key in ("HELIOPAUSE_LAB", "HELIOPAUSE_HOME", "ATLAS_HOME", "GROK_HOOK_EVENT"):
        monkeypatch.delenv(key, raising=False)
    lab = _lab(tmp_path, roles={"lab": "cursor", "factory": ["claude-code"]})
    monkeypatch.setenv("ATLAS_LAB", str(lab))

    from atlas import role_brief

    def _boom(*_args, **_kwargs) -> str:
        raise RuntimeError("broken role brief")

    monkeypatch.setattr(role_brief, "render", _boom)
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps({"cwd": str(lab)})))
    plugin._emit()
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "role brief failed" in captured.err


def test_ac2_claude_code_lead_keeps_full_context(tmp_path: Path) -> None:
    lab = _lab(tmp_path, roles={"lab": "claude-code", "factory": ["cursor"]})
    env = _env(lab, tmp_path / "home")
    text = _context(_hook({"cwd": str(lab)}, env))
    assert "the Heliopause Lead for this lab" in text
    assert "Which project should I watch first?" in text
    assert "Your role: Lab" in text


def test_ac3_builder_only_claude_code_gets_factory_brief_only(tmp_path: Path) -> None:
    lab = _lab(tmp_path, roles={"lab": "cursor", "factory": ["claude-code"]})
    env = _env(lab, tmp_path / "home")
    text = _context(_hook({"cwd": str(lab)}, env))
    assert "Heliopause role brief:" in text
    assert "Your role: Factory" in text
    assert "the Heliopause Lead for this lab" not in text
    assert "Which project should I watch first?" not in text
    assert "Board:" not in text


def test_ac4_cursor_planner_gets_lead_context_without_claude_brief(tmp_path: Path) -> None:
    lab = _lab(tmp_path, roles={"lab": "cursor", "factory": ["claude-code"]})
    env = _env(lab, tmp_path / "home")
    text = _context(_hook(_cursor_payload(lab), env))
    assert "the Heliopause Lead for this lab" in text
    assert "Heliopause role brief" not in text


def test_ac5_no_roles_keeps_lead_context_for_all_payload_shapes(tmp_path: Path) -> None:
    lab = _lab(tmp_path)
    env = _env(lab, tmp_path / "home")
    shapes = (
        {"cwd": str(lab)},
        _cursor_payload(lab),
        {"cwd": str(PLUGIN), "workspace": str(lab)},
    )
    for payload in shapes:
        text = _context(_hook(payload, env))
        assert "the Heliopause Lead for this lab" in text
        assert "Which project should I watch first?" in text


def test_ac6_shared_lead_and_factory_tool_keeps_lead_context(tmp_path: Path) -> None:
    for roles in (
        {"lab": "claude-code", "factory": ["claude-code"]},
        {"hq": "claude-code", "factory": ["claude-code"]},
    ):
        lab = _lab(tmp_path, roles=roles, name="lab-" + ("lab" if "lab" in roles else "hq"))
        env = _env(lab, tmp_path / "home")
        text = _context(_hook({"cwd": str(lab)}, env))
        assert "the Heliopause Lead for this lab" in text
        assert "Which project should I watch first?" in text
        assert "Your role: Factory" in text


def test_ac7_builder_only_cursor_in_marked_folder_is_silent(tmp_path: Path) -> None:
    marked = tmp_path / "watched-project"
    marked.mkdir()
    lab = _lab(tmp_path, roles={"factory": ["cursor"]}, marked=[str(marked)])
    env = _env(lab, tmp_path / "home")
    proc = _hook(_cursor_payload(marked), env)
    assert proc.returncode == 0 and proc.stdout == ""


def test_builder_only_never_calls_first_run(tmp_path: Path, monkeypatch, capsys) -> None:
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setattr(Path, "home", lambda: home)
    for key in ("HELIOPAUSE_LAB", "HELIOPAUSE_HOME", "ATLAS_HOME", "GROK_HOOK_EVENT"):
        monkeypatch.delenv(key, raising=False)

    def _boom(_lab_path: Path) -> str:
        raise AssertionError("_first_run must not be called for a Builder-only session")

    monkeypatch.setattr(plugin, "_first_run", _boom)

    cursor_lab = _lab(tmp_path, roles={"lab": "claude-code", "factory": ["cursor"]}, name="cursor-lab")
    monkeypatch.setenv("ATLAS_LAB", str(cursor_lab))
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(_cursor_payload(cursor_lab))))
    assert plugin.session_start() == 0
    assert capsys.readouterr().out == ""

    claude_lab = _lab(tmp_path, roles={"lab": "cursor", "factory": ["claude-code"]}, name="claude-lab")
    monkeypatch.setenv("ATLAS_LAB", str(claude_lab))
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps({"cwd": str(claude_lab)})))
    assert plugin.session_start() == 0
    out = capsys.readouterr().out
    text = json.loads(out)["hookSpecificOutput"]["additionalContext"]
    assert "Heliopause role brief:" in text and "Your role: Factory" in text
    assert "the Heliopause Lead for this lab" not in text


def test_ac8_project_claude_settings_hook_in_isolated_temp_lab(tmp_path: Path) -> None:
    home = tmp_path / "home"
    home.mkdir(mode=0o700)
    lab = _lab(tmp_path, roles={"lab": "claude-code", "factory": ["cursor"]}, name="heliopause-builder-check")
    assert labfs.check_lab(lab, home=home)
    assert labfs.check_lab(Path("/tmp/heliopause-builder-check"), home=home)

    plugin_dir = tmp_path / "plugin" / "heliopause"
    hooks_dir = plugin_dir / "hooks"
    hooks_dir.mkdir(parents=True)
    os.chmod(hooks_dir, 0o700)
    script = hooks_dir / "session-start.sh"
    shutil.copy2(PLUGIN / "hooks" / "session-start.sh", script)
    os.chmod(script, 0o755)
    runtime = hooks_dir / "runtime"
    runtime.write_text(f"{os.path.abspath(sys.executable)}\n{ROOT}\n", encoding="utf-8")
    os.chmod(runtime, 0o600)

    inner = (
        f"tee {shlex.quote(str(lab))}/payload-$$.json"
        f" | ATLAS_LAB={shlex.quote(str(lab))}"
        f" CLAUDE_PLUGIN_ROOT={shlex.quote(str(plugin_dir))}"
        f" {shlex.quote(str(script))}"
    )
    hook_cmd = f"sh -c {shlex.quote(inner)}"
    settings_path = lab / ".claude" / "settings.json"
    settings_path.parent.mkdir(parents=True)
    settings_path.write_text(
        json.dumps({"hooks": {"SessionStart": [{"hooks": [{"type": "command", "command": hook_cmd}]}]}}, indent=2),
        encoding="utf-8",
    )

    loaded = json.loads(settings_path.read_text(encoding="utf-8"))
    command = loaded["hooks"]["SessionStart"][0]["hooks"][0]["command"]

    env = os.environ.copy()
    for key in ("ATLAS_LAB", "HELIOPAUSE_LAB", "HELIOPAUSE_HOME", "ATLAS_HOME", "GROK_HOOK_EVENT"):
        env.pop(key, None)
    env["HOME"] = str(home)
    env["PYTHONDONTWRITEBYTECODE"] = "1"

    cursor_proc = subprocess.run(
        ["sh", "-c", command],
        input=json.dumps(_cursor_payload(lab, plugin_root=plugin_dir)),
        capture_output=True,
        text=True,
        cwd=str(lab),
        env=env,
    )
    assert cursor_proc.returncode == 0 and cursor_proc.stdout == "", cursor_proc.stderr
    captured = sorted(lab.glob("payload-*.json"))
    assert len(captured) == 1
    recorded = json.loads(captured[0].read_text(encoding="utf-8"))
    assert "cursor_version" in recorded or "workspace_roots" in recorded

    claude_proc = subprocess.run(
        ["sh", "-c", command],
        input=json.dumps({"hook_event_name": "SessionStart", "cwd": str(lab)}),
        capture_output=True,
        text=True,
        cwd=str(lab),
        env=env,
    )
    text = _context(claude_proc)
    assert "the Heliopause Lead for this lab" in text
    assert "Which project should I watch first?" in text
    assert "Your role: Lab" in text
    assert not (home / ".claude").exists()
