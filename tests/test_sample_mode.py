"""AC-2, AC-2b, AC-2c, ADV-1 (/api/mode/*), ADV-2, Steve D1 and D2 for Sample Company mode."""

from __future__ import annotations

import importlib.util, json, os, re, socket, stat, subprocess, sys, threading, time
from contextlib import contextmanager
from http.client import HTTPConnection
from pathlib import Path
import pytest

ROOT = Path(__file__).resolve().parents[1]
_PORT_RE = re.compile(r"http://127\.0\.0\.1:(\d+)/api/state")


def _env(home: Path, tmp_dir: Path) -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if not k.startswith(("ATLAS_", "HELIOPAUSE_"))}
    env.update(HOME=str(home), TMPDIR=str(tmp_dir), PYTHONPATH=str(ROOT),
               PYTHONDONTWRITEBYTECODE="1", NO_PROXY="127.0.0.1,localhost", no_proxy="127.0.0.1,localhost")
    return env


def _snap(root: Path) -> dict[str, tuple]:
    if not root.exists():
        return {}
    out: dict[str, tuple] = {}
    for p in sorted(root.rglob("*")):
        st, rel = p.lstat(), str(p.relative_to(root))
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


def _wait_mode(port: int, want: str, timeout: float = 10.0) -> dict:
    deadline, last = time.monotonic() + timeout, None
    while time.monotonic() < deadline:
        try:
            code, data = _req(port, "GET", "/api/roles")
            last = (code, data)
            if code == 200 and data.get("mode") == want:
                return data
        except OSError:
            pass
        time.sleep(0.1)
    raise AssertionError(f"mode {want!r} not reached on :{port}; last={last}")


def _gate(port: int) -> dict[str, str]:
    code, state = _req(port, "GET", "/api/state")
    assert code == 200 and state.get("nonce")
    return {"Origin": f"http://127.0.0.1:{port}", "X-Atlas-UI": state["nonce"],
            "Sec-Fetch-Site": "same-origin", "Content-Type": "application/json"}


@contextmanager
def _spawn_up(home: Path, tmp_dir: Path, log_dir: Path, *extra: str):
    out_log, err_log = log_dir / "up.out", log_dir / "up.err"
    with out_log.open("w", encoding="utf-8") as fout, err_log.open("w", encoding="utf-8") as ferr:
        proc = subprocess.Popen(
            [sys.executable, "-B", "-m", "heliopause", "up", "--port", "0", *extra],
            cwd=ROOT, env=_env(home, tmp_dir), stdin=subprocess.DEVNULL, stdout=fout, stderr=ferr,
        )
    try:
        deadline, port = time.monotonic() + 15.0, None
        while time.monotonic() < deadline:
            m = _PORT_RE.search(out_log.read_text(encoding="utf-8"))
            if m:
                port = int(m.group(1))
                break
            assert proc.poll() is None, err_log.read_text(encoding="utf-8")
            time.sleep(0.1)
        assert port is not None, out_log.read_text() + err_log.read_text()
        yield proc, port
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=5)


