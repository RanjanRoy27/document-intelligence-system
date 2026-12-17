"""
CONTRACTS — single source of truth for data shapes.

Rules (enforced by scripts/check_contracts.py):
  * Money is Decimal. Never float. JSON carries money as a string ("1150.00").
  * Dates are ISO-8601 (YYYY-MM-DD). Ids are UUID strings.
  * Extraction models forbid unknown fields (extra="forbid") so the LLM can't invent keys.
  * A missing value is None, never a guess. Uncertainty is flagged, not hidden.
Changing this file is a contract change: commit it separately with prefix `contract:`.
"""
from __future__ import annotations

import re
from datetime import date, datetime
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from enum import Enum
from pathlib import Path
from typing import Any, Literal, Optional, Protocol, runtime_checkable
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

# --------------------------------------------------------------------------- #
# Enums (values must match CHECK constraints in backend/db/schema.sql)
# --------------------------------------------------------------------------- #


class FileType(str, Enum):
    PDF = "pdf"
    JPG = "jpg"
    PNG = "png"
    TIFF = "tiff"
    XLSX = "xlsx"
    XLS = "xls"
    CSV = "csv"


class DocumentStatus(str, Enum):
    QUEUED = "queued"
    PROCESSING = "processing"
    PROCESSED = "processed"
    FAILED = "failed"
    REJECTED = "rejected"  # never entered the pipeline (bad type, corrupt, too big)


class JobStatus(str, Enum):
    QUEUED = "queued"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"


class InvoiceStatus(str, Enum):
    EXTRACTED = "extracted"        # validated, nothing flagged
    NEEDS_REVIEW = "needs_review"  # at least one issue with triggers_review
    CORRECTED = "corrected"        # a human edited it and it re-validated clean


class Severity(str, Enum):
    INFO = "info"
    WARNING = "warning"
    ERROR = "error"


class ExtractionMethod(str, Enum):
    DIGITAL = "digital"          # text layer read directly
    OCR = "ocr"                  # Tesseract on a rasterised page / image
    SPREADSHEET = "spreadsheet"  # xlsx / xls / csv parser


class SearchMode(str, Enum):
    KEYWORD = "keyword"
    SEMANTIC = "semantic"
    HYBRID = "hybrid"


# --------------------------------------------------------------------------- #
# Job state machine
# --------------------------------------------------------------------------- #

# queued -> running            worker claims job
# running -> succeeded         pipeline finished
# running -> failed            attempts exhausted or non-retryable error
# running -> queued            transient error, automatic retry with backoff (attempts < max)
# failed  -> queued            manual reprocess via POST /jobs/{id}/retry
ALLOWED_TRANSITIONS: dict[JobStatus, frozenset[JobStatus]] = {
    JobStatus.QUEUED: frozenset({JobStatus.RUNNING}),
    JobStatus.RUNNING: frozenset({JobStatus.SUCCEEDED, JobStatus.FAILED, JobStatus.QUEUED}),
    JobStatus.SUCCEEDED: frozenset(),
    JobStatus.FAILED: frozenset({JobStatus.QUEUED}),
}


# Crash recovery (lease): a worker heartbeats `locked_at` while it works. A `running` job whose
# locked_at is older than JOB_LEASE_SECONDS is considered abandoned and is reaped by JobQueue.reap_expired().
JOB_LEASE_SECONDS = 300
JOB_HEARTBEAT_SECONDS = 60


class InvalidTransition(ValueError):
    pass


def assert_transition(current: JobStatus, new: JobStatus) -> None:
    if new not in ALLOWED_TRANSITIONS[current]:
        raise InvalidTransition(f"illegal job transition {current.value} -> {new.value}")


# --------------------------------------------------------------------------- #
# Extraction models (what the LLM is asked to return; strict)
# --------------------------------------------------------------------------- #

_CURRENCY_RE = re.compile(r"^[A-Z]{3}$")
MONEY_FIELDS = ("subtotal", "tax", "total", "quantity", "unit_price", "amount")


MONEY_MAX_ABS = Decimal("1e14")   # NUMERIC(18,4) holds < 10^14; larger values are rejected, not truncated
MONEY_PLACES = Decimal("0.0001")


def _to_decimal(v: Any) -> Any:
    """Accept str/int/float from JSON/LLM, return Decimal. Floats go via str() to avoid binary noise.
    Precision policy (matches NUMERIC(18,4)): more than 4 decimal places -> rounded half-up to 4;
    |value| >= 1e14 -> rejected. Values with <= 4 places are left exactly as given."""
    if v is None:
        return v
    if isinstance(v, bool):
        raise ValueError("boolean is not a number")
    if isinstance(v, Decimal):
        d = v
    elif isinstance(v, (int, float, str)):
        try:
            d = Decimal(str(v).strip().replace(",", ""))
        except InvalidOperation as e:
            raise ValueError(f"not a number: {v!r}") from e
    else:
        raise ValueError(f"unsupported numeric type: {type(v).__name__}")
    if not d.is_finite():
        raise ValueError("number must be finite")
    if abs(d) >= MONEY_MAX_ABS:
        raise ValueError("number too large for NUMERIC(18,4)")
    if d.as_tuple().exponent < -4:
        d = d.quantize(MONEY_PLACES, rounding=ROUND_HALF_UP)
    return d


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class FieldEvidence(_Strict):
    """Source evidence; superseded records remain as extraction history after correction."""

    field: str = Field(description="invoice field name, or 'line_items[2].amount' style path")
    value: Optional[str] = Field(default=None, description="value as written in the source")
    source_snippet: str = Field(description="verbatim text from the source supporting the value")
    page: Optional[int] = Field(default=None, ge=1, description="1-based PDF page / image number / sheet index")
    sheet: Optional[str] = None
    row: Optional[int] = Field(default=None, ge=1)
    superseded: bool = Field(
        default=False,
        description="true when a later user correction means this evidence no longer supports the current value",
    )


