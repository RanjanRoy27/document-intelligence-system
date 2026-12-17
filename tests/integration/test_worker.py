from __future__ import annotations

from datetime import date
from decimal import Decimal
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import threading
import time
from uuid import uuid4

import pytest
import pymupdf
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from backend.app.schemas.contracts import (
    ExtractionMethod,
    ExtractionResult,
    ExtractedInvoice,
    FieldEvidence,
    LineItem,
    LeaseLostError,
    PageContent,
)
from backend.app.services import persistence, pipeline
from backend.app.services.pipeline import DocumentPipeline, PipelineResult
from backend.app.processors.pdf_processor import PdfProcessor
from backend.app.worker import DocumentWorker


def _create_document(postgres_connection, storage_path: str = "/tmp/invoice.pdf"):
    document_id = uuid4()
    with postgres_connection.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO documents "
                "(id, filename, file_type, size_bytes, sha256, storage_path, status) "
                "VALUES (:id, 'test.pdf', 'pdf', 1, :sha256, :storage_path, 'queued')"
            ),
            {
                "id": document_id,
                "sha256": uuid4().hex + uuid4().hex[:32],
                "storage_path": storage_path,
            },
        )
    return document_id


def _extraction(*, lines: list[LineItem] | None = None) -> ExtractionResult:
    return ExtractionResult(
        prompt_version="test-prompt-v1",
        model="test-model",
        invoices=[
            ExtractedInvoice(
                invoice_number="INV-42",
                invoice_date=date(2026, 12, 1),
                supplier_name="Example Supplier",
                customer_name="Example Customer",
                subtotal=Decimal("10.2500"),
                tax=Decimal("1.2500"),
                total=Decimal("11.5000"),
                currency="USD",
                line_items=lines or [],
                evidence=[
                    FieldEvidence(
                        field="invoice_number",
                        value="INV-42",
                        source_snippet="Invoice INV-42",
                        page=1,
                    ),
                    FieldEvidence(field="invoice_date", value="2026-12-01", source_snippet="Date 2026-12-01", page=1),
                    FieldEvidence(field="supplier_name", value="Example Supplier", source_snippet="Example Supplier", page=1),
                    FieldEvidence(field="subtotal", value="10.2500", source_snippet="Subtotal 10.2500", page=1),
                    FieldEvidence(field="tax", value="1.2500", source_snippet="Tax 1.2500", page=1),
                    FieldEvidence(field="total", value="11.5000", source_snippet="Total 11.5000", page=1),
                    FieldEvidence(field="currency", value="USD", source_snippet="USD", page=1),
                ],
                page_start=1,
                page_end=1,
            )
        ],
    )


class _Processor:
    def __init__(self, pages: list[PageContent]):
        self.pages = pages
        self.path = None

    def process(self, path: Path):
        self.path = path
        return self.pages


class _Extractor:
    def __init__(self, result: ExtractionResult | Exception):
        self.result = result
        self.pages = None

    def extract(self, pages):
        self.pages = pages
        if isinstance(self.result, Exception):
            raise self.result
        return self.result


def _rows(postgres_connection, document_id):
    with postgres_connection.connect() as connection:
        pages = connection.execute(
            text(
                "SELECT page_number, method, sheet_name, row_start, row_end, text, warnings "
                "FROM document_pages WHERE document_id = :document_id ORDER BY page_number"
            ),
            {"document_id": document_id},
        ).mappings().all()
        invoices = connection.execute(
            text(
                "SELECT id, seq, invoice_number, invoice_date, subtotal, tax, total, currency, "
                "evidence, uncertain_fields, page_start, page_end, status, needs_review, "
                "prompt_version, model, search_text, embedding "
                "FROM invoices WHERE document_id = :document_id ORDER BY seq"
            ),
            {"document_id": document_id},
        ).mappings().all()
        line_items = connection.execute(
            text(
                "SELECT li.line_no, li.description, li.quantity, li.unit_price, li.amount "
                "FROM invoice_line_items li JOIN invoices i ON i.id = li.invoice_id "
                "WHERE i.document_id = :document_id ORDER BY i.seq, li.line_no"
            ),
            {"document_id": document_id},
        ).mappings().all()
    return pages, invoices, line_items


