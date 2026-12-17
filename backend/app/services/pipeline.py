"""Small orchestration boundary between the PDF processor and extractor."""

from dataclasses import dataclass, field
from pathlib import Path
import re
from uuid import UUID

from sqlalchemy import text

from backend.app.db import engine
from backend.app.schemas.contracts import (
    ExtractedInvoice,
    ExtractionMethod,
    ExtractionResult,
    Extractor,
    PageContent,
    Processor,
    Validator,
    ValidationIssue,
)
from backend.app.services.embeddings import Embedder
from backend.app.services.persistence import persist_results
from backend.app.services.search_text import build_search_text
from backend.app.validation.validator import InvoiceValidator

_INVOICE_EVIDENCE_FIELDS = frozenset(
    {
        "invoice_number",
        "invoice_date",
        "supplier_name",
        "customer_name",
        "subtotal",
        "tax",
        "total",
        "currency",
    }
)
_LINE_ITEM_EVIDENCE_FIELD = re.compile(
    r"line_items\[(\d+)\]\.(description|quantity|unit_price|amount)"
)


@dataclass(frozen=True)
class PipelineResult:
    pages: list[PageContent]
    extraction: ExtractionResult
    validation_issues: list[list[ValidationIssue]] = field(default_factory=list)
    embeddings: list[list[float] | None] | None = None


class DocumentPipeline:
    def __init__(
        self,
        processor: Processor,
        extractor: Extractor,
        validator: Validator | None = None,
        embedder: Embedder | None = None,
    ) -> None:
        self.processor = processor
        self.extractor = extractor
        self.validator = validator or InvoiceValidator()
        self.embedder = embedder

    def extract_document(self, document_id: UUID) -> PipelineResult:
        with engine.connect() as connection:
            storage_path = connection.execute(
                text("SELECT storage_path FROM documents WHERE id = :document_id"),
                {"document_id": document_id},
            ).scalar_one_or_none()
        if storage_path is None:
            raise LookupError(f"document {document_id} does not exist")

        pages = self.processor.process(Path(storage_path))
        extraction = self.extractor.extract(pages)
        _apply_ocr_quality_uncertainty(extraction, pages)
        with engine.connect() as connection:
            existing_rows = connection.execute(
                text(
                    "SELECT invoice_number, supplier_name FROM invoices "
                    "WHERE document_id <> :document_id"
                ),
                {"document_id": document_id},
            ).mappings().all()
        existing = [
            ExtractedInvoice(
                invoice_number=row["invoice_number"],
                supplier_name=row["supplier_name"],
            )
            for row in existing_rows
        ]
        validation_issues: list[list[ValidationIssue]] = []
        prior_in_batch: list[ExtractedInvoice] = []
        for invoice in extraction.invoices:
            validation_issues.append(
                self.validator.run(invoice, [*existing, *prior_in_batch])
            )
            prior_in_batch.append(invoice)
        embeddings: list[list[float] | None] = [None] * len(extraction.invoices)
        if self.embedder is not None:
            search_texts = [
                (index, build_search_text(invoice))
                for index, invoice in enumerate(extraction.invoices)
            ]
            non_empty = [(index, text) for index, text in search_texts if text]
            vectors = self.embedder.embed([text for _, text in non_empty])
            if len(vectors) != len(non_empty):
                raise RuntimeError("embedder returned an unexpected number of vectors")
            for (index, _), vector in zip(non_empty, vectors, strict=True):
                embeddings[index] = vector
        return PipelineResult(
            pages=pages,
            extraction=extraction,
            validation_issues=validation_issues,
            embeddings=embeddings,
        )

    @staticmethod
    def persist_result(
        document_id: UUID,
        result: PipelineResult,
        *,
        job_id: UUID | None = None,
        worker_id: str | None = None,
    ) -> None:
        persist_results(
            document_id,
            result.pages,
            result.extraction,
            validation_issues=result.validation_issues,
            embeddings=result.embeddings,
            job_id=job_id,
            worker_id=worker_id,
        )

    def run(self, document_id: UUID) -> PipelineResult:
        result = self.extract_document(document_id)
        self.persist_result(document_id, result)
        return result


def _apply_ocr_quality_uncertainty(
    extraction: ExtractionResult,
    pages: list[PageContent],
) -> None:
    low_quality_pages = {
        page.page_number
        for page in pages
        if page.method is ExtractionMethod.OCR
        and "low_ocr_quality" in page.warnings
    }
    if not low_quality_pages:
        return

    for invoice in extraction.invoices:
        uncertain_fields = set(invoice.uncertain_fields)
        for evidence in invoice.evidence:
            if (
                evidence.superseded
                or evidence.page not in low_quality_pages
                or not evidence.source_snippet.strip()
            ):
                continue
            field = evidence.field
            if field in _INVOICE_EVIDENCE_FIELDS:
                is_present = getattr(invoice, field) is not None
            else:
                line_item_match = _LINE_ITEM_EVIDENCE_FIELD.fullmatch(field)
                if line_item_match is None:
                    continue
                line_index, line_field = line_item_match.groups()
                index = int(line_index)
                is_present = (
                    index < len(invoice.line_items)
                    and getattr(invoice.line_items[index], line_field) is not None
                )
            if is_present and field not in uncertain_fields:
                invoice.uncertain_fields.append(field)
                uncertain_fields.add(field)
