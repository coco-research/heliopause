"""Playwright E2E tests for Heliopause 1.0 first-run, sample mode, test message, setup, legacy banner, and error states."""

from __future__ import annotations

import hashlib, json, os, socket, subprocess, sys, time, urllib.request
from pathlib import Path
import pytest

pw = pytest.importorskip("playwright.sync_api")

REPO = Path(__file__).resolve().parent.parent
SHOTS_DIR = Path(os.environ["HELIOPAUSE_SHOTS_DIR"]) if os.environ.get("HELIOPAUSE_SHOTS_DIR") else None
VIEWPORTS = ((1440, 900, "1440"), (960, 900, "960"))


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _tree_hash(root: Path) -> str:
    h = hashlib.sha256()
    if not root.exists():
        return "missing"
    for p in sorted(root.rglob("*")):
        rel = p.relative_to(root).as_posix()
        tag = f"L:{rel}:{os.readlink(p)}" if p.is_symlink() else (f"D:{rel}" if p.is_dir() else f"F:{rel}:{hashlib.sha256(p.read_bytes()).hexdigest()}")
        h.update((tag + "\n").encode())
    return h.hexdigest()


def _base_env(home: Path, tmpdir: Path, extra_path: str = "") -> dict[str, str]:
    return {
        "PATH": (f"{extra_path}:" if extra_path else "") + os.environ.get("PATH", "/usr/bin:/bin"),
        "HOME": str(home), "TMPDIR": str(tmpdir), "PYTHONDONTWRITEBYTECODE": "1",
        "NO_PROXY": "127.0.0.1,localhost", "no_proxy": "127.0.0.1,localhost",
    }


def _start_server(home: Path, tmpdir: Path, port: int, extra_args: tuple[str, ...] = (), extra_path: str = "") -> subprocess.Popen:
    proc = subprocess.Popen(
        [sys.executable, "-B", "-m", "heliopause", "up", "--port", str(port), *extra_args],
        cwd=str(REPO), env=_base_env(home, tmpdir, extra_path),
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
    )
    opener, end = urllib.request.build_opener(urllib.request.ProxyHandler({})), time.monotonic() + 12.0
    while time.monotonic() < end:
        if proc.poll() is not None:
            raise AssertionError(f"server exited early ({proc.returncode}): {proc.stderr.read()}")
        try:
            with opener.open(f"http://127.0.0.1:{port}/api/roles", timeout=1.0) as res:
                if res.status == 200:
                    return proc
        except Exception:
            time.sleep(0.1)
    raise AssertionError(f"server on 127.0.0.1:{port} did not become ready")


def _stop_server(proc: subprocess.Popen | None) -> None:
    if proc is None or proc.poll() is not None:
        return
    proc.terminate()
    try:
        proc.wait(timeout=6)
    except subprocess.TimeoutExpired:
        proc.kill(); proc.wait(timeout=3)


def _launch_browser(p):
    for kwargs in ({}, {"channel": "chrome"}):
        try:
            return p.chromium.launch(**kwargs)
        except Exception:
            continue
    pytest.skip("no Chromium or Chrome browser available for Playwright")


def _attach_guards(page) -> dict:
    log = {"console": [], "page": [], "external": [], "favicon": [], "allow_errors": False}
    page.on("console", lambda m: log["console"].append(m.text) if m.type == "error" and not log["allow_errors"] else None)
    page.on("pageerror", lambda e: log["page"].append(str(e)))
    page.on("request", lambda r: log["external"].append(r.url) if r.url.startswith("http") and not r.url.startswith("http://127.0.0.1:") else None)
    page.on("response", lambda r: log["favicon"].append((r.url, r.status)) if "/favicon." in r.url and r.status != 200 else None)
    return log


def _set_theme(page, theme: str) -> None:
    btn = page.locator(f'.hp .theme button[data-theme-mode="{theme}"]')
    if btn.count() and btn.is_visible():
        btn.click()
    else:
        page.evaluate("(t) => { document.documentElement.setAttribute('data-theme', t); localStorage.setItem('atlas.theme', t); }", theme)
    page.wait_for_timeout(50)


def _check_and_shot(page, frame: str) -> None:
    if SHOTS_DIR:
        SHOTS_DIR.mkdir(parents=True, exist_ok=True)
    for w, h, tag in VIEWPORTS:
        page.set_viewport_size({"width": w, "height": h})
        for theme in ("light", "dark"):
            _set_theme(page, theme)
            assert page.evaluate("() => document.documentElement.scrollWidth - document.documentElement.clientWidth") <= 1, f"{frame} {tag}-{theme} overflow"
            if SHOTS_DIR:
                page.screenshot(path=str(SHOTS_DIR / f"{frame}-{tag}-{theme}.png"), full_page=False)
    page.set_viewport_size({"width": 1440, "height": 900}); _set_theme(page, "light")