def _queue_state(postgres_connection, job_id, document_id):
    with postgres_connection.connect() as connection:
        job = connection.execute(
            text("SELECT * FROM processing_jobs WHERE id = :job_id"),
            {"job_id": job_id},
        ).mappings().one()
        document = connection.execute(
            text("SELECT status FROM documents WHERE id = :document_id"),
            {"document_id": document_id},
        ).scalar_one()
        events = connection.execute(
            text(
                "SELECT event FROM processing_events WHERE job_id = :job_id ORDER BY id"
            ),
            {"job_id": job_id},
        ).scalars().all()
    return job, document, events


def _two_page_pdf(path: Path) -> Path:
    document = pymupdf.open()
    first = document.new_page()
    first.insert_text((72, 72), "Synthetic invoice page one")
    second = document.new_page()
    second.insert_text((72, 72), "Synthetic invoice page two")
    document.save(path)
    document.close()
    return path


def _worker(queue, extractor, worker_id: str, heartbeat_seconds: float = 60.0):
    return DocumentWorker(
        queue=queue,
        pipeline=DocumentPipeline(PdfProcessor(), extractor),
        worker_id=worker_id,
        heartbeat_seconds=heartbeat_seconds,
    )


def _claim_document(
    queue, postgres_connection, document_id, worker_id: str, *, max_attempts: int = 3
):
    job_id = queue.enqueue(document_id)
    with postgres_connection.begin() as connection:
        connection.execute(
            text("UPDATE processing_jobs SET max_attempts = :maximum WHERE id = :job_id"),
            {"maximum": max_attempts, "job_id": job_id},
        )
    job = queue.claim(worker_id)
    assert job is not None and job.id == job_id
    return job


def _result_counts(postgres_connection, document_id):
    with postgres_connection.connect() as connection:
        return tuple(
            connection.execute(
                text(f"SELECT COUNT(*) FROM {table} WHERE document_id = :document_id")
                if table != "invoice_line_items"
                else text(
                    "SELECT COUNT(*) FROM invoice_line_items li "
                    "JOIN invoices i ON i.id = li.invoice_id "
                    "WHERE i.document_id = :document_id"
                ),
                {"document_id": document_id},
            ).scalar_one()
            for table in ("document_pages", "invoices", "invoice_line_items")
        )


class _BlockingExtractor:
    def __init__(self, result: ExtractionResult):
        self.result = result
        self.started = threading.Event()
        self.release = threading.Event()

    def extract(self, pages):
        self.started.set()
        if not self.release.wait(timeout=5):
            raise TimeoutError("test extractor was not released")
        return self.result


def _worker_doc(postgres_connection, monkeypatch, storage_path: str):
    monkeypatch.setattr(pipeline, "engine", postgres_connection)
    monkeypatch.setattr(persistence, "engine", postgres_connection)
    return _create_document(postgres_connection, storage_path)


def _wait_for_advisory_waiter(
    postgres_connection, lock_class: int, lock_object: int, timeout_seconds: float = 5
) -> bool:
    deadline = time.monotonic() + timeout_seconds
    while time.monotonic() < deadline:
        with postgres_connection.connect() as connection:
            waiting = connection.execute(
                text(
                    "SELECT EXISTS (SELECT 1 FROM pg_locks "
                    "WHERE locktype = 'advisory' AND NOT granted AND objsubid = 2 "
                    "AND classid = CAST(:lock_class AS oid) "
                    "AND objid = CAST(:lock_object AS oid))"
                ),
                {"lock_class": lock_class, "lock_object": lock_object},
            ).scalar_one()
        if waiting:
            return True
        threading.Event().wait(0.01)
    return False


