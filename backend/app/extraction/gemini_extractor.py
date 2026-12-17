"""Gemini structured invoice extraction with Pydantic validation."""

from pathlib import Path
import logging
import time
from typing import Any

from google import genai
from pydantic import BaseModel, ConfigDict, ValidationError

from backend.app.config import settings
from backend.app.schemas.contracts import ExtractionResult, PageContent

logger = logging.getLogger(__name__)

PROMPT_VERSION = "invoice-extraction-v1"
PROMPT_PATH = Path(__file__).resolve().parents[3] / "prompts" / "invoice_extraction.md"

_EVIDENCE_SCHEMA = {
    "type": "object",
    "properties": {
        "field": {"type": "string"},
        "value": {"type": "string"},
        "source_snippet": {"type": "string"},
        "page": {"type": "integer"},
        "sheet": {"type": "string"},
        "row": {"type": "integer"},
    },
    "required": ["field", "source_snippet"],
    "additionalProperties": False,
}
_LINE_ITEM_SCHEMA = {
    "type": "object",
    "properties": {
        "line_no": {"type": "integer"},
        "description": {"type": "string"},
        "quantity": {"type": "string", "description": "Decimal written as a string"},
        "unit_price": {"type": "string", "description": "Decimal written as a string"},
        "amount": {"type": "string", "description": "Decimal written as a string"},
    },
    "required": ["line_no"],
    "additionalProperties": False,
}
_INVOICE_SCHEMA = {
    "type": "object",
    "properties": {
        "invoice_number": {"type": "string"},
        "invoice_date": {"type": "string", "description": "ISO-8601 date YYYY-MM-DD"},
        "supplier_name": {"type": "string"},
        "customer_name": {"type": "string"},
        "subtotal": {"type": "string", "description": "Decimal written as a string"},
        "tax": {"type": "string", "description": "Decimal written as a string"},
        "total": {"type": "string", "description": "Decimal written as a string"},
        "currency": {"type": "string"},
        "line_items": {"type": "array", "items": _LINE_ITEM_SCHEMA},
        "evidence": {"type": "array", "items": _EVIDENCE_SCHEMA},
        "uncertain_fields": {"type": "array", "items": {"type": "string"}},
        "page_start": {"type": "integer"},
        "page_end": {"type": "integer"},
    },
    "required": ["line_items", "evidence", "uncertain_fields"],
    "additionalProperties": False,
}
RESPONSE_SCHEMA = {
    "type": "object",
    "properties": {
        "invoices": {"type": "array", "items": _INVOICE_SCHEMA},
    },
    "required": ["invoices"],
    "additionalProperties": False,
}


class _InvoicePayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    invoices: list[dict[str, Any]]


class GeminiExtractor:
    def __init__(
        self,
        client: Any | None = None,
        model: str | None = None,
        api_key: str | None = None,
        prompt: str | None = None,
    ) -> None:
        self.model = model or settings.gemini_model
        if client is not None:
            self.client = client
        elif api_key:
            self.client = genai.Client(
                api_key=api_key,
                http_options={"retry_options": {"attempts": 1}},
            )
        else:
            self.client = genai.Client(http_options={"retry_options": {"attempts": 1}})
        self.prompt = prompt if prompt is not None else PROMPT_PATH.read_text(encoding="utf-8")

    def extract(self, pages: list[PageContent]) -> ExtractionResult:
        if not pages or not any(page.text.strip() for page in pages):
            return ExtractionResult(invoices=[], prompt_version=PROMPT_VERSION, model=self.model)

        document_text = "\n\n".join(_format_page(page) for page in pages)
        request_text = f"{self.prompt}\n\nDocument text:\n{document_text}"
        last_error: ValidationError | ValueError | None = None

        for attempt in range(2):
            if attempt:
                request_text += (
                    "\n\nYour previous response did not satisfy the requested JSON schema. "
                    "Return corrected JSON only."
                )
            call_started = time.monotonic()
            try:
                response = self.client.interactions.create(
                    model=self.model,
                    input=request_text,
                    response_format={
                        "type": "text",
                        "mime_type": "application/json",
                        "schema": RESPONSE_SCHEMA,
                    },
                    timeout=settings.gemini_timeout_seconds,
                )
            except Exception as exc:
                elapsed = time.monotonic() - call_started
                logger.error(
                    "Gemini call failed model=%s elapsed_seconds=%.3f error_type=%s",
                    self.model,
                    elapsed,
                    type(exc).__name__,
                    exc_info=(
                        RuntimeError,
                        RuntimeError(f"{type(exc).__name__}; error details redacted"),
                        exc.__traceback__,
                    ),
                )
                raise
            else:
                logger.info(
                    "Gemini call completed model=%s elapsed_seconds=%.3f",
                    self.model,
                    time.monotonic() - call_started,
                )
            try:
                payload = _InvoicePayload.model_validate_json(response.output_text)
                result = ExtractionResult(
                    invoices=payload.invoices,
                    prompt_version=PROMPT_VERSION,
                    model=self.model,
                )
                return result
            except (ValidationError, ValueError) as exc:
                last_error = exc

        raise ValueError("Gemini returned invalid invoice JSON after one retry") from last_error


def _format_page(page: PageContent) -> str:
    location = f"Page {page.page_number}"
    if page.sheet_name is not None:
        location += f" | Sheet: {page.sheet_name}"
    if page.row_start is not None or page.row_end is not None:
        location += f" | Rows: {page.row_start or page.row_end}-{page.row_end or page.row_start}"
    return f"--- {location} ---\n{page.text}"
