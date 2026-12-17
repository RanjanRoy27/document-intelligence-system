from __future__ import annotations

from datetime import date
from pathlib import Path
import shutil
import struct
from types import SimpleNamespace
from unittest.mock import Mock

import pymupdf
import pytest
import xlwt
from openpyxl import Workbook

from backend.app.config import get_settings
from backend.app.processors import pdf_processor
from backend.app.processors.pdf_processor import (
    LOW_OCR_QUALITY_WARNING,
    OCR_CONFIDENCE_UNAVAILABLE_WARNING,
    PdfProcessor,
    ROWS_PER_PAGE,
    _mean_valid_word_confidence,
)
from backend.app.schemas.contracts import CorruptFileError, ExtractionMethod


def test_mean_valid_word_confidence_uses_only_valid_nonempty_word_rows() -> None:
    tsv = (
        "level\tconf\ttext\n"
        "5\t40\tfirst\n"
        "5\t80\tsecond\n"
        "4\t100\tblock\n"
        "5\t-1\tinvalid\n"
        "5\tNaN\tnot-finite\n"
        "5\t101\tout-of-range\n"
        "5\t60\t   \n"
    )

    assert _mean_valid_word_confidence(tsv) == 60
    assert _mean_valid_word_confidence(
        "level\tconf\ttext\n5\t-1\tinvalid\n5\tbad\tinvalid\n"
    ) is None


@pytest.mark.parametrize(
    ("tsv", "expected_warnings"),
    [
        ("level\tconf\ttext\n5\t59.9\tword\n", [LOW_OCR_QUALITY_WARNING]),
        ("level\tconf\ttext\n5\t60\tword\n", []),
        ("level\tconf\ttext\n5\t-1\tword\n", [OCR_CONFIDENCE_UNAVAILABLE_WARNING]),
    ],
)
def test_ocr_page_keeps_text_and_applies_quality_threshold(
    monkeypatch,
    tmp_path: Path,
    tsv: str,
    expected_warnings: list[str],
) -> None:
    monkeypatch.setattr(pdf_processor.shutil, "which", lambda _name: "tesseract")
    page = Mock()
    text_page = object()
    page.get_textpage_ocr.return_value = text_page
    page.get_text.return_value = "best effort OCR text"
    pixmap = Mock()
    pixmap.tobytes.return_value = b"image bytes"
    page.get_pixmap.return_value = pixmap
    monkeypatch.setattr(
        pdf_processor.subprocess,
        "run",
        lambda *_args, **_kwargs: SimpleNamespace(stdout=tsv.encode("utf-8")),
    )

    text, warnings = PdfProcessor(ocr_low_confidence_threshold=60)._ocr_page(
        page, tmp_path / "scanned.pdf"
    )

    assert text == "best effort OCR text"
    assert warnings == expected_warnings


def test_ocr_page_continues_when_confidence_command_fails(
    monkeypatch,
    tmp_path: Path,
) -> None:
    monkeypatch.setattr(pdf_processor.shutil, "which", lambda _name: "tesseract")
    page = Mock()
    page.get_textpage_ocr.return_value = object()
    page.get_text.return_value = "best effort OCR text"
    page.get_pixmap.return_value.tobytes.return_value = b"image bytes"

    def fail_confidence(*_args, **_kwargs):
        raise OSError("injected Tesseract confidence failure")

    monkeypatch.setattr(pdf_processor.subprocess, "run", fail_confidence)

    text, warnings = PdfProcessor()._ocr_page(page, tmp_path / "scanned.pdf")

    assert text == "best effort OCR text"
    assert warnings == [OCR_CONFIDENCE_UNAVAILABLE_WARNING]