class LineItem(_Strict):
    line_no: int = Field(ge=1)
    description: Optional[str] = None
    quantity: Optional[Decimal] = None
    unit_price: Optional[Decimal] = None
    amount: Optional[Decimal] = None

    _money = field_validator("quantity", "unit_price", "amount", mode="before")(_to_decimal)


class ExtractedInvoice(_Strict):
    invoice_number: Optional[str] = None
    invoice_date: Optional[date] = Field(default=None, description="ISO date; null if absent or unparseable")
    supplier_name: Optional[str] = None
    customer_name: Optional[str] = None
    subtotal: Optional[Decimal] = None
    tax: Optional[Decimal] = None
    total: Optional[Decimal] = None
    currency: Optional[str] = Field(
        default=None,
        description="3-letter code as written; FORMAT-checked only. Membership in docs/validation_rules.yaml "
        "allowed_currencies is rule V019 (flag for review), never a model rejection.",
    )
    line_items: list[LineItem] = Field(default_factory=list)
    evidence: list[FieldEvidence] = Field(default_factory=list)
    uncertain_fields: list[str] = Field(
        default_factory=list, description="fields the extractor is unsure about; triggers review (V017)"
    )
    page_start: Optional[int] = Field(default=None, ge=1, description="first source page of this invoice")
    page_end: Optional[int] = Field(default=None, ge=1, description="last source page of this invoice")

    _money = field_validator("subtotal", "tax", "total", mode="before")(_to_decimal)

    @field_validator("currency")
    @classmethod
    def _currency_iso(cls, v: Optional[str]) -> Optional[str]:
        if v is None:
            return v
        v = v.upper()
        if not _CURRENCY_RE.match(v):
            raise ValueError("currency must be a 3-letter ISO 4217 code")
        return v


class ExtractionResult(_Strict):
    """Whole-document output of the Extractor: one entry per invoice found (segmentation)."""

    invoices: list[ExtractedInvoice] = Field(default_factory=list)
    prompt_version: str
    model: str


# --------------------------------------------------------------------------- #
# Pipeline interfaces (implementations live in backend/app/{processors,extraction,validation,queue})
# --------------------------------------------------------------------------- #


class PageContent(_Strict):
    page_number: int = Field(ge=1, description="1-based page, image index (1), or sheet index")
    text: str
    method: ExtractionMethod
    sheet_name: Optional[str] = None
    row_start: Optional[int] = Field(default=None, ge=1)
    row_end: Optional[int] = Field(default=None, ge=1)
    warnings: list[str] = Field(default_factory=list, description="e.g. 'low_ocr_quality'")


class ValidationIssue(_Strict):
    rule_id: str = Field(pattern=r"^V\d{3}$")
    severity: Severity
    field: Optional[str] = None
    message: str
    expected: Optional[str] = None
    actual: Optional[str] = None
    triggers_review: bool


@runtime_checkable
class Processor(Protocol):
    """Turns one file into pages. Raises CorruptFileError for unreadable input. No LLM calls."""

    def process(self, path: Path) -> list[PageContent]: ...


@runtime_checkable
class Extractor(Protocol):
    """Pages in, invoices out. Must not invent values; must attach evidence."""

    def extract(self, pages: list[PageContent]) -> ExtractionResult: ...


@runtime_checkable
class Validator(Protocol):
    """Pure, deterministic, Decimal-only. `existing` = already-stored invoices for duplicate checks."""

    def run(self, invoice: ExtractedInvoice, existing: list[ExtractedInvoice]) -> list[ValidationIssue]: ...


@runtime_checkable
class JobQueue(Protocol):
    """Postgres-backed (SELECT ... FOR UPDATE SKIP LOCKED). All transitions go through assert_transition."""

    def enqueue(self, document_id: UUID) -> UUID: ...
    def claim(self, worker_id: str) -> Optional["JobOut"]: ...  # queued -> running; attempts += 1; sets locked_by/locked_at
    def heartbeat(self, job_id: UUID, worker_id: str) -> None: ...  # raises LeaseLostError
    def complete(self, job_id: UUID, worker_id: str, checkpoint: Optional[dict[str, Any]] = None) -> None: ...  # raises LeaseLostError
    def fail(self, job_id: UUID, worker_id: str, error: str, retryable: bool) -> None: ...  # raises LeaseLostError
    def retry(self, job_id: UUID) -> None: ...  # failed -> queued (manual)
    def reap_expired(self, lease_seconds: int = JOB_LEASE_SECONDS) -> int:
        """running jobs with locked_at older than the lease: -> queued if attempts < max_attempts,
        else -> failed with error 'lease expired'. Returns number reaped. Workers call this on every poll loop."""
        ...


