from __future__ import annotations

import asyncio
from dataclasses import replace
from decimal import Decimal
import hashlib
import json
from pathlib import Path
import struct
from typing import Any
from urllib.parse import urlsplit
from uuid import UUID, uuid4

import pymupdf
import pytest
import xlwt
from openpyxl import Workbook
from sqlalchemy import text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import sessionmaker

from backend.app import main
from backend.app.db import get_db
from backend.app.queue.pg_queue import PostgresJobQueue
from backend.app.schemas.contracts import (
    DocumentOut,
    HealthOut,
    InvoiceOut,
    JobOut,
    SearchResponse,
    UploadResponse,
)
from backend.app.services import corrections as corrections_service
from backend.app.services import ingest as ingest_service
from backend.app.services import results as results_service
from backend.app.services import search as search_service


class _ASGIClient:
    """Small standard-library ASGI client so API tests need no HTTP client dependency."""

    def __init__(self, app) -> None:
        self.app = app

    def request(
        self,
        method: str,
        path: str,
        *,
        body: bytes = b"",
        content_type: str | None = None,
    ) -> tuple[int, Any]:
        parsed_path = urlsplit(path)
        headers = [(b"host", b"testserver"), (b"content-length", str(len(body)).encode())]
        if content_type is not None:
            headers.append((b"content-type", content_type.encode()))

        scope = {
            "type": "http",
            "asgi": {"version": "3.0"},
            "http_version": "1.1",
            "method": method,
            "scheme": "http",
            "path": parsed_path.path,
            "raw_path": parsed_path.path.encode(),
            "query_string": parsed_path.query.encode(),
            "root_path": "",
            "headers": headers,
            "client": ("127.0.0.1", 12345),
            "server": ("testserver", 80),
            "state": {},
            "app": self.app,
        }
        messages: list[dict[str, Any]] = []
        body_sent = False
        response_complete = asyncio.Event()

        async def receive() -> dict[str, Any]:
            nonlocal body_sent
            if not body_sent:
                body_sent = True
                return {"type": "http.request", "body": body, "more_body": False}
            await response_complete.wait()
            return {"type": "http.disconnect"}

        async def send(message: dict[str, Any]) -> None:
            messages.append(message)
            if (
                message["type"] == "http.response.body"
                and not message.get("more_body", False)
            ):
                response_complete.set()

        asyncio.run(self.app(scope, receive, send))
        response_start = next(message for message in messages if message["type"] == "http.response.start")
        response_body = b"".join(
            message.get("body", b"")
            for message in messages
            if message["type"] == "http.response.body"
        )
        content_type = next(
            (
                value.decode()
                for key, value in response_start["headers"]
                if key.lower() == b"content-type"
            ),
            "",
        )
        response_data = (
            json.loads(response_body)
            if content_type.startswith("application/json")
            else response_body
        )
        return response_start["status"], response_data

    def upload(self, files: list[tuple[str, bytes, str]]) -> tuple[int, dict[str, Any]]:
        boundary = "s0-api-test-boundary"
        chunks = []
        for filename, contents, media_type in files:
            chunks.extend(
                [
                    f"--{boundary}\r\n".encode(),
                    (
                        f'Content-Disposition: form-data; name="files[]"; filename="{filename}"\r\n'
                        f"Content-Type: {media_type}\r\n\r\n"
                    ).encode(),
                    contents,
                    b"\r\n",
                ]
            )
        chunks.append(f"--{boundary}--\r\n".encode())
        return self.request(
            "POST",
            "/api/v1/documents",
            body=b"".join(chunks),
            content_type=f"multipart/form-data; boundary={boundary}",
        )


@pytest.fixture
def api_context(postgres_engine: Engine, monkeypatch, tmp_path: Path):
    with postgres_engine.begin() as connection:
        connection.execute(text("TRUNCATE documents RESTART IDENTITY CASCADE"))

    session_factory = sessionmaker(bind=postgres_engine, autoflush=False, expire_on_commit=False)

    def override_get_db():
        with session_factory() as session:
            yield session

    prior_overrides = main.app.dependency_overrides.copy()
    main.app.dependency_overrides[get_db] = override_get_db
    monkeypatch.setattr(
        ingest_service,
        "settings",
        replace(ingest_service.settings, upload_dir=str(tmp_path)),
    )
    monkeypatch.setattr(
        results_service,
        "settings",
        replace(results_service.settings, upload_dir=str(tmp_path)),
    )
    try:
        yield _ApiContext(_ASGIClient(main.app), postgres_engine, tmp_path)
    finally:
        main.app.dependency_overrides.clear()
        main.app.dependency_overrides.update(prior_overrides)


