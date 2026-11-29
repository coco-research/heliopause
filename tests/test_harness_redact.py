"""Credential redaction and env= denylist tests for harness (AC-1..AC-11)."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path
from typing import List

import pytest

import harness

ROOT = Path(__file__).resolve().parents[1]
BIN = ROOT / "tests" / "fixtures" / "harness" / "bin"
FAKE_KEY = "fake-key-0123456789abcdef"
FAKE_JSON_KEY = 'fake-"key"\\0123456789'
FAKE_UTF8_KEY = 'fake-caf\u00e9-"key"\\0123'


def _mk(tmp_path: Path, name: str = "work") -> Path:
    path = tmp_path / name
    path.mkdir()
    return path


def _assert_no_key_slices(text: str, key: str, width: int = 8) -> None:
    assert key not in text
    for idx in range(len(key) - width + 1):
        assert key[idx : idx + width] not in text


@pytest.fixture(autouse=True)
def _fenced_env(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(_mk(tmp_path, "home")))
    monkeypatch.setenv("TMPDIR", str(_mk(tmp_path, "tmp")))
    monkeypatch.setenv("PATH", str(BIN) + os.pathsep + os.environ.get("PATH", ""))
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.delenv("ANTHROPIC_AUTH_TOKEN", raising=False)
    monkeypatch.delenv("CURSOR_API_KEY", raising=False)


@pytest.mark.parametrize("name,cred_var", [("claude", "ANTHROPIC_API_KEY"), ("cursor", "CURSOR_API_KEY")])
def test_redacts_credential_from_parent_env(name, cred_var, tmp_path, monkeypatch):
    monkeypatch.setenv(cred_var, FAKE_KEY)
    deltas: List[str] = []
    res = harness.run(name, "hi", str(_mk(tmp_path)), 10, on_delta=deltas.append, env={"HARNESS_FAKE": "echo_key"})
    assert res.outcome == "ok" and res.exit_code == 0
    assert res.text == "key=[redacted]\n" and deltas == ["key=[redacted]\n"]
    _assert_no_key_slices(res.text, FAKE_KEY)
    for chunk in deltas:
        _assert_no_key_slices(chunk, FAKE_KEY)


@pytest.mark.parametrize("name,cred_var", [("claude", "ANTHROPIC_API_KEY"), ("cursor", "CURSOR_API_KEY")])
def test_redacts_credential_passed_via_env(name, cred_var, tmp_path):
    deltas: List[str] = []
    env = {"HARNESS_FAKE": "echo_key", cred_var: FAKE_KEY}
    res = harness.run(name, "hi", str(_mk(tmp_path)), 10, on_delta=deltas.append, env=env)
    assert res.outcome == "ok" and res.text == "key=[redacted]\n" and deltas == ["key=[redacted]\n"]
    _assert_no_key_slices(res.text, FAKE_KEY)


def test_redacts_multiple_occurrences_on_same_and_later_lines(tmp_path, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", FAKE_KEY)
    deltas: List[str] = []
    env = {"HARNESS_FAKE": "echo_key", "HARNESS_FAKE_PER_LINE": "3", "HARNESS_FAKE_EXTRA_LINES": "1"}
    res = harness.run("claude", "hi", str(_mk(tmp_path)), 10, on_delta=deltas.append, env=env)
    assert res.outcome == "ok" and res.text == "key=[redacted] key=[redacted] key=[redacted]\nkey=[redacted]\n"
    assert res.text.count("key=[redacted]") == 4 and "".join(deltas) == res.text
    _assert_no_key_slices(res.text, FAKE_KEY)


def test_cap_truncation_redacts_tail_prefix_and_keeps_short_residual(tmp_path, monkeypatch):
    cap = 1024
    monkeypatch.setattr(harness, "_MAX_OUTPUT_BYTES", cap)
    monkeypatch.setenv("ANTHROPIC_API_KEY", FAKE_KEY)
    deltas: List[str] = []
    env_10 = {"HARNESS_FAKE": "echo_key", "HARNESS_FAKE_FILLER": str((cap + 1) - len("key=") - 10)}
    res_10 = harness.run("claude", "hi", str(_mk(tmp_path, "cut10")), 10, on_delta=deltas.append, env=env_10)
    assert res_10.truncated is True and res_10.text.endswith("key=[redacted]")
    assert "".join(deltas) == res_10.text and FAKE_KEY[:4] not in res_10.text
    env_2 = {"HARNESS_FAKE": "echo_key", "HARNESS_FAKE_FILLER": str((cap + 1) - len("key=") - 2)}
    res_2 = harness.run("claude", "hi", str(_mk(tmp_path, "cut2")), 10, env=env_2)
    assert res_2.truncated is True and res_2.text.endswith("key=" + FAKE_KEY[:2])


def test_timeout_redacts_partial_tail_without_newline(tmp_path, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", FAKE_KEY)
    deltas: List[str] = []
    env = {"HARNESS_FAKE": "echo_key", "HARNESS_FAKE_PARTIAL": "12"}
    res = harness.run("claude", "hi", str(_mk(tmp_path)), 0.4, on_delta=deltas.append, env=env)
    assert res.outcome == "timeout" and res.timed_out is True
    assert res.text == "key=[redacted]" and deltas == ["key=[redacted]"] and FAKE_KEY[:4] not in res.text


def test_nonzero_error_exit_redacts_credential(tmp_path, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", FAKE_KEY)
    deltas: List[str] = []
    env = {"HARNESS_FAKE": "echo_key", "HARNESS_FAKE_EXIT": "7"}
    res = harness.run("claude", "hi", str(_mk(tmp_path)), 10, on_delta=deltas.append, env=env)
    assert res.outcome == "error" and res.exit_code == 7
    assert res.text == "key=[redacted]\n" and deltas == ["key=[redacted]\n"]
    _assert_no_key_slices(res.text, FAKE_KEY)


@pytest.mark.parametrize("secret,json_mode", [(FAKE_JSON_KEY, "1"), (FAKE_UTF8_KEY, "1"), (FAKE_UTF8_KEY, "utf8")])
def test_redacts_json_escaped_forms(secret, json_mode, tmp_path, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", secret)
    deltas: List[str] = []
    env = {"HARNESS_FAKE": "echo_key", "HARNESS_FAKE_JSON": json_mode}
    res = harness.run("claude", "hi", str(_mk(tmp_path)), 10, on_delta=deltas.append, env=env)
    assert res.outcome == "ok" and res.text == '{"key": "[redacted]"}\n'
    assert deltas == ['{"key": "[redacted]"}\n'] and secret not in res.text and "0123" not in res.text


def test_cap_truncation_redacts_json_escaped_tail(tmp_path, monkeypatch):
    cap = 256
    monkeypatch.setattr(harness, "_MAX_OUTPUT_BYTES", cap)
    monkeypatch.setenv("ANTHROPIC_API_KEY", FAKE_JSON_KEY)
    filler = (cap + 1) - len('{"key": "') - 12
    env = {"HARNESS_FAKE": "echo_key", "HARNESS_FAKE_JSON": "1", "HARNESS_FAKE_FILLER": str(filler)}
    res = harness.run("claude", "hi", str(_mk(tmp_path)), 10, env=env)
    assert res.truncated is True and res.text.endswith('{"key": "[redacted]') and 'fake-\\"' not in res.text


@pytest.mark.parametrize("sep", ["\n", "\r"])
@pytest.mark.parametrize("source", ["parent", "env"])
def test_credential_with_line_break_refused_before_lock(sep, source, tmp_path, monkeypatch):
    bad = "fake-abc" + sep + "def-secret"
    lock, work = _mk(tmp_path, "lock"), _mk(tmp_path, "work")
    monkeypatch.setenv("PATH", str(_mk(tmp_path, "empty")))
    call_env = {"ANTHROPIC_API_KEY": bad} if source == "env" else None
    if source == "parent":
        monkeypatch.setenv("ANTHROPIC_API_KEY", bad)
    with pytest.raises(ValueError) as exc_info:
        harness.run("claude", "hi", str(work), 10, env=call_env, lock_dir=str(lock))
    msg = str(exc_info.value)
    assert msg == "credential has a line break: ANTHROPIC_API_KEY"
    assert "fake-abc" not in msg and "def-secret" not in msg
    assert not (work / "argv.json").exists() and not (lock / "harness.lock").exists()
    with pytest.raises(ValueError, match="credential has a line break: ANTHROPIC_API_KEY"):
        harness._child_env("claude", call_env)


@pytest.mark.parametrize(
    "name,bad_key",
    [
        ("claude", "CURSOR_API_KEY"), ("cursor", "ANTHROPIC_API_KEY"),
        ("cursor", "ANTHROPIC_AUTH_TOKEN"), ("cursor", "anthropic_auth_token"),
        ("claude", "cursor_api_key"),
        ("claude", "ANTHROPIC_BASE_URL"), ("claude", "OPENAI_API_BASE"), ("claude", "X_API_URL"),
        ("claude", "X_ENDPOINT"), ("claude", "X_HOST"), ("claude", "https_proxy"),
        ("claude", "HTTP_PROXY"), ("claude", "ALL_PROXY"), ("claude", "NO_PROXY"),
        ("claude", "SSL_CERT_FILE"), ("claude", "SSL_CERT_DIR"), ("claude", "REQUESTS_CA_BUNDLE"),
        ("claude", "NODE_EXTRA_CA_CERTS"), ("claude", "NODE_OPTIONS"),
        ("claude", "NODE_TLS_REJECT_UNAUTHORIZED"), ("claude", "CURL_CA_BUNDLE"),
        ("claude", "PYTHONHTTPSVERIFY"), ("cursor", "node_tls_reject_unauthorized"),
        ("claude", "HOME"), ("cursor", "home"), ("claude", "CLAUDE_CONFIG_DIR"),
        ("claude", "XDG_CONFIG_HOME"), ("cursor", "CURSOR_CONFIG_DIR"), ("cursor", "CURSOR_HOME"),
        ("claude", "DYLD_INSERT_LIBRARIES"), ("claude", "LD_PRELOAD"), ("claude", "ld_library_path"),
    ],
)
def test_denylisted_env_keys_refused_before_lock(name, bad_key, tmp_path, monkeypatch):
    lock, work = _mk(tmp_path, "lock"), _mk(tmp_path, "work")
    monkeypatch.setenv("PATH", str(_mk(tmp_path, "empty")))
    sentinel = "fake-sentinel-val"
    with pytest.raises(ValueError) as exc_info:
        harness.run(name, "hi", str(work), 10, env={bad_key: sentinel}, lock_dir=str(lock))
    msg = str(exc_info.value)
    assert msg == "env key not allowed: %s" % (bad_key,) and sentinel not in msg
    assert not (work / "argv.json").exists() and not (lock / "harness.lock").exists()
    with pytest.raises(ValueError, match="env key not allowed:"):
        harness._child_env(name, {bad_key: sentinel})


def test_allowed_env_keys_and_codex_home_pass(tmp_path):
    claude_env = {
        "PATH": os.environ["PATH"], "ANTHROPIC_API_KEY": FAKE_KEY,
        "HARNESS_FAKE": "ok", "REVIEW_MARK": "1", "CODEX_HOME": str(tmp_path / "codex"),
    }
    res = harness.run("claude", "hi", str(_mk(tmp_path, "claude")), 10, env=claude_env)
    assert res.outcome == "ok" and res.text == "ok\n"
    cursor_env = {"CURSOR_API_KEY": FAKE_KEY, "HARNESS_FAKE": "ok", "CODEX_HOME": str(tmp_path / "codex")}
    cursor_res = harness.run("cursor", "hi", str(_mk(tmp_path, "cursor")), 10, env=cursor_env)
    assert cursor_res.outcome == "ok" and cursor_res.text == "ok\n"


def test_cli_module_redacts_credential_on_stdout(tmp_path):
    env = os.environ.copy()
    env["ANTHROPIC_API_KEY"] = FAKE_KEY
    cmd = [sys.executable, "-m", "harness", "run", "--name", "claude", "--cwd", str(_mk(tmp_path)), "--timeout", "10"]
    proc = subprocess.run(cmd, input="echo_key", capture_output=True, text=True, env=env, cwd=str(ROOT), timeout=20)
    assert proc.returncode == 0 and proc.stdout == "key=[redacted]\n" and "outcome: ok" in proc.stderr
    _assert_no_key_slices(proc.stdout, FAKE_KEY)
    _assert_no_key_slices(proc.stderr, FAKE_KEY)


@pytest.mark.parametrize("name,cred_var", [("claude", "ANTHROPIC_API_KEY"), ("cursor", "CURSOR_API_KEY")])
def test_signed_out_redacts_key_and_preserves_outcome(name, cred_var, tmp_path, monkeypatch):
    monkeypatch.setenv(cred_var, FAKE_KEY)
    deltas: List[str] = []
    env = {"HARNESS_FAKE": "echo_key", "HARNESS_FAKE_SIGNED_OUT": "1"}
    res = harness.run(name, "hi", str(_mk(tmp_path)), 10, on_delta=deltas.append, env=env)
    assert res.outcome == "not_signed_in" and res.exit_code == 1
    assert "[redacted]" in res.text and "".join(deltas) == res.text
    _assert_no_key_slices(res.text, FAKE_KEY)


def test_stop_event_redacts_pending_tail_without_newline(tmp_path, monkeypatch):
    monkeypatch.setattr(harness, "_DRAIN_S", 0.15)
    monkeypatch.setenv("ANTHROPIC_API_KEY", FAKE_KEY)
    deltas: List[str] = []
    env = {"HARNESS_FAKE": "echo_key", "HARNESS_FAKE_PARTIAL": "12", "HARNESS_FAKE_LINGER": "1"}
    res = harness.run("claude", "hi", str(_mk(tmp_path)), 10, on_delta=deltas.append, env=env)
    assert res.text == "key=[redacted]" and deltas == ["key=[redacted]"]
    assert FAKE_KEY[:4] not in res.text


@pytest.mark.parametrize(
    "name,lower_key",
    [
        ("claude", "anthropic_api_key"),
        ("claude", "anthropic_auth_token"),
        ("cursor", "cursor_api_key"),
    ],
)
def test_lowercase_credential_via_env_is_redacted_and_validated(name, lower_key, tmp_path):
    deltas: List[str] = []
    res = harness.run(
        name, "hi", str(_mk(tmp_path, "ok")), 10,
        on_delta=deltas.append,
        env={"HARNESS_FAKE": "echo_key", lower_key: FAKE_KEY},
    )
    assert res.outcome == "ok" and res.text == "key=[redacted]\n" and deltas == ["key=[redacted]\n"]
    _assert_no_key_slices(res.text, FAKE_KEY)
    with pytest.raises(ValueError, match="credential has a line break:"):
        harness.run(name, "hi", str(_mk(tmp_path, "nl")), 10, env={lower_key: "bad\nkey"})


def test_cap_truncation_boundary_4_redacted_3_kept(tmp_path, monkeypatch):
    cap = 1024
    monkeypatch.setattr(harness, "_MAX_OUTPUT_BYTES", cap)
    monkeypatch.setenv("ANTHROPIC_API_KEY", FAKE_KEY)
    env_4 = {"HARNESS_FAKE": "echo_key", "HARNESS_FAKE_FILLER": str((cap + 1) - len("key=") - 4)}
    res_4 = harness.run("claude", "hi", str(_mk(tmp_path, "cut4")), 10, env=env_4)
    assert res_4.truncated is True and res_4.text.endswith("key=[redacted]")
    assert FAKE_KEY[:4] not in res_4.text
    env_3 = {"HARNESS_FAKE": "echo_key", "HARNESS_FAKE_FILLER": str((cap + 1) - len("key=") - 3)}
    res_3 = harness.run("claude", "hi", str(_mk(tmp_path, "cut3")), 10, env=env_3)
    assert res_3.truncated is True and res_3.text.endswith("key=" + FAKE_KEY[:3])


def test_cap_truncation_inside_multibyte_char_redacts_tail(tmp_path, monkeypatch):
    cap = 256
    monkeypatch.setattr(harness, "_MAX_OUTPUT_BYTES", cap)
    # "fake-caf" is 8 UTF-8 bytes; U+00E9 is 2 UTF-8 bytes (0xC3 0xA9), so 9 bytes cuts inside it.
    mb_key = "fake-caf\u00e9-0123456789"
    monkeypatch.setenv("ANTHROPIC_API_KEY", mb_key)
    env = {"HARNESS_FAKE": "echo_key", "HARNESS_FAKE_FILLER": str((cap + 1) - len("key=") - 9)}
    res = harness.run("claude", "hi", str(_mk(tmp_path, "cutmb")), 10, env=env)
    assert res.truncated is True and res.text.endswith("key=[redacted]")
    assert "fake-caf" not in res.text and "\ufffd" not in res.text


def test_anthropic_auth_token_redacted_for_claude_and_refused_for_cursor(tmp_path, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_AUTH_TOKEN", FAKE_KEY)
    deltas: List[str] = []
    res_parent = harness.run(
        "claude", "hi", str(_mk(tmp_path, "parent")), 10,
        on_delta=deltas.append, env={"HARNESS_FAKE": "echo_key"},
    )
    assert res_parent.outcome == "ok" and res_parent.text == "key=[redacted]\n"
    assert deltas == ["key=[redacted]\n"] and FAKE_KEY not in res_parent.text

    monkeypatch.delenv("ANTHROPIC_AUTH_TOKEN")
    res_env = harness.run(
        "claude", "hi", str(_mk(tmp_path, "env")), 10,
        env={"HARNESS_FAKE": "echo_key", "ANTHROPIC_AUTH_TOKEN": FAKE_KEY},
    )
    assert res_env.outcome == "ok" and res_env.text == "key=[redacted]\n" and FAKE_KEY not in res_env.text

    with pytest.raises(ValueError, match="env key not allowed: ANTHROPIC_AUTH_TOKEN"):
        harness.run("cursor", "hi", str(_mk(tmp_path, "cursor")), 10, env={"ANTHROPIC_AUTH_TOKEN": FAKE_KEY})


def test_child_inherits_parent_home_while_caller_home_refused(tmp_path, monkeypatch):
    parent_home = os.environ["HOME"]
    child_env = harness._child_env("claude", {"REVIEW_MARK": "1"})
    assert child_env["HOME"] == parent_home
    with pytest.raises(ValueError, match="env key not allowed: HOME"):
        harness._child_env("claude", {"HOME": str(tmp_path / "planted")})


def test_signal_group_ignores_permission_error(monkeypatch):
    called = []

    def _raise_eperm(pid: int, sig: int) -> None:
        called.append((pid, sig))
        raise PermissionError(1, "Operation not permitted")

    monkeypatch.setattr(os, "killpg", _raise_eperm)
    harness._signal_group(12345, 9)
    assert called == [(12345, 9)]


def test_stop_path_redaction_30_iterations_without_flake(tmp_path, monkeypatch):
    cap = 512
    monkeypatch.setattr(harness, "_MAX_OUTPUT_BYTES", cap)
    monkeypatch.setenv("ANTHROPIC_API_KEY", FAKE_KEY)
    work = _mk(tmp_path, "loop30")
    env = {"HARNESS_FAKE": "echo_key", "HARNESS_FAKE_FILLER": str((cap + 1) - len("key=") - 10)}
    for _ in range(30):
        res = harness.run("claude", "hi", str(work), 10, env=env)
        assert res.truncated is True and res.text.endswith("key=[redacted]")
        assert FAKE_KEY[:4] not in res.text


def test_run_computes_secrets_once(tmp_path, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", FAKE_KEY)
    calls = []
    real_secrets = harness._secrets

    def _counting_secrets(child_env):
        calls.append(child_env)
        return real_secrets(child_env)

    monkeypatch.setattr(harness, "_secrets", _counting_secrets)
    res = harness.run("claude", "hi", str(_mk(tmp_path, "once")), 10, env={"HARNESS_FAKE": "echo_key"})
    assert res.outcome == "ok" and res.text == "key=[redacted]\n"
    assert len(calls) == 1
