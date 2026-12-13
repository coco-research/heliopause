"""Test-message round trip, origin and payload validation, and idempotent echo tests."""

from __future__ import annotations

import json, os, socket, stat, subprocess, sys, time
from http.client import HTTPConnection
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _snap(root: Path) -> dict[str, tuple]:
    base = root / ".heliopause"
    if not base.exists():
        return {}
    out: dict[str, tuple] = {}
    for p in sorted(base.rglob("*")):
        st, rel = p.lstat(), str(p.relative_to(base))
        out[rel] = ("link", os.readlink(p)) if p.is_symlink() else (("dir", stat.S_IMODE(st.st_mode)) if p.is_dir() else ("file", stat.S_IMODE(st.st_mode), p.read_bytes()))
    return out


def _req(port: int, method: str, path: str, body: bytes | None = None, headers: dict[str, str] | None = None):
    conn = HTTPConnection("127.0.0.1", port, timeout=5)
    try:
        conn.request(method, path, body=body, headers={"Host": f"127.0.0.1:{port}", **(headers or {})})
        resp = conn.getresponse()
        raw = resp.read()
        return resp.status, (json.loads(raw) if raw else {})
    finally:
        conn.close()


def _wait_up(port: int, timeout: float = 12.0) -> str:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            code, state = _req(port, "GET", "/api/state")
            if code == 200 and state.get("nonce"):
                return state["nonce"]
        except OSError:
            pass
        time.sleep(0.1)
    raise AssertionError(f"server did not come up on :{port}")


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _env(home: Path, tmp_dir: Path) -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if not k.startswith(("ATLAS_", "HELIOPAUSE_"))}
    env.update(HOME=str(home), TMPDIR=str(tmp_dir), PYTHONPATH=str(ROOT),
               PYTHONDONTWRITEBYTECODE="1", NO_PROXY="127.0.0.1,localhost", no_proxy="127.0.0.1,localhost")
    return env


def test_test_message_roundtrip_guards_and_p95(tmp_path: Path) -> None:
    home, tmp_dir = tmp_path / "home", tmp_path / "tmp"
    home.mkdir(); tmp_dir.mkdir()
    port = _free_port()
    proc = subprocess.Popen(
        [sys.executable, "-B", "-m", "heliopause", "up", "--demo", "--port", str(port)],
        cwd=ROOT, env=_env(home, tmp_dir), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
    )
    try:
        nonce = _wait_up(port)
        sample_dirs = list(tmp_dir.glob("heliopause-sample-*"))
        assert len(sample_dirs) == 1
        sample_lab = sample_dirs[0]
        gate = {"Origin": f"http://127.0.0.1:{port}", "X-Atlas-UI": nonce,
                "Sec-Fetch-Site": "same-origin", "Content-Type": "application/json"}

        code, before_now = _req(port, "GET", "/api/now")
        assert code == 200 and before_now["counts"]["messages_today"] == 3 and before_now["counts"]["jobs_done_today"] == 1
        before_snap = _snap(sample_lab)

        # Missing/stale nonce, foreign Origin, cross-site Sec-Fetch-Site -> 403, zero writes.
        payload = json.dumps({"to": "factory", "text": "hi"}).encode()
        assert _req(port, "POST", "/api/test-message", payload, {**gate, "X-Atlas-UI": "stale"})[0] == 403
        assert _req(port, "POST", "/api/test-message", payload, {k: v for k, v in gate.items() if k != "X-Atlas-UI"})[0] == 403
        assert _req(port, "POST", "/api/test-message", payload, {**gate, "Origin": "https://evil.test"})[0] == 403
        assert _req(port, "POST", "/api/test-message", payload, {**gate, "Sec-Fetch-Site": "cross-site"})[0] == 403

        # 201 chars, newline, whitespace-only, empty, unknown role -> 400; 2 KB body -> 403; zero writes.
        assert _req(port, "POST", "/api/test-message", json.dumps({"to": "factory", "text": "x" * 201}).encode(), gate)[0] == 400
        assert _req(port, "POST", "/api/test-message", json.dumps({"to": "factory", "text": "a\nb"}).encode(), gate)[0] == 400
        assert _req(port, "POST", "/api/test-message", json.dumps({"to": "factory", "text": "a\rb"}).encode(), gate)[0] == 400
        assert _req(port, "POST", "/api/test-message", json.dumps({"to": "factory", "text": ""}).encode(), gate)[0] == 400
        assert _req(port, "POST", "/api/test-message", json.dumps({"to": "factory", "text": "   \t  "}).encode(), gate)[0] == 400
        assert _req(port, "POST", "/api/test-message", json.dumps({"to": "boss", "text": "hi"}).encode(), gate)[0] == 400
        assert _req(port, "POST", "/api/test-message", json.dumps({"to": "factory", "text": "a", "pad": "z" * 2048}).encode(), gate)[0] == 403
        assert _snap(sample_lab) == before_snap

        # 200 non-ASCII characters (> 400 UTF-8 bytes) fits under max_bytes=1024 and is accepted (201).
        wide_text = "あ" * 200
        wide_body = json.dumps({"to": "factory", "text": wide_text}, ensure_ascii=False).encode("utf-8")
        assert len(wide_body) > 400
        code, wide_res = _req(port, "POST", "/api/test-message", wide_body, gate)
        assert code == 201 and wide_res["ok"] is True
        assert json.loads((sample_lab / wide_res["file"]).read_text(encoding="utf-8"))["summary"] == wide_text

        # Valid send -> 201, counts +1, file exists at returned path.
        code, res = _req(port, "POST", "/api/test-message", payload, gate)
        assert code == 201 and res["ok"] is True and res["id"].startswith("m-")
        assert isinstance(res["ms"], int) and res["ms"] >= 0
        assert res["file"] == f".heliopause/done/factory/{res['id']}.json"
        assert (sample_lab / res["file"]).is_file()
        code, after_now = _req(port, "GET", "/api/now")
        assert code == 200 and after_now["counts"]["messages_today"] == 5 and after_now["counts"]["jobs_done_today"] == 3
        assert after_now["moving"][0]["id"] == res["id"] and after_now["moving"][0]["summary"] == "hi"

        # Quality target: 20 sends p95 < 1.5 s (1500 ms).
        times_ms: list[int] = []
        for i in range(20):
            t0 = time.monotonic()
            c, r = _req(port, "POST", "/api/test-message", json.dumps({"to": "factory", "text": f"ping {i}"}).encode(), gate)
            elapsed_ms = int(round((time.monotonic() - t0) * 1000))
            assert c == 201 and r["ok"] is True
            times_ms.append(elapsed_ms)
        times_ms.sort()
        assert times_ms[18] < 1500, f"p95 {times_ms[18]}ms >= 1500ms: {times_ms}"
        assert list(home.iterdir()) == []
    finally:
        proc.terminate()
        proc.wait(timeout=10)


