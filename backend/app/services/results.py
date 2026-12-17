"""Document and invoice result queries shared by retrieval and search routes."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from pathlib import Path
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.orm import Session

from backend.app.config import settings
from backend.app.schemas.contracts import (
    CorrectionOut,
    DocumentList,
    DocumentOut,
    DocumentStatus,
    FileType,
    InvoiceList,
    InvoiceOut,
    InvoiceStatus,
    JobOut,
    JobStatus,
    ValidationIssueOut,
)


@dataclass(frozen=True)
class InvoiceFilters:
    supplier: str | None = None
    invoice_number: str | None = None
    currency: str | None = None
    status: InvoiceStatus | None = None
    needs_review: bool | None = None
    date_from: date | None = None
    date_to: date | None = None
    document_id: UUID | None = None


def invoice_filter_sql(alias: str, filters: InvoiceFilters) -> tuple[str, dict[str, object]]:
    clauses: list[str] = []
    parameters: dict[str, object] = {}
    if filters.supplier is not None:
        clauses.append(f"lower({alias}.supplier_name) = lower(:supplier)")
        parameters["supplier"] = filters.supplier
    if filters.invoice_number is not None:
        clauses.append(f"lower({alias}.invoice_number) = lower(:invoice_number)")
        parameters["invoice_number"] = filters.invoice_number
    if filters.currency is not None:
        clauses.append(f"{alias}.currency = :currency")
        parameters["currency"] = filters.currency.upper()
    if filters.status is not None:
        clauses.append(f"{alias}.status = :invoice_status")
        parameters["invoice_status"] = filters.status.value
    if filters.needs_review is not None:
        clauses.append(f"{alias}.needs_review = :needs_review")
        parameters["needs_review"] = filters.needs_review
    if filters.date_from is not None:
        clauses.append(f"{alias}.invoice_date >= :date_from")
        parameters["date_from"] = filters.date_from
    if filters.date_to is not None:
        clauses.append(f"{alias}.invoice_date <= :date_to")
        parameters["date_to"] = filters.date_to
    if filters.document_id is not None:
        clauses.append(f"{alias}.document_id = :document_id")
        parameters["document_id"] = filters.document_id
    return (" AND ".join(clauses) if clauses else "TRUE", parameters)


def get_document(session: Session, document_id: UUID) -> DocumentOut | None:
    row = session.execute(
        text(
            "SELECT id, filename, file_type, size_bytes, sha256, status, reject_reason, "
            "duplicate_of, page_count, uploaded_at FROM documents WHERE id = :document_id"
        ),
        {"document_id": document_id},
    ).mappings().one_or_none()
    if row is None:
        return None

    job_row = session.execute(
        text(
            "SELECT id, document_id, status, attempts, max_attempts, error, "
            "checkpoint AS progress, created_at, started_at, finished_at "
            "FROM processing_jobs WHERE document_id = :document_id "
            "ORDER BY created_at DESC, id DESC LIMIT 1"
        ),
        {"document_id": document_id},
    ).mappings().one_or_none()
    invoice_ids = session.execute(
        text("SELECT id FROM invoices WHERE document_id = :document_id ORDER BY seq, id"),
        {"document_id": document_id},
    ).scalars().all()
    return DocumentOut(
        id=row["id"],
        filename=row["filename"],
        file_type=FileType(row["file_type"]) if row["file_type"] else None,
        size_bytes=row["size_bytes"],
        sha256=row["sha256"].strip(),
        status=DocumentStatus(row["status"]),
        reject_reason=row["reject_reason"],
        duplicate_of=row["duplicate_of"],
        page_count=row["page_count"],
        uploaded_at=row["uploaded_at"],
        latest_job=JobOut.model_validate(dict(job_row)) if job_row is not None else None,
        invoice_ids=invoice_ids,
    )


def get_job(session: Session, job_id: UUID) -> JobOut | None:
    row = session.execute(
        text(
            "SELECT id, document_id, status, attempts, max_attempts, error, "
            "checkpoint AS progress, created_at, started_at, finished_at "
            "FROM processing_jobs WHERE id = :job_id"
        ),
        {"job_id": job_id},
    ).mappings().one_or_none()
    if row is None:
        return None
    return JobOut(
        id=row["id"],
        document_id=row["document_id"],
        status=JobStatus(row["status"]),
        attempts=row["attempts"],
        max_attempts=row["max_attempts"],
        error=row["error"],
        progress=row["progress"],
        created_at=row["created_at"],
        started_at=row["started_at"],
        finished_at=row["finished_at"],
    )


def list_documents(
    session: Session,
    *,
    status: DocumentStatus | None,
    file_type: FileType | None,
    page: int,
    page_size: int,
) -> DocumentList:
    clauses: list[str] = []
    parameters: dict[str, object] = {}
    if status is not None:
        clauses.append("status = :status")
        parameters["status"] = status.value
    if file_type is not None:
        clauses.append("file_type = :file_type")
        parameters["file_type"] = file_type.value
    where = " AND ".join(clauses) if clauses else "TRUE"
    total = session.execute(
        text(f"SELECT count(*) FROM documents WHERE {where}"),
        parameters,
    ).scalar_one()
    rows = session.execute(
        text(
            "SELECT id FROM documents "
            f"WHERE {where} ORDER BY uploaded_at DESC, id DESC "
            "LIMIT :limit OFFSET :offset"
        ),
        {**parameters, "limit": page_size, "offset": (page - 1) * page_size},
    ).scalars().all()
    return DocumentList(
        page=page,
        page_size=page_size,
        total=total,
        items=[document for document_id in rows if (document := get_document(session, document_id))],
    )


def get_invoice(session: Session, invoice_id: UUID) -> InvoiceOut | None:
    row = session.execute(
        text(
            "SELECT id, document_id, invoice_number, invoice_date, supplier_name, customer_name, "
            "subtotal, tax, total, currency, evidence, uncertain_fields, page_start, page_end, "
            "status, needs_review, prompt_version, created_at, updated_at "
            "FROM invoices WHERE id = :invoice_id"
        ),
        {"invoice_id": invoice_id},
    ).mappings().one_or_none()
    if row is None:
        return None
    line_items = session.execute(
        text(
            "SELECT line_no, description, quantity, unit_price, amount "
            "FROM invoice_line_items WHERE invoice_id = :invoice_id ORDER BY line_no"
        ),
        {"invoice_id": invoice_id},
    ).mappings().all()
    issues = session.execute(
        text(
            "SELECT id, rule_id, severity, field, message, expected, actual, triggers_review "
            "FROM validation_issues WHERE invoice_id = :invoice_id ORDER BY created_at, id"
        ),
        {"invoice_id": invoice_id},
    ).mappings().all()
    corrections = session.execute(
        text(
            "SELECT id, field, old_value, new_value, reason, corrected_at, source "
            "FROM invoice_corrections WHERE invoice_id = :invoice_id ORDER BY corrected_at, id"
        ),
        {"invoice_id": invoice_id},
    ).mappings().all()
    return InvoiceOut(
        **dict(row),
        line_items=[dict(item) for item in line_items],
        issues=[ValidationIssueOut.model_validate(dict(issue)) for issue in issues],
        corrections=[CorrectionOut.model_validate(dict(correction)) for correction in corrections],
    )


def list_invoices(
    session: Session,
    *,
    filters: InvoiceFilters,
    page: int,
    page_size: int,
) -> InvoiceList:
    where, parameters = invoice_filter_sql("i", filters)
    total = session.execute(
        text(f"SELECT count(*) FROM invoices i WHERE {where}"),
        parameters,
    ).scalar_one()
    invoice_ids = session.execute(
        text(
            "SELECT i.id FROM invoices i "
            f"WHERE {where} ORDER BY i.invoice_date DESC NULLS LAST, i.created_at DESC, i.id "
            "LIMIT :limit OFFSET :offset"
        ),
        {**parameters, "limit": page_size, "offset": (page - 1) * page_size},
    ).scalars().all()
    return InvoiceList(
        page=page,
        page_size=page_size,
        total=total,
        items=[invoice for invoice_id in invoice_ids if (invoice := get_invoice(session, invoice_id))],
    )


def get_document_file(
    session: Session, document_id: UUID
) -> tuple[Path, str, str] | None:
    row = session.execute(
        text(
            "SELECT storage_path, filename, file_type FROM documents WHERE id = :document_id"
        ),
        {"document_id": document_id},
    ).mappings().one_or_none()
    if row is None or row["file_type"] is None:
        return None

    upload_root = Path(settings.upload_dir).resolve()
    stored_path = Path(row["storage_path"]).resolve()
    if not stored_path.is_relative_to(upload_root) or not stored_path.is_file():
        return None
    media_types = {
        FileType.PDF: "application/pdf",
        FileType.JPG: "image/jpeg",
        FileType.PNG: "image/png",
        FileType.TIFF: "image/tiff",
        FileType.XLSX: "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        FileType.XLS: "application/vnd.ms-excel",
        FileType.CSV: "text/csv",
    }
    return stored_path, row["filename"], media_types[FileType(row["file_type"])]
