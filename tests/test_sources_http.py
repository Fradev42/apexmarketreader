"""The polite HTTP client, with a fake transport: no network, no database."""

import datetime as dt
from collections.abc import Mapping
from pathlib import Path

import pytest

from apex_market_reader.sources.http import (
    FetchError,
    PoliteHttpClient,
    RobotsDisallowed,
    TransportError,
    TransportResponse,
    UserAgentMissing,
)

UA = "APEXMarketReader-test/0.1"
ROBOTS = "User-agent: *\nDisallow: /private/\n"


class FakeWeb:
    """Serves canned responses; each URL maps to a list of responses used in turn."""

    def __init__(self, pages: Mapping[str, object]) -> None:
        self.pages = {url: list(v) if isinstance(v, list) else [v] for url, v in pages.items()}
        self.calls: list[tuple[str, dict[str, str]]] = []

    def __call__(self, url: str, headers: Mapping[str, str], timeout: float) -> TransportResponse:
        self.calls.append((url, dict(headers)))
        queue = self.pages.get(url)
        if not queue:
            return TransportResponse(404, {}, b"not found", url)
        item = queue.pop(0) if len(queue) > 1 else queue[0]
        if isinstance(item, Exception):
            raise item
        if isinstance(item, TransportResponse):
            return item
        return TransportResponse(200, {"Content-Type": "text/html; charset=utf-8"}, item, url)

    def urls(self) -> list[str]:
        return [u for u, _ in self.calls]


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0
        self.slept: list[float] = []

    def sleep(self, seconds: float) -> None:
        self.slept.append(seconds)
        self.now += seconds

    def __call__(self) -> float:
        return self.now


def client(tmp_path: Path, web: FakeWeb, clock: Clock | None = None, **kw: object):
    clock = clock or Clock()
    return PoliteHttpClient(
        user_agent=UA,
        cache_dir=tmp_path / "cache",
        transport=web,
        sleep=clock.sleep,
        clock=clock,
        **kw,  # type: ignore[arg-type]
    )


def test_refuses_to_run_without_a_user_agent(tmp_path: Path) -> None:
    with pytest.raises(UserAgentMissing):
        PoliteHttpClient(user_agent=" ", cache_dir=tmp_path)


def test_identifies_itself_and_checks_robots_first(tmp_path: Path) -> None:
    web = FakeWeb({"https://a.example/robots.txt": ROBOTS.encode(), "https://a.example/p": b"ok"})
    resp = client(tmp_path, web).get("https://a.example/p")
    assert resp.text == "ok" and not resp.from_cache
    assert web.urls() == ["https://a.example/robots.txt", "https://a.example/p"]
    assert all(h["User-Agent"] == UA for _, h in web.calls)


def test_robots_disallow_is_a_hard_stop_before_any_request(tmp_path: Path) -> None:
    web = FakeWeb({"https://a.example/robots.txt": ROBOTS.encode()})
    with pytest.raises(RobotsDisallowed):
        client(tmp_path, web).get("https://a.example/private/lot")
    assert web.urls() == ["https://a.example/robots.txt"]


@pytest.mark.parametrize(
    ("robots", "allowed"),
    [
        (TransportResponse(404, {}, b"", "r"), True),  # no robots.txt: no restrictions
        (TransportResponse(403, {}, b"", "r"), False),
        (TransportResponse(503, {}, b"", "r"), False),  # unreadable: assume disallowed
        (TransportError("dns"), False),
    ],
)
def test_unreadable_robots_txt_counts_as_disallow(
    tmp_path: Path, robots: object, allowed: bool
) -> None:
    web = FakeWeb({"https://a.example/robots.txt": robots, "https://a.example/p": b"ok"})
    c = client(tmp_path, web, max_retries=0)
    if allowed:
        assert c.get("https://a.example/p").text == "ok"
    else:
        with pytest.raises(RobotsDisallowed):
            c.get("https://a.example/p")


