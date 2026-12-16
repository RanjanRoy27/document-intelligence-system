from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from uuid import uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from backend.app.schemas.contracts import InvalidTransition, LeaseLostError


def _document(queue, postgres_connection, *, max_attempts: int = 3):
    document_id = uuid4()
    with postgres_connection.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO documents "
                "(id, filename, file_type, size_bytes, sha256, storage_path, status) "
                "VALUES (:id, 'test.pdf', 'pdf', 1, :sha256, '/tmp/test.pdf', 'queued')"
            ),
            {"id": document_id, "sha256": uuid4().hex + uuid4().hex[:32]},
        )
    job_id = queue.enqueue(document_id)
    with postgres_connection.begin() as connection:
        connection.execute(
            text("UPDATE processing_jobs SET max_attempts = :maximum WHERE id = :job_id"),
            {"maximum": max_attempts, "job_id": job_id},
        )
    return document_id, job_id


def _state(postgres_connection, job_id, document_id):
    with postgres_connection.connect() as connection:
        job = connection.execute(
            text("SELECT * FROM processing_jobs WHERE id = :job_id"), {"job_id": job_id}
        ).mappings().one()
        document = connection.execute(
            text("SELECT status FROM documents WHERE id = :document_id"),
            {"document_id": document_id},
        ).scalar_one()
        events = connection.execute(
            text("SELECT event FROM processing_events WHERE job_id = :job_id ORDER BY id"),
            {"job_id": job_id},
        ).scalars().all()
    return job, document, events


def _backdate_lease(postgres_connection, job_id):
    with postgres_connection.begin() as connection:
        connection.execute(
            text("UPDATE processing_jobs SET locked_at = now() - interval '10 minutes' WHERE id = :id"),
            {"id": job_id},
        )


def test_concurrent_claimers_do_not_receive_same_job(queue, postgres_connection):
    document_id, job_id = _document(queue, postgres_connection)
    barrier = Barrier(2)

    def claim(worker_id):
        barrier.wait(timeout=5)
        return queue.claim(worker_id)

    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(claim, "worker-a")
        second = pool.submit(claim, "worker-b")
        claimed = [first.result(timeout=10), second.result(timeout=10)]

    assert sum(job is not None for job in claimed) == 1
    assert next(job for job in claimed if job is not None).id == job_id
    job, document, events = _state(postgres_connection, job_id, document_id)
    assert job["status"] == "running"
    assert document == "processing"
    assert events == ["job_queued", "job_started"]


def test_expired_lease_requeues_preserving_attempts_and_can_be_claimed(queue, postgres_connection):
    document_id, job_id = _document(queue, postgres_connection)
    first_claim = queue.claim("worker-a")
    assert first_claim is not None
    attempts = first_claim.attempts
    _backdate_lease(postgres_connection, job_id)

    assert queue.reap_expired() == 1
    job, document, events = _state(postgres_connection, job_id, document_id)
    assert job["status"] == "queued"
    assert job["attempts"] == attempts
    assert job["locked_by"] is None and job["locked_at"] is None
    assert document == "queued"
    assert events[-1] == "job_lease_expired"

    second_claim = queue.claim("worker-b")
    assert second_claim is not None and second_claim.id == job_id
    assert second_claim.attempts == attempts + 1


def test_expired_lease_at_max_attempts_fails(queue, postgres_connection):
    document_id, job_id = _document(queue, postgres_connection, max_attempts=1)
    assert queue.claim("worker-a") is not None
    _backdate_lease(postgres_connection, job_id)

    assert queue.reap_expired() == 1
    job, document, events = _state(postgres_connection, job_id, document_id)
    assert job["status"] == "failed"
    assert job["error"] == "lease expired"
    assert job["attempts"] == 1
    assert document == "failed"
    assert events[-1] == "job_lease_expired"


def test_zombie_worker_cannot_complete_reclaimed_job(queue, postgres_connection):
    document_id, job_id = _document(queue, postgres_connection)
    assert queue.claim("zombie") is not None
    _backdate_lease(postgres_connection, job_id)
    assert queue.reap_expired() == 1
    assert queue.claim("new-owner") is not None
    before = _state(postgres_connection, job_id, document_id)

    with pytest.raises(LeaseLostError):
        queue.complete(job_id, "zombie", {"batches_done": 99})

    after = _state(postgres_connection, job_id, document_id)
    assert after == before
    assert after[0]["status"] == "running"
    assert after[0]["locked_by"] == "new-owner"
    assert after[0]["checkpoint"] is None


def test_non_owner_cannot_heartbeat_running_job(queue, postgres_connection):
    document_id, job_id = _document(queue, postgres_connection)
    assert queue.claim("owner") is not None
    before = _state(postgres_connection, job_id, document_id)

    with pytest.raises(LeaseLostError):
        queue.heartbeat(job_id, "other-worker")

    after = _state(postgres_connection, job_id, document_id)
    assert after == before
    assert after[0]["locked_at"] == before[0]["locked_at"]
    assert after[0]["status"] == "running"
    assert after[0]["locked_by"] == "owner"
    assert after[1] == "processing"
    assert after[2] == ["job_queued", "job_started"]


def test_non_owner_cannot_fail_running_job(queue, postgres_connection):
    document_id, job_id = _document(queue, postgres_connection)
    assert queue.claim("owner") is not None
    before = _state(postgres_connection, job_id, document_id)

    with pytest.raises(LeaseLostError):
        queue.fail(job_id, "other-worker", "unauthorized failure", retryable=False)

    after = _state(postgres_connection, job_id, document_id)
    assert after == before
    assert after[0]["status"] == "running"
    assert after[0]["locked_by"] == "owner"
    assert after[0]["attempts"] == before[0]["attempts"]
    assert after[1] == "processing"
    assert after[2] == ["job_queued", "job_started"]