class _ApiContext:
    def __init__(self, client: _ASGIClient, engine: Engine, upload_dir: Path) -> None:
        self.client = client
        self.engine = engine
        self.upload_dir = upload_dir


def _pdf_bytes(*page_texts: str) -> bytes:
    document = pymupdf.open()
    for page_text in page_texts:
        page = document.new_page()
        if page_text:
            page.insert_text((72, 72), page_text)
    contents = document.tobytes()
    document.close()
    return contents


def _tiff_bytes(pixmap: pymupdf.Pixmap) -> bytes:
    width, height = pixmap.width, pixmap.height
    pixels = pixmap.samples
    tags = [
        (256, 4, 1, width), (257, 4, 1, height), (258, 3, 1, 8),
        (259, 3, 1, 1), (262, 3, 1, 1), (273, 4, 1, 0),
        (274, 3, 1, 1), (277, 3, 1, 1), (278, 4, 1, height),
        (279, 4, 1, len(pixels)), (284, 3, 1, 1),
    ]
    pixel_offset = 8 + 2 + len(tags) * 12 + 4
    ifd = bytearray(struct.pack("<H", len(tags)))
    for tag, field_type, count, value in tags:
        packed_value = pixel_offset if tag == 273 else value
        inline = struct.pack("<H", packed_value) + b"\0\0" if field_type == 3 else struct.pack("<I", packed_value)
        ifd.extend(struct.pack("<HHI", tag, field_type, count))
        ifd.extend(inline)
    ifd.extend(struct.pack("<I", 0))
    return b"II*\0\x08\0\0\0" + ifd + pixels


def _upload_one(client: _ASGIClient, filename: str, contents: bytes, media_type="application/pdf"):
    return client.upload([(filename, contents, media_type)])


def _insert_document(engine: Engine, filename: str = "seed.pdf") -> UUID:
    document_id = uuid4()
    with engine.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO documents "
                "(id, filename, file_type, size_bytes, sha256, storage_path, status) "
                "VALUES (:id, :filename, 'pdf', 10, :sha256, '/tmp/seed.pdf', 'queued')"
            ),
            {
                "id": document_id,
                "filename": filename,
                "sha256": hashlib.sha256(filename.encode()).hexdigest(),
            },
        )
    return document_id


def _insert_invoice(engine: Engine, document_id: UUID) -> UUID:
    invoice_id = uuid4()
    with engine.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO invoices "
                "(id, document_id, seq, invoice_number, invoice_date, supplier_name, customer_name, "
                "subtotal, tax, total, currency, evidence, uncertain_fields, page_start, page_end, "
                "status, needs_review, prompt_version, search_text) "
                "VALUES (:id, :document_id, 1, 'INV-API-1', '2026-01-02', 'Northwind', 'Contoso', "
                "12.50, 1.25, 13.75, 'USD', CAST(:evidence AS JSONB), '{}', 1, 1, "
                "'needs_review', TRUE, 'v1', 'INV-API-1 Northwind Contoso USD')"
            ),
            {
                "id": invoice_id,
                "document_id": document_id,
                "evidence": json.dumps(
                    [
                        {
                            "field": "total",
                            "value": "13.75",
                            "source_snippet": "Total 13.75",
                            "page": 1,
                        }
                    ]
                ),
            },
        )
    return invoice_id


class _FakeEmbedder:
    def __init__(self, vector: list[float] | None = None) -> None:
        self.vector = vector or [0.125] + [0.0] * 767
        self.calls: list[list[str]] = []

    def embed(self, texts: list[str]) -> list[list[float]]:
        self.calls.append(texts)
        return [self.vector for _ in texts]


def _document_job_event_counts(engine: Engine) -> tuple[int, int, int]:
    with engine.connect() as connection:
        documents = connection.execute(text("SELECT count(*) FROM documents")).scalar_one()
        jobs = connection.execute(text("SELECT count(*) FROM processing_jobs")).scalar_one()
        events = connection.execute(text("SELECT count(*) FROM processing_events")).scalar_one()
    return documents, jobs, events


def _vector_literal(values: list[float]) -> str:
    return "[" + ",".join(str(value) for value in values) + "]"