def test_ocr_confidence_threshold_is_configurable_and_validated(monkeypatch) -> None:
    monkeypatch.delenv("OCR_LOW_CONFIDENCE_THRESHOLD", raising=False)
    default_settings = get_settings()
    assert default_settings.ocr_low_confidence_threshold == 60
    monkeypatch.setattr(pdf_processor, "settings", default_settings)
    assert PdfProcessor().ocr_low_confidence_threshold == 60

    monkeypatch.setenv("OCR_LOW_CONFIDENCE_THRESHOLD", "72.5")
    configured_settings = get_settings()
    assert configured_settings.ocr_low_confidence_threshold == 72.5
    monkeypatch.setattr(pdf_processor, "settings", configured_settings)
    assert PdfProcessor().ocr_low_confidence_threshold == 72.5

    for invalid_threshold in ("-1", "101", "nan", "not-a-number"):
        monkeypatch.setenv("OCR_LOW_CONFIDENCE_THRESHOLD", invalid_threshold)
        with pytest.raises(ValueError, match="OCR_LOW_CONFIDENCE_THRESHOLD"):
            get_settings()


def _raster_text() -> pymupdf.Pixmap:
    document = pymupdf.open()
    page = document.new_page(width=420, height=160)
    page.insert_text((30, 90), "INVOICE 9876", fontsize=32)
    pixmap = page.get_pixmap(
        matrix=pymupdf.Matrix(2, 2), colorspace=pymupdf.csGRAY, alpha=False
    )
    document.close()
    return pixmap


def _write_tiff(path: Path, pixmap: pymupdf.Pixmap) -> None:
    width, height = pixmap.width, pixmap.height
    pixels = pixmap.samples
    tags = [
        (256, 4, 1, width),
        (257, 4, 1, height),
        (258, 3, 1, 8),
        (259, 3, 1, 1),
        (262, 3, 1, 1),
        (273, 4, 1, 0),
        (274, 3, 1, 1),
        (277, 3, 1, 1),
        (278, 4, 1, height),
        (279, 4, 1, len(pixels)),
        (284, 3, 1, 1),
    ]
    pixel_offset = 8 + 2 + len(tags) * 12 + 4
    tags = [
        (tag, field_type, count, pixel_offset if tag == 273 else value)
        for tag, field_type, count, value in tags
    ]
    ifd = bytearray(struct.pack("<H", len(tags)))
    for tag, field_type, count, value in tags:
        if field_type == 3:
            inline_value = struct.pack("<H", value) + b"\x00\x00"
        else:
            inline_value = struct.pack("<I", value)
        ifd.extend(struct.pack("<HHI", tag, field_type, count))
        ifd.extend(inline_value)
    ifd.extend(struct.pack("<I", 0))
    path.write_bytes(b"II*\x00\x08\x00\x00\x00" + ifd + pixels)


@pytest.mark.skipif(shutil.which("tesseract") is None, reason="Tesseract OCR is not installed")
def test_process_scanned_pdf_ocr_fallback_reads_text(tmp_path: Path) -> None:
    pixmap = _raster_text()
    scanned_pdf = pymupdf.open()
    page = scanned_pdf.new_page(width=420, height=160)
    page.insert_image(page.rect, stream=pixmap.tobytes("png"))
    path = tmp_path / "scanned.pdf"
    scanned_pdf.save(path)
    scanned_pdf.close()

    pages = PdfProcessor().process(path)

    assert len(pages) == 1
    assert pages[0].method is ExtractionMethod.OCR
    assert "9876" in pages[0].text
    assert OCR_CONFIDENCE_UNAVAILABLE_WARNING not in pages[0].warnings


@pytest.mark.skipif(shutil.which("tesseract") is None, reason="Tesseract OCR is not installed")
@pytest.mark.parametrize("extension", ["png", "jpg", "tiff"])
def test_process_images_with_ocr(tmp_path: Path, extension: str) -> None:
    pixmap = _raster_text()
    path = tmp_path / f"invoice.{extension}"
    if extension == "tiff":
        _write_tiff(path, pixmap)
    else:
        path.write_bytes(pixmap.tobytes("png" if extension == "png" else "jpeg"))

    pages = PdfProcessor().process(path)

    assert len(pages) == 1
    assert pages[0].method is ExtractionMethod.OCR
    assert "9876" in pages[0].text
    assert OCR_CONFIDENCE_UNAVAILABLE_WARNING not in pages[0].warnings


