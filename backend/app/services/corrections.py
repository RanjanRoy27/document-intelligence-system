"""Transactional invoice corrections with deterministic revalidation."""

from __future__ import annotations

import json
from datetime import date
from decimal import Decimal
from uuid import UUID

from pydantic import ValidationError
from sqlalchemy import text
from sqlalchemy.orm import Session

from backend.app.schemas.contracts import (
    ExtractedInvoice,
    FieldEvidence,
    InvoiceCorrectionRequest,
    InvoiceOut,
    LineItem,
    ValidationIssue,
)
from backend.app.services.embeddings import Embedder, GeminiEmbedder, to_pgvector
from backend.app.services.results import get_invoice
from backend.app.services.search_text import build_search_text
from backend.app.validation.validator import InvoiceValidator


class CorrectionValidationError(ValueError):
    pass


class CorrectionConflictError(RuntimeError):
    pass


def get_embedder() -> Embedder:
    return GeminiEmbedder()


def apply_correction(
    session: Session,
    invoice_id: UUID,
    correction: InvoiceCorrectionRequest,
) -> InvoiceOut | None:
    row = session.execute(
        text(
            "SELECT id, document_id, invoice_number, invoice_date, supplier_name, customer_name, "
            "subtotal, tax, total, currency, evidence, uncertain_fields, page_start, page_end, "
            "updated_at FROM invoices WHERE id = :invoice_id"
        ),
        {"invoice_id": invoice_id},
    ).mappings().one_or_none()
    if row is None:
        session.rollback()
        return None
    old_updated_at = row["updated_at"]
    line_rows = session.execute(
        text(
            "SELECT line_no, description, quantity, unit_price, amount "
            "FROM invoice_line_items WHERE invoice_id = :invoice_id ORDER BY line_no"
        ),
        {"invoice_id": invoice_id},
    ).mappings().all()
    existing_rows = session.execute(
        text(
            "SELECT invoice_number, supplier_name FROM invoices WHERE id <> :invoice_id"
        ),
        {"invoice_id": invoice_id},
    ).mappings().all()
    session.commit()

    try:
        current = ExtractedInvoice(
            **{
                key: row[key]
                for key in (
                    "invoice_number",
                    "invoice_date",
                    "supplier_name",
                    "customer_name",
                    "subtotal",
                    "tax",
                    "total",
                    "currency",
                    "uncertain_fields",
                    "page_start",
                    "page_end",
                )
            },
            line_items=[LineItem.model_validate(dict(item)) for item in line_rows],
            evidence=[FieldEvidence.model_validate(item) for item in row["evidence"]],
        )
        values = current.model_dump()
        requested_fields = [
            field
            for field in InvoiceCorrectionRequest.model_fields
            if field in correction.model_fields_set and field != "reason"
        ]
        if "line_items" in requested_fields:
            values["line_items"] = correction.line_items or []
        for field in requested_fields:
            if field != "line_items":
                values[field] = getattr(correction, field)
        updated = ExtractedInvoice.model_validate(values)
    except ValidationError as exc:
        raise CorrectionValidationError(
            "Correction values do not satisfy the invoice contract."
        ) from exc

    changed_fields = [
        field
        for field in requested_fields
        if getattr(current, field) != getattr(updated, field)
    ]
    if not changed_fields:
        return get_invoice(session, invoice_id)

    superseded_evidence: list[FieldEvidence] = []
    for evidence in updated.evidence:
        affected = any(
            evidence.field == field
            or (
                field == "line_items"
                and (
                    evidence.field == "line_items"
                    or evidence.field.startswith("line_items[")
                )
            )
            for field in changed_fields
        )
        superseded_evidence.append(
            evidence.model_copy(update={"superseded": True}) if affected else evidence
        )
    updated.evidence = superseded_evidence

    existing = [
        ExtractedInvoice(
            invoice_number=other["invoice_number"],
            supplier_name=other["supplier_name"],
        )
        for other in existing_rows
    ]
    issues = InvoiceValidator().run(updated, existing)
    needs_review = any(issue.triggers_review for issue in issues)
    invoice_status = "needs_review" if needs_review else "corrected"
    search_text = build_search_text(updated)
    vector = None
    if search_text:
        vectors = get_embedder().embed([search_text])
        if len(vectors) != 1:
            raise RuntimeError("embedder returned an unexpected number of vectors")
        vector = to_pgvector(vectors[0])

    with session.begin():
        locked = session.execute(
            text(
                "SELECT updated_at FROM invoices WHERE id = :invoice_id FOR UPDATE"
            ),
            {"invoice_id": invoice_id},
        ).scalar_one_or_none()
        if locked is None:
            return None
        if locked != old_updated_at:
            raise CorrectionConflictError(
                "Invoice changed while the correction was being validated; retry the request."
            )

        updated_row = session.execute(
            text(
                "UPDATE invoices SET invoice_number = :invoice_number, "
                "invoice_date = :invoice_date, supplier_name = :supplier_name, "
                "customer_name = :customer_name, subtotal = :subtotal, tax = :tax, "
                "total = :total, currency = :currency, evidence = CAST(:evidence AS JSONB), "
                "uncertain_fields = :uncertain_fields, page_start = :page_start, "
                "page_end = :page_end, status = :status, needs_review = :needs_review, "
                "search_text = :search_text, embedding = CAST(:embedding AS vector), "
                "updated_at = now() WHERE id = :invoice_id RETURNING id"
            ),
            {
                "invoice_id": invoice_id,
                "invoice_number": updated.invoice_number,
                "invoice_date": updated.invoice_date,
                "supplier_name": updated.supplier_name,
                "customer_name": updated.customer_name,
                "subtotal": updated.subtotal,
                "tax": updated.tax,
                "total": updated.total,
                "currency": updated.currency,
                "evidence": json.dumps(
                    [item.model_dump(mode="json") for item in updated.evidence],
                    ensure_ascii=False,
                ),
                "uncertain_fields": updated.uncertain_fields,
                "page_start": updated.page_start,
                "page_end": updated.page_end,
                "status": invoice_status,
                "needs_review": needs_review,
                "search_text": search_text,
                "embedding": vector,
            },
        ).scalar_one()

        if "line_items" in changed_fields:
            session.execute(
                text("DELETE FROM invoice_line_items WHERE invoice_id = :invoice_id"),
                {"invoice_id": updated_row},
            )
            for item in updated.line_items:
                session.execute(
                    text(
                        "INSERT INTO invoice_line_items "
                        "(invoice_id, line_no, description, quantity, unit_price, amount) "
                        "VALUES (:invoice_id, :line_no, :description, :quantity, :unit_price, :amount)"
                    ),
                    {
                        "invoice_id": updated_row,
                        "line_no": item.line_no,
                        "description": item.description,
                        "quantity": item.quantity,
                        "unit_price": item.unit_price,
                        "amount": item.amount,
                    },
                )

        session.execute(
            text("DELETE FROM validation_issues WHERE invoice_id = :invoice_id"),
            {"invoice_id": invoice_id},
        )
        for issue in issues:
            _insert_issue(session, invoice_id, issue)
        for field in changed_fields:
            session.execute(
                text(
                    "INSERT INTO invoice_corrections "
                    "(invoice_id, field, old_value, new_value, reason, source) "
                    "VALUES (:invoice_id, :field, :old_value, :new_value, :reason, 'user_correction')"
                ),
                {
                    "invoice_id": invoice_id,
                    "field": field,
                    "old_value": _audit_value(field, getattr(current, field)),
                    "new_value": _audit_value(field, getattr(updated, field)),
                    "reason": correction.reason,
                },
            )

    return get_invoice(session, invoice_id)


def _insert_issue(session: Session, invoice_id: UUID, issue: ValidationIssue) -> None:
    session.execute(
        text(
            "INSERT INTO validation_issues "
            "(invoice_id, rule_id, severity, field, message, expected, actual, triggers_review) "
            "VALUES (:invoice_id, :rule_id, :severity, :field, :message, :expected, :actual, "
            ":triggers_review)"
        ),
        {
            "invoice_id": invoice_id,
            "rule_id": issue.rule_id,
            "severity": issue.severity.value,
            "field": issue.field,
            "message": issue.message,
            "expected": issue.expected,
            "actual": issue.actual,
            "triggers_review": issue.triggers_review,
        },
    )


def _audit_value(field: str, value: object) -> str | None:
    if value is None:
        return None
    if field == "line_items":
        return json.dumps(
            [item.model_dump(mode="json") for item in value], ensure_ascii=False
        )
    if isinstance(value, (date, Decimal)):
        return str(value)
    return str(value)