def test_upload_valid_digital_pdf_returns_document_and_job(api_context):
    pdf = _pdf_bytes("Invoice 123")
    status, body = _upload_one(api_context.client, "invoice.pdf", pdf)

    assert status == 202
    response = UploadResponse.model_validate(body)
    item = response.results[0]
    assert item.accepted is True
    assert item.filename == "invoice.pdf"
    assert item.job_id is not None
    assert item.document is not None
    document = DocumentOut.model_validate(item.document)
    assert document.file_type.value == "pdf"
    assert document.status.value == "queued"
    assert document.filename == "invoice.pdf"
    assert document.page_count == 1
    assert UUID(str(document.id))
    assert len(document.sha256) == 64
    stored_files = list(api_context.upload_dir.glob("*.pdf"))
    assert len(stored_files) == 1
    assert stored_files[0].name != "invoice.pdf"
    assert stored_files[0].read_bytes() == pdf


def test_successful_upload_creates_one_document_job_and_queued_event(api_context):
    status, body = _upload_one(api_context.client, "one.pdf", _pdf_bytes("One invoice"))
    item = body["results"][0]

    assert status == 202
    assert item["accepted"] is True
    document_id = UUID(item["document"]["id"])
    job_id = UUID(item["job_id"])
    assert _document_job_event_counts(api_context.engine) == (1, 1, 1)
    with api_context.engine.connect() as connection:
        job = connection.execute(
            text("SELECT id, document_id, status FROM processing_jobs")
        ).mappings().one()
        event = connection.execute(
            text("SELECT job_id, document_id, event FROM processing_events")
        ).mappings().one()
    assert job == {"id": job_id, "document_id": document_id, "status": "queued"}
    assert event == {
        "job_id": job_id,
        "document_id": document_id,
        "event": "job_queued",
    }


def test_upload_rejects_unsupported_file_per_item(api_context):
    status, body = _upload_one(api_context.client, "invoice.png", b"not a PDF", "image/png")

    assert status == 202
    result = body["results"][0]
    assert result["accepted"] is False
    assert result["job_id"] is None
    assert result["error"]["code"] == "unsupported_file_type"
    assert _document_job_event_counts(api_context.engine) == (0, 0, 0)
    assert list(api_context.upload_dir.iterdir()) == []


def test_upload_rejects_file_over_configured_limit(api_context, monkeypatch):
    monkeypatch.setattr(
        ingest_service,
        "settings",
        replace(ingest_service.settings, max_file_size_bytes=32),
    )
    status, body = _upload_one(api_context.client, "large.pdf", b"x" * 33)

    assert status == 202
    result = body["results"][0]
    assert result["accepted"] is False
    assert result["error"]["code"] == "file_too_large"
    assert _document_job_event_counts(api_context.engine) == (0, 0, 0)
    assert list(api_context.upload_dir.iterdir()) == []


def test_upload_rejects_corrupt_pdf_per_item(api_context):
    status, body = _upload_one(api_context.client, "broken.pdf", b"%PDF-1.7\nnot a valid PDF")

    assert status == 202
    result = body["results"][0]
    assert result["accepted"] is False
    assert result["error"]["code"] == "corrupt_file"
    assert _document_job_event_counts(api_context.engine) == (0, 0, 0)
    assert list(api_context.upload_dir.iterdir()) == []


def test_upload_rejects_encrypted_pdf_per_item(api_context):
    source = pymupdf.open()
    page = source.new_page()
    page.insert_text((72, 72), "Encrypted invoice")
    contents = source.tobytes(
        encryption=pymupdf.PDF_ENCRYPT_AES_256,
        owner_pw="owner-only",
        user_pw="user-only",
    )
    source.close()

    status, body = _upload_one(api_context.client, "encrypted.pdf", contents)

    assert status == 202
    assert body["results"][0]["accepted"] is False
    assert body["results"][0]["error"]["code"] == "corrupt_file"
    assert _document_job_event_counts(api_context.engine) == (0, 0, 0)
    assert list(api_context.upload_dir.iterdir()) == []


def test_upload_accepts_scanned_pdf_for_asynchronous_ocr(api_context):
    status, body = _upload_one(api_context.client, "scan.pdf", _pdf_bytes(""))

    assert status == 202
    result = body["results"][0]
    assert result["accepted"] is True
    assert result["document"]["page_count"] == 1
    assert result["job_id"] is not None
    assert _document_job_event_counts(api_context.engine) == (1, 1, 1)


