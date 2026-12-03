"""Settings, read from environment variables (or a local `.env` file)."""

from functools import lru_cache
from pathlib import Path

from pydantic import Field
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


@lru_cache
def get_settings() -> Settings:
    return Settings()
