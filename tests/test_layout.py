"""Shared components of the base layout: the tooltip, the pill and the status badge."""

import re
from pathlib import Path

import pytest

from apex_market_reader.layout import badge, monogram, pill, tooltip, unbroken

ROOT_STATIC = Path(__file__).resolve().parent.parent / "src" / "apex_market_reader" / "static"


def test_tooltip_is_a_described_button() -> None:
    html = tooltip("Uitleg & meer", tip_id="t1", label="Over dit cijfer")
    assert '<button type="button" class="tip-knop" aria-label="Over dit cijfer"' in html
    assert 'aria-describedby="t1"' in html
    assert '<span class="tip-tekst" role="tooltip" id="t1">Uitleg &amp; meer</span>' in html
    assert 'class="info-icoon"' in html  # the ⓘ icon by default
    # With its own trigger text: no aria-label (the text names it), left-aligned bubble.
    own = tooltip("15 november 2025", tip_id="t2", trigger="waardering", align="links")
    assert 'class="tip tip--links"' in own and "aria-label" not in own
    assert 'class="tip-knop tip-knop--tekst" aria-describedby="t2">waardering</button>' in own


def test_pill_and_status_badges_are_plain_labels() -> None:
    assert pill("Fictieve voorbeeldklant") == (
        '<span class="pill pill--neutral">Fictieve voorbeeldklant</span>'
    )
    for tone in ("success", "warning", "error", "neutral"):
        html = badge("geslaagd", tone)
        assert html == f'<span class="badge badge--status badge--{tone}">geslaagd</span>'
    with pytest.raises(ValueError):
        badge("x", "verkocht-vol")


def test_names_do_not_break_at_hyphens() -> None:
    assert unbroken("1965 Jaguar E-Type") == '1965 Jaguar <span class="nobr">E-Type</span>'
    assert unbroken("Rolls & Royce") == "Rolls &amp; Royce"
    assert monogram("lancia") == '<span class="monogram" aria-hidden="true">L</span>'


def test_gear_is_bold_when_current_without_moving() -> None:
    css = (ROOT_STATIC / "app.css").read_text(encoding="utf-8")
    assert '.systeemknop[aria-current="page"] .tandwiel { stroke-width: 2.75; }' in css
    rules = re.findall(r"\.systeemknop[^{]*\{[^}]*\}", css)
    assert rules and not any("border-bottom" in r or "tab-actief" in r for r in rules)
