"""Decode client cars' VINs into suggestions that sit next to, never over, manual data.

Pipeline per car (``holdings``), by ``identifier_type``:

* ``vin17``: offline (WMI table, check digit, model-year hint) -> NHTSA vPIC -> the EU
  decoder, only when it is configured and vPIC gave no clean decode.
* ``chassis``: one ``not_decodable`` row ("pre-standard chassis number"), no request.
  Chassis numbers before the 17-character VIN (about 1981) follow each maker's own
  scheme and cannot be decoded generically.
* ``unknown``: no identifier, nothing to do.

Cache: a provider is not asked again about an identifier it already answered (any
status but ``error``), unless ``force``. Every response is stored raw in
``vehicle_decodes``. Decoded values are only suggestions: :func:`compare` lists them
next to the manual fields and flags mismatches; :func:`apply_field` copies one on
explicit request.

NHTSA vPIC, verified on 2026-12-04 against https://vpic.nhtsa.dot.gov/api/ (API 4.10)
and its FAQ: ``GET /vehicles/DecodeVinValues/{vin}?format=json&modelyear=YYYY`` returns
``{"Count", "Message", "SearchCriteria", "Results": [{flat key/values}]}``. ``ErrorCode``
is a comma-separated list where ``0`` means "decoded clean"; other codes are warnings
(``1`` = check digit wrong, normal for European VINs) or failures. No key, no daily
limit; "automated traffic rate control" applies, so requests go one at a time.

The EU decoder (vindecoder.eu) is an interface stub: its documentation could not be
reached from here, so no request is ever sent (docs/vin.md).
"""

import datetime as dt
import logging
import re
import time
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from typing import Any, Protocol

from sqlalchemy import exists, or_, select
from sqlalchemy.orm import Session

from apex_market_reader.apiclient import ApiError, JsonApiClient
from apex_market_reader.config import get_settings
from apex_market_reader.enums import IdentifierType, VehicleDecodeStatus
from apex_market_reader.identifiers import offline_facts
from apex_market_reader.models import Holding, VehicleDecode

log = logging.getLogger(__name__)

Status = VehicleDecodeStatus
DEFAULT_USER_AGENT = "APEXMarketReader/0.1 (APEX Collection Care; VIN decoding)"
CHASSIS_REASON = "pre-standard chassis number"
PROVIDERS = ("offline", "vpic", "eu")
# Suggestions are taken from the best provider first.
PRIORITY = ("eu", "vpic", "offline")
APPLICABLE_FIELDS = ("make", "model", "model_year")


@dataclass
class DecodeResult:
    status: VehicleDecodeStatus
    decoded: dict[str, Any] | None = None
    raw: Any = None
    url: str | None = None
    http_status: int | None = None
    message: str | None = None


class VinDecoder(Protocol):
    name: str
    requests: int

    def unavailable_reason(self) -> str | None:
        """None when the decoder can be used; otherwise why not (no request is sent)."""
        ...

    def decode(self, vin: str, model_year: int | None) -> DecodeResult: ...


# --------------------------------------------------------------------------- decoders


@dataclass
class OfflineDecoder:
    """Length and characters (already checked by classification), WMI, check digit, and
    the position-10 year as a hint. Never a request."""

    name: str = "offline"
    requests: int = 0

    def unavailable_reason(self) -> str | None:
        return None

    def decode(self, vin: str, model_year: int | None) -> DecodeResult:
        facts = offline_facts(vin).as_dict()
        status = Status.PARTIAL if facts.get("make") else Status.NOT_DECODABLE
        message = None if facts.get("make") else f"WMI {vin[:3]} not in the local table"
        return DecodeResult(status, decoded=facts, message=message)


# vPIC result keys -> our decoded keys (only these are kept; the raw response has all).
VPIC_FIELDS = {
    "Make": "make",
    "Model": "model",
    "ModelYear": "model_year",
    "Series": "series",
    "Trim": "trim",
    "BodyClass": "body",
    "Doors": "doors",
    "EngineModel": "engine",
    "EngineCylinders": "cylinders",
    "DisplacementL": "displacement_l",
    "FuelTypePrimary": "fuel",
    "TransmissionStyle": "transmission",
    "DriveType": "drive",
    "PlantCountry": "plant_country",
    "Manufacturer": "manufacturer",
    "VehicleType": "vehicle_type",
}
_INT_FIELDS = {"model_year", "doors", "cylinders"}


