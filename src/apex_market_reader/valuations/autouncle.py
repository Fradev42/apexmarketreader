"""AutoUncle valuation API: the HTTP client and the request/response contract.

What is verified (read on 2026-12-04, see docs/autouncle.md for the full status):

* Product page (b2b.autouncle.com/en-gb/automotive-api): authenticate with an API key;
  test and live keys, "limited by scope and market"; 14 countries; output includes the
  estimated market value "in the car's own market, with 80%, 95% and 99% price ranges
  and a precision grade", a price rating, selling time, a trade-in price (12 markets)
  and up to five comparable listings on sale plus five that recently left the market.
* data-services.autouncle.com/llms.txt (the docs index): ``POST /v1/valuations`` and
  ``GET /v1/valuations/{id}``; ``GET /v1/catalogue/countries`` (markets);
  ``GET /v1/account`` (key permissions, mode, markets, rate limit, credits); an
  ``Idempotency-Key`` header; per-minute rate limits and concurrent valuation limits;
  refused valuations; ``improve_precision``, ``warnings`` and ``min_precision``; the API
  is in beta "until contract version 1.0" with possible breaking changes.

NOT verified: every documentation page itself (valuations reference, markets, errors,
limits, OpenAPI) sits behind a bot-protection JavaScript challenge that this tool does
not get around. So the base URL, the auth header, the request field names, the market
codes (is Belgium one?), the response field names, how "no valuation" is expressed and
the error codes are unknown. They all live in one place, :data:`UNVERIFIED_CONTRACT`,
which builds a draft payload in our own words for ``--dry-run`` and refuses to send
anything. Replace it with a verified :class:`Contract` once the docs are read.

Comparable listings in a response are kept only inside ``raw_response`` for internal
use; nothing here republishes them.
"""

import datetime as dt
import json
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any

from apex_market_reader.config import Settings, get_settings
from apex_market_reader.enums import MileageUnit, VehicleValuationStatus
from apex_market_reader.sources.http import TransportError, TransportResponse

VALUATIONS_PATH = "/v1/valuations"  # documented in the docs index (llms.txt)
IDEMPOTENCY_HEADER = "Idempotency-Key"  # documented in the docs index (llms.txt)
RETRY_STATUSES = frozenset({429, 500, 502, 503, 504})
MAX_RETRY_AFTER_SECONDS = 300.0
DEFAULT_USER_AGENT = "APEXMarketReader/0.1 (APEX Collection Care; monthly valuations)"


class AutoUncleError(Exception):
    """Base class for AutoUncle errors."""


class AutoUncleConfigError(AutoUncleError):
    """A required setting (API key, base URL, market) is missing."""


class ContractNotVerified(AutoUncleError):
    """The request/response mapping has not been checked against the AutoUncle docs."""


class RequestFailed(AutoUncleError):
    """The request failed for good: network errors or 429/5xx after every retry."""

    def __init__(self, message: str, status: int | None = None, body: Any = None) -> None:
        super().__init__(message)
        self.status = status
        self.body = body


# --------------------------------------------------------------------------- contract


@dataclass(frozen=True)
class VehicleInput:
    """What we know about a client's car, in our own vocabulary."""

    holding_id: int
    make: str | None
    model: str | None
    variant: str | None
    model_year: int | None
    mileage: int | None  # the last known odometer reading
    mileage_unit: MileageUnit | None

    def missing(self, required: tuple[str, ...]) -> list[str]:
        return [name for name in required if getattr(self, name) in (None, "")]


@dataclass(frozen=True)
class ParsedValuation:
    """The parsed answer to one request. ``status`` is OK or NO_VALUATION."""

    status: VehicleValuationStatus
    reason: str | None = None  # why there is no valuation (service's own words)
    estimated_value: Decimal | None = None
    currency: str | None = None
    ranges: Mapping[int, tuple[Decimal | None, Decimal | None]] = field(default_factory=dict)
    precision_grade: str | None = None
    price_rating: str | None = None


@dataclass(frozen=True)
class Contract:
    """How a car becomes a request, and a response becomes a :class:`ParsedValuation`.

    ``parse`` gets the final HTTP status and the decoded JSON body (``None`` if not JSON)
    and returns ``None`` when the response is not a valuation answer at all (an error).
    """

    name: str
    verified: bool
    path: str
    required: tuple[str, ...]
    build_payload: Callable[[VehicleInput, str | None], dict[str, Any]]
    auth_headers: Callable[[str], dict[str, str]]
    parse: Callable[[int, Any], ParsedValuation | None]


def _draft_payload(vehicle: VehicleInput, market: str | None) -> dict[str, Any]:
    return {
        "_draft": "APEX field names, not yet mapped to the AutoUncle request schema",
        "market": market,
        "make": vehicle.make,
        "model": vehicle.model,
        "variant": vehicle.variant,
        "model_year": vehicle.model_year,
        "mileage": vehicle.mileage,
        "mileage_unit": vehicle.mileage_unit.value if vehicle.mileage_unit else None,
    }


