"""Load client collections from a JSON file (``apex-mr import-clients``).

The file is the source of truth for the clients it lists: loading it again updates each
client (matched by ``slug``) and replaces its holdings, valuations, photos and advice, so
the result is the same however often it runs. Clients that are not in the file are left
alone.

Format (see ``tests/fixtures/sample_clients.json`` for a full, fictitious example)::

    {"clients": [{"slug": "...", "display_name": "...", "region": "...",
                  "advisor_note": "...", "fictitious": true,
                  "holdings": [{"make": "...", "model": "...", "variant": null,
                                "model_year": 1987, "chassis_number": null,
                                "mileage": {"value": 118400, "unit": "km"},
                                "matching_numbers": "yes", "restoration_status": "original",
                                "condition_notes": "...",
                                "acquisition": {"date": "2020-03-12", "price": 62000,
                                                "currency": "EUR"},
                                "status": "in_collection",
                                "sold": {"date": "...", "price": 0, "currency": "EUR"},
                                "valuations": [{"date": "...", "value": 0,
                                                "currency": "EUR", "note": null}],
                                "images": [{"file": "front.jpg", "caption": "...",
                                            "primary": true}],
                                "advice": [{"date": "...", "type": "keep",
                                            "text": "...", "closed_on": null}]}]}]}

Amounts are whole units of their currency. A holding's slug (its URL and its photo folder
``media/holdings/<client slug>/<holding slug>/``) is derived from year, make, model and
variant unless the file gives one.
"""

import datetime as dt
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated, Self

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    ValidationError,
    model_validator,
)
from sqlalchemy import select
from sqlalchemy.orm import Session

from apex_market_reader.enums import (
    AdviceType,
    HoldingStatus,
    MileageUnit,
    RestorationStatus,
    TriState,
    ValuationMethod,
)
from apex_market_reader.lot_detail import lot_slug_base
from apex_market_reader.models import (
    Client,
    Holding,
    HoldingAdvice,
    HoldingImage,
    HoldingValuation,
)
from apex_market_reader.normalise.parsing import CURRENCY_EXPONENTS

Slug = Annotated[str, StringConstraints(pattern=r"^[a-z0-9]+(-[a-z0-9]+)*$", max_length=100)]
Currency = Annotated[str, StringConstraints(pattern=r"^[A-Z]{3}$")]
# A photo file name inside the holding's folder: no directories, no "..".
FileName = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]*$")]


class ClientFileError(Exception):
    """The clients file cannot be read or does not match the format."""


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Amount(_Strict):
    date: dt.date
    price: Annotated[int, Field(ge=0)]
    currency: Currency


class Mileage(_Strict):
    value: Annotated[int, Field(ge=0)]
    unit: MileageUnit


class ValuationIn(_Strict):
    date: dt.date
    value: Annotated[int, Field(ge=0)]
    currency: Currency = "EUR"
    method: ValuationMethod = ValuationMethod.ADVISOR
    note: str | None = None


class ImageIn(_Strict):
    file: FileName
    caption: str | None = None
    primary: bool = False


class AdviceIn(_Strict):
    date: dt.date
    type: AdviceType
    text: Annotated[str, StringConstraints(min_length=1)]
    closed_on: dt.date | None = None


class HoldingIn(_Strict):
    slug: Slug | None = None
    make: Annotated[str, StringConstraints(min_length=1)]
    model: Annotated[str, StringConstraints(min_length=1)]
    variant: str | None = None
    model_year: Annotated[int, Field(ge=1880, le=2100)] | None = None
    first_registration_year: Annotated[int, Field(ge=1880, le=2100)] | None = None
    chassis_number: str | None = None
    # VIN or chassis number to classify and decode; defaults to chassis_number.
    identifier: str | None = None
    mileage: Mileage | None = None
    matching_numbers: TriState = TriState.UNKNOWN
    restoration_status: RestorationStatus = RestorationStatus.UNKNOWN
    condition_notes: str | None = None
    acquisition: Amount | None = None
    status: HoldingStatus = HoldingStatus.IN_COLLECTION
    sold: Amount | None = None
    valuations: list[ValuationIn] = []
    images: list[ImageIn] = []
    advice: list[AdviceIn] = []

    @model_validator(mode="after")
    def _consistent(self) -> Self:
        if self.sold is not None and self.status != HoldingStatus.SOLD:
            raise ValueError("'sold' is only allowed when status is 'sold'")
        if sum(i.primary for i in self.images) > 1:
            raise ValueError("at most one image can be primary")
        dates = [v.date for v in self.valuations]
        if len(dates) != len(set(dates)):
            raise ValueError("two valuations on the same date")
        return self