def parse_vpic(body: Any) -> DecodeResult:
    """Turn a DecodeVinValues response into a result (no I/O)."""
    results = body.get("Results") if isinstance(body, dict) else None
    if not results or not isinstance(results[0], dict):
        return DecodeResult(Status.ERROR, raw=body, message="vPIC response without Results")
    row = results[0]
    decoded: dict[str, Any] = {}
    for key, ours in VPIC_FIELDS.items():
        value = row.get(key)
        if value in (None, "", "Not Applicable"):
            continue
        value = str(value).strip()
        if ours in _INT_FIELDS:
            if not value.isdigit():
                continue
            decoded[ours] = int(value)
        elif ours == "displacement_l":
            try:
                decoded[ours] = str(Decimal(value).quantize(Decimal("0.1")))
            except InvalidOperation:
                continue
        else:
            decoded[ours] = value
    codes = [c.strip() for c in str(row.get("ErrorCode") or "").split(",") if c.strip()]
    decoded["error_codes"] = codes
    decoded["check_digit_ok"] = "1" not in codes
    # Code 12: the model year sent with the request disagrees with position 10. vPIC then
    # echoes the year it was given, so its ModelYear proves nothing.
    decoded["model_year_conflict"] = "12" in codes
    text = (row.get("ErrorText") or "").strip() or None
    if not decoded.get("make"):
        return DecodeResult(Status.NOT_DECODABLE, decoded, body, message=text)
    if set(codes) <= {"0"}:
        return DecodeResult(Status.OK, decoded, body)
    return DecodeResult(Status.PARTIAL, decoded, body, message=text)


@dataclass
class NhtsaVpicDecoder:
    client: JsonApiClient
    min_interval: float = 1.0
    clock: Callable[[], float] = time.monotonic
    name: str = "vpic"
    _last: float | None = field(default=None, repr=False)

    @classmethod
    def from_settings(cls, **kw: Any) -> "NhtsaVpicDecoder":
        s = get_settings()
        client = JsonApiClient(
            base_url=s.apex_vpic_base_url,
            user_agent=s.apex_user_agent or DEFAULT_USER_AGENT,
            timeout=s.apex_http_timeout_seconds,
            max_retries=s.apex_http_max_retries,
            **kw,
        )
        return cls(client=client, min_interval=s.apex_vpic_min_interval_seconds)

    @property
    def requests(self) -> int:
        return self.client.requests

    def unavailable_reason(self) -> str | None:
        return None

    def decode(self, vin: str, model_year: int | None) -> DecodeResult:
        if self._last is not None:
            wait = self.min_interval - (self.clock() - self._last)
            if wait > 0:
                self.client.sleep(wait)
        params = {"format": "json"}
        if model_year:  # "It is recommended to always send in the model year."
            params["modelyear"] = str(model_year)
        path = f"/vehicles/DecodeVinValues/{vin}"
        try:
            url, status, body = self.client.get(path, params)
        except ApiError as exc:
            return DecodeResult(
                Status.ERROR,
                raw=exc.body if isinstance(exc.body, dict | list) else None,
                url=self.client.url(path, params),
                http_status=exc.status,
                message=str(exc),
            )
        finally:
            self._last = self.clock()
        result = parse_vpic(body)
        result.url, result.http_status = url, status
        return result


@dataclass
class EuDecoder:
    """vindecoder.eu (key + secret). Interface stub: the API documentation could not be
    reached from this environment, so the request format, signing and response fields
    are unverified and no request is sent. Enabled only with all three settings."""

    api_key: str | None = None
    api_secret: str | None = None
    base_url: str | None = None
    name: str = "eu"
    requests: int = 0

    @classmethod
    def from_settings(cls) -> "EuDecoder":
        s = get_settings()
        return cls(
            api_key=s.vin_eu_api_key.get_secret_value() if s.vin_eu_api_key else None,
            api_secret=s.vin_eu_api_secret.get_secret_value() if s.vin_eu_api_secret else None,
            base_url=s.vin_eu_api_base_url,
        )

    @property
    def configured(self) -> bool:
        return bool(self.api_key and self.api_secret and self.base_url)

    def unavailable_reason(self) -> str | None:
        if not self.configured:
            return "disabled: VIN_EU_API_KEY, VIN_EU_API_SECRET and VIN_EU_API_BASE_URL not all set"
        return "disabled: vindecoder.eu API contract not verified yet (docs/vin.md)"

    def decode(self, vin: str, model_year: int | None) -> DecodeResult:
        raise NotImplementedError("vindecoder.eu contract not verified; see docs/vin.md")


def default_decoders() -> list[VinDecoder]:
    return [OfflineDecoder(), NhtsaVpicDecoder.from_settings(), EuDecoder.from_settings()]


