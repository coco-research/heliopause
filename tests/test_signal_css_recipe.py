"""CSS recipe checks for tabular numerals, flat segmented controls, and offline indicator shape."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

STATIC = Path(__file__).resolve().parents[1] / "atlas" / "static"
APP_CSS = STATIC / "app.css"
MESSAGES_CSS = STATIC / "views" / "messages.css"
TODAY_CSS = STATIC / "views" / "today.css"


def _rule_body(css: str, selector_pattern: str) -> str:
    match = re.search(selector_pattern + r"\s*\{([^}]*)\}", css, re.S)
    assert match is not None, f"missing rule matching {selector_pattern}"
    return match.group(1)


def test_shell_root_uses_tabular_nums() -> None:
    css = APP_CSS.read_text(encoding="utf-8")
    body = _rule_body(css, r"\.hp\.app")
    assert re.search(r"\bfont-variant-numeric\s*:\s*tabular-nums\s*;", body)


@pytest.mark.parametrize(
    ("css_path", "scope"),
    [
        (MESSAGES_CSS, r"\.hp-msg"),
        (TODAY_CSS, r"\.hp-today"),
    ],
)
def test_segmented_controls_use_flat_border_without_shadow(
    css_path: Path,
    scope: str,
) -> None:
    css = css_path.read_text(encoding="utf-8")
    base = _rule_body(css, scope + r"\s+\.hp-seg\s+button")
    assert re.search(r"\bborder\s*:\s*1px\s+solid\s+transparent\s*;", base)

    active = _rule_body(
        css,
        scope
        + r"\s+\.hp-seg\s+button\.on\s*,\s*"
        + scope
        + r'\s+\.hp-seg\s+button\[aria-pressed="true"\]',
    )
    assert "box-shadow" not in active
    assert re.search(r"\bborder\s*:\s*1px\s+solid\s+var\(--line\)\s*;", active)


def test_offline_live_indicator_is_hollow_ring() -> None:
    css = APP_CSS.read_text(encoding="utf-8")
    body = _rule_body(css, r"\.hp\s+\.live\.off::before")
    assert re.search(r"\bbackground\s*:\s*transparent\s*;", body)
    assert re.search(r"\bborder\s*:\s*1\.5px\s+solid\s+var\(--ink-3\)\s*;", body)
    assert re.search(r"\bbox-sizing\s*:\s*border-box\s*;", body)
    assert re.search(r"\banimation\s*:\s*none\s*;", body)
