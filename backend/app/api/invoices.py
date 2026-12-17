"""Invoice result retrieval route."""

from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import text
from sqlalchemy.orm import Session

from backend.app.db import get_db
from backend.app.schemas.contracts import InvoiceOut

router = APIRouter(prefix="/api/v1/invoices", tags=["invoices"])


@router.get("/{id}", response_model=InvoiceOut)
def get_invoice(id: UUID, session: Session = Depends(get_db)) -> InvoiceOut:
    row = session.execute(
        text(
            "SELECT id, document_id, invoice_number, invoice_date, supplier_name, customer_name, "
            "subtotal, tax, total, currency, evidence, uncertain_fields, page_start, page_end, "
            "status, needs_review, prompt_version, created_at, updated_at "
            "FROM invoices WHERE id = :invoice_id"
        ),
        {"invoice_id": id},
    ).mappings().one_or_none()
    if row is None:
        raise HTTPException(status_code=404, detail="Invoice not found.")

    line_items = session.execute(
        text(
            "SELECT line_no, description, quantity, unit_price, amount "
            "FROM invoice_line_items WHERE invoice_id = :invoice_id ORDER BY line_no"
        ),
        {"invoice_id": id},
    ).mappings().all()
    issues = session.execute(
        text(
            "SELECT id, rule_id, severity, field, message, expected, actual, triggers_review "
            "FROM validation_issues WHERE invoice_id = :invoice_id ORDER BY created_at, id"
        ),
        {"invoice_id": id},
    ).mappings().all()
    corrections = session.execute(
        text(
            "SELECT id, field, old_value, new_value, reason, corrected_at, source "
            "FROM invoice_corrections WHERE invoice_id = :invoice_id ORDER BY corrected_at, id"
        ),
        {"invoice_id": id},
    ).mappings().all()

    return InvoiceOut(
        **dict(row),
        line_items=[dict(item) for item in line_items],
        issues=[dict(issue) for issue in issues],
        corrections=[dict(correction) for correction in corrections],
    )
