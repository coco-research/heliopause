"""Sample Company mode, origin guards, startup restoration, port rebind, and caller folder safety tests."""

from __future__ import annotations

import importlib.util, json, os, re, signal, socket, stat, subprocess, sys, threading, time
from contextlib import contextmanager
from http.client import HTTPConnection, HTTPException
from pathlib import Path
import pytest

ROOT = Path(__file__).resolve().parents[1]
_PORT_RE = re.compile(r"http://127\.0\.0\.1:(\d+)/api/state")


def _env(home: Path, tmp_dir: Path, **extra: str) -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if not k.startswith(("ATLAS_", "HELIOPAUSE_"))}
    env.update(HOME=str(home), TMPDIR=str(tmp_dir), PYTHONPATH=str(ROOT),
               PYTHONDONTWRITEBYTECODE="1", NO_PROXY="127.0.0.1,localhost", no_proxy="127.0.0.1,localhost", **extra)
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
        resp = conn.getresponse(); raw = resp.read()
        return resp.status, (json.loads(raw) if raw else {})
    finally:
        conn.close()

def _wait_mode(port: int, want: str, timeout: float = 10.0) -> dict:
    deadline, last = time.monotonic() + timeout, None
    while time.monotonic() < deadline:
        try:
            code, data = _req(port, "GET", "/api/roles"); last = (code, data)
            if code == 200 and data.get("mode") == want:
                return data
        except (OSError, HTTPException):
            pass
        time.sleep(0.1)
    raise AssertionError(f"mode {want!r} not reached on :{port}; last={last}")

def _gate(port: int) -> dict[str, str]:
    code, state = _req(port, "GET", "/api/state")
    assert code == 200 and state.get("nonce")
    return {"Origin": f"http://127.0.0.1:{port}", "X-Atlas-UI": state["nonce"],
            "Sec-Fetch-Site": "same-origin", "Content-Type": "application/json"}

@contextmanager
def _spawn_up(home: Path, tmp_dir: Path, log_dir: Path, *extra: str, extra_env: dict[str, str] | None = None):
    out_log, err_log = log_dir / "up.out", log_dir / "up.err"
    with out_log.open("w", encoding="utf-8") as fout, err_log.open("w", encoding="utf-8") as ferr:
        proc = subprocess.Popen(
            [sys.executable, "-B", "-m", "heliopause", "up", "--port", "0", *extra],
            cwd=ROOT, env=_env(home, tmp_dir, **(extra_env or {})), stdin=subprocess.DEVNULL, stdout=fout, stderr=ferr,
        )
    try:
        deadline, port = time.monotonic() + 15.0, None
        while time.monotonic() < deadline:
            m = _PORT_RE.search(out_log.read_text(encoding="utf-8"))
            if m:
                port = int(m.group(1)); break
            assert proc.poll() is None, err_log.read_text(encoding="utf-8")
            time.sleep(0.1)
        assert port is not None, out_log.read_text() + err_log.read_text()
        yield proc, port
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill(); proc.wait(timeout=5)

@contextmanager
def _spawn_demo(tmp_path: Path, stem: str, *extra: str):
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0)); port = s.getsockname()[1]
    out_log, err_log = tmp_path / f"{stem}.out", tmp_path / f"{stem}.err"
    with out_log.open("w", encoding="utf-8") as fout, err_log.open("w", encoding="utf-8") as ferr:
        proc = subprocess.Popen(
            [sys.executable, "-B", str(ROOT / "scripts" / "demo_serve.py"), "--port", str(port), "--rate", "0.5", *extra],
            cwd=ROOT, env=_env(tmp_path / "home", tmp_path), stdout=fout, stderr=ferr,
        )
    try:
        yield proc, port, err_log
    finally:
        proc.send_signal(signal.SIGINT)
        try:
            proc.wait(timeout=8)
        except subprocess.TimeoutExpired:
            proc.terminate(); proc.wait(timeout=5)

