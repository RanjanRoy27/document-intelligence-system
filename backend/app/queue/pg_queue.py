"""PostgreSQL-backed implementation of the job queue contract."""

import json
from typing import Any
from uuid import UUID

from sqlalchemy import Connection, Engine, text

from backend.app.db import engine as application_engine
from backend.app.schemas.contracts import (
    JOB_LEASE_SECONDS,
    InvalidTransition,
    JobOut,
    JobStatus,
    LeaseLostError,
    assert_transition,
)


class PostgresJobQueue:
    def __init__(self, engine: Engine | None = None) -> None:
        self._engine = engine or application_engine

    def enqueue(
        self, document_id: UUID, *, connection: Connection | None = None
    ) -> UUID:
        """Create a queued job, optionally inside a caller-owned transaction."""
        if connection is not None:
            return self._enqueue(connection, document_id)

        with self._engine.begin() as owned_connection:
            return self._enqueue(owned_connection, document_id)

    def _enqueue(self, connection: Connection, document_id: UUID) -> UUID:
        job_id = connection.execute(
            text(
                "INSERT INTO processing_jobs (document_id, status) "
                "VALUES (:document_id, 'queued') RETURNING id"
            ),
            {"document_id": document_id},
        ).scalar_one()
        self._set_document_status(connection, document_id, "queued")
        self._append_event(connection, document_id, job_id, "job_queued", {})
        return job_id

    def claim(self, worker_id: str) -> JobOut | None:
        with self._engine.begin() as connection:
            candidate = connection.execute(
                text(
                    "SELECT id, document_id, status "
                    "FROM processing_jobs "
                    "WHERE status = 'queued' AND available_at <= now() "
                    "ORDER BY created_at, id "
                    "LIMIT 1 FOR UPDATE SKIP LOCKED"
                )
            ).mappings().first()
            if candidate is None:
                return None

            assert_transition(JobStatus(candidate["status"]), JobStatus.RUNNING)
            row = connection.execute(
                text(
                    "UPDATE processing_jobs "
                    "SET status = 'running', attempts = attempts + 1, "
                    "    locked_by = :worker_id, locked_at = now(), "
                    "    started_at = COALESCE(started_at, now()) "
                    "WHERE id = :job_id "
                    "RETURNING id, document_id, status, attempts, max_attempts, error, "
                    "          checkpoint AS progress, created_at, started_at, finished_at"
                ),
                {"job_id": candidate["id"], "worker_id": worker_id},
            ).mappings().one()
            self._set_document_status(connection, row["document_id"], "processing")
            self._append_event(
                connection,
                row["document_id"],
                row["id"],
                "job_started",
                {"worker_id": worker_id, "attempts": row["attempts"]},
            )
            job = JobOut.model_validate(dict(row))
        return job

    def heartbeat(self, job_id: UUID, worker_id: str) -> None:
        with self._engine.begin() as connection:
            updated = connection.execute(
                text(
                    "UPDATE processing_jobs SET locked_at = now() "
                    "WHERE id = :job_id AND status = 'running' AND locked_by = :worker_id"
                ),
                {"job_id": job_id, "worker_id": worker_id},
            )
            if updated.rowcount != 1:
                raise LeaseLostError(f"worker {worker_id!r} no longer owns job {job_id}")

    def complete(
        self,
        job_id: UUID,
        worker_id: str,
        checkpoint: dict[str, Any] | None = None,
    ) -> None:
        with self._engine.begin() as connection:
            job = self._lock_owned_running_job(connection, job_id, worker_id)
            assert_transition(JobStatus(job["status"]), JobStatus.SUCCEEDED)
            if checkpoint is None:
                updated = connection.execute(
                    text(
                        "UPDATE processing_jobs "
                        "SET status = 'succeeded', finished_at = now(), "
                        "    locked_by = NULL, locked_at = NULL "
                        "WHERE id = :job_id AND status = 'running' AND locked_by = :worker_id "
                        "RETURNING document_id"
                    ),
                    {"job_id": job_id, "worker_id": worker_id},
                ).mappings().one()
            else:
                updated = connection.execute(
                    text(
                        "UPDATE processing_jobs "
                        "SET status = 'succeeded', finished_at = now(), "
                        "    checkpoint = CAST(:checkpoint AS JSONB), "
                        "    locked_by = NULL, locked_at = NULL "
                        "WHERE id = :job_id AND status = 'running' AND locked_by = :worker_id "
                        "RETURNING document_id"
                    ),
                    {
                        "job_id": job_id,
                        "worker_id": worker_id,
                        "checkpoint": json.dumps(checkpoint),
                    },
                ).mappings().one()
            document_id = updated["document_id"]
            self._set_document_status(connection, document_id, "processed")
            self._append_event(
                connection, document_id, job_id, "job_succeeded", {"worker_id": worker_id}
            )

    def fail(self, job_id: UUID, worker_id: str, error: str, retryable: bool) -> None:
        with self._engine.begin() as connection:
            job = self._lock_owned_running_job(connection, job_id, worker_id)
            attempts = job["attempts"]
            max_attempts = job["max_attempts"]

            if retryable and attempts < max_attempts:
                new_status = JobStatus.QUEUED
                assert_transition(JobStatus(job["status"]), new_status)
                row = connection.execute(
                    text(
                        "UPDATE processing_jobs "
                        "SET status = 'queued', error = :error, "
                        "    available_at = now() + make_interval("
                        "        secs => (5 * power(2::numeric, attempts))::double precision), "
                        "    locked_by = NULL, locked_at = NULL "
                        "WHERE id = :job_id AND status = 'running' AND locked_by = :worker_id "
                        "RETURNING document_id, attempts, available_at"
                    ),
                    {"job_id": job_id, "worker_id": worker_id, "error": error},
                ).mappings().one()
                self._set_document_status(connection, row["document_id"], "queued")
                self._append_event(
                    connection,
                    row["document_id"],
                    job_id,
                    "job_retry_scheduled",
                    {"error": error, "attempts": row["attempts"]},
                )
                return

            new_status = JobStatus.FAILED
            assert_transition(JobStatus(job["status"]), new_status)
            row = connection.execute(
                text(
                    "UPDATE processing_jobs "
                    "SET status = 'failed', error = :error, finished_at = now(), "
                    "    locked_by = NULL, locked_at = NULL "
                    "WHERE id = :job_id AND status = 'running' AND locked_by = :worker_id "
                    "RETURNING document_id"
                ),
                {"job_id": job_id, "worker_id": worker_id, "error": error},
            ).mappings().one()
            self._set_document_status(connection, row["document_id"], "failed")
            self._append_event(
                connection, row["document_id"], job_id, "job_failed", {"error": error}
            )

    def retry(self, job_id: UUID) -> None:
        with self._engine.begin() as connection:
            job = connection.execute(
                text(
                    "SELECT id, document_id, status FROM processing_jobs "
                    "WHERE id = :job_id FOR UPDATE"
                ),
                {"job_id": job_id},
            ).mappings().first()
            if job is None:
                raise KeyError(f"job {job_id} does not exist")

            assert_transition(JobStatus(job["status"]), JobStatus.QUEUED)
            connection.execute(
                text(
                    "UPDATE processing_jobs "
                    "SET status = 'queued', attempts = 0, available_at = now(), "
                    "    locked_by = NULL, locked_at = NULL, error = NULL, "
                    "    started_at = NULL, finished_at = NULL "
                    "WHERE id = :job_id"
                ),
                {"job_id": job_id},
            )
            self._set_document_status(connection, job["document_id"], "queued")
            self._append_event(
                connection, job["document_id"], job_id, "job_retried", {}
            )

    def reap_expired(self, lease_seconds: int = JOB_LEASE_SECONDS) -> int:
        with self._engine.begin() as connection:
            expired_jobs = connection.execute(
                text(
                    "SELECT id, document_id, status, attempts, max_attempts "
                    "FROM processing_jobs "
                    "WHERE status = 'running' AND locked_at < "
                    "      now() - (CAST(:lease_seconds AS double precision) * interval '1 second') "
                    "ORDER BY locked_at, id "
                    "FOR UPDATE SKIP LOCKED"
                ),
                {"lease_seconds": lease_seconds},
            ).mappings().all()

            for job in expired_jobs:
                if job["attempts"] < job["max_attempts"]:
                    new_status = JobStatus.QUEUED
                    assert_transition(JobStatus(job["status"]), new_status)
                    connection.execute(
                        text(
                            "UPDATE processing_jobs "
                            "SET status = 'queued', available_at = now(), "
                            "    locked_by = NULL, locked_at = NULL "
                            "WHERE id = :job_id"
                        ),
                        {"job_id": job["id"]},
                    )
                    document_status = "queued"
                else:
                    new_status = JobStatus.FAILED
                    assert_transition(JobStatus(job["status"]), new_status)
                    connection.execute(
                        text(
                            "UPDATE processing_jobs "
                            "SET status = 'failed', error = 'lease expired', finished_at = now(), "
                            "    locked_by = NULL, locked_at = NULL "
                            "WHERE id = :job_id"
                        ),
                        {"job_id": job["id"]},
                    )
                    document_status = "failed"

                self._set_document_status(connection, job["document_id"], document_status)
                self._append_event(
                    connection,
                    job["document_id"],
                    job["id"],
                    "job_lease_expired",
                    {"status": new_status.value, "attempts": job["attempts"]},
                )
        return len(expired_jobs)

    @staticmethod
    def _lock_owned_running_job(connection: Any, job_id: UUID, worker_id: str) -> Any:
        job = connection.execute(
            text(
                "SELECT id, document_id, status, attempts, max_attempts "
                "FROM processing_jobs "
                "WHERE id = :job_id AND status = 'running' AND locked_by = :worker_id "
                "FOR UPDATE"
            ),
            {"job_id": job_id, "worker_id": worker_id},
        ).mappings().first()
        if job is None:
            raise LeaseLostError(f"worker {worker_id!r} no longer owns job {job_id}")
        return job

    @staticmethod
    def _set_document_status(connection: Any, document_id: UUID, status: str) -> None:
        updated = connection.execute(
            text("UPDATE documents SET status = :status WHERE id = :document_id"),
            {"document_id": document_id, "status": status},
        )
        if updated.rowcount != 1:
            raise KeyError(f"document {document_id} does not exist")

    @staticmethod
    def _append_event(
        connection: Any,
        document_id: UUID,
        job_id: UUID,
        event: str,
        detail: dict[str, Any],
    ) -> None:
        connection.execute(
            text(
                "INSERT INTO processing_events (document_id, job_id, event, detail) "
                "VALUES (:document_id, :job_id, :event, CAST(:detail AS JSONB))"
            ),
            {
                "document_id": document_id,
                "job_id": job_id,
                "event": event,
                "detail": json.dumps(detail),
            },
        )
