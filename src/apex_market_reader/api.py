"""Minimal HTTP API. Run with: ``uv run uvicorn apex_market_reader.api:app``."""

from fastapi import FastAPI
from fastapi.responses import JSONResponse
from sqlalchemy import Engine, text
from sqlalchemy.exc import SQLAlchemyError

from apex_market_reader import __version__
from apex_market_reader.db import make_engine


def create_app(engine: Engine | None = None) -> FastAPI:
    app = FastAPI(title="APEX Market Reader", version=__version__)
    app.state.engine = engine or make_engine()

    @app.get("/health")
    def health() -> JSONResponse:
        try:
            with app.state.engine.connect() as conn:
                conn.execute(text("SELECT 1"))
        except SQLAlchemyError:
            return JSONResponse(
                status_code=503, content={"status": "error", "database": "unreachable"}
            )
        return JSONResponse(content={"status": "ok", "database": "ok"})

    return app


app = create_app()