def test_upload_accepts_supported_image_and_spreadsheet_formats(api_context):
    pdf = pymupdf.open()
    page = pdf.new_page(width=300, height=100)
    page.insert_text((20, 50), "Invoice image")
    pixmap = page.get_pixmap(matrix=pymupdf.Matrix(2, 2), alpha=False)
    png_bytes = pixmap.tobytes("png")
    jpg_bytes = pixmap.tobytes("jpeg")
    tiff_data = _tiff_bytes(pixmap)
    pdf.close()

    workbook = Workbook()
    workbook.active.title = "Invoices"
    workbook.active.append(["Invoice", "Total"])
    workbook.active.append(["INV-X", "12.50"])
    workbook.create_sheet("Items").append(["Description"])
    xlsx_path = api_context.upload_dir / "fixture.xlsx"
    workbook.save(xlsx_path)
    xlsx_bytes = xlsx_path.read_bytes()
    xlsx_path.unlink()

    old_workbook = xlwt.Workbook()
    old_workbook.add_sheet("Invoices").write(0, 0, "INV-XLS")
    xls_path = api_context.upload_dir / "fixture.xls"
    old_workbook.save(str(xls_path))
    xls_bytes = xls_path.read_bytes()
    xls_path.unlink()

    uploads = [
        ("invoice.png", png_bytes, "image/png"),
        ("invoice.jpg", jpg_bytes, "image/jpeg"),
        ("invoice.tiff", tiff_data, "image/tiff"),
        ("invoice.xlsx", xlsx_bytes, "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"),
        ("invoice.xls", xls_bytes, "application/vnd.ms-excel"),
        ("invoice.csv", b"Invoice,Total\nINV-CSV,25.00\n", "text/csv"),
    ]
    status, body = api_context.client.upload(uploads)

    assert status == 202
    assert [result["accepted"] for result in body["results"]] == [True] * len(uploads)
    assert [result["document"]["file_type"] for result in body["results"]] == [
        "png", "jpg", "tiff", "xlsx", "xls", "csv"
    ]
    assert body["results"][3]["document"]["page_count"] == 2
    assert _document_job_event_counts(api_context.engine) == (6, 6, 6)
    assert {path.suffix for path in api_context.upload_dir.iterdir()} == {
        ".png", ".jpg", ".tiff", ".xlsx", ".xls", ".csv"
    }


def test_upload_accepts_pdf_with_text_even_if_another_page_is_blank(api_context):
    status, body = _upload_one(
        api_context.client,
        "text-and-blank.pdf",
        _pdf_bytes("Digital text page", ""),
    )

    assert status == 202
    result = body["results"][0]
    assert result["accepted"] is True
    assert result["job_id"] is not None
    assert len(list(api_context.upload_dir.glob("*.pdf"))) == 1
    assert _document_job_event_counts(api_context.engine) == (1, 1, 1)


def test_upload_mixed_batch_returns_independent_results(api_context):
    status, body = api_context.client.upload(
        [
            ("good.pdf", _pdf_bytes("Good invoice"), "application/pdf"),
            ("bad.txt", b"plain text", "application/pdf"),
        ]
    )

    assert status == 202
    assert [item["accepted"] for item in body["results"]] == [True, False]
    assert body["results"][0]["job_id"] is not None
    assert body["results"][1]["error"]["code"] == "unsupported_file_type"
    assert _document_job_event_counts(api_context.engine) == (1, 1, 1)
    assert len(list(api_context.upload_dir.glob("*.pdf"))) == 1


def test_queue_transaction_failure_rolls_back_rows_and_removes_stored_file(api_context):
    with api_context.engine.begin() as connection:
        connection.execute(
            text(
                "CREATE FUNCTION reject_api_job_queued_event() RETURNS trigger LANGUAGE plpgsql AS $$ "
                "BEGIN RAISE EXCEPTION 'injected queue event failure'; END; $$"
            )
        )
        connection.execute(
            text(
                "CREATE TRIGGER reject_api_job_queued_event BEFORE INSERT ON processing_events "
                "FOR EACH ROW WHEN (NEW.event = 'job_queued') "
                "EXECUTE FUNCTION reject_api_job_queued_event()"
            )
        )
    try:
        status, body = _upload_one(
            api_context.client, "transaction-failure.pdf", _pdf_bytes("Will roll back")
        )
    finally:
        with api_context.engine.begin() as connection:
            connection.execute(
                text("DROP TRIGGER IF EXISTS reject_api_job_queued_event ON processing_events")
            )
            connection.execute(text("DROP FUNCTION IF EXISTS reject_api_job_queued_event()"))

    assert status == 202
    assert body["results"][0]["accepted"] is False
    assert body["results"][0]["error"] is not None
    assert _document_job_event_counts(api_context.engine) == (0, 0, 0)
    assert list(api_context.upload_dir.iterdir()) == []