def test_process_xlsx_preserves_all_sheets_and_row_ranges(tmp_path: Path) -> None:
    workbook = Workbook()
    first = workbook.active
    first.title = "Invoices"
    first.append(["Invoice", "Total"])
    first.append(["INV-1", 12.5])
    second = workbook.create_sheet("Items")
    second.append(["Description", "Amount"])
    second.append(["Widget", 12.5])
    path = tmp_path / "two-sheets.xlsx"
    workbook.save(path)

    pages = PdfProcessor().process(path)

    assert [page.sheet_name for page in pages] == ["Invoices", "Items"]
    assert [page.page_number for page in pages] == [1, 2]
    assert all(page.method is ExtractionMethod.SPREADSHEET for page in pages)
    assert [(page.row_start, page.row_end) for page in pages] == [(1, 2), (1, 2)]
    assert "INV-1" in pages[0].text and "Widget" in pages[1].text


def test_process_xlsx_chunks_long_worksheet_with_source_rows(tmp_path: Path) -> None:
    workbook = Workbook()
    worksheet = workbook.active
    worksheet.title = "Rows"
    for row_number in range(1, ROWS_PER_PAGE + 2):
        worksheet.append([f"row-{row_number}", row_number])
    path = tmp_path / "long.xlsx"
    workbook.save(path)

    pages = PdfProcessor().process(path)

    assert [(page.row_start, page.row_end) for page in pages] == [
        (1, ROWS_PER_PAGE),
        (ROWS_PER_PAGE + 1, ROWS_PER_PAGE + 1),
    ]
    assert [page.page_number for page in pages] == [1, 2]


def test_process_xls_preserves_sheets_and_rows(tmp_path: Path) -> None:
    workbook = xlwt.Workbook()
    first = workbook.add_sheet("Invoices")
    first.write(0, 0, "Invoice")
    first.write(0, 1, "Date")
    first.write(1, 0, "INV-XLS-1")
    date_style = xlwt.easyxf(num_format_str="YYYY-MM-DD")
    first.write(1, 1, date(2026, 12, 17), date_style)
    second = workbook.add_sheet("Items")
    second.write(0, 0, "Description")
    second.write(1, 0, "Gear")
    path = tmp_path / "two-sheets.xls"
    workbook.save(str(path))

    pages = PdfProcessor().process(path)

    assert [page.sheet_name for page in pages] == ["Invoices", "Items"]
    assert [page.page_number for page in pages] == [1, 2]
    assert all(page.method is ExtractionMethod.SPREADSHEET for page in pages)
    assert "INV-XLS-1" in pages[0].text
    assert "2026-12-17" in pages[0].text
    assert "Gear" in pages[1].text


def test_process_csv_preserves_rows_and_row_ranges(tmp_path: Path) -> None:
    path = tmp_path / "invoice.csv"
    path.write_text("Invoice;Total\nINV-CSV-1;25.75\n", encoding="utf-8")

    pages = PdfProcessor().process(path)

    assert len(pages) == 1
    assert pages[0].method is ExtractionMethod.SPREADSHEET
    assert (pages[0].row_start, pages[0].row_end) == (1, 2)
    assert "INV-CSV-1" in pages[0].text
    assert "25.75" in pages[0].text


def test_corrupt_xlsx_raises_corrupt_file_error(tmp_path: Path) -> None:
    path = tmp_path / "corrupt.xlsx"
    path.write_bytes(b"PK\x03\x04broken workbook")

    with pytest.raises(CorruptFileError):
        PdfProcessor().process(path)
