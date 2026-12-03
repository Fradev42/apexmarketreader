"""Portfolio figures, comparables, Dutch formats and the photo slot (no database)."""

import datetime as dt
from decimal import Decimal

import pytest

from apex_market_reader import nl
from apex_market_reader.dashboard import lot_row
from apex_market_reader.enums import HoldingStatus, ResultStatus
from apex_market_reader.fx import FxTable
from apex_market_reader.layout import delta, photo, sparkline
from apex_market_reader.models import Client, FxRate, Holding, HoldingValuation
from apex_market_reader.portfolio import (
    PERIOD_3M,
    PERIOD_12M,
    PERIOD_SINCE_PURCHASE,
    Portfolio,
    PrivateClientDataError,
    check_publishable,
    held_value_trend,
    holding_comparables,
    holding_view,
    months_before,
    movers,
    portfolio,
    private_pages_allowed,
    summarise,
    to_eur,
    value_history,
)
from tests.test_dashboard import _lot

D = dt.date
NO_FX = FxTable()
COST_DATE = D(2020, 1, 1)


def _holding(
    slug: str,
    make: str = "Porsche",
    model: str = "911",
    year: int | None = 1987,
    cost: int | None = None,
    cost_currency: str = "EUR",
    cost_date: dt.date = COST_DATE,
    values: tuple[tuple[dt.date, int], ...] = (),
    status: HoldingStatus = HoldingStatus.IN_COLLECTION,
    sold: tuple[dt.date, int] | None = None,
) -> Holding:
    h = Holding(
        slug=slug,
        make=make,
        model=model,
        model_year=year,
        acquisition_date=cost_date if cost is not None else None,
        acquisition_price_minor=cost * 100 if cost is not None else None,
        acquisition_currency=cost_currency if cost is not None else None,
        status=status,
        sold_date=sold[0] if sold else None,
        sold_price_minor=sold[1] * 100 if sold else None,
        sold_currency="EUR" if sold else None,
    )
    h.valuations = [
        HoldingValuation(valuation_date=d, value_minor=v * 100, currency="EUR", note=None)
        for d, v in values
    ]
    h.images = []
    h.advice = []
    return h


# --------------------------------------------------------------------------- aggregation


def test_summary_totals_and_unrealised_result() -> None:
    views = [
        holding_view(_holding("a", cost=80_000, values=((D(2024, 5, 15), 100_000),)), NO_FX),
        holding_view(_holding("b", cost=50_000, values=((D(2025, 5, 15), 40_000),)), NO_FX),
        # No acquisition price: counts in the value, not in the result.
        holding_view(_holding("c", values=((D(2025, 11, 15), 30_000),)), NO_FX),
        # Sold: in neither.
        holding_view(
            _holding(
                "d",
                cost=10_000,
                values=((D(2023, 1, 1), 20_000),),
                status=HoldingStatus.SOLD,
                sold=(D(2024, 1, 1), 25_000),
            ),
            NO_FX,
        ),
    ]
    s = summarise(views)
    assert s.total_value_minor == 170_000_00
    assert s.total_cost_minor == 130_000_00
    assert s.unrealised_minor == 10_000_00  # (100k + 40k) - (80k + 50k)
    assert s.unrealised_pct == pytest.approx(10_000 / 130_000 * 100)
    assert (s.cars, s.valued, s.compared) == (3, 3, 2)
    assert s.best is not None and s.best.slug == "a"  # +25%
    assert [h.slug for h in s.without_cost] == ["c"]
    assert s.last_valuation == D(2025, 11, 15)


def test_allocation_sums_to_100() -> None:
    client = Client(slug="x", display_name="X", fictitious=True)
    client.holdings = [
        _holding("a", make="Porsche", year=1965, values=((D(2025, 1, 1), 1),)),
        _holding("b", make="BMW", year=1975, values=((D(2025, 1, 1), 1),)),
        _holding("c", make="Jaguar", year=1995, values=((D(2025, 1, 1), 1),)),
    ]
    pf = portfolio(client, NO_FX)
    marque = pf.by_marque()
    # Three equal thirds: whole percentages still add up to exactly 100.
    assert sorted(r.display_pct for r in marque) == [33, 33, 34]
    assert sum(r.display_pct for r in marque) == 100
    assert sum(r.share for r in marque) == pytest.approx(1)
    era = pf.by_era()
    assert [r.label for r in era] == ["Vóór 1970", "1970\u20131989", "1990\u20132009"]
    assert sum(r.display_pct for r in era) == 100