def test_get_document_returns_document_and_related_ids(api_context):
    document_id = _insert_document(api_context.engine)
    job_id = PostgresJobQueue(api_context.engine).enqueue(document_id)
    invoice_id = _insert_invoice(api_context.engine, document_id)

    status, body = api_context.client.request("GET", f"/api/v1/documents/{document_id}")

    assert status == 200
    document = DocumentOut.model_validate(body)
    assert document.id == document_id
    assert document.filename == "seed.pdf"
    assert document.status.value == "queued"
    assert document.latest_job is not None
    assert document.latest_job.id == job_id
    assert document.latest_job.status.value == "queued"
    assert document.invoice_ids == [invoice_id]


def test_list_documents_filters_and_paginates(api_context):
    queued_document = _insert_document(api_context.engine, "queued.pdf")
    processed_document = _insert_document(api_context.engine, "processed.pdf")
    with api_context.engine.begin() as connection:
        connection.execute(
            text("UPDATE documents SET status = 'processed' WHERE id = :document_id"),
            {"document_id": processed_document},
        )

    status, body = api_context.client.request(
        "GET", "/api/v1/documents?status=queued&page=1&page_size=1"
    )

    assert status == 200
    result = body
    assert result["total"] == 1
    assert result["page"] == 1 and result["page_size"] == 1
    assert [item["id"] for item in result["items"]] == [str(queued_document)]


def test_get_document_file_returns_only_stored_file_under_upload_root(api_context):
    document_id = _insert_document(api_context.engine, "source.pdf")
    source_path = api_context.upload_dir / "stored-source.pdf"
    source_contents = b"%PDF-1.7\nsynthetic source"
    source_path.write_bytes(source_contents)
    with api_context.engine.begin() as connection:
        connection.execute(
            text("UPDATE documents SET storage_path = :path WHERE id = :document_id"),
            {"path": str(source_path), "document_id": document_id},
        )

    status, body = api_context.client.request(
        "GET", f"/api/v1/documents/{document_id}/file"
    )

    assert status == 200
    assert body == source_contents


def test_get_job_returns_expected_job_out(api_context):
    document_id = _insert_document(api_context.engine)
    job_id = PostgresJobQueue(api_context.engine).enqueue(document_id)

    status, body = api_context.client.request("GET", f"/api/v1/jobs/{job_id}")

    assert status == 200
    job = JobOut.model_validate(body)
    assert job.id == job_id
    assert job.document_id == document_id
    assert job.status.value == "queued"
    assert job.attempts == 0
    assert job.max_attempts == 3


def test_get_invoice_includes_lines_issues_and_corrections(api_context):
    document_id = _insert_document(api_context.engine)
    invoice_id = _insert_invoice(api_context.engine, document_id)
    issue_id = uuid4()
    correction_id = uuid4()
    with api_context.engine.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO invoice_line_items "
                "(invoice_id, line_no, description, quantity, unit_price, amount) "
                "VALUES (:invoice_id, 1, 'Widget', 1, 12.50, 12.50)"
            ),
            {"invoice_id": invoice_id},
        )
        connection.execute(
            text(
                "INSERT INTO validation_issues "
                "(id, invoice_id, rule_id, severity, field, message, triggers_review) "
                "VALUES (:id, :invoice_id, 'V018', 'warning', 'total', 'Evidence requires review', TRUE)"
            ),
            {"id": issue_id, "invoice_id": invoice_id},
        )
        connection.execute(
            text(
                "INSERT INTO invoice_corrections (id, invoice_id, field, old_value, new_value, reason) "
                "VALUES (:id, :invoice_id, 'supplier_name', 'Northwind', 'Northwind Ltd', 'Verified')"
            ),
            {"id": correction_id, "invoice_id": invoice_id},
        )

    status, body = api_context.client.request("GET", f"/api/v1/invoices/{invoice_id}")

    assert status == 200
    invoice = InvoiceOut.model_validate(body)
    assert invoice.id == invoice_id
    assert invoice.document_id == document_id
    assert invoice.invoice_number == "INV-API-1"
    assert isinstance(body["subtotal"], str)
    assert Decimal(body["subtotal"]) == Decimal("12.50")
    assert len(invoice.evidence) == 1
    assert len(invoice.line_items) == 1
    assert invoice.line_items[0].description == "Widget"
    assert Decimal(str(invoice.line_items[0].amount)) == Decimal("12.50")
    assert len(invoice.issues) == 1 and invoice.issues[0].id == issue_id
    assert len(invoice.corrections) == 1 and invoice.corrections[0].id == correction_id
    assert invoice.corrections[0].source == "user_correction"


