"""Job status retrieval route."""

from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from backend.app.db import get_db
from backend.app.queue.pg_queue import PostgresJobQueue
from backend.app.schemas.contracts import InvalidTransition, JobOut
from backend.app.services.results import get_job as fetch_job

router = APIRouter(prefix="/api/v1/jobs", tags=["jobs"])


@router.get("/{id}", response_model=JobOut)
def get_job(id: UUID, session: Session = Depends(get_db)) -> JobOut:
    job = fetch_job(session, id)
    if job is None:
        raise HTTPException(status_code=404, detail="Job not found.")
    return job


@router.post("/{id}/retry", status_code=202, response_model=JobOut)
def retry_job(id: UUID, session: Session = Depends(get_db)) -> JobOut:
    queue = PostgresJobQueue(session.get_bind())
    try:
        queue.retry(id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="Job not found.") from exc
    except InvalidTransition as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    job = fetch_job(session, id)
    if job is None:
        raise HTTPException(status_code=404, detail="Job not found.")
    return job