class CorruptFileError(Exception):
    pass


class LeaseLostError(Exception):
    """Worker no longer owns the job (reaped, reclaimed, finished, or never owned)."""


# --------------------------------------------------------------------------- #
# API models (responses and requests). Money serialises as string.
# --------------------------------------------------------------------------- #


class _Out(BaseModel):
    model_config = ConfigDict(from_attributes=True)


class ErrorBody(BaseModel):
    code: str = Field(description="machine code, e.g. 'unsupported_file_type', 'not_found', 'invalid_transition'")
    message: str
    details: Optional[dict[str, Any]] = None


class ErrorResponse(BaseModel):
    error: ErrorBody


class Page(BaseModel):
    page: int = Field(default=1, ge=1)
    page_size: int = Field(default=20, ge=1, le=100)
    total: int = Field(default=0, ge=0)


class JobOut(_Out):
    id: UUID
    document_id: UUID
    status: JobStatus
    attempts: int
    max_attempts: int
    error: Optional[str] = None
    progress: Optional[dict[str, Any]] = Field(
        default=None, description="e.g. {'stage':'extracting','batches_done':3,'batches_total':10}"
    )
    created_at: datetime
    started_at: Optional[datetime] = None
    finished_at: Optional[datetime] = None


class DocumentOut(_Out):
    id: UUID
    filename: str
    file_type: Optional[FileType] = None
    size_bytes: int
    sha256: str
    status: DocumentStatus
    reject_reason: Optional[str] = None
    duplicate_of: Optional[UUID] = Field(default=None, description="earlier document with identical sha256")
    page_count: Optional[int] = None
    uploaded_at: datetime
    latest_job: Optional[JobOut] = None
    invoice_ids: list[UUID] = Field(default_factory=list)


class UploadItemResult(BaseModel):
    filename: str
    accepted: bool
    document: Optional[DocumentOut] = None
    job_id: Optional[UUID] = Field(default=None, description="always set when accepted; the id to poll at /jobs/{id}")
    error: Optional[ErrorBody] = None

    @model_validator(mode="after")
    def _consistent(self) -> "UploadItemResult":
        if self.accepted and (self.document is None or self.job_id is None):
            raise ValueError("accepted upload must carry document and job_id")
        if not self.accepted and self.error is None:
            raise ValueError("rejected upload must carry error")
        return self


class UploadResponse(BaseModel):
    """202 Accepted. One entry per file; a bad file never fails the batch."""

    results: list[UploadItemResult]


class DocumentList(Page):
    items: list[DocumentOut]


class ValidationIssueOut(_Out):
    id: UUID
    rule_id: str
    severity: Severity
    field: Optional[str] = None
    message: str
    expected: Optional[str] = None
    actual: Optional[str] = None
    triggers_review: bool


class CorrectionOut(_Out):
    id: UUID
    field: str
    old_value: Optional[str] = None
    new_value: Optional[str] = None
    reason: Optional[str] = None
    corrected_at: datetime
    source: str = "user_correction"


class InvoiceOut(ExtractedInvoice):
    """Extracted fields plus system fields. Reuses ExtractedInvoice so there is one field list."""

    model_config = ConfigDict(extra="forbid", from_attributes=True, str_strip_whitespace=True)

    id: UUID
    document_id: UUID
    status: InvoiceStatus
    needs_review: bool
    issues: list[ValidationIssueOut] = Field(default_factory=list)
    corrections: list[CorrectionOut] = Field(default_factory=list)
    prompt_version: Optional[str] = None
    created_at: datetime
    updated_at: datetime


class InvoiceList(Page):
    items: list[InvoiceOut]


class InvoiceCorrectionRequest(_Strict):
    """PATCH body. Only fields present in the request are changed (use model_fields_set);
    an explicit null clears the field. line_items, if present, replaces the whole list."""

    invoice_number: Optional[str] = None
    invoice_date: Optional[date] = None
    supplier_name: Optional[str] = None
    customer_name: Optional[str] = None
    subtotal: Optional[Decimal] = None
    tax: Optional[Decimal] = None
    total: Optional[Decimal] = None
    currency: Optional[str] = None
    line_items: Optional[list[LineItem]] = None
    reason: Optional[str] = None

    _money = field_validator("subtotal", "tax", "total", mode="before")(_to_decimal)


class SearchHit(BaseModel):
    kind: Literal["invoice", "document"]
    id: UUID
    document_id: UUID
    score: float = Field(description="ranking score only; not money")
    snippet: Optional[str] = None
    invoice: Optional[InvoiceOut] = None


class SearchResponse(Page):
    mode: SearchMode
    items: list[SearchHit]


class HealthOut(BaseModel):
    status: Literal["ok"]
    database: bool
