"""Real PostgreSQL fixtures for integration tests."""

from __future__ import annotations

import os
import uuid
from collections.abc import Iterator
from pathlib import Path

import psycopg
import pytest
from psycopg import sql
from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine, make_url


@pytest.fixture(scope="session")
def temporary_database_url() -> Iterator[str]:
    configured_url = os.environ.get("TEST_DATABASE_URL")
    if not configured_url:
        pytest.fail(
            "TEST_DATABASE_URL is required for PostgreSQL integration tests; "
            "set it to the Compose db service and run docker compose up -d db.",
            pytrace=False,
        )

    configured = make_url(configured_url)
    database_name = f"test_docsys_{uuid.uuid4().hex}"
    admin_url = configured.set(drivername="postgresql", database="postgres")
    database_created = False
    try:
        with psycopg.connect(admin_url.render_as_string(hide_password=False), autocommit=True) as admin:
            admin.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(database_name)))
        database_created = True
    except Exception as exc:
        pytest.fail(
            "Cannot reach PostgreSQL using TEST_DATABASE_URL; run docker compose up -d db "
            f"and check the URL. Connection error: {exc}",
            pytrace=False,
        )

    test_url = configured.set(database=database_name)
    try:
        schema_path = Path(__file__).resolve().parents[1] / "backend" / "db" / "schema.sql"
        schema = schema_path.read_text(encoding="utf-8")
        psycopg_test_url = test_url.set(drivername="postgresql")
        with psycopg.connect(
            psycopg_test_url.render_as_string(hide_password=False), autocommit=True
        ) as connection:
            connection.execute(schema, prepare=False)
        yield test_url.render_as_string(hide_password=False)
    finally:
        if database_created:
            try:
                with psycopg.connect(admin_url.render_as_string(hide_password=False), autocommit=True) as admin:
                    admin.execute(
                        "SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
                        "WHERE datname = %s AND pid <> pg_backend_pid()",
                        (database_name,),
                    )
                    admin.execute(sql.SQL("DROP DATABASE IF EXISTS {}").format(sql.Identifier(database_name)))
            except Exception as exc:
                pytest.fail(f"Could not drop temporary PostgreSQL database: {exc}", pytrace=False)


@pytest.fixture(scope="session")
def postgres_engine(temporary_database_url: str) -> Iterator[Engine]:
    engine = create_engine(temporary_database_url, pool_pre_ping=True)
    try:
        yield engine
    finally:
        engine.dispose()


@pytest.fixture
def queue(postgres_engine: Engine):
    from backend.app.queue.pg_queue import PostgresJobQueue

    with postgres_engine.begin() as connection:
        connection.execute(text("TRUNCATE documents RESTART IDENTITY CASCADE"))
    return PostgresJobQueue(postgres_engine)


@pytest.fixture
def postgres_connection(postgres_engine: Engine) -> Engine:
    return postgres_engine
