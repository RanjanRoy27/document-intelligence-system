from pathlib import Path

import pymupdf
import pytest

from backend.app.processors.pdf_processor import PdfProcessor
from backend.app.schemas.contracts import CorruptFileError, ExtractionMethod, PageContent


def test_process_returns_two_digital_pages_with_one_based_numbers(tmp_path: Path) -> None:
    pdf_path = tmp_path / "two-pages.pdf"
    document = pymupdf.open()
    first_page = document.new_page()
    first_page.insert_text((72, 72), "First invoice page")
    second_page = document.new_page()
    second_page.insert_text((72, 72), "Second invoice page")
    document.save(pdf_path)
    document.close()

    pages = PdfProcessor().process(pdf_path)

    assert len(pages) == 2
    assert all(isinstance(page, PageContent) for page in pages)
    assert [page.page_number for page in pages] == [1, 2]
    assert [page.method for page in pages] == [ExtractionMethod.DIGITAL] * 2


def test_process_raises_corrupt_file_error_for_corrupt_pdf_bytes(tmp_path: Path) -> None:
    corrupt_pdf = tmp_path / "corrupt.pdf"
    corrupt_pdf.write_bytes(b"not a valid PDF document")

    with pytest.raises(CorruptFileError):
        PdfProcessor().process(corrupt_pdf)