def test_list_invoices_applies_documented_filters(api_context):
    document_id = _insert_document(api_context.engine)
    invoice_id = _insert_invoice(api_context.engine, document_id)

    status, body = api_context.client.request(
        "GET",
        "/api/v1/invoices?supplier=Northwind&currency=USD&needs_review=true&page=1&page_size=10",
    )

    assert status == 200
    result = body
    assert result["total"] == 1
    assert [item["id"] for item in result["items"]] == [str(invoice_id)]
    assert result["items"][0]["document_id"] == str(document_id)


def test_keyword_search_returns_invoice_and_document_hits(api_context):
    document_id = _insert_document(api_context.engine)
    invoice_id = _insert_invoice(api_context.engine, document_id)
    with api_context.engine.begin() as connection:
        connection.execute(
            text(
                "UPDATE invoices SET search_text = 'querytoken INV-API-1 Northwind' "
                "WHERE id = :invoice_id"
            ),
            {"invoice_id": invoice_id},
        )
        connection.execute(
            text(
                "INSERT INTO document_pages (document_id, page_number, method, text) "
                "VALUES (:document_id, 1, 'digital', 'querytoken appears in source text')"
            ),
            {"document_id": document_id},
        )

    status, body = api_context.client.request(
        "GET", "/api/v1/search?q=querytoken&mode=keyword"
    )

    assert status == 200
    response = SearchResponse.model_validate(body)
    assert response.total == 2
    invoice_hit = next(hit for hit in response.items if hit.kind == "invoice")
    document_hit = next(hit for hit in response.items if hit.kind == "document")
    assert invoice_hit.id == invoice_id and invoice_hit.invoice is not None
    assert document_hit.id == document_id and document_hit.document_id == document_id


def test_semantic_and_hybrid_search_use_pgvector_and_fake_embedder(api_context, monkeypatch):
    first_document = _insert_document(api_context.engine, "first.pdf")
    second_document = _insert_document(api_context.engine, "second.pdf")
    first_invoice = _insert_invoice(api_context.engine, first_document)
    second_invoice = _insert_invoice(api_context.engine, second_document)
    nearest = [1.0] + [0.0] * 767
    distant = [0.0, 1.0] + [0.0] * 766
    with api_context.engine.begin() as connection:
        for invoice_id, vector in ((first_invoice, nearest), (second_invoice, distant)):
            connection.execute(
                text("UPDATE invoices SET embedding = CAST(:embedding AS vector) WHERE id = :id"),
                {"embedding": _vector_literal(vector), "id": invoice_id},
            )
    fake_embedder = _FakeEmbedder(nearest)
    monkeypatch.setattr(search_service, "get_embedder", lambda: fake_embedder)
    monkeypatch.setattr(
        search_service,
        "settings",
        replace(search_service.settings, gemini_api_key="test-key"),
    )

    status, semantic_body = api_context.client.request(
        "GET", "/api/v1/search?q=similar&mode=semantic"
    )
    hybrid_status, hybrid_body = api_context.client.request(
        "GET", "/api/v1/search?q=INV-API-1&mode=hybrid"
    )

    assert status == 200
    semantic = SearchResponse.model_validate(semantic_body)
    assert semantic.items[0].id == first_invoice
    assert semantic.items[0].score > semantic.items[1].score
    assert hybrid_status == 200
    assert SearchResponse.model_validate(hybrid_body).mode.value == "hybrid"
    assert fake_embedder.calls == [["similar"], ["INV-API-1"]]


