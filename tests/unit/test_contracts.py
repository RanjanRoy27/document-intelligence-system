import json
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pymupdf
import pytest
from pydantic import ValidationError

from backend.app.extraction.gemini_extractor import GeminiExtractor, RESPONSE_SCHEMA
from backend.app.processors.pdf_processor import PdfProcessor
from backend.app.schemas.contracts import (
    CorrectionOut,
    CorruptFileError,
    ExtractionMethod,
    ExtractedInvoice,
    FieldEvidence,
    InvoiceCorrectionRequest,
    PageContent,
)
from backend.app.validation.validator import InvoiceValidator

ROOT = Path(__file__).resolve().parents[2]


def test_valid_invoice_example_round_trips_with_decimal_and_date() -> None:
    raw = json.loads((ROOT / "docs/examples/valid/invoice_full.json").read_text(encoding="utf-8"))
    invoice = ExtractedInvoice.model_validate(raw)

    assert str(invoice.subtotal) == "1000.00"
    assert invoice.invoice_date.isoformat() == "2026-11-15"
    assert invoice.evidence[0].field == "invoice_number"


def test_missing_fields_example_round_trips_as_none() -> None:
    raw = json.loads(
        (ROOT / "docs/examples/valid/invoice_missing_fields.json").read_text(encoding="utf-8")
    )
    invoice = ExtractedInvoice.model_validate(raw)

    assert invoice.invoice_number is None
    assert invoice.subtotal is None
    assert str(invoice.total) == "980.5"


def test_money_precision_rounds_half_up_and_rejects_overflow() -> None:
    invoice = ExtractedInvoice.model_validate({"total": "12.34565"})
    assert str(invoice.total) == "12.3457"

    with pytest.raises(ValidationError):
        ExtractedInvoice.model_validate({"total": "100000000000000"})


def test_money_serializes_as_json_string() -> None:
    invoice = ExtractedInvoice.model_validate({"total": "1150.00"})
    assert json.loads(invoice.model_dump_json())["total"] == "1150.00"


def test_legacy_evidence_defaults_to_not_superseded_and_serializes_additively() -> None:
    legacy_evidence = {
        "field": "total",
        "value": "12.30",
        "source_snippet": "Total 12.30",
        "page": 1,
    }

    evidence = FieldEvidence.model_validate(legacy_evidence)

    assert evidence.superseded is False
    assert evidence.model_dump(mode="json")["superseded"] is False
    assert FieldEvidence(**legacy_evidence, superseded=True).model_dump(mode="json")[
        "superseded"
    ] is True
    assert "superseded" not in RESPONSE_SCHEMA["properties"]["invoices"]["items"]["properties"][
        "evidence"
    ]["items"]["properties"]


def test_legacy_correction_defaults_source_and_request_contract_stays_unchanged() -> None:
    correction = CorrectionOut(
        id=uuid4(),
        field="total",
        old_value="12.30",
        new_value="13.30",
        corrected_at=datetime.now(timezone.utc),
    )

    assert correction.source == "user_correction"
    assert json.loads(correction.model_dump_json())["source"] == "user_correction"
    with pytest.raises(ValidationError):
        InvoiceCorrectionRequest.model_validate(
            {"total": "13.30", "evidence": [{"field": "total", "source_snippet": "Total 13.30"}]}
        )


def test_v017_accepts_extractor_reported_uncertainty_and_triggers_review() -> None:
    invoice = ExtractedInvoice(uncertain_fields=["total"])

    issues = InvoiceValidator().run(invoice, [])
    uncertain_issue = next(issue for issue in issues if issue.rule_id == "V017")

    assert uncertain_issue.field == "total"
    assert uncertain_issue.triggers_review is True
    assert InvoiceValidator.requires_review([uncertain_issue]) is True


