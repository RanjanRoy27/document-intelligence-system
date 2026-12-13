"""Read text already present in a PDF; this processor never performs OCR."""

from pathlib import Path

import pymupdf

from backend.app.schemas.contracts import CorruptFileError, ExtractionMethod, PageContent


class PdfProcessor:
    def process(self, path: Path) -> list[PageContent]:
        try:
            document = pymupdf.open(path)
        except Exception as exc:
            raise CorruptFileError(f"unable to read PDF: {path.name}") from exc

        try:
            if not document.is_pdf:
                raise CorruptFileError(f"file is not a PDF: {path.name}")
            return [
                PageContent(
                    page_number=page_number,
                    text=page.get_text("text"),
                    method=ExtractionMethod.DIGITAL,
                )
                for page_number, page in enumerate(document, start=1)
            ]
        except CorruptFileError:
            raise
        except Exception as exc:
            raise CorruptFileError(f"unable to read PDF pages: {path.name}") from exc
        finally:
            document.close()
