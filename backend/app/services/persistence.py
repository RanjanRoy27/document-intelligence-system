"""Transactional persistence for processed pages and extracted invoices."""

import json
from uuid import UUID

from sqlalchemy import Connection, text

from backend.app.db import engine
from backend.app.schemas.contracts import (
    ExtractionResult,
    LeaseLostError,
    PageContent,
    ValidationIssue,
)
from backend.app.services.embeddings import to_pgvector
from backend.app.services.search_text import build_search_text


def persist_results(
    document_id: UUID,
    pages: list[PageContent],
    extraction: ExtractionResult,
    *,
    validation_issues: list[list[ValidationIssue]] | None = None,
    embeddings: list[list[float] | None] | None = None,
    job_id: UUID | None = None,
    worker_id: str | None = None,
) -> None:
    """Replace result rows atomically, optionally fenced by the owning queue row.

    When job ownership is supplied, its row lock is held through commit. Lease
    recovery and a subsequent claim therefore cannot overtake this persistence.
    """
    if (job_id is None) != (worker_id is None):
        raise ValueError("job_id and worker_id must be supplied together")

    with engine.begin() as connection:
        if job_id is not None and worker_id is not None:
            owns_job = connection.execute(
                text(
                    "SELECT id FROM processing_jobs "
                    "WHERE id = :job_id AND status = 'running' AND locked_by = :worker_id "
                    "FOR UPDATE"
                ),
                {"job_id": job_id, "worker_id": worker_id},
            ).scalar_one_or_none()
            if owns_job is None:
                raise LeaseLostError(
                    f"worker {worker_id!r} no longer owns job {job_id}"
                )

        page_count_update = connection.execute(
            text("UPDATE documents SET page_count = :page_count WHERE id = :document_id"),
            {"page_count": len(pages), "document_id": document_id},
        )
        if page_count_update.rowcount != 1:
            raise KeyError(f"document {document_id} does not exist")

        _upsert_pages(connection, document_id, pages)
        if validation_issues is None or not validation_issues:
            validation_issues = [[] for _ in extraction.invoices]
        if len(validation_issues) != len(extraction.invoices):
            raise ValueError("validation issue groups must match extracted invoice count")
        if embeddings is None:
            embeddings = [None for _ in extraction.invoices]
        if len(embeddings) != len(extraction.invoices):
            raise ValueError("embedding vectors must match extracted invoice count")
        _upsert_invoices(
            connection, document_id, extraction, validation_issues, embeddings
        )


def _upsert_pages(
    connection: Connection,
    document_id: UUID,
    pages: list[PageContent],
) -> None:
    page_numbers = [page.page_number for page in pages]
    for page in pages:
        connection.execute(
            text(
                "INSERT INTO document_pages "
                "(document_id, page_number, method, sheet_name, row_start, row_end, text, warnings) "
                "VALUES (:document_id, :page_number, :method, :sheet_name, :row_start, :row_end, "
                ":page_text, :warnings) "
                "ON CONFLICT (document_id, page_number) DO UPDATE SET "
                "method = EXCLUDED.method, sheet_name = EXCLUDED.sheet_name, "
                "row_start = EXCLUDED.row_start, row_end = EXCLUDED.row_end, "
                "text = EXCLUDED.text, warnings = EXCLUDED.warnings"
            ),
            {
                "document_id": document_id,
                "page_number": page.page_number,
                "method": page.method.value,
                "sheet_name": page.sheet_name,
                "row_start": page.row_start,
                "row_end": page.row_end,
                "page_text": page.text,
                "warnings": page.warnings,
            },
        )
    if page_numbers:
        connection.execute(
            text(
                "DELETE FROM document_pages "
                "WHERE document_id = :document_id AND page_number <> ALL(:page_numbers)"
            ),
            {"document_id": document_id, "page_numbers": page_numbers},
        )
    else:
        connection.execute(
            text("DELETE FROM document_pages WHERE document_id = :document_id"),
            {"document_id": document_id},
        )