def test_pipeline_processes_document_uuid_and_replaces_persisted_results(
    queue, postgres_connection, monkeypatch
):
    monkeypatch.setattr(pipeline, "engine", postgres_connection)
    monkeypatch.setattr(persistence, "engine", postgres_connection)
    document_id = _create_document(postgres_connection, "/tmp/persisted.pdf")
    initial_pages = [
        PageContent(
            page_number=1,
            text="old text",
            method=ExtractionMethod.DIGITAL,
            warnings=["old warning"],
        ),
        PageContent(
            page_number=2,
            text="second page",
            method=ExtractionMethod.SPREADSHEET,
            sheet_name="Sheet A",
            row_start=2,
            row_end=5,
        ),
    ]
    initial_lines = [
        LineItem(line_no=1, description="Widget", quantity=Decimal("2"), amount=Decimal("10.25")),
        LineItem(line_no=2, description="Shipping", amount=Decimal("0.00")),
    ]
    processor = _Processor(initial_pages)
    extractor = _Extractor(_extraction(lines=initial_lines))

    result = DocumentPipeline(processor, extractor).run(document_id)

    assert processor.path == Path("/tmp/persisted.pdf")
    assert extractor.pages == initial_pages
    assert result.pages == initial_pages
    assert result.extraction == extractor.result
    pages, invoices, line_items = _rows(postgres_connection, document_id)
    assert len(pages) == 2
    assert pages[0]["text"] == "old text"
    assert pages[0]["warnings"] == ["old warning"]
    assert (pages[1]["sheet_name"], pages[1]["row_start"], pages[1]["row_end"]) == (
        "Sheet A",
        2,
        5,
    )
    assert len(invoices) == 1
    assert invoices[0]["seq"] == 1
    assert invoices[0]["subtotal"] == Decimal("10.2500")
    assert invoices[0]["invoice_date"] == date(2026, 12, 1)
    assert invoices[0]["evidence"][0]["source_snippet"] == "Invoice INV-42"
    assert invoices[0]["status"] == "extracted"
    assert invoices[0]["needs_review"] is False
    assert invoices[0]["prompt_version"] == "test-prompt-v1"
    assert invoices[0]["model"] == "test-model"
    assert invoices[0]["embedding"] is None
    assert invoices[0]["search_text"] == (
        "INV-42 Example Supplier Example Customer USD 10.2500 1.2500 11.5000 Widget Shipping"
    )
    assert len(line_items) == 2
    assert line_items[0]["amount"] == Decimal("10.2500")

    replacement_pages = [
        PageContent(
            page_number=1,
            text="replacement text",
            method=ExtractionMethod.OCR,
            warnings=["updated warning"],
        )
    ]
    replacement_extraction = _extraction(
        lines=[LineItem(line_no=2, description="Updated shipping", amount=Decimal("0.50"))]
    )
    replacement_processor = _Processor(replacement_pages)
    replacement_extractor = _Extractor(replacement_extraction)
    DocumentPipeline(replacement_processor, replacement_extractor).run(document_id)

    pages, invoices, line_items = _rows(postgres_connection, document_id)
    assert len(pages) == 1
    assert pages[0]["text"] == "replacement text"
    assert pages[0]["method"] == "ocr"
    assert pages[0]["warnings"] == ["updated warning"]
    assert len(invoices) == 1
    assert invoices[0]["seq"] == 1
    assert len(line_items) == 1
    assert line_items[0]["line_no"] == 2
    assert line_items[0]["amount"] == Decimal("0.5000")


def test_pipeline_persists_validation_issues_and_recomputes_review_status(
    queue, postgres_connection, monkeypatch
):
    monkeypatch.setattr(pipeline, "engine", postgres_connection)
    monkeypatch.setattr(persistence, "engine", postgres_connection)
    document_id = _create_document(postgres_connection, "/tmp/reviewed.pdf")
    extracted = _extraction()
    extracted.invoices[0].uncertain_fields = ["tax"]
    extracted.invoices[0].evidence = []
    processor = _Processor(
        [PageContent(page_number=1, text="source", method=ExtractionMethod.DIGITAL)]
    )

    DocumentPipeline(processor, _Extractor(extracted)).run(document_id)

    with postgres_connection.connect() as connection:
        reviewed = connection.execute(
            text("SELECT status, needs_review FROM invoices WHERE document_id = :document_id"),
            {"document_id": document_id},
        ).mappings().one()
        issue_ids = set(
            connection.execute(
                text(
                    "SELECT rule_id FROM validation_issues vi JOIN invoices i ON i.id = vi.invoice_id "
                    "WHERE i.document_id = :document_id"
                ),
                {"document_id": document_id},
            ).scalars()
        )
    assert reviewed == {"status": "needs_review", "needs_review": True}
    assert "V017" in issue_ids
    assert "V018" in issue_ids

    clean_extraction = _extraction()
    DocumentPipeline(processor, _Extractor(clean_extraction)).run(document_id)
    with postgres_connection.connect() as connection:
        clean = connection.execute(
            text("SELECT status, needs_review FROM invoices WHERE document_id = :document_id"),
            {"document_id": document_id},
        ).mappings().one()
        remaining_issue_ids = set(connection.execute(
            text(
                "SELECT rule_id FROM validation_issues vi JOIN invoices i ON i.id = vi.invoice_id "
                "WHERE i.document_id = :document_id"
            ),
            {"document_id": document_id},
        ).scalars())
    assert clean == {"status": "extracted", "needs_review": False}
    assert remaining_issue_ids == {"V009"}


