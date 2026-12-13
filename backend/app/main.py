"""FastAPI application entry point."""

from fastapi import FastAPI
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from backend.app.db import engine
from backend.app.schemas.contracts import HealthOut

app = FastAPI(title="Document Intelligence API", version="0.1.0")


@app.get("/api/v1/health", response_model=HealthOut)
def health() -> HealthOut:
    try:
        with engine.connect() as connection:
            connection.execute(text("SELECT 1"))
    except SQLAlchemyError:
        return HealthOut(status="ok", database=False)
    return HealthOut(status="ok", database=True)