def test_value_history_carries_forward_and_drops_sold_cars() -> None:
    a = _holding("a", values=((D(2021, 1, 1), 100), (D(2023, 1, 1), 150)))
    b = _holding(
        "b",
        values=((D(2022, 1, 1), 50),),
        status=HoldingStatus.SOLD,
        sold=(D(2024, 1, 1), 60),
    )
    history = value_history([holding_view(a, NO_FX), holding_view(b, NO_FX)])
    assert history == [
        (D(2021, 1, 1), 100_00),
        (D(2022, 1, 1), 150_00),  # a carried forward (100) + b (50)
        (D(2023, 1, 1), 200_00),  # a's new value (150) + b carried forward
        (D(2024, 1, 1), 150_00),  # b sold: no longer counted
    ]


def test_held_value_trend_starts_when_every_held_car_is_valued() -> None:
    a = _holding("a", values=((D(2020, 1, 1), 100), (D(2022, 1, 1), 120), (D(2024, 1, 1), 130)))
    b = _holding("b", values=((D(2021, 6, 1), 50), (D(2023, 1, 1), 60)))
    never = _holding("never")  # never valued: left out
    sold = _holding(
        "sold", values=((D(2019, 1, 1), 500),), status=HoldingStatus.SOLD, sold=(D(2023, 6, 1), 1)
    )
    views = [holding_view(h, NO_FX) for h in (a, b, never, sold)]
    assert held_value_trend(views) == [
        (D(2021, 6, 1), 150_00),  # b's first valuation: from here both held cars count
        (D(2022, 1, 1), 170_00),
        (D(2023, 1, 1), 180_00),
        (D(2024, 1, 1), 190_00),
    ]
    assert held_value_trend([holding_view(never, NO_FX)]) == []


def test_sparkline_shows_the_change_as_text() -> None:
    line = sparkline([(D(2021, 6, 1), 150_00), (D(2024, 1, 1), 190_00)])
    assert '<svg viewBox="0 0 160 40"' in line and 'aria-hidden="true"' in line
    assert '+26,7\u202f% sinds <time datetime="2021-06-01">1 jun. 2021</time>' in line
    assert '<polyline points="3.0,37.0 157.0,3.0"' in line  # rises from bottom left
    assert sparkline([(D(2021, 6, 1), 150_00)]) == ""  # one point: no line
    assert sparkline([(D(2021, 6, 1), 0), (D(2022, 1, 1), 10)]) == ""  # no base


# --------------------------------------------------------------------------- currency


def _fx() -> FxTable:
    return FxTable(
        [FxRate(currency="GBP", date=D(2025, 3, 14), eur_rate=Decimal("1.2"), source="ECB")]
    )


def test_to_eur_converts_only_with_a_rate() -> None:
    eur = to_eur(100_00, "EUR", D(2025, 1, 1), NO_FX)
    assert eur is not None and not eur.converted and eur.minor == 100_00
    gbp = to_eur(82_500_00, "GBP", D(2025, 3, 14), _fx())
    assert gbp is not None and gbp.converted and gbp.minor == 99_000_00
    assert (gbp.original_minor, gbp.original_currency) == (82_500_00, "GBP")
    assert to_eur(100_00, "GBP", D(2019, 1, 1), _fx()) is None  # no rate that day
    assert to_eur(None, "EUR", None, NO_FX) is None


def test_converted_acquisition_is_marked() -> None:
    view = holding_view(
        _holding(
            "j",
            cost=82_500,
            cost_currency="GBP",
            cost_date=D(2025, 3, 14),
            values=((D(2025, 11, 15), 101_000),),
        ),
        _fx(),
    )
    assert view.uses_conversion
    assert view.change_minor == 2_000_00  # 101.000 - 99.000
    # Without a rate the car is left out of the result rather than guessed.
    bare = holding_view(view.holding, NO_FX)
    assert bare.acquisition is None and bare.change_minor is None


# --------------------------------------------------------------------------- comparables


def _sale(id: int, year: int, day: dt.date, **kw: object):
    return lot_row(_lot(id=id, make="Porsche", model="911", model_year=year, event_date=day, **kw))