def test_low_quality_ocr_warning_marks_only_supported_fields_and_persists(
    queue, postgres_connection, monkeypatch
):
    monkeypatch.setattr(pipeline, "engine", postgres_connection)
    monkeypatch.setattr(persistence, "engine", postgres_connection)
    document_id = _create_document(postgres_connection, "/tmp/low-quality.pdf")
    pages = [
        PageContent(
            page_number=1,
            text="unclear scan",
            method=ExtractionMethod.OCR,
            warnings=["low_ocr_quality"],
        ),
        PageContent(
            page_number=2,
            text="clear text",
            method=ExtractionMethod.DIGITAL,
        ),
    ]
    extracted = _extraction(
        lines=[LineItem(line_no=1, description="Widget", amount=Decimal("10.2500"))]
    )
    invoice = extracted.invoices[0]
    invoice.uncertain_fields = ["tax"]
    invoice.evidence = [
        evidence.model_copy(
            update={
                "page": (
                    1
                    if evidence.field
                    in {
                        "supplier_name",
                        "invoice_number",
                        "invoice_date",
                    }
                    else 2
                    if evidence.field == "total"
                    else None
                ),
                "superseded": evidence.field == "invoice_number",
                "source_snippet": (
                    ""
                    if evidence.field == "invoice_date"
                    else evidence.source_snippet
                ),
            }
        )
        for evidence in invoice.evidence
    ]
    invoice.evidence.extend(
        [
            FieldEvidence(
                field="line_items[0].amount",
                value="10.2500",
                source_snippet="Amount 10.2500",
                page=1,
            ),
            FieldEvidence(
                field="line_items[1].amount",
                value="99.0000",
                source_snippet="Amount 99.0000",
                page=1,
            ),
        ]
    )

    result = DocumentPipeline(_Processor(pages), _Extractor(extracted)).run(document_id)

    expected_uncertain_fields = ["tax", "supplier_name", "line_items[0].amount"]
    assert result.extraction.invoices[0].uncertain_fields == expected_uncertain_fields
    stored_pages, stored_invoices, _ = _rows(postgres_connection, document_id)
    assert stored_pages[0]["warnings"] == ["low_ocr_quality"]
    assert stored_invoices[0]["uncertain_fields"] == expected_uncertain_fields
    assert stored_invoices[0]["status"] == "needs_review"
    assert stored_invoices[0]["needs_review"] is True
    with postgres_connection.connect() as connection:
        v017_fields = set(
            connection.execute(
                text(
                    "SELECT field FROM validation_issues vi "
                    "JOIN invoices i ON i.id = vi.invoice_id "
                    "WHERE i.document_id = :document_id AND vi.rule_id = 'V017'"
                ),
                {"document_id": document_id},
            ).scalars()
        )
    assert v017_fields == {"tax", "supplier_name", "line_items[0].amount"}


def test_unavailable_ocr_quality_warning_persists_without_field_uncertainty(
    queue, postgres_connection, monkeypatch
):
    monkeypatch.setattr(pipeline, "engine", postgres_connection)
    monkeypatch.setattr(persistence, "engine", postgres_connection)
    document_id = _create_document(postgres_connection, "/tmp/unavailable-quality.pdf")
    pages = [
        PageContent(
            page_number=1,
            text="OCR text",
            method=ExtractionMethod.OCR,
            warnings=["ocr_confidence_unavailable"],
        )
    ]

    DocumentPipeline(_Processor(pages), _Extractor(_extraction())).run(document_id)

    stored_pages, stored_invoices, _ = _rows(postgres_connection, document_id)
    assert stored_pages[0]["warnings"] == ["ocr_confidence_unavailable"]
    assert stored_invoices[0]["uncertain_fields"] == []
    assert stored_invoices[0]["status"] == "extracted"
    assert stored_invoices[0]["needs_review"] is False
    with postgres_connection.connect() as connection:
        v017_count = connection.execute(
            text(
                "SELECT count(*) FROM validation_issues vi "
                "JOIN invoices i ON i.id = vi.invoice_id "
                "WHERE i.document_id = :document_id AND vi.rule_id = 'V017'"
            ),
            {"document_id": document_id},
        ).scalar_one()
    assert v017_count == 0


