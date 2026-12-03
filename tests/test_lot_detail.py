"""Detail-page data: slugs, price vs estimate, completeness, comparables, timeline."""

import datetime as dt
import re

import pytest
from sqlalchemy import text
from sqlalchemy.orm import Session

from apex_market_reader.dashboard import lot_row
from apex_market_reader.enums import RestorationStatus, ResultStatus, TriState
from apex_market_reader.importer import import_csv
from apex_market_reader.lot_detail import (
    KNOWN,
    MISSING,
    NOT_APPLICABLE,
    PriceVsEstimate,
    assign_slugs,
    comparables,
    lot_completeness,
    lot_slug_base,
    percent_text,
    price_vs_estimate,
    slugify,
    timeline_events,
)
from apex_market_reader.site import load_site_data
from tests.conftest import SAMPLE_CSV
from tests.test_dashboard import _lot

SLUG_SAFE = re.compile(r"^[a-z0-9]+(-[a-z0-9]+)*$")

# --------------------------------------------------------------------------- slugs


def test_slugify_folds_accents_and_punctuation() -> None:
    assert slugify("Citroën") == "citroen"
    assert slugify("  Carrera 4 (964) backdate ") == "carrera-4-964-backdate"
    assert slugify("3.0 CSL") == "3-0-csl"
    assert lot_slug_base(1971, "Citroën", "DS 21", "Pallas") == "1971-citroen-ds-21-pallas"
    assert lot_slug_base(None, "Ferrari", "308 GTB", None) == "ferrari-308-gtb"
    assert lot_slug_base(None, "", "", None) == "lot"


def test_slug_base_is_truncated_on_a_word_boundary() -> None:
    base = lot_slug_base(2000, "Make", "Model", "very long variant name " * 10)
    assert len(base) <= 80
    assert SLUG_SAFE.match(base)


def test_assign_slugs_unique_and_stable() -> None:
    items = [
        (1, "1973-porsche-911", "aaaaaaaa11111111"),
        (2, "1973-porsche-911", "aaaaaaaa22222222"),  # same base, same 8-char prefix
        (3, "1971-citroen-ds-21", "bbbbbbbbcccc"),
        (4, "1971-citroen-ds-21", "bbbbbbbbcccc"),  # identical row from another source
    ]
    slugs = assign_slugs(items)
    assert len(set(slugs.values())) == 4
    assert slugs[1] == "1973-porsche-911-aaaaaaaa1111"  # collision: longer hash
    assert slugs[2] == "1973-porsche-911-aaaaaaaa2222"
    assert slugs[3] == "1971-citroen-ds-21-bbbbbbbbcccc"
    assert slugs[4] == "1971-citroen-ds-21-bbbbbbbbcccc-2"
    assert all(SLUG_SAFE.match(s) for s in slugs.values())
    # Input order does not matter; a lot without collisions keeps the short form.
    assert assign_slugs(list(reversed(items))) == slugs
    assert assign_slugs([(9, "x", "ABCDEF0123")]) == {9: "x-abcdef01"}


def test_fixture_slugs_are_unique_and_survive_a_fresh_import(session: Session) -> None:
    import_csv(session, SAMPLE_CSV, "Sample (fictitious)")
    first = load_site_data(session)
    by_title = {(r.title, r.year): first.slugs[r.id] for r in first.rows}
    assert len(set(by_title.values())) == 31
    assert by_title[("Citroën DS 21 Pallas", 1971)].startswith("1971-citroen-ds-21-pallas-")
    assert all(SLUG_SAFE.match(s) for s in by_title.values())

    # Re-import into an empty database under another source name: new ids, same slugs.
    for table in ("observations", "raw_documents", "sources"):
        session.execute(text(f"DELETE FROM {table}"))
    import_csv(session, SAMPLE_CSV, "Another name (fictitious)")
    second = load_site_data(session)
    assert {(r.title, r.year): second.slugs[r.id] for r in second.rows} == by_title
    assert {r.id for r in second.rows}.isdisjoint({r.id for r in first.rows})


# --------------------------------------------------------------------------- price vs estimate


def _pve(price: int | None, low: int | None, high: int | None, **kw: object) -> PriceVsEstimate:
    return price_vs_estimate(
        lot_row(
            _lot(price_amount_minor=price, estimate_low_minor=low, estimate_high_minor=high, **kw)
        )
    )


def test_percent_text() -> None:
    assert percent_text(0.129) == "13\u202f%"
    assert percent_text(0.004) == "minder dan 1\u202f%"
    assert percent_text(0.0) == "0\u202f%"
    assert percent_text(0.125) == "13\u202f%"  # half up, not to even


