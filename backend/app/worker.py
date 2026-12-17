"""Background worker for PostgreSQL-backed document processing jobs."""

from __future__ import annotations

import logging
import os
import signal
import socket
import threading
import uuid
from typing import Any
from uuid import UUID

from backend.app.config import settings
from backend.app.extraction.gemini_extractor import GeminiExtractor
from backend.app.processors.pdf_processor import PdfProcessor
from backend.app.queue.pg_queue import PostgresJobQueue
from backend.app.services.embeddings import GeminiEmbedder
from backend.app.schemas.contracts import (
    CorruptFileError,
    JobOut,
    JobQueue,
    LeaseLostError,
)
from backend.app.services.pipeline import DocumentPipeline

logger = logging.getLogger(__name__)


def make_worker_id() -> str:
    return f"{socket.gethostname()}-{os.getpid()}-{uuid.uuid4().hex[:8]}"


class DocumentWorker:
    def __init__(
        self,
        queue: JobQueue,
        pipeline: DocumentPipeline,
        worker_id: str | None = None,
        poll_seconds: float = 2.0,
        heartbeat_seconds: float = 60.0,
    ) -> None:
        if poll_seconds <= 0:
            raise ValueError("poll_seconds must be greater than zero")
        if heartbeat_seconds <= 0:
            raise ValueError("heartbeat_seconds must be greater than zero")
        self.queue = queue
        self.pipeline = pipeline
        self.worker_id = worker_id or make_worker_id()
        self.poll_seconds = poll_seconds
        self.heartbeat_seconds = heartbeat_seconds

    def run(self, shutdown_requested: threading.Event | None = None) -> None:
        shutdown_requested = shutdown_requested or threading.Event()
        while not shutdown_requested.is_set():
            try:
                self.queue.reap_expired()
                if shutdown_requested.is_set():
                    break
                job = self.queue.claim(self.worker_id)
            except Exception as exc:
                _log_redacted_exception(
                    "Queue poll failed", job_id=None, worker_id=self.worker_id, error=exc
                )
                shutdown_requested.wait(self.poll_seconds)
                continue

            if job is None:
                shutdown_requested.wait(self.poll_seconds)
                continue

            self.process_claimed_job(job)

    def process_claimed_job(self, job: JobOut) -> None:
        lease_lost = threading.Event()
        heartbeat_stop = threading.Event()
        heartbeat_thread = threading.Thread(
            target=self._heartbeat_loop,
            args=(job.id, lease_lost, heartbeat_stop),
            name=f"heartbeat-{job.id}",
            daemon=True,
        )
        heartbeat_thread.start()

        try:
            try:
                result = self.pipeline.extract_document(job.document_id)
            except CorruptFileError as exc:
                _log_redacted_exception(
                    "Corrupt document file",
                    job_id=job.id,
                    worker_id=self.worker_id,
                    error=exc,
                )
                self._stop_heartbeat(heartbeat_stop, heartbeat_thread)
                if not lease_lost.is_set():
                    self._fail_job(job.id, "corrupt file", retryable=False)
                return
            except Exception as exc:
                _log_redacted_exception(
                    "Document processing failed",
                    job_id=job.id,
                    worker_id=self.worker_id,
                    error=exc,
                )
                self._stop_heartbeat(heartbeat_stop, heartbeat_thread)
                if not lease_lost.is_set():
                    self._fail_job(
                        job.id,
                        f"processing error ({type(exc).__name__})",
                        retryable=True,
                    )
                return

            if lease_lost.is_set():
                logger.warning(
                    "Abandoning job after lease ownership became uncertain job_id=%s worker_id=%s",
                    job.id,
                    self.worker_id,
                )
                return

            try:
                self.queue.heartbeat(job.id, self.worker_id)
            except LeaseLostError:
                lease_lost.set()
                logger.warning(
                    "Lease lost before result persistence job_id=%s worker_id=%s",
                    job.id,
                    self.worker_id,
                )
                return
            except Exception as exc:
                lease_lost.set()
                _log_redacted_exception(
                    "Ownership check failed before result persistence",
                    job_id=job.id,
                    worker_id=self.worker_id,
                    error=exc,
                )
                return

            if lease_lost.is_set():
                return

            # A lease may expire just after this heartbeat; persistence is idempotent,
            # and the persistence transaction fences ownership with a row lock.
            try:
                self.pipeline.persist_result(
                    job.document_id,
                    result,
                    job_id=job.id,
                    worker_id=self.worker_id,
                )
            except LeaseLostError:
                lease_lost.set()
                logger.warning(
                    "Persistence fence found lease lost job_id=%s worker_id=%s",
                    job.id,
                    self.worker_id,
                )
                return
            except Exception as exc:
                _log_redacted_exception(
                    "Result persistence failed",
                    job_id=job.id,
                    worker_id=self.worker_id,
                    error=exc,
                )
                self._stop_heartbeat(heartbeat_stop, heartbeat_thread)
                if not lease_lost.is_set():
                    self._fail_job(
                        job.id,
                        f"persistence error ({type(exc).__name__})",
                        retryable=True,
                    )
                return

            if lease_lost.is_set():
                logger.warning(
                    "Lease lost during result persistence; leaving job for lease recovery "
                    "job_id=%s worker_id=%s",
                    job.id,
                    self.worker_id,
                )
                return

            try:
                self.queue.complete(job.id, self.worker_id)
            except LeaseLostError:
                logger.warning(
                    "Lease lost before job completion job_id=%s worker_id=%s",
                    job.id,
                    self.worker_id,
                )
            except Exception as exc:
                _log_redacted_exception(
                    "Job completion failed; lease recovery will retry",
                    job_id=job.id,
                    worker_id=self.worker_id,
                    error=exc,
                )
        finally:
            self._stop_heartbeat(heartbeat_stop, heartbeat_thread)

    def _heartbeat_loop(
        self,
        job_id: UUID,
        lease_lost: threading.Event,
        heartbeat_stop: threading.Event,
    ) -> None:
        while not heartbeat_stop.wait(self.heartbeat_seconds):
            try:
                self.queue.heartbeat(job_id, self.worker_id)
            except LeaseLostError:
                lease_lost.set()
                logger.warning(
                    "Heartbeat found lease lost job_id=%s worker_id=%s",
                    job_id,
                    self.worker_id,
                )
                return
            except Exception as exc:
                # A failed ownership check is not proof that this worker still owns the job.
                lease_lost.set()
                _log_redacted_exception(
                    "Heartbeat failed; abandoning job without persistence",
                    job_id=job_id,
                    worker_id=self.worker_id,
                    error=exc,
                )
                return

    @staticmethod
    def _stop_heartbeat(stop_event: threading.Event, thread: threading.Thread) -> None:
        stop_event.set()
        if thread is not threading.current_thread():
            thread.join()

    def _fail_job(self, job_id: UUID, error: str, retryable: bool) -> None:
        try:
            self.queue.fail(job_id, self.worker_id, error, retryable=retryable)
        except LeaseLostError:
            logger.warning(
                "Could not fail job because lease was lost job_id=%s worker_id=%s",
                job_id,
                self.worker_id,
            )
        except Exception as exc:
            _log_redacted_exception(
                "Queue failure transition failed",
                job_id=job_id,
                worker_id=self.worker_id,
                error=exc,
            )


