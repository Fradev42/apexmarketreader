"""The one HTTP client every source adapter uses. It is deliberately polite:

* identifies itself with ``APEX_USER_AGENT`` (refuses to start without one);
* reads each host's robots.txt (``urllib.robotparser``, cached) and raises
  :class:`RobotsDisallowed`, a hard stop, for a URL it may not fetch. A robots.txt that
  cannot be read (network error, 5xx) counts as "disallow everything"; 401/403 too;
  a missing one (404) allows everything, as the robots.txt standard says;
* waits at least ``APEX_HTTP_MIN_INTERVAL_SECONDS`` (>= 5 s) between two requests to
  the same host, longer if robots.txt asks for a Crawl-delay;
* retries network errors, 429 and 5xx with exponential backoff (and Retry-After);
* follows redirects itself, so every hop is checked against robots.txt;
* caches successful responses on disk, so a re-run does not fetch them again;
* never sends more than ``max_requests`` (the run's budget; cached answers are free).

``transport`` performs the actual request; tests pass a fake one, so they need no network.
"""

import datetime as dt
import hashlib
import json
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from email.message import Message
from pathlib import Path
from urllib.parse import urljoin, urlsplit
from urllib.robotparser import RobotFileParser

from apex_market_reader.config import Settings, get_settings

RETRY_STATUSES = frozenset({429, 500, 502, 503, 504})
REDIRECT_STATUSES = frozenset({301, 302, 303, 307, 308})
MAX_REDIRECTS = 5
MAX_RETRY_AFTER_SECONDS = 300.0


class HttpClientError(Exception):
    """Base class for errors of the polite client."""


class UserAgentMissing(HttpClientError):
    """APEX_USER_AGENT is not set: nothing is fetched anonymously."""


class RobotsDisallowed(HttpClientError):
    """robots.txt does not allow this URL. Ingestion of the source must stop."""


class FetchError(HttpClientError):
    """The request failed for good (after retries), or returned a non-2xx status."""

    def __init__(self, url: str, reason: str, status: int | None = None) -> None:
        super().__init__(f"{url}: {reason}")
        self.url = url
        self.status = status


class BudgetExhausted(HttpClientError):
    """The run's request budget (APEX_MAX_REQUESTS_PER_RUN) is spent: no more requests."""


class TransportError(Exception):
    """A network-level failure (DNS, connection, timeout). Retried."""


@dataclass(frozen=True)
class TransportResponse:
    status: int
    headers: Mapping[str, str]
    body: bytes
    url: str


Transport = Callable[[str, Mapping[str, str], float], TransportResponse]


@dataclass(frozen=True)
class HttpResponse:
    url: str
    status: int
    content_type: str | None
    text: str
    fetched_at: dt.datetime
    from_cache: bool


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args: object, **kwargs: object) -> None:  # type: ignore[override]
        return None  # surface 3xx to the client, which checks robots.txt for the target


_OPENER = urllib.request.build_opener(_NoRedirect)


def urllib_transport(url: str, headers: Mapping[str, str], timeout: float) -> TransportResponse:
    """The real transport (standard library only)."""
    request = urllib.request.Request(url, headers=dict(headers), method="GET")
    try:
        with _OPENER.open(request, timeout=timeout) as resp:
            return TransportResponse(resp.status, dict(resp.headers.items()), resp.read(), url)
    except urllib.error.HTTPError as exc:
        body = exc.read() if exc.fp is not None else b""
        return TransportResponse(exc.code, dict(exc.headers.items()), body, url)
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise TransportError(str(exc)) from exc


def _header(headers: Mapping[str, str], name: str) -> str | None:
    for key, value in headers.items():
        if key.lower() == name:
            return value
    return None


def _decode(body: bytes, content_type: str | None) -> str:
    msg = Message()
    msg["content-type"] = content_type or "text/plain"
    charset = msg.get_content_charset() or "utf-8"
    try:
        return body.decode(charset, errors="replace")
    except LookupError:
        return body.decode("utf-8", errors="replace")


@dataclass
class HttpStats:
    requests: int = 0  # requests actually sent over the network (robots.txt included)
    cache_hits: int = 0


