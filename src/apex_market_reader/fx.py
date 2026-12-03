"""Exchange rates: load published reference rates and convert sale prices to EUR.

Rates are stored in ``fx_rates`` as the EUR value of one unit of a currency on a date,
with the name of their source. A sale is converted at the rate of its sale date or, when
no rate was published that day (weekends, holidays), the last rate before it, at most
:data:`MAX_RATE_AGE_DAYS` earlier. No rate is ever estimated or interpolated: without one
the price stays unconverted and the page says so.
"""

import csv
import datetime as dt
from bisect import bisect_right
from collections import defaultdict
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from apex_market_reader.models import FxRate
from apex_market_reader.normalise.parsing import CURRENCY_EXPONENTS

ECB_SOURCE = "ECB euro foreign exchange reference rates"
MAX_RATE_AGE_DAYS = 7
RATE_PLACES = Decimal("0.00000001")  # fx_rates.eur_rate is NUMERIC(18, 8)


class FxFileError(Exception):
    """The rates file cannot be read."""


@dataclass(frozen=True)
class FxQuote:
    currency: str
    rate_date: dt.date
    eur_rate: Decimal  # EUR per unit of currency
    source: str


def read_ecb_csv(path: Path) -> list[tuple[dt.date, str, Decimal]]:
    """Rows of an ECB ``eurofxref`` CSV as (date, currency, EUR per unit).

    The ECB publishes units of currency per 1 EUR; the inverse is stored. Lines starting
    with ``#`` are comments; ``N/A`` and empty cells (no fixing that day) are skipped.
    """
    try:
        lines = [
            line
            for line in path.read_text(encoding="utf-8").splitlines()
            if line.strip() and not line.startswith("#")
        ]
    except (OSError, UnicodeDecodeError) as exc:
        raise FxFileError(f"cannot read {path}: {exc}") from exc
    reader = csv.DictReader(lines)
    if not reader.fieldnames or reader.fieldnames[0].strip() != "Date":
        raise FxFileError(f"{path} is not an ECB rates file (first column must be Date)")
    out: list[tuple[dt.date, str, Decimal]] = []
    for row in reader:
        day = dt.date.fromisoformat(row["Date"].strip())
        for currency, value in row.items():
            currency = (currency or "").strip()
            value = (value or "").strip()
            if currency == "Date" or len(currency) != 3 or value in ("", "N/A"):
                continue
            per_eur = Decimal(value)
            if per_eur <= 0:
                raise FxFileError(f"{path}: non-positive rate for {currency} on {day}")
            out.append((day, currency, (1 / per_eur).quantize(RATE_PLACES, ROUND_HALF_UP)))
    return out


def load_rates(session: Session, path: Path, source: str = ECB_SOURCE) -> int:
    """Upsert the rates from an ECB CSV. Returns the number of rates in the file.

    Idempotent: loading the same file again leaves the table unchanged.
    """
    rows = read_ecb_csv(path)
    for start in range(0, len(rows), 500):
        chunk = rows[start : start + 500]
        stmt = insert(FxRate).values(
            [{"date": d, "currency": c, "eur_rate": r, "source": source} for d, c, r in chunk]
        )
        session.execute(
            stmt.on_conflict_do_update(
                index_elements=["date", "currency"],
                set_={"eur_rate": stmt.excluded.eur_rate, "source": stmt.excluded.source},
            )
        )
    session.commit()
    return len(rows)


class FxTable:
    """In-memory lookup of stored rates (one build reads them once)."""

    def __init__(self, rates: list[FxRate] | None = None) -> None:
        by_currency: dict[str, list[tuple[dt.date, Decimal, str]]] = defaultdict(list)
        for rate in rates or []:
            by_currency[rate.currency].append((rate.date, rate.eur_rate, rate.source))
        self._rates = {c: sorted(v) for c, v in by_currency.items()}
        self._dates = {c: [d for d, _, _ in v] for c, v in self._rates.items()}

    @classmethod
    def load(cls, session: Session) -> "FxTable":
        return cls(list(session.scalars(select(FxRate))))

    def __bool__(self) -> bool:
        return bool(self._rates)

    def quote(self, currency: str | None, on: dt.date | None) -> FxQuote | None:
        """The rate for ``on`` or the last one before it (within the age limit)."""
        if currency is None or on is None or currency not in self._rates:
            return None
        i = bisect_right(self._dates[currency], on)
        if i == 0:
            return None
        day, rate, source = self._rates[currency][i - 1]
        if (on - day).days > MAX_RATE_AGE_DAYS:
            return None
        return FxQuote(currency, day, rate, source)


def to_eur_minor(amount_minor: int, currency: str, eur_rate: Decimal) -> int:
    """Convert an amount in minor units to EUR cents, rounded half up."""
    exponent = CURRENCY_EXPONENTS.get(currency, 2)
    major = Decimal(amount_minor) / (Decimal(10) ** exponent)
    return int((major * eur_rate * 100).quantize(Decimal(1), ROUND_HALF_UP))
