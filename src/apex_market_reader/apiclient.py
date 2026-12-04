"""A small JSON-over-HTTP GET client for public data APIs (Frankfurter, Eurostat, vPIC).

Identifies itself, uses a timeout, and retries network errors, 429 and 5xx with
exponential backoff (honouring ``Retry-After``). ``transport`` performs the request;
tests pass a fake one, so they need no network. ``requests`` counts every request sent.
"""

import json
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlencode

from apex_market_reader.sources.http import TransportError, TransportResponse, urllib_transport

RETRY_STATUSES = frozenset({429, 500, 502, 503, 504})
DEFAULT_USER_AGENT = "APEXMarketReader/0.1 (APEX Collection Care)"
Transport = Callable[[str, Mapping[str, str], float], TransportResponse]


class ApiError(Exception):
    """A request failed for good (after retries) or returned an error status."""

    def __init__(self, message: str, status: int | None = None, body: Any = None) -> None:
        super().__init__(message)
        self.status = status
        self.body = body


@dataclass
class JsonApiClient:
    base_url: str
    user_agent: str = DEFAULT_USER_AGENT
    timeout: float = 30.0
    max_retries: int = 3
    backoff_base: float = 2.0
    transport: Transport = urllib_transport
    sleep: Callable[[float], None] = time.sleep
    requests: int = 0  # requests sent, retries included

    def url(self, path: str, params: Mapping[str, str] | None = None) -> str:
        query = f"?{urlencode(params)}" if params else ""
        return f"{self.base_url.rstrip('/')}{path}{query}"

    def get(self, path: str, params: Mapping[str, str] | None = None) -> tuple[str, int, Any]:
        """(url, status, decoded JSON); :class:`ApiError` on a final failure."""
        url = self.url(path, params)
        headers = {"User-Agent": self.user_agent, "Accept": "application/json"}
        attempt = 0
        while True:
            self.requests += 1
            try:
                resp: TransportResponse | None = self.transport(url, headers, self.timeout)
            except TransportError as exc:
                if attempt >= self.max_retries:
                    raise ApiError(f"{url}: network error: {exc}") from exc
                resp = None
            if resp is not None and resp.status not in RETRY_STATUSES:
                body = decode_json(resp.body)
                if not 200 <= resp.status < 300:
                    message = _message(body)
                    raise ApiError(
                        f"{url}: HTTP {resp.status}" + (f": {message}" if message else ""),
                        resp.status,
                        body,
                    )
                return url, resp.status, body
            if resp is not None and attempt >= self.max_retries:
                raise ApiError(
                    f"{url}: HTTP {resp.status} after {attempt + 1} tries",
                    resp.status,
                    decode_json(resp.body),
                )
            delay = self.backoff_base * (2**attempt)
            retry_after = None
            if resp is not None:
                retry_after = next(
                    (v for k, v in resp.headers.items() if k.lower() == "retry-after"), None
                )
            if retry_after and retry_after.strip().isdigit():
                delay = max(delay, min(float(retry_after), 300.0))
            self.sleep(delay)
            attempt += 1


def _message(body: Any) -> str | None:
    if isinstance(body, dict):
        for key in ("message", "Message", "error", "label"):
            if isinstance(body.get(key), str):
                return body[key]
    return None


def decode_json(body: bytes) -> Any:
    try:
        return json.loads(body.decode("utf-8")) if body else None
    except (UnicodeDecodeError, ValueError):
        return None
