"""AC-3, AC-3b, ADV-1 (/api/test-message), ADV-5, and roles.echo idempotency tests."""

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

        # ADV-1: missing/stale nonce, foreign Origin, cross-site Sec-Fetch-Site -> 403, zero writes.
        payload = json.dumps({"to": "factory", "text": "hi"}).encode()
        assert _req(port, "POST", "/api/test-message", payload, {**gate, "X-Atlas-UI": "stale"})[0] == 403
        assert _req(port, "POST", "/api/test-message", payload, {k: v for k, v in gate.items() if k != "X-Atlas-UI"})[0] == 403
        assert _req(port, "POST", "/api/test-message", payload, {**gate, "Origin": "https://evil.test"})[0] == 403
        assert _req(port, "POST", "/api/test-message", payload, {**gate, "Sec-Fetch-Site": "cross-site"})[0] == 403

        # ADV-5: 201 chars or line break -> 400; 2 KB body -> 403; unknown role -> 400; zero writes.
        assert _req(port, "POST", "/api/test-message", json.dumps({"to": "factory", "text": "x" * 201}).encode(), gate)[0] == 400
        assert _req(port, "POST", "/api/test-message", json.dumps({"to": "factory", "text": "a\nb"}).encode(), gate)[0] == 400
        assert _req(port, "POST", "/api/test-message", json.dumps({"to": "factory", "text": "a\rb"}).encode(), gate)[0] == 400
        assert _req(port, "POST", "/api/test-message", json.dumps({"to": "factory", "text": ""}).encode(), gate)[0] == 400
        assert _req(port, "POST", "/api/test-message", json.dumps({"to": "boss", "text": "hi"}).encode(), gate)[0] == 400
        assert _req(port, "POST", "/api/test-message", json.dumps({"to": "factory", "text": "a", "pad": "z" * 2048}).encode(), gate)[0] == 403
        assert _snap(sample_lab) == before_snap

        # AC-3: valid send -> 201, counts +1, file exists at returned path.
        code, res = _req(port, "POST", "/api/test-message", payload, gate)
        assert code == 201 and res["ok"] is True and res["id"].startswith("m-")
        assert isinstance(res["ms"], int) and res["ms"] >= 0
        assert res["file"] == f".heliopause/done/factory/{res['id']}.json"
        assert (sample_lab / res["file"]).is_file()
        code, after_now = _req(port, "GET", "/api/now")
        assert code == 200 and after_now["counts"]["messages_today"] == 4 and after_now["counts"]["jobs_done_today"] == 2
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