def test_demo_serve_defaults_to_acme_without_traceback(tmp_path: Path) -> None:
    spec = importlib.util.spec_from_file_location("demo_serve", ROOT / "scripts" / "demo_serve.py")
    mod = importlib.util.module_from_spec(spec); spec.loader.exec_module(mod)
    assert mod.SRC == ROOT / "demo" / "acme"
    dest = mod.prepare(tmp_path / "heliopause-sample-check")
    assert all("{{" not in p.read_text(encoding="utf-8") for p in dest.rglob("*") if p.is_file())
    with _spawn_demo(tmp_path, "ds") as (_proc, port, err_log):
        assert _wait_mode(port, "sample", timeout=12.0)["mode"] == "sample"
        code, now = _req(port, "GET", "/api/now")
        assert code == 200 and now["counts"]["messages_today"] == 3 and now["counts"]["repos"] == 2
        assert sum(len(now["seats"][r]) for r in ("hq", "lab", "factory")) == 4
    assert "Traceback" not in err_log.read_text(encoding="utf-8")

@pytest.mark.parametrize("name", ["caller-demo-dir", "heliopause-sample-caller"])
def test_demo_serve_caller_root_survives_sigint(tmp_path: Path, name: str) -> None:
    caller = tmp_path / name; caller.mkdir()
    (caller / "keep.txt").write_text("caller data\n", encoding="utf-8")
    with _spawn_demo(tmp_path, name, "--root", str(caller)) as (proc, port, err_log):
        deadline, ready = time.monotonic() + 10.0, False
        while time.monotonic() < deadline:
            assert proc.poll() is None, err_log.read_text(encoding="utf-8")
            try:
                code, now = _req(port, "GET", "/api/now")
                if code == 200 and now["counts"]["messages_today"] == 3:
                    ready = True; break
            except OSError:
                pass
            time.sleep(0.1)
        assert ready, err_log.read_text(encoding="utf-8")
    assert caller.is_dir() and (caller / "keep.txt").read_text(encoding="utf-8") == "caller data\n"

def test_up_demo_never_touches_home_and_cleans_temp_dir(tmp_path: Path) -> None:
    home, tmp_dir = tmp_path / "home", tmp_path / "tmp"; home.mkdir(); tmp_dir.mkdir()
    with _spawn_up(home, tmp_dir, tmp_dir, "--demo") as (_proc, port):
        assert _wait_mode(port, "sample")["mode"] == "sample"
        assert len(list(tmp_dir.glob("heliopause-sample-*"))) == 1 and list(home.iterdir()) == []
    assert list(tmp_dir.glob("heliopause-sample-*")) == [] and list(home.iterdir()) == []

def test_mode_switch_restores_custom_lab_and_guards_origin(tmp_path: Path) -> None:
    home, tmp_dir, custom = tmp_path / "home", tmp_path / "tmp", tmp_path / "custom-lab"
    home.mkdir(); tmp_dir.mkdir()
    secret = "tok_should_never_hit_disk_987654"
    with _spawn_up(home, tmp_dir, tmp_dir, "--lab", str(custom), extra_env={"TEST_SECRET_TOKEN": secret}) as (proc, port):
        assert _wait_mode(port, "own")["mode"] == "own"
        pid, before_custom, before_home, gate = proc.pid, _snap(custom), _snap(home), _gate(port)
        for bad in ({"X-Atlas-UI": "bad"}, {"Origin": "https://evil.test"}, {"Sec-Fetch-Site": "cross-site"}):
            assert _req(port, "POST", "/api/mode/sample", b"{}", {**gate, **bad})[0] == 403
        assert _snap(custom) == before_custom
        assert _req(port, "POST", "/api/mode/sample", b"{}", gate) == (202, {"mode": "sample", "restarting": True})
        assert _wait_mode(port, "sample")["mode"] == "sample" and proc.pid == pid
        sample_dirs = list(tmp_dir.glob("heliopause-sample-*"))
        assert len(sample_dirs) == 1
        raw = (sample_dirs[0] / ".sample-origin.json").read_text(encoding="utf-8")
        doc = json.loads(raw)
        assert set(doc.keys()) == {"argv", "atlas_lab"} and "env" not in doc and secret not in raw and "TEST_SECRET_TOKEN" not in raw
        assert _snap(custom) == before_custom and _snap(home) == before_home
        assert _req(port, "POST", "/api/mode/own", b"{}", _gate(port)) == (202, {"mode": "own", "restarting": True})
        assert _wait_mode(port, "own")["mode"] == "own" and proc.pid == pid and list(tmp_dir.glob("heliopause-sample-*")) == []
        assert sorted(_req(port, "GET", "/api/state")[1]["nodes"]) == ["lead", "owner", "worker"]
        assert _snap(custom) == before_custom and _snap(home) == before_home


