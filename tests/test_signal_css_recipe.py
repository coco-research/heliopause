"""CSS recipe checks for tabular numerals, flat segmented controls, and offline indicator shape."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

STATIC = Path(__file__).resolve().parents[1] / "atlas" / "static"
APP_CSS = STATIC / "app.css"
MESSAGES_CSS = STATIC / "views" / "messages.css"
TODAY_CSS = STATIC / "views" / "today.css"


_TABULAR_SHORTHAND_SELECTORS = (
    ".hp .rail-foot .a",
    ".hp .ph h1",
    ".hp .eyebrow",
    ".hp .ph .sub",
    ".hp .live",
    ".hp .sec-h h2",
    ".hp .sec-h h2 .c",
    ".hp .repo",
    ".hp .ask h3",
    ".hp .tool .meta",
    ".hp .wire .lbl",
    ".hp .msg .t",
    ".hp .compose .count",
)


def _rule_body(css: str, selector_pattern: str) -> str:
    match = re.search(selector_pattern + r"\s*\{([^}]*)\}", css, re.S)
    assert match is not None, f"missing rule matching {selector_pattern}"
    return match.group(1)


def _parse_rules(css: str) -> list[tuple[int, list[str], str]]:
    cleaned = re.sub(r"/\*.*?\*/", "", css, flags=re.S)
    rules: list[tuple[int, list[str], str]] = []
    for match in re.finditer(r"([^{}]+)\{([^{}]*)\}", cleaned):
        selectors = [
            " ".join(part.split())
            for part in match.group(1).split(",")
            if part.strip()
        ]
        rules.append((match.start(), selectors, match.group(2)))
    return rules


def test_shell_root_uses_tabular_nums() -> None:
    css = APP_CSS.read_text(encoding="utf-8")
    body = _rule_body(css, r"\.hp\.app")
    assert re.search(r"\bfont-variant-numeric\s*:\s*tabular-nums\s*;", body)


def test_app_css_restores_tabular_nums_after_font_shorthands() -> None:
    css = APP_CSS.read_text(encoding="utf-8")
    rules = _parse_rules(css)

    last_tabular_pos: dict[str, int] = {}
    last_font_pos: dict[str, int] = {}
    for pos, selectors, body in rules:
        has_tabular = bool(re.search(r"\bfont-variant-numeric\s*:\s*tabular-nums\s*;", body))
        has_font_shorthand = bool(re.search(r"(?<![-\w])font\s*:", body))
        for sel in selectors:
            if has_tabular:
                last_tabular_pos[sel] = pos
            if has_font_shorthand:
                last_font_pos[sel] = pos

    for sel in _TABULAR_SHORTHAND_SELECTORS:
        assert sel in last_font_pos, f"expected font shorthand rule for {sel}"
        assert sel in last_tabular_pos, f"missing tabular-nums override for {sel}"
        assert last_tabular_pos[sel] > last_font_pos[sel], (
            f"tabular-nums rule for {sel} must appear after its font shorthand"
        )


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
