"""Settings, read from environment variables (or a local `.env` file)."""

from functools import lru_cache
from pathlib import Path

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    database_url: str = "postgresql+psycopg://apex:apex@localhost:5432/apex_market_reader"
    test_database_url: str | None = None
    # Systeem flags a held car whose latest valuation is older than this many months.
    apex_valuation_stale_months: int = 12
    # The status chip in the header turns "aandacht" when the build is older than the
    # first, "fout" when older than the second (hours; checked in the browser).
    apex_status_warn_hours: int = 48
    apex_status_error_hours: int = 168

    # Ingestion over HTTP (see sources/http.py). No source adapter fetches anything
    # without an identifying User-Agent, e.g. "APEXMarketReader/0.1 (+https://...)".
    apex_user_agent: str | None = None
    # Minimum seconds between two requests to the same host (a robots.txt Crawl-delay
    # that asks for more wins). Not configurable below 5.
    apex_http_min_interval_seconds: float = Field(default=5.0, ge=5.0)
    apex_http_max_retries: int = Field(default=3, ge=0, le=10)
    apex_http_timeout_seconds: float = Field(default=30.0, gt=0)
    # On-disk response cache. Lot pages are kept until deleted; listing pages and
    # robots.txt are re-fetched when older than the TTL.
    apex_http_cache_dir: Path = Path("data/http-cache")
    apex_http_cache_ttl_hours: float = Field(default=24.0, ge=0)

    # The watchlist of models to collect (docs/watchlist.md).
    apex_watchlist_path: Path = Path("config/watchlist.yaml")
    # Skip records that match no watchlist entry (their raw document is still kept).
    # Unset: on for paid sources, off for the rest (CSV, bulk files).
    apex_only_watchlist: bool | None = None
    # Hard cap on HTTP requests per ingest run, and per-source overrides as JSON,
    # e.g. {"some-api": 5}. The planner spreads them over the watchlist by priority.
    apex_max_requests_per_run: int = Field(default=20, ge=1)
    apex_max_requests_per_run_by_source: dict[str, int] = Field(default_factory=dict)
    # ECB exchange rates via Frankfurter (fx_frankfurter.py, docs/fx.md). No key needed.
    apex_fx_base_url: str = "https://api.frankfurter.dev/v2"
    # After `ingest` / `import-csv`, fetch the ECB rates still missing for new prices.
    apex_fx_fetch_on_ingest: bool = True
    # Belgian HICP from Eurostat (hicp.py, docs/hicp.md). prc_hicp_midx is discontinued;
    # prc_hicp_minr replaces it.
    apex_eurostat_base_url: str = "https://ec.europa.eu/eurostat/api/dissemination/statistics/1.0"
    apex_hicp_dataset: str = "prc_hicp_minr"
    # AutoUncle valuation API (docs/autouncle.md). Use a TEST key in development; the
    # key decides test or live mode. No default base URL or market: both must be taken
    # from the AutoUncle docs / account (Belgium is not confirmed as a market).
    autouncle_api_key: SecretStr | None = None
    autouncle_base_url: str | None = None
    autouncle_market: str | None = None
    autouncle_timeout_seconds: float = Field(default=30.0, gt=0)
    autouncle_max_retries: int = Field(default=4, ge=0, le=10)
    # Requests are sent one at a time, at least this far apart (rate limits: docs/autouncle.md).
    autouncle_min_interval_seconds: float = Field(default=1.0, ge=0)
    # Segments and valuation routing (docs/valuation-routing.md). Ages in years
    # (valuation year - first registration year, else model year).
    apex_segment_oldtimer_min_age: int = Field(default=25, ge=1)
    apex_segment_youngtimer_min_age: int = Field(default=15, ge=0)
    # Market comparables a car needs (in the window) before they count as enough.
    apex_valuation_min_comps: int = Field(default=3, ge=1)
    apex_valuation_comps_window_months: int = Field(default=36, ge=1)
    # After an AutoUncle no_valuation, wait this long unless the car's input changed.
    apex_no_valuation_cooldown_months: int = Field(default=3, ge=0)
    # PLACEHOLDER: AutoUncle precision grades that count as "low precision". The scale is
    # not verified (docs/autouncle.md), so the default is empty: the check never fires.
    autouncle_low_precision_grades: str = ""
    # VIN decoding (docs/vin.md). NHTSA vPIC: free, no key. The optional EU decoder
    # (vindecoder.eu) is enabled only when key, secret and base URL are all set.
    apex_vpic_base_url: str = "https://vpic.nhtsa.dot.gov/api"
    apex_vpic_min_interval_seconds: float = Field(default=1.0, ge=0)
    vin_eu_api_key: SecretStr | None = None
    vin_eu_api_secret: SecretStr | None = None
    vin_eu_api_base_url: str | None = None


@lru_cache
def get_settings() -> Settings:
    return Settings()