def test_test_message_404_without_lab(tmp_path: Path) -> None:
    port = _free_port()
    proc = subprocess.Popen(
        [sys.executable, "-B", "-m", "atlas", "--root", str(tmp_path), "--port", str(port), "--no-ring"],
        cwd=ROOT, env=_env(tmp_path, tmp_path), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
    )
    try:
        nonce = _wait_up(port)
        gate = {"Origin": f"http://127.0.0.1:{port}", "X-Atlas-UI": nonce,
                "Sec-Fetch-Site": "same-origin", "Content-Type": "application/json"}
        code, body = _req(port, "POST", "/api/test-message", b'{"to":"factory","text":"hi"}', gate)
        assert code == 404 and body == {"error": "no lab"}
    finally:
        proc.terminate()
        proc.wait(timeout=10)


def test_test_message_requires_node_and_hq_roles_fallback(tmp_path: Path) -> None:
    from atlas import init

    home, tmp_dir, lab = tmp_path / "home", tmp_path / "tmp", tmp_path / "lab"
    home.mkdir(); tmp_dir.mkdir()
    init.ensure(lab)  # nodes: lead (lab), worker (factory); no hq node and no roles.hq
    port = _free_port()
    proc = subprocess.Popen(
        [sys.executable, "-B", "-m", "atlas", "--lab", str(lab), "--root", str(lab), "--port", str(port), "--no-ring"],
        cwd=ROOT, env=_env(home, tmp_dir), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
    )
    try:
        nonce = _wait_up(port)
        gate = {"Origin": f"http://127.0.0.1:{port}", "X-Atlas-UI": nonce,
                "Sec-Fetch-Site": "same-origin", "Content-Type": "application/json"}

        # No hq node and no roles.hq -> 400 "role has no nodes".
        code, body = _req(port, "POST", "/api/test-message", b'{"to":"hq","text":"hi"}', gate)
        assert code == 400 and body == {"error": "role has no nodes"}

        # Setting roles.hq enables to="hq" even with no hq entry in nodes.
        roles_body = json.dumps({"roles": {"hq": "you", "lab": "claude-code", "factory": ["claude-code"]}}).encode()
        code, _ = _req(port, "POST", "/api/roles", roles_body, gate)
        assert code == 200
        code, res = _req(port, "POST", "/api/test-message", b'{"to":"hq","text":"hello hq"}', gate)
        assert code == 201 and res["ok"] is True
        assert res["file"] == f".heliopause/done/hq/{res['id']}.json"
        assert (lab / res["file"]).is_file()

        # Removing nodes causes factory and lab to return 400 "role has no nodes", while hq keeps working.
        doc = json.loads((lab / "atlas.json").read_text(encoding="utf-8"))
        doc["nodes"] = []
        (lab / "atlas.json").write_text(json.dumps(doc, indent=2) + "\n", encoding="utf-8")
        for role in ("factory", "lab"):
            code, body = _req(port, "POST", "/api/test-message", json.dumps({"to": role, "text": "hi"}).encode(), gate)
            assert code == 400 and body == {"error": "role has no nodes"}
        code, res2 = _req(port, "POST", "/api/test-message", b'{"to":"hq","text":"still ok"}', gate)
        assert code == 201 and res2["ok"] is True
    finally:
        proc.terminate()
        proc.wait(timeout=10)