def test_holding_comparables() -> None:
    holding = _holding("p", year=1987)
    holding.variant = "Carrera 3.2"
    rows = [
        _sale(1, 1985, D(2025, 1, 1), variant="Carrera 3.2"),
        _sale(2, 1990, D(2025, 6, 1)),  # 3 years: in
        _sale(3, 1991, D(2025, 7, 1)),  # 4 years: out
        _sale(4, 1986, D(2025, 6, 1), variant="Carrera 3.2"),  # same date as 2: lower id
        _sale(5, 1987, D(2025, 8, 1), status=ResultStatus.NOT_SOLD),  # not sold
        _sale(6, 1987, D(2025, 9, 1), price_amount_minor=None),  # no price
        lot_row(_lot(id=7, make=" porsche ", model="911", model_year=1987)),  # case/space
        lot_row(_lot(id=8, make="Porsche", model="912", model_year=1987)),  # other model
    ]
    found = holding_comparables(holding, rows)
    assert [r.id for r in found] == [2, 4, 1, 7]  # most recent first, undated last
    assert [r.id for r in holding_comparables(holding, rows, match_variant=True)] == [4, 1]
    assert [r.id for r in holding_comparables(holding, rows, limit=1)] == [2]
    holding.model_year = None
    assert holding_comparables(holding, rows) == []


# --------------------------------------------------------------------------- privacy guard


def test_check_publishable() -> None:
    sample = Client(slug="a", display_name="A", fictitious=True)
    real = Client(slug="b", display_name="B", fictitious=False)
    check_publishable([sample], environ={})
    with pytest.raises(PrivateClientDataError, match="not marked fictitious"):
        check_publishable([sample, real], environ={})
    check_publishable([real], environ={"APEX_ALLOW_PRIVATE_CLIENT_PAGES": "1"})
    assert not private_pages_allowed({"APEX_ALLOW_PRIVATE_CLIENT_PAGES": "0"})
    assert private_pages_allowed({"APEX_ALLOW_PRIVATE_CLIENT_PAGES": "true"})


# --------------------------------------------------------------------------- formats, photos


def test_dutch_wording() -> None:
    assert nl.cars(1) == "1 wagen" and nl.cars(2) == "2 wagens"  # formats: test_formatting


def test_delta_says_the_sign_without_colour() -> None:
    up = delta(20_000_00, 32.0)
    assert "▲" in up and "+€\u00a020.000" in up and "(+32,0\u202f%)" in up
    down = delta(-2_500_00, -8.0)
    assert "▼" in down and "\u2212€\u00a02.500" in down and "delta--min" in down
    assert "niet te berekenen" in delta(None, None)


def test_photo_falls_back_to_the_placeholder() -> None:
    img = photo("media/holdings/a/b/front.jpg", "1987 Porsche 911", "Porsche 911")
    assert 'loading="lazy"' in img and 'alt="1987 Porsche 911"' in img
    empty = photo(None, "1987 Porsche 911", "Porsche 911")
    assert "<img" not in empty
    assert 'role="img" aria-label="Nog geen foto van 1987 Porsche 911"' in empty
    assert "foto--leeg" in empty and "Porsche 911</span>" in empty


# --------------------------------------------------------------------------- movers

AS_OF = D(2026, 12, 3)


def _pf(*holdings: Holding, slug: str = "klant-x") -> Portfolio:
    client = Client(slug=slug, display_name=slug.upper(), fictitious=True)
    client.holdings = list(holdings)
    return portfolio(client, _fx())


def _rising(slug: str, start: int, end: int, **kw: object) -> Holding:
    return _holding(slug, values=((D(2025, 11, 15), start), (D(2026, 11, 15), end)), **kw)  # type: ignore[arg-type]


def test_months_before_clamps_the_day() -> None:
    assert months_before(D(2026, 12, 3), 12) == D(2025, 12, 3)
    assert months_before(D(2026, 5, 31), 3) == D(2026, 2, 28)
    assert months_before(D(2026, 1, 15), 3) == D(2025, 10, 15)


