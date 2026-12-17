"""Small orchestration boundary between the PDF processor and extractor."""

from dataclasses import dataclass, field
from pathlib import Path
from uuid import UUID

from sqlalchemy import text

from backend.app.db import engine
from backend.app.schemas.contracts import (
    ExtractedInvoice,
    ExtractionResult,
    Extractor,
    PageContent,
    Processor,
    Validator,
    ValidationIssue,
)
from backend.app.services.persistence import persist_results
from backend.app.validation.validator import InvoiceValidator


@dataclass(frozen=True)
class PipelineResult:
    pages: list[PageContent]
    extraction: ExtractionResult
    validation_issues: list[list[ValidationIssue]] = field(default_factory=list)


class DocumentPipeline:
    def __init__(
        self,
        processor: Processor,
        extractor: Extractor,
        validator: Validator | None = None,
    ) -> None:
        self.processor = processor
        self.extractor = extractor
        self.validator = validator or InvoiceValidator()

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
        return PipelineResult(
            pages=pages,
            extraction=extraction,
            validation_issues=validation_issues,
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
            job_id=job_id,
            worker_id=worker_id,
        )

    def run(self, document_id: UUID) -> PipelineResult:
        result = self.extract_document(document_id)
        self.persist_result(document_id, result)
        return result
