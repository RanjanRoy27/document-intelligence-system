from __future__ import annotations

from datetime import date
from decimal import Decimal
from pathlib import Path
from uuid import uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from backend.app.schemas.contracts import (
    ExtractionMethod,
    ExtractionResult,
    ExtractedInvoice,
    FieldEvidence,
    LineItem,
    PageContent,
)
from backend.app.services import persistence, pipeline
from backend.app.services.pipeline import DocumentPipeline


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
                    )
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
