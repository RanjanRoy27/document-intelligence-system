"""Job status retrieval route."""

from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import text
from sqlalchemy.orm import Session

from backend.app.db import get_db
from backend.app.schemas.contracts import JobOut

router = APIRouter(prefix="/api/v1/jobs", tags=["jobs"])


@router.get("/{id}", response_model=JobOut)
def get_job(id: UUID, session: Session = Depends(get_db)) -> JobOut:
    row = session.execute(
        text(
            "SELECT id, document_id, status, attempts, max_attempts, error, "
            "checkpoint AS progress, created_at, started_at, finished_at "
            "FROM processing_jobs WHERE id = :job_id"
        ),
        {"job_id": id},
    ).mappings().one_or_none()
    if row is None:
        raise HTTPException(status_code=404, detail="Job not found.")
    return JobOut.model_validate(dict(row))