def _flat(loc) -> str:
    return " ".join(loc.inner_text().split())


@pytest.mark.journey
def test_first_run_sample_message_setup_and_errors(tmp_path: Path):
    home, fake_bin, tmpdir = tmp_path / "home", tmp_path / "bin", tmp_path / "tmp"
    for d in (home, fake_bin, tmpdir):
        d.mkdir()
    for name in ("claude", "codex"):
        exe = fake_bin / name; exe.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8"); exe.chmod(0o755)
    port, proc = _free_port(), None
    base = f"http://127.0.0.1:{port}/"
    try:
        proc = _start_server(home, tmpdir, port, extra_path=str(fake_bin))
        lab = home / "heliopause-lab"
        lab_before = _tree_hash(lab)
        with pw.sync_playwright() as p:
            browser = _launch_browser(p)
            page = browser.new_context(viewport={"width": 1440, "height": 900}).new_page()
            log = _attach_guards(page)

            # Welcome screen, theme persistence across reload, and SVG favicon 200
            page.goto(base, wait_until="networkidle")
            page.locator('[data-action="open-sample"]').wait_for(timeout=5000)
            assert "#/welcome" in page.url
            _set_theme(page, "dark"); page.reload(wait_until="networkidle")
            assert page.evaluate("() => document.documentElement.getAttribute('data-theme')") == "dark"
            _check_and_shot(page, "welcome-dark")

            # Read-only TMPDIR -> 507 alert, own lab untouched; loading skeleton during switch
            tmpdir.chmod(0o555); log["allow_errors"] = True
            page.locator('[data-action="open-sample"]').click()
            err_box = page.locator('.hp-sample-err[role="alert"]'); err_box.wait_for(timeout=5000)
            assert "The sample company didn't open." in err_box.inner_text() and _tree_hash(lab) == lab_before
            _check_and_shot(page, "sample-unavailable")
            page.evaluate("() => window.HP.renderLoading(document.getElementById('hp-view'), 'Opening Sample Company...')")
            page.locator(".skel").first.wait_for(timeout=3000)
            _check_and_shot(page, "sample-loading")
            page.reload(wait_until="networkidle"); tmpdir.chmod(0o700); log["allow_errors"] = False

            # Open Sample Company (<= 2 clicks, < 10s)
            t0 = time.monotonic(); log["allow_errors"] = True
            page.locator('[data-action="open-sample"]').click()
            page.locator(".modebar").wait_for(timeout=10000); log["allow_errors"] = False
            assert (time.monotonic() - t0) < 10.0 and _tree_hash(lab) == lab_before
            sub_txt = page.locator(".sub").inner_text()
            assert "Acme Studio" in page.locator(".modebar").inner_text() and "3 messages today" in sub_txt and "queue 1 done" in sub_txt
            _check_and_shot(page, "sample-open")

            # Send a test message -> focus -> Delivered -> 4 messages today, You -> Builder
            page.locator('.modebar [data-action="open-test-composer"]').click()
            page.locator("#hp-compose-msg").wait_for(timeout=3000)
            page.wait_for_function("() => document.activeElement && document.activeElement.id === 'hp-compose-msg'", timeout=3000)
            page.locator('[data-action="submit-test-message"]').click()
            ok = page.locator('.compose .result.ok[role="status"]'); ok.wait_for(timeout=5000)
            assert "Delivered" in ok.inner_text() and "saved as a done message for Builder in" in ok.inner_text()
            assert "4 messages today" in page.locator(".sub").inner_text() and "queue 2 done" in page.locator(".sub").inner_text()
            assert "You → Builder" in _flat(page.locator(".msg.new"))
            _check_and_shot(page, "message-sent")

            # Server restart rotates nonce -> 403 -> Reload page recovers
            _stop_server(proc)
            proc = _start_server(home, tmpdir, port, extra_args=("--demo",), extra_path=str(fake_bin))
            log["allow_errors"] = True
            page.locator('[data-action="submit-test-message"]').click()
            bad = page.locator('.compose .result.bad[role="alert"]'); bad.wait_for(timeout=5000)
            assert "Not sent." in bad.inner_text()
            page.locator('[data-action="reload-page"]').wait_for(timeout=3000)
            _check_and_shot(page, "expired-key")
            log["allow_errors"] = False
            page.locator('[data-action="reload-page"]').click()
            page.locator(".modebar").wait_for(timeout=5000)

            # Switch to My Setup: sample temp dir removed, returns to own Welcome
            sample_dirs = list(tmpdir.glob("heliopause-sample-*"))
            log["allow_errors"] = True
            page.locator('[data-action="switch-to-own"]').click()
            page.locator('[data-action="start-setup"]').wait_for(timeout=10000); log["allow_errors"] = False
            assert not [d for d in sample_dirs if d.exists()]

            # Start Setup Wizard -> Step 5 proof + focused Open Now (1 message) -> Now
            page.locator('[data-action="start-setup"]').click()
            for label in ("Find my tools", "Next: pick roles", "Next"):
                page.get_by_role("button", name=label).wait_for(timeout=5000)
                page.get_by_role("button", name=label).click()
            page.locator(".hp-setup .proof").wait_for(timeout=8000)
            txt = page.locator(".hp-setup").inner_text()
            assert "You're set up." in txt and "Self-test passed" in txt
            assert "Visible right away in Now: 1 message today · 1 queue done" in txt
            open_now = page.get_by_role("link", name="Open Now (1 message)")
            assert open_now.evaluate("el => el === document.activeElement")
            _check_and_shot(page, "setup-complete")
            open_now.click(); page.locator(".sub").wait_for(timeout=5000)
            assert "1 message today" in page.locator(".sub").inner_text() and "You → Worker" in _flat(page.locator(".msgs"))
            assert not (log["console"] or log["page"] or log["external"] or log["favicon"]), log
            browser.close()
    finally:
        if tmpdir.exists():
            tmpdir.chmod(0o700)
        _stop_server(proc)