def test_corrections_preserve_superseded_evidence_revalidate_and_deduplicate_repeats(
    api_context, monkeypatch
):
    document_id = _insert_document(api_context.engine)
    invoice_id = _insert_invoice(api_context.engine, document_id)
    source_fields = {
        "invoice_number": "INV-API-1",
        "invoice_date": "2026-01-02",
        "supplier_name": "Northwind",
        "subtotal": "12.50",
        "tax": "1.25",
        "total": "13.75",
        "currency": "USD",
    }
    evidence = [
        {
            "field": field,
            "value": value,
            "source_snippet": f"{field}: {value}",
            "page": 1,
        }
        for field, value in source_fields.items()
    ]
    with api_context.engine.begin() as connection:
        connection.execute(
            text("UPDATE invoices SET evidence = CAST(:evidence AS JSONB) WHERE id = :id"),
            {"evidence": json.dumps(evidence), "id": invoice_id},
        )
    fake_embedder = _FakeEmbedder()
    monkeypatch.setattr(corrections_service, "get_embedder", lambda: fake_embedder)

    first_status, first_body = api_context.client.request(
        "PATCH",
        f"/api/v1/invoices/{invoice_id}",
        body=json.dumps({"total": "15.00", "reason": "Rechecked"}).encode(),
        content_type="application/json",
    )
    second_status, second_body = api_context.client.request(
        "PATCH",
        f"/api/v1/invoices/{invoice_id}",
        body=json.dumps({"total": "13.75", "reason": "Corrected again"}).encode(),
        content_type="application/json",
    )
    repeated_status, repeated_body = api_context.client.request(
        "PATCH",
        f"/api/v1/invoices/{invoice_id}",
        body=json.dumps({"total": "13.75", "reason": "No value change"}).encode(),
        content_type="application/json",
    )

    assert first_status == second_status == repeated_status == 200
    assert first_body["needs_review"] is True
    assert "V015" in {issue["rule_id"] for issue in first_body["issues"]}
    assert "V018" in {
        issue["rule_id"] for issue in first_body["issues"] if issue["field"] == "total"
    }
    total_evidence = next(item for item in second_body["evidence"] if item["field"] == "total")
    assert total_evidence["value"] == "13.75"
    assert total_evidence["source_snippet"] == "total: 13.75"
    assert total_evidence["superseded"] is True
    assert second_body["needs_review"] is True
    assert repeated_body["needs_review"] is True
    corrections = second_body["corrections"]
    assert len(corrections) == 2
    assert [item["source"] for item in corrections] == [
        "user_correction",
        "user_correction",
    ]
    assert [(item["old_value"], item["new_value"]) for item in corrections] == [
        ("13.7500", "15.00"),
        ("15.0000", "13.75"),
    ]
    with api_context.engine.connect() as connection:
        audit_count = connection.execute(
            text("SELECT count(*) FROM invoice_corrections WHERE invoice_id = :id"),
            {"id": invoice_id},
        ).scalar_one()
    assert audit_count == 2
    assert len(fake_embedder.calls) == 2


def test_correction_persists_recomputed_embedding(api_context, monkeypatch):
    document_id = _insert_document(api_context.engine)
    invoice_id = _insert_invoice(api_context.engine, document_id)
    old_vector = [1.0] + [0.0] * 767
    corrected_vector = [0.0, 1.0] + [0.0] * 766
    with api_context.engine.begin() as connection:
        connection.execute(
            text("UPDATE invoices SET embedding = CAST(:embedding AS vector) WHERE id = :id"),
            {"embedding": _vector_literal(old_vector), "id": invoice_id},
        )
    fake_embedder = _FakeEmbedder(corrected_vector)
    monkeypatch.setattr(corrections_service, "get_embedder", lambda: fake_embedder)

    status, body = api_context.client.request(
        "PATCH",
        f"/api/v1/invoices/{invoice_id}",
        body=json.dumps({"total": "15.00", "reason": "Rechecked"}).encode(),
        content_type="application/json",
    )

    assert status == 200
    assert isinstance(body["total"], str)
    assert Decimal(body["total"]) == Decimal("15.00")
    with api_context.engine.connect() as connection:
        corrected_distance = connection.execute(
            text(
                "SELECT embedding <=> CAST(:vector AS vector) "
                "FROM invoices WHERE id = :id"
            ),
            {"vector": _vector_literal(corrected_vector), "id": invoice_id},
        ).scalar_one()
        old_distance = connection.execute(
            text(
                "SELECT embedding <=> CAST(:vector AS vector) "
                "FROM invoices WHERE id = :id"
            ),
            {"vector": _vector_literal(old_vector), "id": invoice_id},
        ).scalar_one()
    assert corrected_distance == pytest.approx(0.0, abs=1e-6)
    assert old_distance > 0.5
    assert fake_embedder.calls == [
        ["INV-API-1 Northwind Contoso USD 12.5000 1.2500 15.00"]
    ]


