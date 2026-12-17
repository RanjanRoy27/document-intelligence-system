from pathlib import Path
from uuid import uuid4

import psycopg
from psycopg import sql
from sqlalchemy.engine import make_url


MIGRATION_PATH = (
    Path(__file__).resolve().parents[2]
    / "backend"
    / "db"
    / "migrations"
    / "0001_correction_provenance.sql"
)


def test_correction_provenance_migration_preserves_rows_and_is_idempotent(
    temporary_database_url: str,
) -> None:
    database_url = make_url(temporary_database_url).set(drivername="postgresql")
    schema_name = f"test_migration_{uuid4().hex}"
    correction_id = uuid4()
    invoice_id = uuid4()
    migration = MIGRATION_PATH.read_text(encoding="utf-8")

    with psycopg.connect(
        database_url.render_as_string(hide_password=False),
        autocommit=True,
    ) as connection:
        connection.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(schema_name)))
        try:
            connection.execute(
                sql.SQL("SET search_path TO {}").format(sql.Identifier(schema_name))
            )
            connection.execute(
                "CREATE TABLE invoice_corrections ("
                "id UUID PRIMARY KEY, invoice_id UUID NOT NULL, field TEXT NOT NULL, "
                "old_value TEXT, new_value TEXT, reason TEXT, "
                "corrected_at TIMESTAMPTZ NOT NULL DEFAULT now())"
            )
            connection.execute(
                "INSERT INTO invoice_corrections "
                "(id, invoice_id, field, old_value, new_value, reason) "
                "VALUES (%s, %s, 'total', '12.30', '13.30', 'Verified')",
                (correction_id, invoice_id),
            )

            connection.execute(migration, prepare=False)
            connection.execute(migration, prepare=False)

            row = connection.execute(
                "SELECT id, invoice_id, field, old_value, new_value, reason, source "
                "FROM invoice_corrections"
            ).fetchone()
            column = connection.execute(
                "SELECT is_nullable, column_default FROM information_schema.columns "
                "WHERE table_schema = %s AND table_name = 'invoice_corrections' "
                "AND column_name = 'source'",
                (schema_name,),
            ).fetchone()
            assert row == (
                correction_id,
                invoice_id,
                "total",
                "12.30",
                "13.30",
                "Verified",
                "user_correction",
            )
            assert column == ("NO", "'user_correction'::text")
        finally:
            connection.execute("RESET search_path")
            connection.execute(
                sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(schema_name))
            )