def test_extraction_failure_persists_no_results(queue, postgres_connection, monkeypatch):
    monkeypatch.setattr(pipeline, "engine", postgres_connection)
    monkeypatch.setattr(persistence, "engine", postgres_connection)
    document_id = _create_document(postgres_connection)
    processor = _Processor(
        [PageContent(page_number=1, text="invoice", method=ExtractionMethod.DIGITAL)]
    )
    extractor = _Extractor(RuntimeError("extractor failed"))

    with pytest.raises(RuntimeError, match="extractor failed"):
        DocumentPipeline(processor, extractor).run(document_id)

    assert _rows(postgres_connection, document_id) == ([], [], [])


def test_result_persistence_rolls_back_pages_when_invoice_write_fails(
    queue, postgres_connection, monkeypatch
):
    monkeypatch.setattr(persistence, "engine", postgres_connection)
    document_id = _create_document(postgres_connection)
    with postgres_connection.begin() as connection:
        connection.execute(
            text(
                "CREATE FUNCTION reject_invoice_insert() RETURNS trigger LANGUAGE plpgsql AS $$ "
                "BEGIN RAISE EXCEPTION 'invoice insert rejected'; END; $$"
            )
        )
        connection.execute(
            text(
                "CREATE TRIGGER reject_invoice_insert BEFORE INSERT ON invoices "
                "FOR EACH ROW EXECUTE FUNCTION reject_invoice_insert()"
            )
        )

    try:
        with pytest.raises(DBAPIError):
            persistence.persist_results(
                document_id,
                [PageContent(page_number=1, text="persist me", method=ExtractionMethod.DIGITAL)],
                _extraction(),
            )
    finally:
        with postgres_connection.begin() as connection:
            connection.execute(text("DROP TRIGGER reject_invoice_insert ON invoices"))
            connection.execute(text("DROP FUNCTION reject_invoice_insert()"))

    assert _rows(postgres_connection, document_id) == ([], [], [])


def test_invoice_persistence_removes_sequences_missing_from_rerun(
    queue, postgres_connection, monkeypatch
):
    monkeypatch.setattr(persistence, "engine", postgres_connection)
    document_id = _create_document(postgres_connection)
    base_invoice = _extraction().invoices[0]

    def result_with_invoice_count(count: int) -> ExtractionResult:
        invoices = [
            base_invoice.model_copy(update={"invoice_number": f"INV-{sequence}"})
            for sequence in range(1, count + 1)
        ]
        return ExtractionResult(
            invoices=invoices,
            prompt_version="test-prompt-v1",
            model="test-model",
        )

    persistence.persist_results(document_id, [], result_with_invoice_count(3))
    _, invoices, _ = _rows(postgres_connection, document_id)
    assert [invoice["seq"] for invoice in invoices] == [1, 2, 3]

    persistence.persist_results(document_id, [], result_with_invoice_count(2))
    _, invoices, _ = _rows(postgres_connection, document_id)
    assert [invoice["seq"] for invoice in invoices] == [1, 2]

    persistence.persist_results(document_id, [], result_with_invoice_count(0))
    _, invoices, _ = _rows(postgres_connection, document_id)
    assert invoices == []


def test_worker_processes_two_page_pdf_to_success(queue, postgres_connection, monkeypatch, tmp_path):
    pdf_path = _two_page_pdf(tmp_path / "synthetic-two-page.pdf")
    document_id = _worker_doc(postgres_connection, monkeypatch, str(pdf_path))
    extractor = _Extractor(
        _extraction(lines=[LineItem(line_no=1, description="Synthetic item", amount=Decimal("11.50"))])
    )
    job = _claim_document(queue, postgres_connection, document_id, "worker-success")

    _worker(queue, extractor, "worker-success").process_claimed_job(job)

    state, document, events = _queue_state(postgres_connection, job.id, document_id)
    assert state["status"] == "succeeded"
    assert document == "processed"
    assert events == ["job_queued", "job_started", "job_succeeded"]
    assert _result_counts(postgres_connection, document_id) == (2, 1, 1)