def test_period_start_is_the_latest_valuation_on_or_before_it() -> None:
    h = _holding(
        "a",
        values=(
            (D(2025, 5, 15), 80),
            (D(2025, 12, 3), 90),  # exactly on the 12-month start: used
            (D(2026, 5, 15), 95),
            (D(2026, 11, 15), 99),
        ),
    )
    m12 = movers([_pf(h)], PERIOD_12M, AS_OF)
    (row,) = m12.risers
    assert (row.start_date, row.start.minor, row.end_date, row.end.minor) == (
        D(2025, 12, 3),
        90_00,
        D(2026, 11, 15),
        99_00,
    )
    assert m12.period_start == D(2025, 12, 3)
    (row3,) = movers([_pf(h)], PERIOD_3M, AS_OF).risers
    assert row3.start_date == D(2026, 5, 15)  # latest on or before 3 September 2026
    # A valuation after as_of is not used as the end value.
    (early,) = movers([_pf(h)], PERIOD_12M, D(2026, 11, 1)).risers
    assert early.end_date == D(2026, 5, 15) and early.start_date == D(2025, 5, 15)
    # ...and over 3 months that leaves one valuation as both start and end: excluded.
    assert movers([_pf(h)], PERIOD_3M, D(2026, 11, 1)).compared == 0


def test_movers_exclusions() -> None:
    sold = _rising("sold", 100, 150, status=HoldingStatus.SOLD, sold=(D(2026, 11, 20), 150))
    no_start = _holding("new", values=((D(2026, 6, 1), 50), (D(2026, 11, 15), 60)))
    one_value = _holding("one", values=((D(2025, 1, 1), 50),))  # start would also be the end
    flat = _rising("flat", 100, 100)
    ok = _rising("ok", 100, 110)
    mv = movers([_pf(sold, no_start, one_value, flat, ok)], PERIOD_12M, AS_OF)
    assert [m.view.slug for m in mv.risers] == ["ok"]
    assert mv.fallers == []
    assert mv.compared == 2  # ok and flat (flat is in neither list)
    # Total value: every held car's latest value, also those without a start value.
    assert mv.total_value_minor == (60 + 50 + 100 + 110) * 100
    assert (mv.change_minor, mv.start_total_minor) == (10_00, 200_00)
    assert mv.change_pct == pytest.approx(5.0)


def test_movers_split_sort_and_tie_breaks() -> None:
    a = _pf(
        _rising("up-small", 100, 110),  # +10%, +10
        _rising("up-big", 1000, 1100, make="Alfa"),  # +10%, +100: same %, more EUR first
        _rising("up-most", 100, 135),  # +35%
        _rising("down", 100, 80),  # -20%
        _rising("down-less", 100, 95),  # -5%
        slug="klant-a",
    )
    b = _pf(_rising("down-tie", 1000, 950, make="Alfa"), slug="klant-b")  # -5%, -50
    mv = movers([a, b], PERIOD_12M, AS_OF)
    assert [m.view.slug for m in mv.risers] == ["up-most", "up-big", "up-small"]
    assert [m.view.slug for m in mv.fallers] == ["down", "down-tie", "down-less"]
    assert {id(m) for m in mv.risers}.isdisjoint({id(m) for m in mv.fallers})
    assert mv.fallers[1].client.slug == "klant-b"
    # Same % and same EUR change: by name.
    twins = _pf(_rising("z", 100, 110, make="Zeta"), _rising("y", 100, 110, make="Alfa"))
    assert [m.view.slug for m in movers([twins], PERIOD_12M, AS_OF).risers] == ["y", "z"]
    many = _pf(*(_rising(f"c{i}", 100, 101 + i) for i in range(7)))
    assert len(movers([many], PERIOD_12M, AS_OF).risers) == 5
    with pytest.raises(ValueError, match="unknown period"):
        movers([a], "6m", AS_OF)


def test_movers_since_purchase_and_conversion() -> None:
    bought_gbp = _holding(
        "j",
        cost=82_500,
        cost_currency="GBP",
        cost_date=D(2025, 3, 14),
        values=((D(2026, 11, 15), 95_000),),
    )
    no_cost = _rising("n", 100, 120)
    mv = movers([_pf(bought_gbp, no_cost)], PERIOD_SINCE_PURCHASE, AS_OF)
    assert mv.period_start is None
    assert [m.view.slug for m in mv.fallers] == ["j"]  # 95.000 against 99.000 (GBP x 1.2)
    (j,) = mv.fallers
    assert (j.start_date, j.start.minor, j.change_minor) == (D(2025, 3, 14), 99_000_00, -4_000_00)
    assert j.converted and j.start.original_currency == "GBP"
    assert mv.compared == 1  # the car without an acquisition price has no start value
    # Without a stored rate the purchase cannot be compared.
    plain = portfolio(_pf(bought_gbp).client, NO_FX)
    assert movers([plain], PERIOD_SINCE_PURCHASE, AS_OF).compared == 0
