"""Shared fixtures.

Database tests run against ``TEST_DATABASE_URL``. At the start of the session every table
there is dropped and the schema is rebuilt with ``alembic upgrade head`` (so the migration
itself is tested). Each test then starts from empty tables.
"""

import os
from collections.abc import Iterator
from pathlib import Path

# No test may reach the network: the import commands would otherwise fetch ECB rates.
os.environ["APEX_FX_FETCH_ON_INGEST"] = "false"

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import Engine, create_engine, text
from sqlalchemy.orm import Session

from apex_market_reader.config import get_settings
from apex_market_reader.models import Base

ROOT = Path(__file__).resolve().parent.parent
FIXTURES = Path(__file__).resolve().parent / "fixtures"
SAMPLE_CSV = FIXTURES / "sample_auction_results.csv"


@pytest.fixture(scope="session")
def test_database_url() -> str:
    url = get_settings().test_database_url
    if not url:
        pytest.skip("TEST_DATABASE_URL is not set; database tests skipped")
    return url


@pytest.fixture(scope="session")
def engine(test_database_url: str) -> Iterator[Engine]:
    eng = create_engine(test_database_url)
    with eng.begin() as conn:
        # Drop every table in the schema, including ones from older revisions.
        names = conn.scalars(text("SELECT tablename FROM pg_tables WHERE schemaname = 'public'"))
        for name in names.all():
            conn.execute(text(f'DROP TABLE IF EXISTS "{name}" CASCADE'))
    cfg = Config(str(ROOT / "alembic.ini"))
    cfg.attributes["database_url"] = test_database_url
    command.upgrade(cfg, "head")
    yield eng
    eng.dispose()


@pytest.fixture
def session(engine: Engine) -> Iterator[Session]:
    with engine.begin() as conn:
        tables = ", ".join(t.name for t in Base.metadata.sorted_tables)
        conn.execute(text(f"TRUNCATE {tables} RESTART IDENTITY CASCADE"))
    with Session(engine, expire_on_commit=False) as s:
        yield s
