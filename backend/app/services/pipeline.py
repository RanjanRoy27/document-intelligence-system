"""Small orchestration boundary between the PDF processor and extractor."""

from dataclasses import dataclass
from pathlib import Path
from uuid import UUID

from sqlalchemy import text

from backend.app.db import engine
from backend.app.schemas.contracts import ExtractionResult, Extractor, PageContent, Processor
from backend.app.services.persistence import persist_results


@dataclass(frozen=True)
class PipelineResult:
    pages: list[PageContent]
    extraction: ExtractionResult


class DocumentPipeline:
    def __init__(self, processor: Processor, extractor: Extractor) -> None:
        self.processor = processor
        self.extractor = extractor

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
        return PipelineResult(pages=pages, extraction=extraction)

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
            job_id=job_id,
            worker_id=worker_id,
        )

    def run(self, document_id: UUID) -> PipelineResult:
        result = self.extract_document(document_id)
        self.persist_result(document_id, result)
        return result
