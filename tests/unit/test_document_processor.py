from __future__ import annotations

from datetime import date
from pathlib import Path
import shutil
import struct

import pymupdf
import pytest
import xlwt
from openpyxl import Workbook

from backend.app.processors.pdf_processor import PdfProcessor, ROWS_PER_PAGE
from backend.app.schemas.contracts import CorruptFileError, ExtractionMethod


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
