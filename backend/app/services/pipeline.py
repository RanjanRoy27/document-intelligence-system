"""Small orchestration boundary between the PDF processor and extractor."""

from dataclasses import dataclass
from pathlib import Path

from backend.app.schemas.contracts import ExtractionResult, Extractor, PageContent, Processor


@dataclass(frozen=True)
class PipelineResult:
    pages: list[PageContent]
    extraction: ExtractionResult


class DocumentPipeline:
    def __init__(self, processor: Processor, extractor: Extractor) -> None:
        self.processor = processor
        self.extractor = extractor

    def run(self, path: Path) -> PipelineResult:
        pages = self.processor.process(path)
        return PipelineResult(pages=pages, extraction=self.extractor.extract(pages))