class ClientIn(_Strict):
    slug: Slug
    display_name: Annotated[str, StringConstraints(min_length=1, max_length=200)]
    region: str | None = None
    advisor_note: str | None = None
    fictitious: bool  # required: every file must say whether it holds real people's data
    holdings: list[HoldingIn] = []


class ClientFile(BaseModel):
    model_config = ConfigDict(extra="forbid")

    comment: str | None = Field(default=None, alias="_comment")
    clients: list[ClientIn]


@dataclass(frozen=True)
class ClientImportSummary:
    clients_created: int
    clients_updated: int
    holdings: int
    valuations: int
    advice: int
    images: int


def to_minor(amount: int, currency: str) -> int:
    return amount * 10 ** CURRENCY_EXPONENTS.get(currency, 2)


def read_client_file(path: Path) -> ClientFile:
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ClientFileError(f"cannot read {path}: {exc}") from exc
    try:
        data = ClientFile.model_validate(raw)
    except ValidationError as exc:
        raise ClientFileError(f"{path} does not match the clients format:\n{exc}") from exc
    slugs = [c.slug for c in data.clients]
    if len(slugs) != len(set(slugs)):
        raise ClientFileError(f"{path}: a client slug appears twice")
    return data


def holding_slugs(holdings: list[HoldingIn]) -> list[str]:
    """Each holding's slug: as given, else ``<year>-<make>-<model>-<variant>``, made
    unique within the client with ``-2``, ``-3`` in file order."""
    used: set[str] = {h.slug for h in holdings if h.slug}
    out: list[str] = []
    for h in holdings:
        if h.slug:
            out.append(h.slug)
            continue
        base = lot_slug_base(h.model_year, h.make, h.model, h.variant)
        slug, n = base, 2
        while slug in used:
            slug, n = f"{base}-{n}", n + 1
        used.add(slug)
        out.append(slug)
    if len(out) != len(set(out)):
        raise ClientFileError("two holdings of one client have the same slug")
    return out


def _holding(h: HoldingIn, slug: str) -> Holding:
    acq, sold = h.acquisition, h.sold
    holding = Holding(
        slug=slug,
        make=h.make,
        model=h.model,
        variant=h.variant,
        model_year=h.model_year,
        first_registration_year=h.first_registration_year,
        chassis_number=h.chassis_number,
        mileage_value=h.mileage.value if h.mileage else None,
        mileage_unit=h.mileage.unit if h.mileage else None,
        matching_numbers=h.matching_numbers,
        restoration_status=h.restoration_status,
        condition_notes=h.condition_notes,
        acquisition_date=acq.date if acq else None,
        acquisition_price_minor=to_minor(acq.price, acq.currency) if acq else None,
        acquisition_currency=acq.currency if acq else None,
        status=h.status,
        sold_date=sold.date if sold else None,
        sold_price_minor=to_minor(sold.price, sold.currency) if sold else None,
        sold_currency=sold.currency if sold else None,
    )
    holding.set_identifier(h.identifier or h.chassis_number)
    holding.valuations = [
        HoldingValuation(
            valuation_date=v.date,
            value_minor=to_minor(v.value, v.currency),
            currency=v.currency,
            method=v.method,
            note=v.note,
        )
        for v in sorted(h.valuations, key=lambda v: v.date)
    ]
    holding.images = [
        HoldingImage(file_path=i.file, caption=i.caption, sort_order=n, is_primary=i.primary)
        for n, i in enumerate(h.images)
    ]
    holding.advice = [
        HoldingAdvice(advice_date=a.date, advice_type=a.type, text=a.text, closed_on=a.closed_on)
        for a in h.advice
    ]
    return holding


def import_clients(session: Session, path: Path) -> ClientImportSummary:
    data = read_client_file(path)
    created = updated = 0
    for c in data.clients:
        slugs = holding_slugs(c.holdings)
        client = session.scalar(select(Client).where(Client.slug == c.slug))
        if client is None:
            client = Client(slug=c.slug)
            session.add(client)
            created += 1
        else:
            updated += 1
            client.holdings.clear()
            session.flush()  # delete the old holdings before their slugs are reused
        client.display_name = c.display_name
        client.region = c.region
        client.advisor_note = c.advisor_note
        client.fictitious = c.fictitious
        client.holdings.extend(_holding(h, s) for h, s in zip(c.holdings, slugs, strict=True))
    session.commit()
    holdings = [h for c in data.clients for h in c.holdings]
    return ClientImportSummary(
        clients_created=created,
        clients_updated=updated,
        holdings=len(holdings),
        valuations=sum(len(h.valuations) for h in holdings),
        advice=sum(len(h.advice) for h in holdings),
        images=sum(len(h.images) for h in holdings),
    )