def test_sample_unavailable_returns_507_no_exec(tmp_path: Path) -> None:
    home, tmp_dir = tmp_path / "home", tmp_path / "ro-tmp"; home.mkdir(); tmp_dir.mkdir()
    lab = home / "heliopause-lab"; tmp_dir.chmod(0o555)
    try:
        with _spawn_up(home, tmp_dir, tmp_path) as (_proc, port):
            _wait_mode(port, "own"); before_lab = _snap(lab)
            assert _req(port, "POST", "/api/mode/sample", b"{}", _gate(port)) == (507, {"error": "sample_unavailable"})
            assert _req(port, "GET", "/api/roles")[1]["mode"] == "own" and _snap(lab) == before_lab
    finally:
        tmp_dir.chmod(0o755)


def test_port_rebind_retry_and_busy_exit(tmp_path: Path, monkeypatch) -> None:
    from atlas.__main__ import main, make_server

    holder = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    holder.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    holder.bind(("127.0.0.1", 0)); holder.listen(1); port = holder.getsockname()[1]
    t = threading.Thread(target=lambda: (time.sleep(0.15), holder.close()), daemon=True); t.start()
    server = make_server(tmp_path, port, watch=False)
    try:
        assert server.server_address[1] == port
    finally:
        server.server_close(); t.join(timeout=2)
    busy = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    busy.bind(("127.0.0.1", 0)); busy.listen(1); busy_port = busy.getsockname()[1]
    monkeypatch.setattr("atlas.__main__._BIND_RETRIES", 3); monkeypatch.setattr("atlas.__main__._BIND_DELAY", 0.02)
    try:
        with pytest.raises(SystemExit) as exc:
            main(["--root", str(tmp_path), "--port", str(busy_port), "--no-ring"])
        assert f"127.0.0.1:{busy_port}" in str(exc.value)
    finally:
        busy.close()


def test_mode_own_keeps_unmarked_folder_and_removes_marked_sample(tmp_path: Path) -> None:
    spec = importlib.util.spec_from_file_location("demo_serve", ROOT / "scripts" / "demo_serve.py")
    mod = importlib.util.module_from_spec(spec); spec.loader.exec_module(mod)
    home, tmp_dir = tmp_path / "home", tmp_path / "tmp"; home.mkdir(); tmp_dir.mkdir()

    unmarked = tmp_dir / "heliopause-sample-caller"
    mod.prepare(unmarked)
    (unmarked / "keep.txt").write_text("caller data\n", encoding="utf-8")
    logs_unmarked = tmp_path / "logs-unmarked"; logs_unmarked.mkdir()
    with _spawn_up(home, tmp_dir, logs_unmarked, "--sample-dir", str(unmarked)) as (_proc, port):
        assert _wait_mode(port, "sample")["mode"] == "sample"
        assert _req(port, "POST", "/api/mode/own", b"{}", _gate(port)) == (202, {"mode": "own", "restarting": True})
        assert _wait_mode(port, "own")["mode"] == "own"
    assert unmarked.is_dir() and (unmarked / "keep.txt").read_text(encoding="utf-8") == "caller data\n"

    marked = tmp_dir / "heliopause-sample-owned"
    mod.prepare(marked)
    (marked / ".heliopause-sample").write_text("1\n", encoding="utf-8")
    logs_marked = tmp_path / "logs-marked"; logs_marked.mkdir()
    with _spawn_up(home, tmp_dir, logs_marked, "--sample-dir", str(marked)) as (_proc, port):
        assert _wait_mode(port, "sample")["mode"] == "sample"
        assert _req(port, "POST", "/api/mode/own", b"{}", _gate(port)) == (202, {"mode": "own", "restarting": True})
        assert _wait_mode(port, "own")["mode"] == "own"
    assert not marked.exists()