def test_retrying_queued_job_is_an_illegal_transition_and_has_no_side_effects(queue, postgres_connection):
    document_id, job_id = _document(queue, postgres_connection)
    before = _state(postgres_connection, job_id, document_id)

    with pytest.raises(InvalidTransition):
        queue.retry(job_id)

    assert _state(postgres_connection, job_id, document_id) == before


def test_retryable_failure_schedules_future_retry(queue, postgres_connection):
    document_id, job_id = _document(queue, postgres_connection)
    assert queue.claim("worker-a") is not None
    queue.fail(job_id, "worker-a", "temporary", retryable=True)

    job, document, events = _state(postgres_connection, job_id, document_id)
    with postgres_connection.connect() as connection:
        is_future = connection.execute(
            text("SELECT available_at > now() FROM processing_jobs WHERE id = :id"),
            {"id": job_id},
        ).scalar_one()
    assert job["status"] == "queued"
    assert is_future
    assert job["locked_by"] is None and job["locked_at"] is None
    assert document == "queued"
    assert events[-1] == "job_retry_scheduled"


def test_transitions_keep_job_document_and_events_consistent(queue, postgres_connection):
    document_id, job_id = _document(queue, postgres_connection)
    assert _state(postgres_connection, job_id, document_id)[1:] == ("queued", ["job_queued"])

    assert queue.claim("worker-a") is not None
    job, document, events = _state(postgres_connection, job_id, document_id)
    assert (job["status"], document, events[-1]) == ("running", "processing", "job_started")
    queue.heartbeat(job_id, "worker-a")
    assert _state(postgres_connection, job_id, document_id)[1:] == (
        "processing",
        ["job_queued", "job_started"],
    )

    queue.fail(job_id, "worker-a", "temporary", retryable=True)
    job, document, events = _state(postgres_connection, job_id, document_id)
    assert (job["status"], document, events[-1]) == ("queued", "queued", "job_retry_scheduled")

    with postgres_connection.begin() as connection:
        connection.execute(
            text("UPDATE processing_jobs SET available_at = now() WHERE id = :id"), {"id": job_id}
        )
    assert queue.claim("worker-b") is not None
    queue.fail(job_id, "worker-b", "permanent", retryable=False)
    job, document, events = _state(postgres_connection, job_id, document_id)
    assert (job["status"], document, events[-1]) == ("failed", "failed", "job_failed")

    queue.retry(job_id)
    job, document, events = _state(postgres_connection, job_id, document_id)
    assert (job["status"], document, events[-1]) == ("queued", "queued", "job_retried")
    assert job["attempts"] == 0
    assert queue.claim("worker-c") is not None
    queue.complete(job_id, "worker-c", {"stage": "done"})
    job, document, events = _state(postgres_connection, job_id, document_id)
    assert (job["status"], document, events[-1]) == ("succeeded", "processed", "job_succeeded")
    assert job["checkpoint"] == {"stage": "done"}


def test_transition_rolls_back_all_side_effects_if_event_append_fails(queue, postgres_connection):
    document_id, job_id = _document(queue, postgres_connection)
    assert queue.claim("worker-a") is not None
    with postgres_connection.begin() as connection:
        connection.execute(
            text(
                "CREATE FUNCTION reject_success_event() RETURNS trigger LANGUAGE plpgsql AS $$ "
                "BEGIN RAISE EXCEPTION 'event insert rejected'; END; $$"
            )
        )
        connection.execute(
            text(
                "CREATE TRIGGER reject_success_event BEFORE INSERT ON processing_events "
                "FOR EACH ROW WHEN (NEW.event = 'job_succeeded') "
                "EXECUTE FUNCTION reject_success_event()"
            )
        )

    before = _state(postgres_connection, job_id, document_id)
    try:
        with pytest.raises(DBAPIError):
            queue.complete(job_id, "worker-a", {"stage": "done"})
    finally:
        with postgres_connection.begin() as connection:
            connection.execute(text("DROP TRIGGER reject_success_event ON processing_events"))
            connection.execute(text("DROP FUNCTION reject_success_event()"))

    assert _state(postgres_connection, job_id, document_id) == before


def test_document_insert_and_enqueue_share_the_callers_transaction(
    queue, postgres_connection
):
    document_id = uuid4()

    with pytest.raises(RuntimeError, match="force transaction rollback"):
        with postgres_connection.begin() as connection:
            connection.execute(
                text(
                    "INSERT INTO documents "
                    "(id, filename, file_type, size_bytes, sha256, storage_path, status) "
                    "VALUES (:id, 'atomic.pdf', 'pdf', 4, :sha256, '/tmp/atomic.pdf', 'queued')"
                ),
                {"id": document_id, "sha256": uuid4().hex + uuid4().hex[:32]},
            )
            queue.enqueue(document_id, connection=connection)
            raise RuntimeError("force transaction rollback")

    with postgres_connection.connect() as connection:
        assert connection.execute(
            text("SELECT count(*) FROM documents WHERE id = :id"), {"id": document_id}
        ).scalar_one() == 0
        assert connection.execute(
            text("SELECT count(*) FROM processing_jobs WHERE document_id = :id"),
            {"id": document_id},
        ).scalar_one() == 0
        assert connection.execute(
            text("SELECT count(*) FROM processing_events WHERE document_id = :id"),
            {"id": document_id},
        ).scalar_one() == 0
