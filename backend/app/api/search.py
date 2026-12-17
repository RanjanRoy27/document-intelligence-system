"""Keyword and semantic invoice search routes."""

from datetime import date
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session

from backend.app.db import get_db
from backend.app.schemas.contracts import InvoiceStatus, SearchMode, SearchResponse
from backend.app.services.results import InvoiceFilters
from backend.app.services.search import SearchUnavailableError, search_results

router = APIRouter(prefix="/api/v1/search", tags=["search"])


@router.get("", response_model=SearchResponse)
def search(
    q: str = Query(..., min_length=1),
    mode: SearchMode = Query(...),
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
) -> SearchResponse:
    if date_from is not None and date_to is not None and date_from > date_to:
        raise HTTPException(
            status_code=422,
            detail="date_from must be on or before date_to.",
        )
    try:
        return search_results(
            session,
            query=q,
            mode=mode,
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
    except SearchUnavailableError as exc:
        raise HTTPException(
            status_code=503,
            detail="Semantic search is unavailable.",
        ) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
