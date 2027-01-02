"""CSS recipe checks for mono tabular numerals, flat segmented controls, and offline indicator shape."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

STATIC = Path(__file__).resolve().parents[1] / "atlas" / "static"
APP_CSS = STATIC / "app.css"
MESSAGES_CSS = STATIC / "views" / "messages.css"
TODAY_CSS = STATIC / "views" / "today.css"

_APP_TABULAR_SELECTORS = (
    ".hp .rail-foot .a",
    ".hp .eyebrow",
    ".hp .ph .sub",
    ".hp .live",
    ".hp .sec-h h2 .c",
    ".hp .repo",
    ".hp .tool .meta",
    ".hp .wire .lbl",
    ".hp .msg .t",
    ".hp .compose .count",
)
_MESSAGES_TABULAR_SELECTORS = (
    ".hp-msg .eyebrow",
    ".hp-msg .live",
    ".hp-msg .st .c",
    ".hp-msg .day",
    ".hp-msg .msg .t",
    ".hp-msg .repo",
    ".hp-msg .tool-cell",
)
_TODAY_TABULAR_SELECTORS = (
    ".hp-today .eyebrow",
    ".hp-today .live",
    ".hp-today .td-rh .sum",
    ".hp-today .td-row .t",
    ".hp-today .td-row .by",
    ".hp-today .mono",
)
_PROSE_NO_TABULAR = (
    (APP_CSS, (".hp.app", ".hp .ph h1", ".hp .sec-h h2", ".hp .ask h3")),
    (MESSAGES_CSS, (".hp-msg", ".hp-msg h1", ".hp-msg .sum-text", ".hp-msg .thread h3")),
    (TODAY_CSS, (".hp-today", ".hp-today h1", ".hp-today .sub", ".hp-today .td-row .what b")),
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


def _tabular_and_font_positions(css_path: Path) -> tuple[dict[str, int], dict[str, int]]:
    css = css_path.read_text(encoding="utf-8")
    last_tabular_pos: dict[str, int] = {}
    last_font_pos: dict[str, int] = {}
    for pos, selectors, body in _parse_rules(css):
        has_tabular = bool(re.search(r"\bfont-variant-numeric\s*:\s*tabular-nums\s*;", body))
        has_font_shorthand = bool(re.search(r"(?<![-\w])font\s*:", body))
        for sel in selectors:
            if has_tabular:
                last_tabular_pos[sel] = pos
            if has_font_shorthand:
                last_font_pos[sel] = pos
    return last_tabular_pos, last_font_pos


@pytest.mark.parametrize(("css_path", "forbidden_selectors"), _PROSE_NO_TABULAR)
def test_prose_and_heading_selectors_omit_tabular_nums(
    css_path: Path,
    forbidden_selectors: tuple[str, ...],
) -> None:
    last_tabular_pos, _ = _tabular_and_font_positions(css_path)
    for sel in forbidden_selectors:
        assert sel not in last_tabular_pos, (
            f"{css_path.name} must not set tabular-nums on proportional selector {sel}"
        )


@pytest.mark.parametrize(
    ("css_path", "expected_selectors"),
    [
        (APP_CSS, _APP_TABULAR_SELECTORS),
        (MESSAGES_CSS, _MESSAGES_TABULAR_SELECTORS),
        (TODAY_CSS, _TODAY_TABULAR_SELECTORS),
    ],
)
def test_mono_numeric_selectors_set_tabular_nums_after_font_shorthands(
    css_path: Path,
    expected_selectors: tuple[str, ...],
) -> None:
    last_tabular_pos, last_font_pos = _tabular_and_font_positions(css_path)
    assert set(last_tabular_pos) == set(expected_selectors), (
        f"{css_path.name} tabular-nums selectors drifted: {sorted(last_tabular_pos)}"
    )
    for sel in expected_selectors:
        assert sel in last_tabular_pos, f"missing tabular-nums rule for {sel} in {css_path.name}"
        if sel in last_font_pos:
            assert last_tabular_pos[sel] > last_font_pos[sel], (
                f"tabular-nums rule for {sel} in {css_path.name} must appear after its font shorthand"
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