def test_v017_contract_allows_ocr_assessed_field_uncertainty() -> None:
    page = PageContent(
        page_number=2,
        text="Total 12.30",
        method=ExtractionMethod.OCR,
        warnings=["low_ocr_quality"],
    )
    invoice = ExtractedInvoice(
        total="12.30",
        evidence=[
            FieldEvidence(
                field="total",
                value="12.30",
                source_snippet="Total 12.30",
                page=page.page_number,
            )
        ],
        uncertain_fields=["total"],
    )

    issues = InvoiceValidator().run(invoice, [])
    uncertain_issue = next(issue for issue in issues if issue.rule_id == "V017")

    assert page.warnings == ["low_ocr_quality"]
    assert invoice.evidence[0].page == page.page_number
    assert uncertain_issue.field == "total"
    assert uncertain_issue.triggers_review is True
    assert InvoiceValidator.requires_review([uncertain_issue]) is True


def test_pdf_processor_reads_text_layer_and_numbers_pages(tmp_path: Path) -> None:
    pdf_path = tmp_path / "digital.pdf"
    document = pymupdf.open()
    page = document.new_page()
    page.insert_text((72, 72), "Invoice INV-1001")
    second_page = document.new_page()
    second_page.insert_text((72, 72), "Second digital page")
    document.save(pdf_path)
    document.close()

    pages = PdfProcessor().process(pdf_path)

    assert [page.page_number for page in pages] == [1, 2]
    assert "Invoice INV-1001" in pages[0].text
    assert "Second digital page" in pages[1].text
    assert all(page.method == ExtractionMethod.DIGITAL for page in pages)


def test_pdf_processor_rejects_corrupt_input(tmp_path: Path) -> None:
    corrupt = tmp_path / "broken.pdf"
    corrupt.write_text("not a PDF", encoding="utf-8")

    with pytest.raises(CorruptFileError):
        PdfProcessor().process(corrupt)


class _FakeInteractions:
    def __init__(self, outputs: list[str]) -> None:
        self.outputs = iter(outputs)
        self.calls = 0
        self.last_kwargs = None

    def create(self, **kwargs: object) -> SimpleNamespace:
        self.calls += 1
        self.last_kwargs = kwargs
        return SimpleNamespace(output_text=next(self.outputs))


class _FakeClient:
    def __init__(self, outputs: list[str]) -> None:
        self.interactions = _FakeInteractions(outputs)


def _valid_payload() -> str:
    return json.dumps(
        {
            "invoices": [
                {
                    "invoice_number": "INV-1",
                    "invoice_date": "2026-11-15",
                    "total": "12.30",
                    "line_items": [],
                    "evidence": [],
                    "uncertain_fields": [],
                }
            ]
        }
    )


def test_gemini_retries_once_on_invalid_json_and_uses_string_schema() -> None:
    client = _FakeClient(["not json", _valid_payload()])
    extractor = GeminiExtractor(client=client, model="test-model", prompt="extract")
    page = PageContent(page_number=1, text="Invoice INV-1 Total 12.30", method=ExtractionMethod.DIGITAL)

    result = extractor.extract([page])

    assert client.interactions.calls == 2
    assert result.invoices[0].total.as_tuple().exponent == -2
    assert result.model == "test-model"
    assert client.interactions.last_kwargs["response_format"]["schema"] == RESPONSE_SCHEMA
    assert RESPONSE_SCHEMA["properties"]["invoices"]["items"]["properties"]["total"]["type"] == "string"


def test_gemini_accepts_missing_evidence_without_retry() -> None:
    client = _FakeClient([_valid_payload()])
    extractor = GeminiExtractor(client=client, model="test-model", prompt="extract")
    page = PageContent(page_number=1, text="Invoice INV-1 Total 12.30", method=ExtractionMethod.DIGITAL)

    result = extractor.extract([page])

    assert client.interactions.calls == 1
    assert result.invoices[0].evidence == []


def test_gemini_retries_once_on_contract_schema_failure() -> None:
    invalid = json.dumps({"invoices": [{"unknown": "field"}]})
    client = _FakeClient([invalid, _valid_payload()])
    extractor = GeminiExtractor(client=client, model="test-model", prompt="extract")
    page = PageContent(page_number=1, text="Invoice INV-1 Total 12.30", method=ExtractionMethod.DIGITAL)

    result = extractor.extract([page])

    assert client.interactions.calls == 2
    assert result.invoices[0].invoice_number == "INV-1"