@dataclass
class PoliteHttpClient:
    user_agent: str
    cache_dir: Path
    min_interval: float = 5.0
    max_retries: int = 3
    timeout: float = 30.0
    cache_ttl: dt.timedelta = dt.timedelta(hours=24)
    transport: Transport = urllib_transport
    sleep: Callable[[float], None] = time.sleep
    clock: Callable[[], float] = time.monotonic
    stats: HttpStats = field(default_factory=HttpStats)
    #: Stop with BudgetExhausted once ``stats.requests`` reaches this (None: no cap).
    max_requests: int | None = None
    _robots: dict[str, RobotFileParser] = field(default_factory=dict, repr=False)
    _last_request: dict[str, float] = field(default_factory=dict, repr=False)

    def __post_init__(self) -> None:
        if not self.user_agent or not self.user_agent.strip():
            raise UserAgentMissing(
                "APEX_USER_AGENT is not set; set an identifying User-Agent before fetching"
            )

    @classmethod
    def from_settings(
        cls, settings: Settings | None = None, **overrides: object
    ) -> "PoliteHttpClient":
        s = settings or get_settings()
        kwargs: dict[str, object] = {
            "user_agent": s.apex_user_agent or "",
            "cache_dir": s.apex_http_cache_dir,
            "min_interval": s.apex_http_min_interval_seconds,
            "max_retries": s.apex_http_max_retries,
            "timeout": s.apex_http_timeout_seconds,
            "cache_ttl": dt.timedelta(hours=s.apex_http_cache_ttl_hours),
        }
        kwargs.update(overrides)
        return cls(**kwargs)  # type: ignore[arg-type]

    # ------------------------------------------------------------------ public

    def get(self, url: str, *, max_age: dt.timedelta | None = None) -> HttpResponse:
        """GET ``url`` (a 2xx response), from the cache when it is there and fresh enough.

        ``max_age=None`` keeps a cached response for good (lot pages of past sales do not
        change); listing pages should pass a max age. Raises :class:`RobotsDisallowed`
        or :class:`FetchError`.
        """
        cached = self._cache_read(url, max_age)
        if cached is not None:
            self.stats.cache_hits += 1
            return cached
        target = url
        for _ in range(MAX_REDIRECTS + 1):
            self.check_allowed(target)
            resp = self._send_with_retries(target)
            if resp.status in REDIRECT_STATUSES:
                location = _header(resp.headers, "location")
                if not location:
                    reason = f"redirect {resp.status} without Location"
                    raise FetchError(target, reason, resp.status)
                target = urljoin(target, location)
                continue
            if not 200 <= resp.status < 300:
                raise FetchError(target, f"HTTP {resp.status}", resp.status)
            content_type = _header(resp.headers, "content-type")
            result = HttpResponse(
                url=target,
                status=resp.status,
                content_type=content_type,
                text=_decode(resp.body, content_type),
                fetched_at=dt.datetime.now(dt.UTC),
                from_cache=False,
            )
            self._cache_write(url, result)
            return result
        raise FetchError(url, f"more than {MAX_REDIRECTS} redirects")

    def is_cached(self, url: str, max_age: dt.timedelta | None = None) -> bool:
        return self._cache_read(url, max_age) is not None

    def check_allowed(self, url: str) -> None:
        parts = urlsplit(url)
        if parts.scheme not in ("http", "https") or not parts.netloc:
            raise FetchError(url, "only http(s) URLs are fetched")
        if not self._robots_for(url).can_fetch(self.user_agent, url):
            raise RobotsDisallowed(f"robots.txt of {parts.netloc} does not allow {url}")

    # ------------------------------------------------------------------ robots.txt

    def _robots_for(self, url: str) -> RobotFileParser:
        parts = urlsplit(url)
        origin = f"{parts.scheme}://{parts.netloc}"
        parser = self._robots.get(origin)
        if parser is not None:
            return parser
        robots_url = f"{origin}/robots.txt"
        parser = RobotFileParser(robots_url)
        cached = self._cache_read(robots_url, self.cache_ttl, any_status=True)
        if cached is not None:
            self.stats.cache_hits += 1
            status, text = cached.status, cached.text
        else:
            try:
                resp = self._send_with_retries(robots_url)
            except FetchError:
                status, text = 503, ""
            else:
                status = resp.status
                text = _decode(resp.body, _header(resp.headers, "content-type"))
                self._cache_write(
                    robots_url,
                    HttpResponse(robots_url, status, None, text, dt.datetime.now(dt.UTC), False),
                    any_status=True,
                )
        if status in (401, 403) or status >= 500 or status in REDIRECT_STATUSES:
            parser.disallow_all = True  # cannot read the rules: assume nothing is allowed
        elif 400 <= status < 500:
            parser.allow_all = True  # no robots.txt: no restrictions
        else:
            parser.parse(text.splitlines())
        self._robots[origin] = parser
        return parser

    def _interval_for(self, url: str) -> float:
        origin = "{0.scheme}://{0.netloc}".format(urlsplit(url))
        parser = self._robots.get(origin)
        delay = parser.crawl_delay(self.user_agent) if parser is not None else None
        return max(self.min_interval, float(delay or 0))

    # ------------------------------------------------------------------ sending

    def _wait_turn(self, url: str) -> None:
        host = urlsplit(url).netloc
        last = self._last_request.get(host)
        if last is not None:
            remaining = self._interval_for(url) - (self.clock() - last)
            if remaining > 0:
                self.sleep(remaining)
        self._last_request[host] = self.clock()

    def _send_with_retries(self, url: str) -> TransportResponse:
        headers = {"User-Agent": self.user_agent, "Accept": "text/html,application/json;q=0.9"}
        attempt = 0
        while True:
            if self.max_requests is not None and self.stats.requests >= self.max_requests:
                raise BudgetExhausted(f"request budget reached before {url}")
            self._wait_turn(url)
            self.stats.requests += 1
            try:
                resp = self.transport(url, headers, self.timeout)
            except TransportError as exc:
                if attempt >= self.max_retries:
                    raise FetchError(url, f"network error: {exc}") from exc
                resp = None
            if resp is not None and resp.status not in RETRY_STATUSES:
                return resp
            if resp is not None and attempt >= self.max_retries:
                return resp  # the caller reports the final status
            self.sleep(self._backoff(attempt, resp))
            attempt += 1

    def _backoff(self, attempt: int, resp: TransportResponse | None) -> float:
        delay = self.min_interval * (2**attempt)
        retry_after = _header(resp.headers, "retry-after") if resp is not None else None
        if retry_after and retry_after.strip().isdigit():
            delay = max(delay, min(float(retry_after), MAX_RETRY_AFTER_SECONDS))
        return delay

    # ------------------------------------------------------------------ disk cache

    def _cache_path(self, url: str) -> Path:
        host = urlsplit(url).netloc.replace(":", "_") or "_"
        return self.cache_dir / host / f"{hashlib.sha256(url.encode()).hexdigest()}.json"

    def _cache_read(
        self, url: str, max_age: dt.timedelta | None, any_status: bool = False
    ) -> HttpResponse | None:
        path = self._cache_path(url)
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            fetched_at = dt.datetime.fromisoformat(data["fetched_at"])
            status = int(data["status"])
        except (OSError, ValueError, KeyError, TypeError):
            return None
        if not any_status and not 200 <= status < 300:
            return None
        if max_age is not None and dt.datetime.now(dt.UTC) - fetched_at > max_age:
            return None
        return HttpResponse(
            data.get("final_url") or url,
            status,
            data.get("content_type"),
            data.get("body", ""),
            fetched_at,
            True,
        )

    def _cache_write(self, url: str, resp: HttpResponse, any_status: bool = False) -> None:
        if not any_status and not 200 <= resp.status < 300:
            return
        path = self._cache_path(url)
        path.parent.mkdir(parents=True, exist_ok=True)
        data = {
            "url": url,
            "final_url": resp.url,
            "status": resp.status,
            "content_type": resp.content_type,
            "fetched_at": resp.fetched_at.isoformat(),
            "body": resp.text,
        }
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        tmp.replace(path)
