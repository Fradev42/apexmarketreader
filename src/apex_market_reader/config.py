"""Settings, read from environment variables (or a local `.env` file)."""

from functools import lru_cache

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


@lru_cache
def get_settings() -> Settings:
    return Settings()