def test_waits_between_requests_to_the_same_host_and_honours_crawl_delay(
    tmp_path: Path,
) -> None:
    clock = Clock()
    web = FakeWeb(
        {
            "https://a.example/robots.txt": b"User-agent: *\nCrawl-delay: 12\n",
            "https://a.example/1": b"1",
            "https://a.example/2": b"2",
            "https://b.example/robots.txt": TransportResponse(404, {}, b"", "r"),
            "https://b.example/1": b"1",
        }
    )
    c = client(tmp_path, web, clock)
    c.get("https://a.example/1")
    c.get("https://a.example/2")
    assert clock.slept == [12.0, 12.0]  # robots -> /1 -> /2, Crawl-delay beats the 5 s
    clock.slept.clear()
    c.get("https://b.example/1")
    assert clock.slept == [5.0]  # robots.txt of b, then /1 after the minimum interval


def test_retries_with_backoff_then_gives_up(tmp_path: Path) -> None:
    clock = Clock()
    busy = TransportResponse(503, {"Retry-After": "30"}, b"", "x")
    web = FakeWeb(
        {
            "https://a.example/robots.txt": TransportResponse(404, {}, b"", "r"),
            "https://a.example/p": [busy, TransportError("reset"), b"ok"],
            "https://a.example/gone": TransportResponse(410, {}, b"", "x"),
        }
    )
    c = client(tmp_path, web, clock, max_retries=3)
    assert c.get("https://a.example/p").text == "ok"
    assert c.stats.requests == 4  # robots + 3 attempts
    assert 30.0 in clock.slept and 10.0 in clock.slept  # Retry-After, then 5 * 2**1
    with pytest.raises(FetchError) as err:
        c.get("https://a.example/gone")  # 4xx is final: no retry
    assert err.value.status == 410
    assert web.urls().count("https://a.example/gone") == 1


def test_cached_responses_are_not_fetched_again(tmp_path: Path) -> None:
    pages = {"https://a.example/robots.txt": ROBOTS.encode(), "https://a.example/p": b"ok"}
    c = client(tmp_path, FakeWeb(pages))
    c.get("https://a.example/p")
    # A new client (a new run) with the same cache directory makes no request at all.
    web2 = FakeWeb(pages)
    c2 = client(tmp_path, web2)
    resp = c2.get("https://a.example/p")
    assert resp.from_cache and resp.text == "ok"
    assert web2.calls == [] and c2.stats.cache_hits == 1
    # A listing page older than its max age is fetched again (robots.txt still cached).
    c2.get("https://a.example/p", max_age=dt.timedelta(0))
    assert web2.urls() == ["https://a.example/p"]


def test_errors_are_not_cached(tmp_path: Path) -> None:
    web = FakeWeb({"https://a.example/robots.txt": TransportResponse(404, {}, b"", "r")})
    c = client(tmp_path, web)
    for _ in range(2):
        with pytest.raises(FetchError):
            c.get("https://a.example/missing")
    assert web.urls().count("https://a.example/missing") == 2


def test_redirects_are_checked_against_robots(tmp_path: Path) -> None:
    web = FakeWeb(
        {
            "https://a.example/robots.txt": ROBOTS.encode(),
            "https://a.example/old": TransportResponse(301, {"Location": "/new"}, b"", "x"),
            "https://a.example/new": b"moved",
            "https://a.example/sneaky": TransportResponse(
                302, {"Location": "/private/x"}, b"", "x"
            ),
        }
    )
    c = client(tmp_path, web)
    resp = c.get("https://a.example/old")
    assert (resp.url, resp.text) == ("https://a.example/new", "moved")
    with pytest.raises(RobotsDisallowed):
        c.get("https://a.example/sneaky")
    assert "https://a.example/private/x" not in web.urls()


def test_only_http_urls(tmp_path: Path) -> None:
    with pytest.raises(FetchError):
        client(tmp_path, FakeWeb({})).get("file:///etc/passwd")