def test_demo_serve_defaults_to_acme_without_traceback(tmp_path: Path) -> None:
    spec = importlib.util.spec_from_file_location("demo_serve", ROOT / "scripts" / "demo_serve.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    assert mod.SRC == ROOT / "demo" / "acme"
    dest = tmp_path / "heliopause-sample-check"
    mod.prepare(dest)
    assert all("{{" not in p.read_text(encoding="utf-8") for p in dest.rglob("*") if p.is_file())
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    out_log, err_log = tmp_path / "ds.out", tmp_path / "ds.err"
    with out_log.open("w", encoding="utf-8") as fout, err_log.open("w", encoding="utf-8") as ferr:
        proc = subprocess.Popen(
            [sys.executable, "-B", str(ROOT / "scripts" / "demo_serve.py"), "--port", str(port), "--rate", "0.5"],
            cwd=ROOT, env=_env(tmp_path / "home", tmp_path), stdout=fout, stderr=ferr,
        )
    try:
        assert _wait_mode(port, "sample", timeout=12.0)["mode"] == "sample"
        code, now = _req(port, "GET", "/api/now")
        assert code == 200 and now["counts"]["messages_today"] == 3 and now["counts"]["repos"] == 2
        assert sum(len(now["seats"][r]) for r in ("hq", "lab", "factory")) == 4
    finally:
        proc.terminate()
        proc.wait(timeout=8)
    assert "Traceback" not in err_log.read_text(encoding="utf-8")


def test_up_demo_never_touches_home_and_cleans_temp_dir(tmp_path: Path) -> None:
    home, tmp_dir = tmp_path / "home", tmp_path / "tmp"
    home.mkdir(); tmp_dir.mkdir()
    with _spawn_up(home, tmp_dir, tmp_dir, "--demo") as (_proc, port):
        assert _wait_mode(port, "sample")["mode"] == "sample"
        assert len(list(tmp_dir.glob("heliopause-sample-*"))) == 1 and list(home.iterdir()) == []
    assert list(tmp_dir.glob("heliopause-sample-*")) == [] and list(home.iterdir()) == []


def test_mode_switch_restores_custom_lab_d1_and_guards_adv1_adv2(tmp_path: Path) -> None:
    home, tmp_dir, custom = tmp_path / "home", tmp_path / "tmp", tmp_path / "custom-lab"
    home.mkdir(); tmp_dir.mkdir()
    with _spawn_up(home, tmp_dir, tmp_dir, "--lab", str(custom)) as (proc, port):
        assert _wait_mode(port, "own")["mode"] == "own"
        pid, before_custom, before_home, gate = proc.pid, _snap(custom), _snap(home), _gate(port)
        # ADV-1 refusals leave custom lab untouched.
        assert _req(port, "POST", "/api/mode/sample", b"{}", {**gate, "X-Atlas-UI": "bad"})[0] == 403
        assert _req(port, "POST", "/api/mode/sample", b"{}", {**gate, "Origin": "https://evil.test"})[0] == 403
        assert _req(port, "POST", "/api/mode/sample", b"{}", {**gate, "Sec-Fetch-Site": "cross-site"})[0] == 403
        assert _snap(custom) == before_custom
        # AC-2c: own -> sample keeps PID & port; own lab & home byte-identical (ADV-2).
        assert _req(port, "POST", "/api/mode/sample", b"{}", gate) == (202, {"mode": "sample", "restarting": True})
        assert _wait_mode(port, "sample")["mode"] == "sample" and proc.pid == pid
        assert len(list(tmp_dir.glob("heliopause-sample-*"))) == 1
        assert _snap(custom) == before_custom and _snap(home) == before_home
        # AC-2c + D1: sample -> own deletes temp folder and returns to the exact custom lab.
        assert _req(port, "POST", "/api/mode/own", b"{}", _gate(port)) == (202, {"mode": "own", "restarting": True})
        assert _wait_mode(port, "own")["mode"] == "own" and proc.pid == pid
        assert list(tmp_dir.glob("heliopause-sample-*")) == []
        assert sorted(_req(port, "GET", "/api/state")[1]["nodes"]) == ["lead", "owner", "worker"]
        assert _snap(custom) == before_custom and _snap(home) == before_home


def test_sample_unavailable_returns_507_no_exec(tmp_path: Path) -> None:
    home, tmp_dir = tmp_path / "home", tmp_path / "ro-tmp"
    home.mkdir(); tmp_dir.mkdir()
    lab = home / "heliopause-lab"
    tmp_dir.chmod(0o555)
    try:
        with _spawn_up(home, tmp_dir, tmp_path) as (_proc, port):
            _wait_mode(port, "own")
            before_lab = _snap(lab)
            assert _req(port, "POST", "/api/mode/sample", b"{}", _gate(port)) == (507, {"error": "sample_unavailable"})
            assert _req(port, "GET", "/api/roles")[1]["mode"] == "own" and _snap(lab) == before_lab
    finally:
        tmp_dir.chmod(0o755)


def test_d2_port_rebind_retry_and_busy_exit_with_fake_exec(tmp_path: Path, monkeypatch) -> None:
    from atlas.__main__ import main, make_server

    holder = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    holder.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    holder.bind(("127.0.0.1", 0)); holder.listen(1)
    port = holder.getsockname()[1]
    t = threading.Thread(target=lambda: (time.sleep(0.15), holder.close()), daemon=True)
    t.start()
    server = make_server(tmp_path, port, watch=False)
    try:
        assert server.server_address[1] == port
    finally:
        server.server_close(); t.join(timeout=2)

    busy = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    busy.bind(("127.0.0.1", 0)); busy.listen(1)
    busy_port = busy.getsockname()[1]
    monkeypatch.setattr("atlas.__main__._BIND_RETRIES", 3)
    monkeypatch.setattr("atlas.__main__._BIND_DELAY", 0.02)
    try:
        with pytest.raises(SystemExit) as exc:
            main(["--root", str(tmp_path), "--port", str(busy_port), "--no-ring"])
        assert f"127.0.0.1:{busy_port}" in str(exc.value)
    finally:
        busy.close()
