"""Document upload and retrieval routes."""

from uuid import UUID
from urllib.parse import quote

from fastapi import APIRouter, Depends, File, HTTPException, Query, UploadFile
from fastapi.responses import StreamingResponse
from sqlalchemy.orm import Session

from backend.app.db import get_db
from backend.app.schemas.contracts import (
    DocumentList,
    DocumentOut,
    DocumentStatus,
    FileType,
    UploadResponse,
)
from backend.app.services.ingest import ingest_upload
from backend.app.services.results import (
    get_document as fetch_document,
    get_document_file,
    list_documents,
)

router = APIRouter(prefix="/api/v1/documents", tags=["documents"])


@router.post("", status_code=202, response_model=UploadResponse)
def upload_documents(
    files: list[UploadFile] = File(..., alias="files[]"),
    session: Session = Depends(get_db),
) -> UploadResponse:
    return UploadResponse(results=[ingest_upload(upload, session) for upload in files])


@router.get("", response_model=DocumentList)
def list_document_results(
    status: DocumentStatus | None = None,
    file_type: FileType | None = None,
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
    session: Session = Depends(get_db),
) -> DocumentList:
    return list_documents(
        session,
        status=status,
        file_type=file_type,
        page=page,
        page_size=page_size,
    )


@router.get("/{id}/file")
def get_document_source_file(id: UUID, session: Session = Depends(get_db)) -> StreamingResponse:
    stored_file = get_document_file(session, id)
    if stored_file is None:
        raise HTTPException(status_code=404, detail="Document file not found.")
    path, filename, media_type = stored_file

    def file_chunks():
        with path.open("rb") as source:
            while chunk := source.read(64 * 1024):
                yield chunk

    return StreamingResponse(
        file_chunks(),
        media_type=media_type,
        headers={"Content-Disposition": f"attachment; filename*=utf-8''{quote(filename)}"},
    )


@router.get("/{id}", response_model=DocumentOut)
def get_document(id: UUID, session: Session = Depends(get_db)) -> DocumentOut:
    document = fetch_document(session, id)
    if document is None:
        raise HTTPException(status_code=404, detail="Document not found.")
    return document