@pytest.mark.journey
def test_legacy_banner_and_offline_recovery(tmp_path: Path):
    home, tmpdir = tmp_path / "home", tmp_path / "tmp"
    home.mkdir(); tmpdir.mkdir()
    res = subprocess.run([sys.executable, "-B", "-m", "atlas", "init", "--dir", str(home / "atlas-lab"), "--yes"],
                         cwd=str(REPO), env=_base_env(home, tmpdir), capture_output=True, text=True, timeout=20)
    assert res.returncode == 0, res.stderr
    cfg, lab = home / ".atlas", home / "atlas-lab"
    for d in (cfg, lab / ".atlas"):
        d.mkdir(exist_ok=True); d.chmod(0o700)
        tok = d / "token"; tok.write_text("legacy-test-token-value-1234567890abcdef", encoding="utf-8"); tok.chmod(0o600)
    (cfg / "lab").write_text(f"{lab}\n", encoding="utf-8")
    cfg_before, lab_before, port, proc = _tree_hash(cfg), _tree_hash(lab), _free_port(), None
    try:
        proc = _start_server(home, tmpdir, port)
        with pw.sync_playwright() as p:
            browser = _launch_browser(p)
            page = browser.new_context(viewport={"width": 1440, "height": 900}).new_page()
            log = _attach_guards(page)

            # Legacy ~/.atlas lands on Now, banner shows, zero writes
            page.goto(f"http://127.0.0.1:{port}/", wait_until="networkidle")
            page.locator(".hp-legacy-banner").wait_for(timeout=5000)
            assert "#/welcome" not in page.url
            page.locator('[data-action="view-migrate-plan"]').click()
            assert "heliopause migrate --dry-run" in page.locator(".migrate-details").inner_text()
            _check_and_shot(page, "legacy-banner")
            page.locator('[data-action="keep-legacy"]').click()
            assert page.locator(".hp-legacy-banner").count() == 0
            page.reload(wait_until="networkidle"); page.locator(".sub").wait_for(timeout=5000)
            assert page.locator(".hp-legacy-banner").count() == 0
            assert _tree_hash(cfg) == cfg_before and _tree_hash(lab) == lab_before

            # Stop server -> live poll shows offline alert -> restart + Retry recovers
            log["allow_errors"] = True; _stop_server(proc); proc = None
            down = page.locator('.down[role="alert"]'); down.wait_for(timeout=9000)
            assert f"heliopause up --port {port}" in down.inner_text() and "cd " not in down.inner_text() and f"127.0.0.1:{port}" in down.inner_text()
            _check_and_shot(page, "offline-recovery")
            proc = _start_server(home, tmpdir, port); log["allow_errors"] = False
            down.get_by_role("button", name="Retry").click()
            page.wait_for_function("() => !document.querySelector('.down')", timeout=5000)
            assert "Live" in page.locator("#hp-live").inner_text()
            assert not (log["console"] or log["page"] or log["external"] or log["favicon"]), log
            browser.close()
    finally:
        _stop_server(proc)