def test_price_vs_estimate_positions() -> None:
    above = _pve(112_00, 80_00, 100_00)
    assert (above.state, above.position, above.summary) == (
        "compared",
        "above",
        "12\u202f% boven de hoge schatting",
    )
    assert above.above_high == pytest.approx(0.12)

    below = _pve(72_00, 80_00, 100_00)
    assert (below.position, below.summary) == ("below", "10\u202f% onder de lage schatting")

    # The fixture's Porsche RS: 621k against 550k-650k.
    within = _pve(621_000_00, 550_000_00, 650_000_00)
    assert within.position == "within"
    assert within.above_low == pytest.approx(71 / 550)
    assert within.summary == (
        "Binnen de schatting: 13\u202f% boven de lage en 4\u202f% onder de hoge schatting"
    )
    assert _pve(80_00, 80_00, 100_00).summary == "Op de lage schatting"
    assert _pve(100_00, 80_00, 100_00).summary == "Op de hoge schatting"
    assert _pve(90_00, 80_00, None).summary == "13\u202f% boven de lage schatting"
    assert _pve(90_00, None, 100_00).summary == "10\u202f% onder de hoge schatting"


def test_price_vs_estimate_empty_states() -> None:
    assert _pve(None, None, None, status=ResultStatus.NOT_SOLD).state == "nothing"
    assert _pve(50_00, None, None).state == "no_estimate"
    withdrawn = _pve(None, 120_00, 145_00, status=ResultStatus.WITHDRAWN)
    assert (withdrawn.state, withdrawn.position) == ("no_price", None)
    assert "ingetrokken" in withdrawn.summary
    # A price on a lot that did not sell is not treated as a sale price.
    assert _pve(90_00, 80_00, 100_00, status=ResultStatus.NOT_SOLD).state == "no_price"


# --------------------------------------------------------------------------- completeness


def test_completeness_score() -> None:
    bare = lot_completeness(_lot())
    assert [c.status for c in bare.checks] == [KNOWN, MISSING, MISSING, MISSING, MISSING, MISSING]
    assert (bare.known, bare.applicable) == (1, 6)

    full = lot_completeness(
        _lot(
            estimate_low_minor=1,
            mileage_value=10,
            mileage_unit="km",
            matching_numbers=TriState.NO,  # "no" is known
            restoration_status=RestorationStatus.ORIGINAL,
            number_of_owners=None,
            provenance_notes=None,
            documentation_notes="Service book",
        )
    )
    assert full.score == 1.0

    withdrawn = lot_completeness(
        _lot(status=ResultStatus.WITHDRAWN, price_amount_minor=None, estimate_high_minor=5)
    )
    assert withdrawn.checks[0].status == NOT_APPLICABLE
    assert (withdrawn.known, withdrawn.applicable) == (1, 5)

    unknown_result = lot_completeness(_lot(status=ResultStatus.UNKNOWN, price_amount_minor=None))
    assert unknown_result.checks[0].status == MISSING


# --------------------------------------------------------------------------- comparables


def test_comparables_selection() -> None:
    this = lot_row(_lot(id=1, make="Porsche", model="911", variant="RS", model_year=1973))
    rows = [
        this,
        lot_row(_lot(id=2, make="porsche", model="911", variant="SC", model_year=1980)),
        lot_row(_lot(id=3, make="Porsche", model="911", variant="RS", model_year=1974)),
        lot_row(_lot(id=4, make="Porsche", model="912", model_year=1966)),  # other model
        lot_row(_lot(id=5, make="Ferrari", model="911")),  # other make
        lot_row(
            _lot(id=6, make="Porsche", model="911", currency="USD", model_year=1970)
        ),  # other currency
        lot_row(
            _lot(
                id=7,
                make="Porsche",
                model="911",
                status=ResultStatus.NOT_SOLD,
                price_amount_minor=None,
                model_year=1975,
            )
        ),
    ]
    comps = comparables(this, rows)
    assert [r.id for r in comps.lots] == [3, 6, 7, 2]  # same variant first, then by year
    assert [r.id for r in comps.plotted] == [1, 3, 2]  # EUR sales only, this lot included
    assert [r.id for r in comps.other_currency] == [6]
    assert comps.can_plot


def test_comparables_none_or_other_currency_only() -> None:
    this = lot_row(_lot(id=1))
    assert comparables(this, [this]).lots == []
    assert not comparables(this, [this]).can_plot
    usd = lot_row(_lot(id=2, currency="USD"))
    comps = comparables(this, [this, usd])
    assert (len(comps.lots), comps.can_plot) == (1, False)


# --------------------------------------------------------------------------- timeline


def test_timeline_only_uses_dates_in_the_data() -> None:
    assert timeline_events(_lot(model_year=None), None) == []
    lot = _lot(
        model_year=1966,
        first_registration_year=1967,
        event_date=dt.date(2025, 10, 4),
        sale_name="Autumn Sale",
    )
    events = timeline_events(lot, None)
    assert [(e.label, e.title) for e in events] == [
        ("1966", "Bouwjaar"),
        ("1967", "Eerste inschrijving"),
        ("4 okt. 2025", "Verkocht op veiling"),
    ]
    same_year = _lot(model_year=1966, first_registration_year=1966)
    assert len(timeline_events(same_year, None)) == 1