def _not_verified(*_: object) -> Any:
    raise ContractNotVerified(
        "the AutoUncle request/response mapping is not verified against the docs "
        "(docs/autouncle.md); only --dry-run is possible"
    )


UNVERIFIED_CONTRACT = Contract(
    name="autouncle-unverified",
    verified=False,
    path=VALUATIONS_PATH,
    # A guess at the minimum (to be confirmed): a valuation needs the car and its mileage.
    required=("make", "model", "model_year", "mileage", "mileage_unit"),
    build_payload=_draft_payload,
    auth_headers=_not_verified,
    parse=_not_verified,
)


# --------------------------------------------------------------------------- client

HttpCall = Callable[[str, str, Mapping[str, str], bytes | None, float], TransportResponse]


def urllib_http(
    method: str, url: str, headers: Mapping[str, str], body: bytes | None, timeout: float
) -> TransportResponse:
    """The real transport (standard library only)."""
    request = urllib.request.Request(url, data=body, headers=dict(headers), method=method)
    try:
        with urllib.request.urlopen(request, timeout=timeout) as resp:
            return TransportResponse(resp.status, dict(resp.headers.items()), resp.read(), url)
    except urllib.error.HTTPError as exc:
        data = exc.read() if exc.fp is not None else b""
        return TransportResponse(exc.code, dict(exc.headers.items()), data, url)
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise TransportError(str(exc)) from exc


def decode_json(body: bytes) -> Any:
    try:
        return json.loads(body.decode("utf-8")) if body else None
    except (UnicodeDecodeError, ValueError):
        return None


@dataclass
class AutoUncleClient:
    """Sends requests one at a time, retrying network errors, 429 and 5xx with
    exponential backoff (honouring ``Retry-After``). ``calls`` counts every request
    sent, retries included. The API key is never logged or stored."""

    api_key: str
    base_url: str
    user_agent: str = DEFAULT_USER_AGENT
    timeout: float = 30.0
    max_retries: int = 4
    min_interval: float = 1.0
    backoff_base: float = 2.0
    http: HttpCall = urllib_http
    sleep: Callable[[float], None] = time.sleep
    clock: Callable[[], float] = time.monotonic
    calls: int = 0
    _last: float | None = None

    @classmethod
    def from_settings(cls, settings: Settings | None = None, **kw: Any) -> "AutoUncleClient":
        s = settings or get_settings()
        if s.autouncle_api_key is None or not s.autouncle_api_key.get_secret_value():
            raise AutoUncleConfigError("AUTOUNCLE_API_KEY is not set")
        if not s.autouncle_base_url:
            raise AutoUncleConfigError("AUTOUNCLE_BASE_URL is not set")
        return cls(
            api_key=s.autouncle_api_key.get_secret_value(),
            base_url=s.autouncle_base_url,
            user_agent=s.apex_user_agent or DEFAULT_USER_AGENT,
            timeout=s.autouncle_timeout_seconds,
            max_retries=s.autouncle_max_retries,
            min_interval=s.autouncle_min_interval_seconds,
            **kw,
        )

    def post_json(
        self, path: str, payload: Mapping[str, Any], headers: Mapping[str, str]
    ) -> TransportResponse:
        """POST ``payload``; the final response (any status), or :class:`RequestFailed`."""
        url = self.base_url.rstrip("/") + path
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        sent = {
            "User-Agent": self.user_agent,
            "Accept": "application/json",
            "Content-Type": "application/json",
            **headers,
        }
        attempt = 0
        while True:
            self._wait_turn()
            self.calls += 1
            try:
                resp: TransportResponse | None = self.http("POST", url, sent, body, self.timeout)
            except TransportError as exc:
                if attempt >= self.max_retries:
                    raise RequestFailed(f"network error after {attempt + 1} tries: {exc}") from exc
                resp = None
            if resp is not None and resp.status not in RETRY_STATUSES:
                return resp
            if resp is not None and attempt >= self.max_retries:
                raise RequestFailed(
                    f"HTTP {resp.status} after {attempt + 1} tries",
                    resp.status,
                    decode_json(resp.body),
                )
            self.sleep(self._backoff(attempt, resp))
            attempt += 1

    def _wait_turn(self) -> None:
        now = self.clock()
        if self._last is not None and now - self._last < self.min_interval:
            self.sleep(self.min_interval - (now - self._last))
            now = self.clock()
        self._last = now

    def _backoff(self, attempt: int, resp: TransportResponse | None) -> float:
        delay = self.backoff_base * (2**attempt)
        retry_after = None
        if resp is not None:
            retry_after = next(
                (v for k, v in resp.headers.items() if k.lower() == "retry-after"), None
            )
        if retry_after and retry_after.strip().isdigit():
            delay = max(delay, min(float(retry_after), MAX_RETRY_AFTER_SECONDS))
        return delay


def idempotency_key(holding_id: int, month: dt.date, requested_at: dt.datetime) -> str:
    """One key per attempt at valuing a car for a month (retries within it reuse it)."""
    return f"apex-{holding_id}-{month:%Y-%m}-{requested_at:%Y%m%dT%H%M%S}"
