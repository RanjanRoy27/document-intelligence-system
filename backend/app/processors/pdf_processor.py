"""Extract searchable PDF text, OCR image content, and parse spreadsheets."""

from __future__ import annotations

import csv
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
import shutil
from typing import Iterable

import pymupdf

from backend.app.schemas.contracts import CorruptFileError, ExtractionMethod, FileType, PageContent

ROWS_PER_PAGE = 200
OCR_LANGUAGE = "eng"
OCR_DPI = 300


class PdfProcessor:
    """S0 document processor; the historical class name remains a public import."""

    def process(self, path: Path) -> list[PageContent]:
        suffix = path.suffix.lower()
        if suffix == ".pdf":
            return self._process_pdf(path)
        if suffix in {".jpg", ".jpeg", ".png", ".tif", ".tiff"}:
            return self._process_image(path)
        if suffix == ".xlsx":
            return self._process_xlsx(path)
        if suffix == ".xls":
            return self._process_xls(path)
        if suffix == ".csv":
            return self._process_csv(path)
        raise CorruptFileError(f"unsupported stored document type: {path.suffix.lower()}")

    def inspect(self, path: Path, file_type: FileType) -> int:
        """Validate a container before enqueueing without running OCR in the API process."""
        if file_type in {FileType.PDF, FileType.JPG, FileType.PNG, FileType.TIFF}:
            try:
                document = pymupdf.open(path)
            except Exception as exc:
                raise CorruptFileError(f"unable to read document: {path.name}") from exc
            try:
                if file_type is FileType.PDF and not document.is_pdf:
                    raise CorruptFileError(f"file is not a PDF: {path.name}")
                if document.needs_pass:
                    raise CorruptFileError(f"encrypted document cannot be read: {path.name}")
                page_count = len(document)
                if page_count < 1:
                    raise CorruptFileError(f"document contains no pages: {path.name}")
                return page_count
            finally:
                document.close()

        try:
            if file_type is FileType.XLSX:
                from openpyxl import load_workbook

                with path.open("rb") as stream:
                    workbook = load_workbook(stream, read_only=True, data_only=True)
                try:
                    if not workbook.worksheets:
                        raise CorruptFileError(f"workbook contains no worksheets: {path.name}")
                    return len(workbook.worksheets)
                finally:
                    workbook.close()
            if file_type is FileType.XLS:
                import xlrd

                workbook = xlrd.open_workbook(path, on_demand=True)
                try:
                    if workbook.nsheets < 1:
                        raise CorruptFileError(f"workbook contains no worksheets: {path.name}")
                    return workbook.nsheets
                finally:
                    workbook.release_resources()
            if file_type is FileType.CSV:
                with path.open("r", encoding="utf-8-sig", newline="") as stream:
                    reader = csv.reader(stream, strict=True)
                    for _row in reader:
                        pass
                return 1
        except CorruptFileError:
            raise
        except Exception as exc:
            raise CorruptFileError(f"unable to read document: {path.name}") from exc
        raise CorruptFileError(f"unsupported stored document type: {file_type.value}")

    def _process_pdf(self, path: Path) -> list[PageContent]:
        document = self._open_image_or_pdf(path)
        try:
            if not document.is_pdf:
                raise CorruptFileError(f"file is not a PDF: {path.name}")
            if document.needs_pass:
                raise CorruptFileError(f"encrypted PDF cannot be read: {path.name}")
            pages: list[PageContent] = []
            for page_number, page in enumerate(document, start=1):
                try:
                    text = page.get_text("text")
                except Exception as exc:
                    raise CorruptFileError(f"unable to read PDF page: {path.name}") from exc
                method = ExtractionMethod.DIGITAL
                if not text.strip():
                    text = self._ocr_page(page, path)
                    method = ExtractionMethod.OCR
                pages.append(
                    PageContent(page_number=page_number, text=text, method=method)
                )
            return pages
        finally:
            document.close()

    def _process_image(self, path: Path) -> list[PageContent]:
        document = self._open_image_or_pdf(path)
        try:
            if document.needs_pass:
                raise CorruptFileError(f"encrypted image document cannot be read: {path.name}")
            return [
                PageContent(
                    page_number=page_number,
                    text=self._ocr_page(page, path),
                    method=ExtractionMethod.OCR,
                )
                for page_number, page in enumerate(document, start=1)
            ]
        finally:
            document.close()

    @staticmethod
    def _open_image_or_pdf(path: Path):
        try:
            return pymupdf.open(path)
        except Exception as exc:
            raise CorruptFileError(f"unable to read document: {path.name}") from exc

    @staticmethod
    def _ocr_page(page, path: Path) -> str:
        if shutil.which("tesseract") is None:
            raise RuntimeError(
                "Tesseract OCR is not installed; install tesseract-ocr and its language data"
            )
        try:
            text_page = page.get_textpage_ocr(
                language=OCR_LANGUAGE,
                dpi=OCR_DPI,
                full=True,
            )
            return page.get_text("text", textpage=text_page)
        except Exception as exc:
            raise RuntimeError(f"OCR failed for {path.name}") from exc

    def _process_xlsx(self, path: Path) -> list[PageContent]:
        try:
            from openpyxl import load_workbook

            workbook = load_workbook(path, read_only=True, data_only=True)
            pages: list[PageContent] = []
            page_number = 1
            try:
                for worksheet in workbook.worksheets:
                    chunk: list[str] = []
                    chunk_start = 1
                    last_row = 0
                    for row_number, row in enumerate(worksheet.iter_rows(values_only=True), start=1):
                        if not chunk:
                            chunk_start = row_number
                        chunk.append(_format_row(row))
                        last_row = row_number
                        if len(chunk) >= ROWS_PER_PAGE:
                            pages.append(
                                PageContent(
                                    page_number=page_number,
                                    text="\n".join(chunk),
                                    method=ExtractionMethod.SPREADSHEET,
                                    sheet_name=worksheet.title,
                                    row_start=chunk_start,
                                    row_end=last_row,
                                )
                            )
                            page_number += 1
                            chunk = []
                    if chunk:
                        pages.append(
                            PageContent(
                                page_number=page_number,
                                text="\n".join(chunk),
                                method=ExtractionMethod.SPREADSHEET,
                                sheet_name=worksheet.title,
                                row_start=chunk_start,
                                row_end=last_row,
                            )
                        )
                        page_number += 1
                    elif last_row == 0:
                        pages.append(
                            PageContent(
                                page_number=page_number,
                                text="",
                                method=ExtractionMethod.SPREADSHEET,
                                sheet_name=worksheet.title,
                                row_start=1,
                                row_end=1,
                            )
                        )
                        page_number += 1
            finally:
                workbook.close()
            if not pages:
                raise CorruptFileError(f"workbook contains no worksheets: {path.name}")
            return pages
        except CorruptFileError:
            raise
        except Exception as exc:
            raise CorruptFileError(f"unable to read XLSX workbook: {path.name}") from exc

    def _process_xls(self, path: Path) -> list[PageContent]:
        try:
            import xlrd

            workbook = xlrd.open_workbook(path, on_demand=True)
            pages: list[PageContent] = []
            page_number = 1
            try:
                for worksheet in workbook.sheets():
                    chunk: list[str] = []
                    chunk_start = 1
                    last_row = 0
                    for row_index in range(worksheet.nrows):
                        row_number = row_index + 1
                        if not chunk:
                            chunk_start = row_number
                        values = [
                            _format_xls_cell(worksheet.cell(row_index, column), workbook.datemode, xlrd)
                            for column in range(worksheet.ncols)
                        ]
                        chunk.append(_format_row(values))
                        last_row = row_number
                        if len(chunk) >= ROWS_PER_PAGE:
                            pages.append(
                                PageContent(
                                    page_number=page_number,
                                    text="\n".join(chunk),
                                    method=ExtractionMethod.SPREADSHEET,
                                    sheet_name=worksheet.name,
                                    row_start=chunk_start,
                                    row_end=last_row,
                                )
                            )
                            page_number += 1
                            chunk = []
                    if chunk:
                        pages.append(
                            PageContent(
                                page_number=page_number,
                                text="\n".join(chunk),
                                method=ExtractionMethod.SPREADSHEET,
                                sheet_name=worksheet.name,
                                row_start=chunk_start,
                                row_end=last_row,
                            )
                        )
                        page_number += 1
                    elif worksheet.nrows == 0:
                        pages.append(
                            PageContent(
                                page_number=page_number,
                                text="",
                                method=ExtractionMethod.SPREADSHEET,
                                sheet_name=worksheet.name,
                                row_start=1,
                                row_end=1,
                            )
                        )
                        page_number += 1
            finally:
                workbook.release_resources()
            if not pages:
                raise CorruptFileError(f"workbook contains no worksheets: {path.name}")
            return pages
        except CorruptFileError:
            raise
        except Exception as exc:
            raise CorruptFileError(f"unable to read XLS workbook: {path.name}") from exc

    def _process_csv(self, path: Path) -> list[PageContent]:
        try:
            with path.open("r", encoding="utf-8-sig", newline="") as stream:
                sample = stream.read(8192)
                stream.seek(0)
                try:
                    dialect = csv.Sniffer().sniff(sample, delimiters=",;\t|")
                except csv.Error:
                    dialect = csv.excel
                reader = csv.reader(stream, dialect=dialect, strict=True)
                pages: list[PageContent] = []
                chunk: list[str] = []
                chunk_start = 1
                last_row = 0
                page_number = 1
                for row_number, row in enumerate(reader, start=1):
                    if not chunk:
                        chunk_start = row_number
                    chunk.append(_format_row(row))
                    last_row = row_number
                    if len(chunk) >= ROWS_PER_PAGE:
                        pages.append(
                            PageContent(
                                page_number=page_number,
                                text="\n".join(chunk),
                                method=ExtractionMethod.SPREADSHEET,
                                row_start=chunk_start,
                                row_end=last_row,
                            )
                        )
                        page_number += 1
                        chunk = []
                if chunk:
                    pages.append(
                        PageContent(
                            page_number=page_number,
                            text="\n".join(chunk),
                            method=ExtractionMethod.SPREADSHEET,
                            row_start=chunk_start,
                            row_end=last_row,
                        )
                    )
            if not pages:
                raise CorruptFileError(f"CSV contains no rows: {path.name}")
            return pages
        except CorruptFileError:
            raise
        except Exception as exc:
            raise CorruptFileError(f"unable to read CSV file: {path.name}") from exc


def _format_row(values: Iterable[object]) -> str:
    return "\t".join(_format_cell(value) for value in values)


def _format_cell(value: object) -> str:
    if value is None:
        return ""
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, Decimal):
        text = format(value, "f")
    elif isinstance(value, float):
        text = format(Decimal(str(value)), "f")
    else:
        text = str(value)
    return text.replace("\\", "\\\\").replace("\t", "\\t").replace("\r", "\\r").replace("\n", "\\n")


def _format_xls_cell(cell, datemode: int, xlrd_module) -> object:
    if cell.ctype in {xlrd_module.XL_CELL_EMPTY, xlrd_module.XL_CELL_BLANK}:
        return None
    if cell.ctype == xlrd_module.XL_CELL_DATE:
        return xlrd_module.xldate_as_datetime(cell.value, datemode)
    if cell.ctype == xlrd_module.XL_CELL_ERROR:
        return ""
    return cell.value
