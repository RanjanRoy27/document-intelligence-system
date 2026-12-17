"""Invoice result retrieval route."""

from uuid import UUID

from datetime import date

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session

from backend.app.db import get_db
from backend.app.schemas.contracts import (
    InvoiceCorrectionRequest,
    InvoiceList,
    InvoiceOut,
    InvoiceStatus,
)
from backend.app.services import corrections
from backend.app.services.results import (
    InvoiceFilters,
    get_invoice as fetch_invoice,
    list_invoices,
)

router = APIRouter(prefix="/api/v1/invoices", tags=["invoices"])


@router.get("", response_model=InvoiceList)
def list_invoice_results(
    supplier: str | None = None,
    invoice_number: str | None = None,
    currency: str | None = None,
    status: InvoiceStatus | None = None,
    needs_review: bool | None = None,
    date_from: date | None = None,
    date_to: date | None = None,
    document_id: UUID | None = None,
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
    session: Session = Depends(get_db),
) -> InvoiceList:
    if date_from is not None and date_to is not None and date_from > date_to:
        raise HTTPException(
            status_code=422,
            detail="date_from must be on or before date_to.",
        )
    return list_invoices(
        session,
        filters=InvoiceFilters(
            supplier=supplier,
            invoice_number=invoice_number,
            currency=currency,
            status=status,
            needs_review=needs_review,
            date_from=date_from,
            date_to=date_to,
            document_id=document_id,
        ),
        page=page,
        page_size=page_size,
    )


@router.get("/{id}", response_model=InvoiceOut)
def get_invoice(id: UUID, session: Session = Depends(get_db)) -> InvoiceOut:
    invoice = fetch_invoice(session, id)
    if invoice is None:
        raise HTTPException(status_code=404, detail="Invoice not found.")
    return invoice


@router.patch("/{id}", response_model=InvoiceOut)
def correct_invoice(
    id: UUID,
    correction: InvoiceCorrectionRequest,
    session: Session = Depends(get_db),
) -> InvoiceOut:
    try:
        result = corrections.apply_correction(session, id, correction)
    except corrections.CorrectionValidationError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except corrections.CorrectionConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    if result is None:
        raise HTTPException(status_code=404, detail="Invoice not found.")
    return result