def test_reexec_error_not_masked_by_cleanup_error(tmp_path: Path, monkeypatch) -> None:
    import atlas.__main__ as main_mod
    from atlas import labfs

    cleanup_calls: list[Path] = []
    drop_dir = tmp_path / "heliopause-sample-drop"

    class _FakeServer:
        server_address = ("127.0.0.1", 0)
        _pending_exec = (["/nonexistent-binary"], {})
        _pending_cleanup = drop_dir

        def serve_forever(self) -> None:
            return None

        def server_close(self) -> None:
            return None

    def _fail_exec(_argv, _env) -> None:
        raise OSError("exec failed")

    def _fail_cleanup(path: Path | str) -> None:
        cleanup_calls.append(Path(path))
        raise OSError("cleanup failed")

    monkeypatch.setattr(main_mod, "make_server", lambda *a, **kw: _FakeServer())
    monkeypatch.setattr(main_mod, "_reexec", _fail_exec)
    monkeypatch.setattr(labfs, "remove_sample_dir", _fail_cleanup)

    with pytest.raises(OSError, match="exec failed"):
        main_mod.main(["--root", str(tmp_path), "--port", "0", "--no-ring"])
    assert cleanup_calls == [drop_dir]


def test_api_now_reports_mode_in_sample_and_own(tmp_path: Path) -> None:
    home, tmp_dir, logs = tmp_path / "home", tmp_path / "tmp", tmp_path / "logs"
    for p in (home, tmp_dir, logs):
        p.mkdir()
    with _spawn_up(home, tmp_dir, logs) as (_proc, port):
        code, now_own = _req(port, "GET", "/api/now")
        assert code == 200 and now_own.get("mode") == "own"
        code, body = _req(port, "POST", "/api/mode/sample", b"{}", headers=_gate(port))
        assert code == 202 and body.get("mode") == "sample"
        _wait_mode(port, "sample")
        code, now_sample = _req(port, "GET", "/api/now")
        assert code == 200 and now_sample.get("mode") == "sample"


def test_orig_argv_for_keeps_start_route(monkeypatch) -> None:
    import atlas.__main__ as main_mod

    monkeypatch.setattr(sys, "argv", ["/x/atlas/__main__.py"])

    monkeypatch.setattr(sys, "orig_argv", ["python3", "-B", "-m", "atlas", "up"], raising=False)
    clone_argv = main_mod._orig_argv_for(["up"])
    assert clone_argv[1:3] == ["-B", "-m"]
    assert clone_argv[3] == "atlas"

    monkeypatch.setattr(sys, "orig_argv", ["python3", "-B", "-m", "heliopause", "up"], raising=False)
    launcher_argv = main_mod._orig_argv_for(["up"])
    assert launcher_argv[1:3] == ["-B", "-m"]
    assert launcher_argv[3] == "heliopause"


def test_wait_mode_retries_incomplete_read(monkeypatch: pytest.MonkeyPatch) -> None:
    from http.client import IncompleteRead

    calls = 0

    def _flaky_req(*_args, **_kwargs):
        nonlocal calls
        calls += 1
        if calls == 1:
            raise IncompleteRead(b"")
        return 200, {"mode": "own"}

    monkeypatch.setattr(sys.modules[__name__], "_req", _flaky_req)
    assert _wait_mode(0, "own", timeout=2) == {"mode": "own"}
    assert calls == 2