def _log_redacted_exception(
    message: str,
    *,
    job_id: UUID | None,
    worker_id: str,
    error: Exception,
) -> None:
    # Keep the traceback while redacting exception messages that could contain document data.
    logger.error(
        "%s job_id=%s worker_id=%s error_type=%s",
        message,
        job_id,
        worker_id,
        type(error).__name__,
        exc_info=(
            RuntimeError,
            RuntimeError(f"{type(error).__name__}; exception details redacted"),
            error.__traceback__,
        ),
    )


def _build_worker() -> DocumentWorker:
    return DocumentWorker(
        queue=PostgresJobQueue(),
        pipeline=DocumentPipeline(
            PdfProcessor(), GeminiExtractor(), embedder=GeminiEmbedder()
        ),
        poll_seconds=settings.worker_poll_seconds,
    )


def main() -> None:
    logging.basicConfig(level=logging.INFO)
    shutdown_requested = threading.Event()

    def request_shutdown(signum: int, _frame: Any) -> None:
        logger.info("Shutdown requested signal=%s", signum)
        shutdown_requested.set()

    signal.signal(signal.SIGTERM, request_shutdown)
    signal.signal(signal.SIGINT, request_shutdown)
    _build_worker().run(shutdown_requested)


if __name__ == "__main__":
    main()