def test_worker_reprocessing_same_document_does_not_duplicate_invoices_or_lines(
    queue, postgres_connection, monkeypatch, tmp_path
):
    pdf_path = _two_page_pdf(tmp_path / "rerun-two-page.pdf")
    document_id = _worker_doc(postgres_connection, monkeypatch, str(pdf_path))
    extractor = _Extractor(
        _extraction(lines=[LineItem(line_no=1, description="Synthetic item", amount=Decimal("11.50"))])
    )
    worker = _worker(queue, extractor, "worker-rerun")

    first_job = _claim_document(queue, postgres_connection, document_id, "worker-rerun")
    worker.process_claimed_job(first_job)
    assert _result_counts(postgres_connection, document_id) == (2, 1, 1)

    second_job = _claim_document(queue, postgres_connection, document_id, "worker-rerun")
    worker.process_claimed_job(second_job)

    assert _result_counts(postgres_connection, document_id) == (2, 1, 1)
    _, invoices, line_items = _rows(postgres_connection, document_id)
    assert [invoice["seq"] for invoice in invoices] == [1]
    assert [item["line_no"] for item in line_items] == [1]


def test_corrupt_file_fails_non_retryably_and_appends_event(
    queue, postgres_connection, monkeypatch, tmp_path
):
    corrupt_path = tmp_path / "corrupt.pdf"
    corrupt_path.write_bytes(b"not a pdf")
    document_id = _worker_doc(postgres_connection, monkeypatch, str(corrupt_path))
    job = _claim_document(queue, postgres_connection, document_id, "worker-corrupt")

    _worker(queue, _Extractor(_extraction()), "worker-corrupt").process_claimed_job(job)

    state, document, events = _queue_state(postgres_connection, job.id, document_id)
    assert state["status"] == "failed"
    assert state["error"] == "corrupt file"
    assert state["attempts"] == 1
    assert document == "failed"
    assert events == ["job_queued", "job_started", "job_failed"]
    assert _result_counts(postgres_connection, document_id) == (0, 0, 0)


def test_extractor_failure_retries_until_max_attempts_then_fails(
    queue, postgres_connection, monkeypatch, tmp_path
):
    pdf_path = _two_page_pdf(tmp_path / "retry-two-page.pdf")
    document_id = _worker_doc(postgres_connection, monkeypatch, str(pdf_path))
    worker = _worker(queue, _Extractor(RuntimeError("extractor unavailable")), "worker-retry")

    first_job = _claim_document(
        queue, postgres_connection, document_id, "worker-retry", max_attempts=2
    )
    worker.process_claimed_job(first_job)
    state, document, events = _queue_state(postgres_connection, first_job.id, document_id)
    assert state["status"] == "queued"
    assert state["attempts"] == 1
    assert document == "queued"
    assert events[-1] == "job_retry_scheduled"
    with postgres_connection.begin() as connection:
        connection.execute(
            text("UPDATE processing_jobs SET available_at = now() WHERE id = :job_id"),
            {"job_id": first_job.id},
        )

    second_job = queue.claim("worker-retry")
    assert second_job is not None and second_job.id == first_job.id
    worker.process_claimed_job(second_job)

    state, document, events = _queue_state(postgres_connection, first_job.id, document_id)
    assert state["status"] == "failed"
    assert state["attempts"] == 2
    assert document == "failed"
    assert events[-1] == "job_failed"
    assert _result_counts(postgres_connection, document_id) == (0, 0, 0)


def test_lease_lost_during_extraction_prevents_persistence(
    queue, postgres_connection, monkeypatch, tmp_path
):
    pdf_path = _two_page_pdf(tmp_path / "lease-lost-two-page.pdf")
    document_id = _worker_doc(postgres_connection, monkeypatch, str(pdf_path))
    extractor = _BlockingExtractor(_extraction())
    worker = _worker(queue, extractor, "worker-old", heartbeat_seconds=5)
    job = _claim_document(queue, postgres_connection, document_id, "worker-old")
    finished = threading.Event()

    def run_job():
        try:
            worker.process_claimed_job(job)
        finally:
            finished.set()

    thread = threading.Thread(target=run_job)
    thread.start()
    try:
        assert extractor.started.wait(timeout=3)
        before_counts = _result_counts(postgres_connection, document_id)
        with postgres_connection.begin() as connection:
            connection.execute(
                text(
                    "UPDATE processing_jobs SET locked_at = now() - interval '10 minutes' "
                    "WHERE id = :job_id"
                ),
                {"job_id": job.id},
            )
        assert queue.reap_expired() == 1
        new_owner = queue.claim("worker-new")
        assert new_owner is not None and new_owner.id == job.id
        extractor.release.set()
        assert finished.wait(timeout=5)
    finally:
        extractor.release.set()
        thread.join(timeout=5)

    assert not thread.is_alive()
    assert _result_counts(postgres_connection, document_id) == before_counts == (0, 0, 0)
    state, document, _ = _queue_state(postgres_connection, job.id, document_id)
    assert state["status"] == "running"
    assert state["locked_by"] == "worker-new"
    assert document == "processing"


