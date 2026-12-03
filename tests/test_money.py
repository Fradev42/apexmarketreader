"""The money helper: Intl-identical formatting, the span it renders, and display rates."""

import datetime as dt
import json
import re
from decimal import Decimal

import pytest

from apex_market_reader.money import (
    AGGREGATE,
    DisplayRates,
    IndicativeFx,
    aggregate,
    disclosure,
    format_axis,
    format_minor,
    money,
    money_range,
    option_label,
    selector,
    text_template,
    title_attr,
    using_rates,
)
from tests.conftest import FIXTURES
from tests.money_scan import stray_amounts

SHARED = json.loads((FIXTURES / "money_format.json").read_text(encoding="utf-8"))
RATES = DisplayRates(
    as_of=dt.date(2025, 12, 31),
    source="ECB euro foreign exchange reference rates",
    eur={c: Decimal(r) for c, r in SHARED["rates"]["rates"].items()},
    currencies=("EUR", "CHF", "GBP", "USD"),
)


@pytest.fixture(autouse=True)
def _rates():
    with using_rates(RATES):
        yield


def test_formatter_matches_intl() -> None:
    for case in SHARED["format"]:
        assert format_minor(case["minor"], case["currency"]) == case["text"], case
    for case in SHARED["signed"]:
        assert format_minor(case["minor"], case["currency"], signed=True) == case["text"], case
    for case in SHARED["axis"]:
        assert format_axis(case["minor"], case["currency"]) == case["text"], case


def test_conversion_matches_the_browser() -> None:
    for case in SHARED["convert"]:
        if case["to"] == "EUR" and case["expected"] is not None:
            assert RATES.to_eur_minor(case["minor"], case["from"]) == case["expected"]
    assert RATES.to_eur_minor(100, "JPY") is None


def _parts(html: str) -> tuple[str, str | None, bool]:
    main = re.search(r'<span class="money-main">([^<]*)</span>', html)
    orig = re.search(r'<span class="money-orig"( hidden)?>([^<]*)</span>', html)
    assert main is not None
    return main.group(1), orig.group(2) if orig else None, bool(orig and not orig.group(1))


def test_original_in_eur_has_a_hidden_parenthetical() -> None:
    html = money(98_500_00, "EUR")
    assert 'data-amount="9850000" data-currency="EUR" data-kind="original"' in html
    assert _parts(html) == ("€\u00a098.500", "(€\u00a098.500)", False)


def test_original_in_another_currency_shows_it_below() -> None:
    html = money(423_000_00, "GBP")
    assert 'data-amount="42300000" data-currency="GBP" data-kind="original"' in html
    assert _parts(html) == ("€\u00a0484.758", "(£\u00a0423.000)", True)
    # Without a rate the amount stays in its own currency, nothing in parentheses.
    assert _parts(money(5_000_00, "JPY"))[0] == "JP¥\u00a0500.000"
    assert _parts(money(5_000_00, "JPY"))[2] is False


def test_aggregate_is_eur_and_never_has_a_parenthetical() -> None:
    html = aggregate(-6_000_00, signed=True)
    assert 'data-currency="EUR" data-kind="aggregate" data-sign="always"' in html
    assert "money-orig" not in html
    assert _parts(html)[0] == "\u2212€\u00a06.000"
    assert money(5, "GBP", kind=AGGREGATE).count('data-currency="EUR"') == 1
    assert aggregate(None, missing="—") == "—"


def test_range_is_one_unit() -> None:
    html = money_range(400_000_00, 450_000_00, "GBP")
    assert html.count('class="money ') == 1 and html.count('class="money-orig"') == 1
    assert 'data-low="40000000" data-high="45000000" data-currency="GBP"' in html
    assert _parts(html) == (
        "€\u00a0458.400 \u2013 €\u00a0515.700",
        "(£\u00a0400.000 \u2013 £\u00a0450.000)",
        True,
    )
    assert _parts(money_range(None, 30_000_00, "EUR"))[0] == "tot €\u00a030.000"
    assert money_range(None, None, "EUR") == ""


def test_templates_for_titles_and_attributes() -> None:
    amounts = [(423_000_00, "GBP", "original"), (5_00, "EUR", AGGREGATE)]
    assert text_template("{0} / {1}", amounts) == ("€\u00a0484.758 (£\u00a0423.000) / €\u00a05")
    attr = title_attr("Prijs {0}", amounts[:1])
    assert attr.startswith(' title="Prijs €\u00a0484.758 (£\u00a0423.000)"')
    assert 'data-money-target="title"' in attr


def test_selector_and_rates() -> None:
    html = selector()
    assert '<label for="valuta-keuze">Valuta</label>' in html
    assert '<option value="EUR" selected>EUR €</option>' in html
    assert [option_label(c) for c in ("GBP", "CHF", "USD")] == ["GBP £", "CHF", "USD $"]
    assert 'aria-describedby="valuta-hulp"' in html  # its helper text, with the disclosure
    assert '<p class="valuta-hulp" id="valuta-hulp">Prijzen worden in deze valuta getoond. ' in html
    assert "Omgerekend aan indicatieve koers van 31 december 2025" in html
    assert '<p class="valuta-zonder-js">Prijzen worden in EUR getoond.' in html
    assert disclosure() == (
        "Omgerekend aan indicatieve koers van 31 december 2025; niet de koers op de verkoopdatum."
    )
    data = json.loads(RATES.as_json())
    assert data["asOf"] == "2025-12-31" and data["source"] == "ECB-referentiekoers"
    assert data["rates"]["GBP"] == "1.14600046" and data["currencies"][0] == "EUR"


def test_indicative_fx_uses_one_rate_for_every_date() -> None:
    fx = IndicativeFx(RATES)
    early, late = fx.quote("GBP", dt.date(2016, 1, 1)), fx.quote("GBP", None)
    assert early == late and early is not None and early.rate_date == dt.date(2025, 12, 31)
    assert fx.quote("EUR", dt.date(2025, 1, 1)) is None
    assert fx.quote("JPY", dt.date(2025, 1, 1)) is None


def test_scan_finds_amounts_outside_the_helper() -> None:
    assert stray_amounts(f"<p>Prijs {money(1_00, 'GBP')}</p>") == []
    assert stray_amounts("<p>Prijs €\u00a01.000</p>")
    assert stray_amounts('<p title="GBP 5">x</p>')
    assert stray_amounts("<details data-ruw><td>£59,800</td></details>") == []