# --------------------------------------------------------------------------- pipeline


@dataclass
class Step:
    holding_id: int
    provider: str
    action: str  # call (a request) / record (no request) / cached / skipped
    reason: str | None = None
    status: VehicleDecodeStatus | None = None


@dataclass
class DecodeSummary:
    holdings: int = 0
    by_type: dict[str, int] = field(default_factory=dict)
    steps: list[Step] = field(default_factory=list)
    http_requests: int = 0
    rows_added: int = 0

    def count(self, action: str) -> int:
        return sum(s.action == action for s in self.steps)


def cached_decode(session: Session, identifier: str, provider: str) -> VehicleDecode | None:
    """The latest answer (anything but an error) of a provider for an identifier."""
    return session.scalar(
        select(VehicleDecode)
        .where(
            VehicleDecode.identifier == identifier,
            VehicleDecode.provider == provider,
            VehicleDecode.status != Status.ERROR,
        )
        .order_by(VehicleDecode.requested_at.desc(), VehicleDecode.id.desc())
        .limit(1)
    )


def select_for_decoding(
    session: Session, *, holding_id: int | None = None, all_missing: bool = False
) -> list[Holding]:
    """One car, or every car whose current identifier has no decode yet (cars without an
    identifier are included so a dry run can show them). A VIN whose only decodes are
    offline facts or errors still counts as missing."""
    query = select(Holding).order_by(Holding.id)
    if holding_id is not None:
        query = query.where(Holding.id == holding_id)
    elif all_missing:
        decoded = exists().where(
            VehicleDecode.holding_id == Holding.id,
            VehicleDecode.identifier == Holding.identifier_normalised,
            VehicleDecode.status != Status.ERROR,
            # A VIN counts as decoded once a remote provider answered; offline facts
            # alone are not enough. A chassis number only ever gets the offline row.
            or_(
                VehicleDecode.provider != "offline",
                Holding.identifier_type == IdentifierType.CHASSIS,
            ),
        )
        query = query.where(~decoded)
    else:
        raise ValueError("give a holding id or all_missing")
    return list(session.scalars(query))


def _row(holding: Holding, provider: str, result: DecodeResult, now: dt.datetime) -> VehicleDecode:
    assert holding.identifier_normalised is not None
    return VehicleDecode(
        holding_id=holding.id,
        identifier=holding.identifier_normalised,
        identifier_type=holding.identifier_type,
        provider=provider,
        requested_at=now,
        status=result.status,
        decoded=result.decoded,
        request_url=result.url,
        http_status=result.http_status,
        raw_response=result.raw if isinstance(result.raw, dict) else None,
        error_message=result.message,
    )


def decode_holdings(
    session: Session,
    holdings: Iterable[Holding],
    decoders: Sequence[VinDecoder],
    *,
    providers: Iterable[str] | None = None,
    dry_run: bool = False,
    force: bool = False,
    now: dt.datetime | None = None,
) -> DecodeSummary:
    """Run the pipeline. A dry run sends nothing and writes nothing. Commits per car."""
    now = now or dt.datetime.now(dt.UTC)
    wanted = set(providers or PROVIDERS)
    before = sum(d.requests for d in decoders)
    summary = DecodeSummary()
    for holding in holdings:
        summary.holdings += 1
        kind = holding.identifier_type.value
        summary.by_type[kind] = summary.by_type.get(kind, 0) + 1
        vin = holding.identifier_normalised
        if holding.identifier_type == IdentifierType.UNKNOWN or vin is None:
            summary.steps.append(Step(holding.id, "-", "skipped", "no identifier"))
            continue
        if holding.identifier_type == IdentifierType.CHASSIS:
            if not force and cached_decode(session, vin, "offline"):
                summary.steps.append(Step(holding.id, "offline", "cached", CHASSIS_REASON))
                continue
            step = Step(holding.id, "offline", "record", CHASSIS_REASON, Status.NOT_DECODABLE)
            summary.steps.append(step)
            if not dry_run:
                result = DecodeResult(Status.NOT_DECODABLE, message=CHASSIS_REASON)
                session.add(_row(holding, "offline", result, now))
                summary.rows_added += 1
                session.commit()
            continue

        clean = False  # a provider decoded it cleanly: the paid EU decoder is not needed
        for decoder in decoders:
            if decoder.name not in wanted:
                continue
            reason = decoder.unavailable_reason()
            if reason:
                summary.steps.append(Step(holding.id, decoder.name, "skipped", reason))
                continue
            hit = None if force else cached_decode(session, vin, decoder.name)
            if hit is not None:
                clean = clean or hit.status == Status.OK
                if hit.holding_id != holding.id and not dry_run:
                    # Same VIN on another car: copy the answer, no request.
                    copy = DecodeResult(
                        hit.status,
                        hit.decoded,
                        hit.raw_response,
                        hit.request_url,
                        hit.http_status,
                        hit.error_message,
                    )
                    session.add(_row(holding, decoder.name, copy, now))
                    summary.rows_added += 1
                summary.steps.append(Step(holding.id, decoder.name, "cached", None, hit.status))
                continue
            if decoder.name == "eu" and clean:
                summary.steps.append(
                    Step(holding.id, decoder.name, "skipped", "vPIC already decoded it cleanly")
                )
                continue
            action = "record" if decoder.name == "offline" else "call"  # offline: no I/O
            if dry_run:
                summary.steps.append(Step(holding.id, decoder.name, action))
                continue
            result = decoder.decode(vin, holding.model_year)
            clean = clean or result.status == Status.OK
            session.add(_row(holding, decoder.name, result, now))
            summary.rows_added += 1
            summary.steps.append(
                Step(holding.id, decoder.name, action, result.message, result.status)
            )
            log.info("decoded holding %s with %s: %s", holding.id, decoder.name, result.status)
        if not dry_run:
            session.commit()
    summary.http_requests = sum(d.requests for d in decoders) - before
    return summary