def test_stale_persistence_racing_new_claim_is_fenced_by_postgres(
    queue, postgres_connection, monkeypatch
):
    document_id = _worker_doc(postgres_connection, monkeypatch, "/tmp/stale-race.pdf")
    old_job = _claim_document(queue, postgres_connection, document_id, "worker-old")
    with postgres_connection.begin() as connection:
        connection.execute(
            text(
                "UPDATE processing_jobs SET locked_at = now() - interval '10 minutes' "
                "WHERE id = :job_id"
            ),
            {"job_id": old_job.id},
        )
    assert queue.reap_expired() == 1

    result = PipelineResult(
        pages=[PageContent(page_number=1, text="stale page", method=ExtractionMethod.DIGITAL)],
        extraction=_extraction(
            lines=[LineItem(line_no=1, description="stale item", amount=Decimal("11.50"))]
        ),
    )
    worker = _worker(queue, _Extractor(result.extraction), "worker-old")
    barrier = threading.Barrier(3)

    def claim_with_new_owner():
        barrier.wait(timeout=3)
        return queue.claim("worker-new")

    def stale_persist():
        barrier.wait(timeout=3)
        try:
            worker.pipeline.persist_result(
                document_id,
                result,
                job_id=old_job.id,
                worker_id="worker-old",
            )
        except LeaseLostError as exc:
            return exc
        return None

    with ThreadPoolExecutor(max_workers=2) as executor:
        claim_future = executor.submit(claim_with_new_owner)
        persist_future = executor.submit(stale_persist)
        barrier.wait(timeout=3)
        new_job = claim_future.result(timeout=5)
        persist_error = persist_future.result(timeout=5)

    assert new_job is not None and new_job.id == old_job.id
    assert isinstance(persist_error, LeaseLostError)
    assert _result_counts(postgres_connection, document_id) == (0, 0, 0)
    state, document, _ = _queue_state(postgres_connection, old_job.id, document_id)
    assert state["status"] == "running"
    assert state["locked_by"] == "worker-new"
    assert document == "processing"