def test_roles_echo_and_idempotent_echo_job(tmp_path: Path) -> None:
    from atlas import init, lifecycle, roles, screens

    lab = tmp_path / "lab"
    init.ensure(lab)
    assert lifecycle.echo_job(lab) is True
    done = list((lab / ".heliopause" / "done" / "factory").glob("m-*.json"))
    assert len(done) == 1
    assert list((lab / "queue" / "done").glob("echo-*.md")) == []
    now_body = screens.now(lab)
    assert now_body["counts"]["messages_today"] == 1 and now_body["counts"]["jobs_done_today"] == 1
    assert lifecycle.echo_job(lab) is False
    assert len(list((lab / ".heliopause" / "done" / "factory").glob("m-*.json"))) == 1
    # Explicit roles.echo always creates a new message.
    m = roles.echo(lab, "factory", "second message")
    assert m["state"] == "done" and (lab / ".heliopause" / "done" / "factory" / f"{m['id']}.json").is_file()
    assert screens.now(lab)["counts"]["messages_today"] == 2


def test_roles_echo_is_atomic_and_unleasable_under_concurrent_consumer(tmp_path: Path, monkeypatch) -> None:
    from contextlib import contextmanager
    from email.message import Message
    from io import BytesIO
    from types import SimpleNamespace
    from atlas import __main__ as atlas_main, init, roles

    lab = tmp_path / "lab"
    init.ensure(lab)
    (lab / "atlas.json").write_text(json.dumps({"nodes": [{"id": "n1", "role": "factory"}]}), encoding="utf-8")
    monkeypatch.setattr(atlas_main, "LAB", True)
    monkeypatch.setattr(atlas_main, "LAB_DIR", lab)

    real_lock = roles._role_lock
    lock_entries = 0
    leased_ids: list[str] = []
    in_consumer = False

    @contextmanager
    def _racing_lock(root, role):
        nonlocal lock_entries, in_consumer
        if not in_consumer:
            lock_entries += 1
        with real_lock(root, role):
            yield
        # Right after echo releases the role lock, simulate a consumer racing to take + ack inbox items.
        if not in_consumer:
            in_consumer = True
            try:
                taken = roles.take(lab, "factory")
                for item in taken:
                    leased_ids.append(item["id"])
                    roles.ack(lab, "factory", item["id"])
            finally:
                in_consumer = False

    monkeypatch.setattr(roles, "_role_lock", _racing_lock)
    payload = json.dumps({"to": "factory", "text": "concurrent probe"}).encode("utf-8")
    headers = Message()
    for k, v in (
        ("Host", "127.0.0.1:8765"),
        ("Origin", "http://127.0.0.1:8765"),
        ("X-Atlas-UI", "test-nonce"),
        ("Sec-Fetch-Site", "same-origin"),
        ("Content-Type", "application/json"),
        ("Content-Length", str(len(payload))),
    ):
        headers[k] = v
    handler = SimpleNamespace(
        server=SimpleNamespace(ui_nonce="test-nonce", server_address=("127.0.0.1", 8765)),
        headers=headers,
        rfile=BytesIO(payload),
    )
    code, body = atlas_main._test_message_post(handler)
    assert code == 201, f"expected 201, got {code}: {body}"
    assert body["ok"] is True
    assert lock_entries == 1, f"echo took the role lock {lock_entries} times instead of 1"
    assert leased_ids == [], f"consumer leased the test job: {leased_ids}"
    done_path = lab / ".heliopause" / "done" / "factory" / f"{body['id']}.json"
    assert done_path.is_file()
    assert stat.S_IMODE(done_path.stat().st_mode) == 0o600
    assert json.loads(done_path.read_text(encoding="utf-8"))["state"] == "done"
    assert list((lab / ".heliopause" / "inbox" / "factory").glob("*.json")) == []