# --------------------------------------------------------------------------- suggestions


@dataclass
class Suggestion:
    field: str
    manual: Any
    decoded: Any
    provider: str | None
    state: str  # match / mismatch / conflict / no_manual / no_decoded


def latest_decodes(session: Session, holding: Holding) -> dict[str, VehicleDecode]:
    """provider -> latest usable decode of the car's current identifier."""
    out: dict[str, VehicleDecode] = {}
    if not holding.identifier_normalised:
        return out
    rows = session.scalars(
        select(VehicleDecode)
        .where(
            VehicleDecode.holding_id == holding.id,
            VehicleDecode.identifier == holding.identifier_normalised,
            VehicleDecode.status.in_([Status.OK, Status.PARTIAL]),
        )
        .order_by(VehicleDecode.requested_at, VehicleDecode.id)
    )
    for row in rows:
        out[row.provider] = row
    return out


def _same(a: Any, b: Any) -> bool:
    if isinstance(a, int) or isinstance(b, int):
        return str(a) == str(b)
    norm = lambda v: re.sub(r"[^0-9a-z]", "", str(v).casefold())  # noqa: E731
    return norm(a) == norm(b)


def compare(session: Session, holding: Holding) -> list[Suggestion]:
    """Decoded values next to the manual ones, per field, mismatches flagged.

    Offline decodes only suggest the make (the position-10 year is a hint, not a value).
    Nothing is written.
    """
    decodes = latest_decodes(session, holding)
    out = []
    for name in APPLICABLE_FIELDS:
        value, provider = None, None
        for p in PRIORITY:
            row = decodes.get(p)
            if row is None or not row.decoded:
                continue
            if p == "offline" and name != "make":
                continue
            if row.decoded.get(name) not in (None, ""):
                value, provider = row.decoded[name], p
                break
        manual = getattr(holding, name)
        conflict = (
            name == "model_year"
            and provider is not None
            and bool(decodes[provider].decoded.get("model_year_conflict"))  # type: ignore[union-attr]
        )
        if value is None:
            state = "no_decoded"
        elif conflict:
            state = "conflict"  # the year contradicts the VIN's position 10: check by hand
        elif manual in (None, ""):
            state = "no_manual"
        else:
            state = "match" if _same(manual, value) else "mismatch"
        out.append(Suggestion(name, manual, value, provider, state))
    return out


def apply_field(session: Session, holding: Holding, name: str) -> Suggestion:
    """Copy one decoded suggestion onto the manual field. Explicit only; commits."""
    if name not in APPLICABLE_FIELDS:
        raise ValueError(f"cannot apply {name!r}; choose from {', '.join(APPLICABLE_FIELDS)}")
    found = next(s for s in compare(session, holding) if s.field == name)
    if found.decoded is None:
        raise ValueError(f"no decoded value for {name!r} on holding {holding.id}")
    if found.state == "conflict":
        raise ValueError(f"decoded {name} of holding {holding.id} conflicts with the VIN")
    value = int(found.decoded) if name == "model_year" else str(found.decoded)
    setattr(holding, name, value)
    session.commit()
    return found