def test_reaper_cannot_overtake_locked_result_persistence(
    queue, postgres_connection, monkeypatch
):
    document_id = _worker_doc(postgres_connection, monkeypatch, "/tmp/locked-persist.pdf")
    job = _claim_document(queue, postgres_connection, document_id, "worker-lock-holder")
    with postgres_connection.begin() as connection:
        connection.execute(
            text(
                "UPDATE processing_jobs SET locked_at = now() - interval '10 minutes' "
                "WHERE id = :job_id"
            ),
            {"job_id": job.id},
        )

    lock_class = 921337
    lock_object = 1111337
    lock_holder = postgres_connection.connect()
    lock_holder.execute(
        text("SELECT pg_advisory_lock(:lock_class, :lock_object)"),
        {"lock_class": lock_class, "lock_object": lock_object},
    )
    lock_holder.commit()

    with postgres_connection.begin() as connection:
        connection.execute(
            text(
                "CREATE FUNCTION pause_result_page_insert() RETURNS trigger LANGUAGE plpgsql AS $$ "
                "BEGIN "
                "PERFORM pg_advisory_lock(921337, 1111337); "
                "PERFORM pg_advisory_unlock(921337, 1111337); "
                "RETURN NEW; "
                "END; $$"
            )
        )
        connection.execute(
            text(
                "CREATE TRIGGER pause_result_page_insert BEFORE INSERT ON document_pages "
                "FOR EACH ROW EXECUTE FUNCTION pause_result_page_insert()"
            )
        )

    result = PipelineResult(
        pages=[
            PageContent(page_number=1, text="persisted page", method=ExtractionMethod.DIGITAL)
        ],
        extraction=_extraction(
            lines=[LineItem(line_no=1, description="Persisted item", amount=Decimal("11.50"))]
        ),
    )
    worker = _worker(queue, _Extractor(result.extraction), "worker-lock-holder")
    persistence_started = threading.Event()
    persistence_finished = threading.Event()
    persistence_error = []

    def persist_while_paused():
        persistence_started.set()
        try:
            worker.pipeline.persist_result(
                document_id,
                result,
                job_id=job.id,
                worker_id="worker-lock-holder",
            )
        except Exception as exc:
            persistence_error.append(exc)
        finally:
            persistence_finished.set()

    persistence_thread = threading.Thread(target=persist_while_paused)
    persistence_thread.start()
    try:
        assert persistence_started.wait(timeout=3)
        assert _wait_for_advisory_waiter(postgres_connection, lock_class, lock_object)

        # The persistence statement is paused in its trigger after taking the job-row lock.
        assert queue.reap_expired() == 0
        held_state, held_document, held_events = _queue_state(
            postgres_connection, job.id, document_id
        )
        assert held_state["status"] == "running"
        assert held_state["locked_by"] == "worker-lock-holder"
        assert held_document == "processing"
        assert held_events == ["job_queued", "job_started"]
        assert _result_counts(postgres_connection, document_id) == (0, 0, 0)

        lock_holder.execute(
            text("SELECT pg_advisory_unlock(:lock_class, :lock_object)"),
            {"lock_class": lock_class, "lock_object": lock_object},
        )
        lock_holder.commit()
        assert persistence_finished.wait(timeout=5)
        persistence_thread.join(timeout=5)
        assert not persistence_thread.is_alive()
        assert persistence_error == []

        assert _result_counts(postgres_connection, document_id) == (1, 1, 1)
        assert queue.reap_expired() == 1
    finally:
        if not lock_holder.closed:
            try:
                lock_holder.execute(
                    text("SELECT pg_advisory_unlock(:lock_class, :lock_object)"),
                    {"lock_class": lock_class, "lock_object": lock_object},
                )
                lock_holder.commit()
            finally:
                lock_holder.close()
        if persistence_thread.is_alive():
            persistence_thread.join(timeout=5)
        with postgres_connection.begin() as connection:
            connection.execute(
                text("DROP TRIGGER IF EXISTS pause_result_page_insert ON document_pages")
            )
            connection.execute(text("DROP FUNCTION IF EXISTS pause_result_page_insert()"))

    final_job, final_document, events = _queue_state(postgres_connection, job.id, document_id)
    assert final_job["status"] == "queued"
    assert final_job["attempts"] == 1
    assert final_job["locked_by"] is None
    assert final_job["locked_at"] is None
    assert final_document == "queued"
    assert events[-1] == "job_lease_expired"
    assert _result_counts(postgres_connection, document_id) == (1, 1, 1)


def test_heartbeat_thread_refreshes_lease_during_slow_extraction(
    queue, postgres_connection, monkeypatch, tmp_path
):
    pdf_path = _two_page_pdf(tmp_path / "heartbeat-two-page.pdf")
    document_id = _worker_doc(postgres_connection, monkeypatch, str(pdf_path))
    extractor = _BlockingExtractor(_extraction())
    worker = _worker(queue, extractor, "worker-heartbeat", heartbeat_seconds=0.05)
    job = _claim_document(queue, postgres_connection, document_id, "worker-heartbeat")
    with postgres_connection.connect() as connection:
        initial_locked_at = connection.execute(
            text("SELECT locked_at FROM processing_jobs WHERE id = :job_id"),
            {"job_id": job.id},
        ).scalar_one()
    finished = threading.Event()

    def run_job():
        try:
            worker.process_claimed_job(job)
        finally:
            finished.set()

    thread = threading.Thread(target=run_job)
    thread.start()
    try:
        assert extractor.started.wait(timeout=3)
        deadline = time.monotonic() + 2
        refreshed_locked_at = initial_locked_at
        while time.monotonic() < deadline and refreshed_locked_at <= initial_locked_at:
            time.sleep(0.02)
            with postgres_connection.connect() as connection:
                refreshed_locked_at = connection.execute(
                    text("SELECT locked_at FROM processing_jobs WHERE id = :job_id"),
                    {"job_id": job.id},
                ).scalar_one()
        assert refreshed_locked_at > initial_locked_at
        extractor.release.set()
        assert finished.wait(timeout=5)
    finally:
        extractor.release.set()
        thread.join(timeout=5)

    assert not thread.is_alive()
    state, document, _ = _queue_state(postgres_connection, job.id, document_id)
    assert state["status"] == "succeeded"
    assert document == "processed"
