"""Document upload and retrieval routes."""

from uuid import UUID

from fastapi import APIRouter, Depends, File, HTTPException, UploadFile
from sqlalchemy import text
from sqlalchemy.orm import Session

from backend.app.db import get_db
from backend.app.schemas.contracts import (
    DocumentOut,
    DocumentStatus,
    FileType,
    JobOut,
    UploadResponse,
)
from backend.app.services.ingest import ingest_upload

router = APIRouter(prefix="/api/v1/documents", tags=["documents"])


@router.post("", status_code=202, response_model=UploadResponse)
def upload_documents(
    files: list[UploadFile] = File(..., alias="files[]"),
    session: Session = Depends(get_db),
) -> UploadResponse:
    return UploadResponse(results=[ingest_upload(upload, session) for upload in files])


@router.get("/{id}", response_model=DocumentOut)
def get_document(id: UUID, session: Session = Depends(get_db)) -> DocumentOut:
    document = session.execute(
        text(
            "SELECT id, filename, file_type, size_bytes, sha256, status, reject_reason, "
            "duplicate_of, page_count, uploaded_at FROM documents WHERE id = :document_id"
        ),
        {"document_id": id},
    ).mappings().one_or_none()
    if document is None:
        raise HTTPException(status_code=404, detail="Document not found.")

    job_row = session.execute(
        text(
            "SELECT id, document_id, status, attempts, max_attempts, error, "
            "checkpoint AS progress, created_at, started_at, finished_at "
            "FROM processing_jobs WHERE document_id = :document_id "
            "ORDER BY created_at DESC, id DESC LIMIT 1"
        ),
        {"document_id": id},
    ).mappings().one_or_none()
    invoice_ids = session.execute(
        text("SELECT id FROM invoices WHERE document_id = :document_id ORDER BY seq, id"),
        {"document_id": id},
    ).scalars().all()

    latest_job = JobOut.model_validate(dict(job_row)) if job_row is not None else None
    return DocumentOut(
        id=document["id"],
        filename=document["filename"],
        file_type=FileType(document["file_type"]) if document["file_type"] else None,
        size_bytes=document["size_bytes"],
        sha256=document["sha256"].strip(),
        status=DocumentStatus(document["status"]),
        reject_reason=document["reject_reason"],
        duplicate_of=document["duplicate_of"],
        page_count=document["page_count"],
        uploaded_at=document["uploaded_at"],
        latest_job=latest_job,
        invoice_ids=invoice_ids,
    )
