"""Validate and store uploaded S0 PDF documents, then enqueue each atomically."""

from __future__ import annotations

import hashlib
import logging
import tempfile
from pathlib import Path
from uuid import uuid4
import csv
import zipfile

from fastapi import UploadFile
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from backend.app.config import settings
from backend.app.processors.pdf_processor import PdfProcessor
from backend.app.queue.pg_queue import PostgresJobQueue
from backend.app.schemas.contracts import (
    DocumentOut,
    DocumentStatus,
    CorruptFileError,
    ErrorBody,
    FileType,
    UploadItemResult,
)

logger = logging.getLogger(__name__)


def ingest_upload(upload: UploadFile, session: Session) -> UploadItemResult:
    """Process one file independently; return safe per-file errors for expected failures."""
    filename = upload.filename or "unnamed"
    upload_dir = Path(settings.upload_dir)
    temporary_path: Path | None = None
    stored_path: Path | None = None
    transaction_committed = False

    try:
        upload_dir.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(
            mode="wb", prefix=".upload-", suffix=".tmp", dir=upload_dir, delete=False
        ) as temporary_file:
            temporary_path = Path(temporary_file.name)
            digest = hashlib.sha256()
            header = bytearray()
            size_bytes = 0
            upload.file.seek(0)
            while chunk := upload.file.read(64 * 1024):
                size_bytes += len(chunk)
                if size_bytes > settings.max_file_size_bytes:
                    return _rejected(filename, "file_too_large", "File exceeds the upload size limit.")
                if len(header) < 1024:
                    header.extend(chunk[: 1024 - len(header)])
                digest.update(chunk)
                temporary_file.write(chunk)

        try:
            file_type = _detect_file_type(temporary_path, bytes(header))
        except CorruptFileError:
            return _rejected(filename, "corrupt_file", "The file is corrupt or unreadable.")
        if file_type is None:
            return _rejected(
                filename,
                "unsupported_file_type",
                "This file format is not supported.",
            )

        try:
            page_count = PdfProcessor().inspect(temporary_path, file_type)
        except CorruptFileError:
            return _rejected(filename, "corrupt_file", "The file is corrupt or unreadable.")

        document_id = uuid4()
        stored_path = upload_dir / f"{document_id}.{file_type.value}"
        temporary_path.replace(stored_path)
        temporary_path = None

        try:
            with session.begin():
                connection = session.connection()
                document_row = connection.execute(
                    text(
                        "INSERT INTO documents "
                        "(id, filename, file_type, size_bytes, sha256, storage_path, page_count, status) "
                        "VALUES (:id, :filename, :file_type, :size_bytes, :sha256, :storage_path, "
                        ":page_count, 'queued') "
                        "RETURNING id, filename, file_type, size_bytes, sha256, status, "
                        "reject_reason, duplicate_of, page_count, uploaded_at"
                    ),
                    {
                        "id": document_id,
                        "filename": filename,
                        "file_type": file_type.value,
                        "size_bytes": size_bytes,
                        "sha256": digest.hexdigest(),
                        "storage_path": str(stored_path),
                        "page_count": page_count,
                    },
                ).mappings().one()
                job_id = PostgresJobQueue().enqueue(document_id, connection=connection)
                document = DocumentOut(
                    id=document_row["id"],
                    filename=document_row["filename"],
                    file_type=FileType(document_row["file_type"]),
                    size_bytes=document_row["size_bytes"],
                    sha256=document_row["sha256"].strip(),
                    status=DocumentStatus(document_row["status"]),
                    reject_reason=document_row["reject_reason"],
                    duplicate_of=document_row["duplicate_of"],
                    page_count=document_row["page_count"],
                    uploaded_at=document_row["uploaded_at"],
                    invoice_ids=[],
                )
                accepted_result = UploadItemResult(
                    filename=filename,
                    accepted=True,
                    document=document,
                    job_id=job_id,
                )
        except SQLAlchemyError:
            return _rejected(filename, "ingestion_failed", "The file could not be stored.")

        transaction_committed = True
        return accepted_result
    except OSError:
        return _rejected(filename, "storage_error", "The file could not be stored.")
    finally:
        if temporary_path is not None:
            _remove_file(temporary_path)
        if stored_path is not None and not transaction_committed:
            _remove_file(stored_path)


def _remove_file(path: Path) -> None:
    try:
        path.unlink(missing_ok=True)
    except OSError:
        logger.warning("Could not remove temporary upload artifact: %s", path)


def _rejected(filename: str, code: str, message: str) -> UploadItemResult:
    return UploadItemResult(
        filename=filename,
        accepted=False,
        error=ErrorBody(code=code, message=message),
    )


def _detect_file_type(path: Path, header: bytes) -> FileType | None:
    if b"%PDF-" in header[:1024]:
        return FileType.PDF
    if header.startswith(b"\xff\xd8\xff"):
        return FileType.JPG
    if header.startswith(b"\x89PNG\r\n\x1a\n"):
        return FileType.PNG
    if header.startswith((b"II*\x00", b"MM\x00*")):
        return FileType.TIFF
    if header.startswith(b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"):
        return FileType.XLS
    if header.startswith(b"PK\x03\x04"):
        try:
            with zipfile.ZipFile(path) as archive:
                names = set(archive.namelist())
        except (OSError, zipfile.BadZipFile) as exc:
            raise CorruptFileError("corrupt ZIP-based upload") from exc
        if "xl/workbook.xml" in names and "[Content_Types].xml" in names:
            return FileType.XLSX
        if "[Content_Types].xml" in names:
            raise CorruptFileError("corrupt XLSX workbook")
        return None

    try:
        with path.open("r", encoding="utf-8-sig", newline="") as stream:
            sample = stream.read(8192)
            stream.seek(0)
            try:
                csv.Sniffer().sniff(sample, delimiters=",;\t|")
            except csv.Error:
                rows = csv.reader(stream, strict=True)
                sample_rows = list(rows)
                if len(sample_rows) < 2 or any(len(row) != 1 for row in sample_rows):
                    return None
            return FileType.CSV if sample.strip() else None
    except UnicodeDecodeError:
        return None
    except csv.Error as exc:
        raise CorruptFileError("malformed CSV upload") from exc