def test_correction_with_empty_search_text_clears_embedding(api_context):
    document_id = _insert_document(api_context.engine)
    invoice_id = _insert_invoice(api_context.engine, document_id)
    old_vector = [1.0] + [0.0] * 767
    with api_context.engine.begin() as connection:
        connection.execute(
            text("UPDATE invoices SET embedding = CAST(:embedding AS vector) WHERE id = :id"),
            {"embedding": _vector_literal(old_vector), "id": invoice_id},
        )

    status, body = api_context.client.request(
        "PATCH",
        f"/api/v1/invoices/{invoice_id}",
        body=json.dumps(
            {
                "invoice_number": None,
                "supplier_name": None,
                "customer_name": None,
                "subtotal": None,
                "tax": None,
                "total": None,
                "currency": None,
                "line_items": [],
                "reason": "Remove searchable values",
            }
        ).encode(),
        content_type="application/json",
    )

    assert status == 200
    with api_context.engine.connect() as connection:
        stored = connection.execute(
            text("SELECT search_text, embedding IS NULL AS embedding_cleared FROM invoices WHERE id = :id"),
            {"id": invoice_id},
        ).mappings().one()
    assert stored == {"search_text": "", "embedding_cleared": True}


def test_embedding_failure_leaves_invoice_and_vector_unchanged(api_context, monkeypatch):
    document_id = _insert_document(api_context.engine)
    invoice_id = _insert_invoice(api_context.engine, document_id)
    old_vector = [1.0] + [0.0] * 767
    with api_context.engine.begin() as connection:
        connection.execute(
            text("UPDATE invoices SET embedding = CAST(:embedding AS vector) WHERE id = :id"),
            {"embedding": _vector_literal(old_vector), "id": invoice_id},
        )

    class _FailingEmbedder:
        def embed(self, _texts: list[str]) -> list[list[float]]:
            raise RuntimeError("injected embedding failure")

    monkeypatch.setattr(corrections_service, "get_embedder", lambda: _FailingEmbedder())

    with pytest.raises(RuntimeError, match="injected embedding failure"):
        api_context.client.request(
            "PATCH",
            f"/api/v1/invoices/{invoice_id}",
            body=json.dumps({"total": "15.00", "reason": "Rechecked"}).encode(),
            content_type="application/json",
        )
    with api_context.engine.connect() as connection:
        row = connection.execute(
            text(
                "SELECT total, search_text, embedding <=> CAST(:vector AS vector) AS distance "
                "FROM invoices WHERE id = :id"
            ),
            {"vector": _vector_literal(old_vector), "id": invoice_id},
        ).mappings().one()
        correction_count = connection.execute(
            text("SELECT count(*) FROM invoice_corrections WHERE invoice_id = :id"),
            {"id": invoice_id},
        ).scalar_one()
    assert row["total"] == Decimal("13.7500")
    assert row["search_text"] == "INV-API-1 Northwind Contoso USD"
    assert row["distance"] == pytest.approx(0.0, abs=1e-6)
    assert correction_count == 0


def test_retry_endpoint_preserves_queue_transitions_and_is_idempotent(api_context):
    document_id = _insert_document(api_context.engine)
    queue = PostgresJobQueue(api_context.engine)
    job_id = queue.enqueue(document_id)
    claimed = queue.claim("retry-route-test")
    assert claimed is not None and claimed.id == job_id
    queue.fail(job_id, "retry-route-test", "non-retryable test failure", retryable=False)

    status, body = api_context.client.request("POST", f"/api/v1/jobs/{job_id}/retry")
    repeated_status, repeated_body = api_context.client.request(
        "POST", f"/api/v1/jobs/{job_id}/retry"
    )

    assert status == 202
    assert JobOut.model_validate(body).status.value == "queued"
    assert body["attempts"] == 0
    assert repeated_status == 409
    assert repeated_body["error"]["code"] == "invalid_transition"
    with api_context.engine.connect() as connection:
        retries = connection.execute(
            text(
                "SELECT count(*) FROM processing_events "
                "WHERE job_id = :job_id AND event = 'job_retried'"
            ),
            {"job_id": job_id},
        ).scalar_one()
        stored = connection.execute(
            text("SELECT status, locked_by, locked_at FROM processing_jobs WHERE id = :id"),
            {"id": job_id},
        ).mappings().one()
    assert retries == 1
    assert stored == {"status": "queued", "locked_by": None, "locked_at": None}


def test_missing_document_job_and_invoice_return_not_found_error_response(api_context):
    for path in (
        f"/api/v1/documents/{uuid4()}",
        f"/api/v1/jobs/{uuid4()}",
        f"/api/v1/invoices/{uuid4()}",
    ):
        status, body = api_context.client.request("GET", path)
        assert status == 404
        assert body["error"]["code"] == "not_found"
        assert body["error"]["message"]


def test_health_reports_database_available(api_context):
    status, body = api_context.client.request("GET", "/api/v1/health")

    assert status == 200
    assert HealthOut.model_validate(body).model_dump() == {"status": "ok", "database": True}