@pytest.mark.journey
def test_composer_holds_post_across_poll_redraw_and_renders_error_in_live_box(tmp_path: Path):
    home, tmpdir = tmp_path / "home", tmp_path / "tmp"
    home.mkdir(); tmpdir.mkdir()
    port, proc = _free_port(), None
    base = f"http://127.0.0.1:{port}/"
    try:
        proc = _start_server(home, tmpdir, port, extra_args=("--demo",))
        with pw.sync_playwright() as p:
            browser = _launch_browser(p)
            page = browser.new_context(viewport={"width": 1440, "height": 900}).new_page()
            log = _attach_guards(page)

            held: list = []
            now_mode = {"step": 0}

            def on_post(route):
                held.append(route)

            def on_now(route):
                resp = route.fetch()
                if now_mode["step"] == 0:
                    route.fulfill(response=resp)
                    return
                data = json.loads(resp.body())
                if now_mode["step"] == 1:
                    data["sentence"] = "Poll redraw during first held POST."
                elif now_mode["step"] == 2:
                    data["sentence"] = "Poll redraw during second held POST."
                route.fulfill(
                    status=resp.status,
                    content_type="application/json",
                    body=json.dumps(data),
                )

            page.route("**/api/test-message", on_post)
            page.route("**/api/now", on_now)

            page.goto(base, wait_until="networkidle")
            page.locator('.modebar [data-action="open-test-composer"]').click()
            page.locator("#hp-compose-msg").wait_for(timeout=3000)
            page.wait_for_function("() => document.activeElement && document.activeElement.id === 'hp-compose-msg'", timeout=3000)

            # Hold 1st POST in flight until a real poll redraw replaces the composer DOM node.
            page.evaluate("() => { document.querySelector('.compose').__hpTag = 'box1'; }")
            now_mode["step"] = 1
            page.locator("#hp-compose-msg").press("Enter")
            deadline = time.monotonic() + 5.0
            while len(held) < 1 and time.monotonic() < deadline:
                page.wait_for_timeout(50)
            assert len(held) == 1
            assert page.locator('[data-action="submit-test-message"]').is_disabled()

            page.wait_for_function(
                "() => { var h = document.querySelector('.ph h1'); var c = document.querySelector('.compose'); "
                "return h && h.textContent === 'Poll redraw during first held POST.' && c && !c.__hpTag; }",
                timeout=10000,
            )
            assert page.locator('[data-action="submit-test-message"]').is_disabled()
            page.locator("#hp-compose-msg").press("Enter")
            page.wait_for_timeout(150)
            assert len(held) == 1, "Enter during held POST after redraw sent a duplicate POST"

            held[0].continue_()
            page.locator('.compose .result.ok[role="status"]').wait_for(timeout=5000)

            # Hold 2nd POST after delivery, trigger another poll redraw, then fail it -> error on live box.
            page.evaluate("() => { document.querySelector('.compose').__hpTag = 'box2'; }")
            page.locator("#hp-compose-msg").fill("Second held message")
            now_mode["step"] = 2
            page.locator("#hp-compose-msg").press("Enter")
            deadline = time.monotonic() + 5.0
            while len(held) < 2 and time.monotonic() < deadline:
                page.wait_for_timeout(50)
            assert len(held) == 2
            assert page.locator('[data-action="submit-test-message"]').is_disabled()

            page.wait_for_function(
                "() => { var h = document.querySelector('.ph h1'); var c = document.querySelector('.compose'); "
                "return h && h.textContent === 'Poll redraw during second held POST.' && c && !c.__hpTag; }",
                timeout=10000,
            )
            assert page.locator('[data-action="submit-test-message"]').is_disabled()
            assert page.locator("#hp-compose-msg").input_value() == "Second held message"
            page.locator("#hp-compose-msg").press("Enter")
            page.wait_for_timeout(150)
            assert len(held) == 2, "Enter during held 2nd POST after redraw sent a duplicate POST"

            log["allow_errors"] = True
            held[1].fulfill(
                status=400,
                content_type="application/json",
                body=json.dumps({"error": "role has no nodes"}),
            )
            bad = page.locator('.compose .result.bad[role="alert"]')
            bad.wait_for(timeout=5000)
            bad_text = bad.inner_text()
            assert "Not sent." in bad_text and "role has no nodes" in bad_text
            assert not page.locator('[data-action="submit-test-message"]').is_disabled()
            assert page.locator('[data-action="reload-page"]').count() == 0
            assert not (log["page"] or log["external"] or log["favicon"]), log
            page.unroute_all(behavior="ignoreErrors")
            browser.close()
    finally:
        _stop_server(proc)