def _upsert_invoices(
    connection: Connection,
    document_id: UUID,
    extraction: ExtractionResult,
    validation_issues: list[list[ValidationIssue]],
    embeddings: list[list[float] | None],
) -> None:
    for sequence, invoice in enumerate(extraction.invoices, start=1):
        issues = validation_issues[sequence - 1]
        needs_review = any(issue.triggers_review for issue in issues)
        status = "needs_review" if needs_review else "extracted"
        search_text = build_search_text(invoice)
        embedding = to_pgvector(embeddings[sequence - 1])
        evidence = json.dumps(
            [item.model_dump(mode="json") for item in invoice.evidence],
            ensure_ascii=False,
        )
        row = connection.execute(
            text(
                "INSERT INTO invoices "
                "(document_id, seq, invoice_number, invoice_date, supplier_name, customer_name, "
                "subtotal, tax, total, currency, evidence, uncertain_fields, page_start, page_end, "
                "status, needs_review, prompt_version, model, search_text, embedding) "
                "VALUES (:document_id, :seq, :invoice_number, :invoice_date, :supplier_name, "
                ":customer_name, :subtotal, :tax, :total, :currency, CAST(:evidence AS JSONB), "
                ":uncertain_fields, :page_start, :page_end, :status, :needs_review, :prompt_version, "
                ":model, :search_text, CAST(:embedding AS vector)) "
                "ON CONFLICT (document_id, seq) DO UPDATE SET "
                "invoice_number = EXCLUDED.invoice_number, invoice_date = EXCLUDED.invoice_date, "
                "supplier_name = EXCLUDED.supplier_name, customer_name = EXCLUDED.customer_name, "
                "subtotal = EXCLUDED.subtotal, tax = EXCLUDED.tax, total = EXCLUDED.total, "
                "currency = EXCLUDED.currency, evidence = EXCLUDED.evidence, "
                "uncertain_fields = EXCLUDED.uncertain_fields, page_start = EXCLUDED.page_start, "
                "page_end = EXCLUDED.page_end, status = EXCLUDED.status, "
                "needs_review = EXCLUDED.needs_review, "
                "prompt_version = EXCLUDED.prompt_version, model = EXCLUDED.model, "
                "search_text = EXCLUDED.search_text, embedding = EXCLUDED.embedding, "
                "updated_at = now() "
                "RETURNING id"
            ),
            {
                "document_id": document_id,
                "seq": sequence,
                "invoice_number": invoice.invoice_number,
                "invoice_date": invoice.invoice_date,
                "supplier_name": invoice.supplier_name,
                "customer_name": invoice.customer_name,
                "subtotal": invoice.subtotal,
                "tax": invoice.tax,
                "total": invoice.total,
                "currency": invoice.currency,
                "evidence": evidence,
                "uncertain_fields": invoice.uncertain_fields,
                "page_start": invoice.page_start,
                "page_end": invoice.page_end,
                "status": status,
                "needs_review": needs_review,
                "prompt_version": extraction.prompt_version,
                "model": extraction.model,
                "search_text": search_text,
                "embedding": embedding,
            },
        ).scalar_one()

        connection.execute(
            text("DELETE FROM validation_issues WHERE invoice_id = :invoice_id"),
            {"invoice_id": row},
        )
        for issue in issues:
            connection.execute(
                text(
                    "INSERT INTO validation_issues "
                    "(invoice_id, rule_id, severity, field, message, expected, actual, triggers_review) "
                    "VALUES (:invoice_id, :rule_id, :severity, :field, :message, :expected, :actual, "
                    ":triggers_review)"
                ),
                {
                    "invoice_id": row,
                    "rule_id": issue.rule_id,
                    "severity": issue.severity.value,
                    "field": issue.field,
                    "message": issue.message,
                    "expected": issue.expected,
                    "actual": issue.actual,
                    "triggers_review": issue.triggers_review,
                },
            )

        line_numbers = [item.line_no for item in invoice.line_items]
        if line_numbers:
            connection.execute(
                text(
                    "DELETE FROM invoice_line_items "
                    "WHERE invoice_id = :invoice_id AND line_no <> ALL(:line_numbers)"
                ),
                {"invoice_id": row, "line_numbers": line_numbers},
            )
        else:
            connection.execute(
                text("DELETE FROM invoice_line_items WHERE invoice_id = :invoice_id"),
                {"invoice_id": row},
            )

        for item in invoice.line_items:
            connection.execute(
                text(
                    "INSERT INTO invoice_line_items "
                    "(invoice_id, line_no, description, quantity, unit_price, amount) "
                    "VALUES (:invoice_id, :line_no, :description, :quantity, :unit_price, :amount) "
                    "ON CONFLICT (invoice_id, line_no) DO UPDATE SET "
                    "description = EXCLUDED.description, quantity = EXCLUDED.quantity, "
                    "unit_price = EXCLUDED.unit_price, amount = EXCLUDED.amount"
                ),
                {
                    "invoice_id": row,
                    "line_no": item.line_no,
                    "description": item.description,
                    "quantity": item.quantity,
                    "unit_price": item.unit_price,
                    "amount": item.amount,
                },
            )

    current_sequences = list(range(1, len(extraction.invoices) + 1))
    if current_sequences:
        connection.execute(
            text(
                "DELETE FROM invoices "
                "WHERE document_id = :document_id AND seq <> ALL(:sequences)"
            ),
            {"document_id": document_id, "sequences": current_sequences},
        )
    else:
        connection.execute(
            text("DELETE FROM invoices WHERE document_id = :document_id"),
            {"document_id": document_id},
        )
