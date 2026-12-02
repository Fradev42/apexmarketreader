from fastapi.testclient import TestClient
from sqlalchemy import Engine, create_engine

from apex_market_reader.api import create_app


def test_health_ok(engine: Engine) -> None:
    client = TestClient(create_app(engine))
    response = client.get("/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok", "database": "ok"}


def test_health_db_unreachable() -> None:
    dead = create_engine(
        "postgresql+psycopg://nobody:nothing@127.0.0.1:1/none",
        connect_args={"connect_timeout": 2},
    )
    client = TestClient(create_app(dead))
    response = client.get("/health")
    assert response.status_code == 503
    assert response.json() == {"status": "error", "database": "unreachable"}
