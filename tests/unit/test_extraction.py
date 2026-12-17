import json
import os
import threading
import time
from decimal import Decimal
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace

from google import genai
from google.genai import _interactions as genai_interactions
import pytest

from backend.app.extraction import gemini_extractor as gemini_extractor_module
from backend.app.extraction.gemini_extractor import GeminiExtractor
from backend.app.schemas.contracts import ExtractionMethod, PageContent

ROOT = Path(__file__).resolve().parents[2]
VALID_INVOICE_PATH = ROOT / "docs" / "examples" / "valid" / "invoice_full.json"


class FakeInteractions:
    def __init__(self, responses: list[str]) -> None:
        self._responses = iter(responses)
        self.calls = 0
        self.call_kwargs: list[dict[str, object]] = []

    def create(self, **kwargs: object) -> SimpleNamespace:
        self.calls += 1
        self.call_kwargs.append(kwargs)
        return SimpleNamespace(output_text=next(self._responses))


class FakeGeminiClient:
    def __init__(self, responses: list[str]) -> None:
        self.interactions = FakeInteractions(responses)


def valid_result_json() -> str:
    invoice = json.loads(VALID_INVOICE_PATH.read_text(encoding="utf-8"))
    return json.dumps({"invoices": [invoice]})


def make_extractor(responses: list[str]) -> tuple[GeminiExtractor, FakeGeminiClient]:
    client = FakeGeminiClient(responses)
    extractor = GeminiExtractor(client=client, model="unit-test-model", prompt="Extract invoices.")
    return extractor, client


def sample_page() -> PageContent:
    return PageContent(
        page_number=1,
        text="Invoice No: INV-1001\nTotal Due BDT 1,150.00",
        method=ExtractionMethod.DIGITAL,
    )


def test_valid_invoice_json_parses_to_extraction_contract() -> None:
    extractor, client = make_extractor([valid_result_json()])

    result = extractor.extract([sample_page()])

    invoice = result.invoices[0]
    assert client.interactions.calls == 1
    assert invoice.invoice_number == "INV-1001"
    assert invoice.invoice_date.isoformat() == "2026-11-15"
    assert str(invoice.total) == "1150.00"
    assert result.model == "unit-test-model"


def test_missing_evidence_is_accepted_without_retry() -> None:
    invoice = json.loads(VALID_INVOICE_PATH.read_text(encoding="utf-8"))
    invoice["evidence"] = []
    extractor, client = make_extractor([json.dumps({"invoices": [invoice]})])

    result = extractor.extract([sample_page()])

    assert client.interactions.calls == 1
    assert result.invoices[0].evidence == []


def test_omitted_optional_core_fields_remain_null_without_inference() -> None:
    response = {
        "invoices": [
            {
                "line_items": [],
                "evidence": [],
                "uncertain_fields": [],
            }
        ]
    }
    extractor, client = make_extractor([json.dumps(response)])

    result = extractor.extract([sample_page()])

    invoice = result.invoices[0]
    assert client.interactions.calls == 1
    assert invoice.invoice_number is None
    assert invoice.invoice_date is None
    assert invoice.supplier_name is None
    assert invoice.customer_name is None
    assert invoice.subtotal is None
    assert invoice.tax is None
    assert invoice.total is None
    assert invoice.currency is None
    assert invoice.line_items == []
    assert invoice.evidence == []


def test_invalid_json_then_valid_json_succeeds_after_two_calls() -> None:
    extractor, client = make_extractor(["not valid JSON", valid_result_json()])

    result = extractor.extract([sample_page()])

    assert client.interactions.calls == 2
    assert result.invoices[0].invoice_number == "INV-1001"


def test_invalid_json_twice_raises_after_exactly_two_calls() -> None:
    extractor, client = make_extractor(["not valid JSON", "still not valid JSON"])

    with pytest.raises(ValueError, match="invalid invoice JSON after one retry"):
        extractor.extract([sample_page()])

    assert client.interactions.calls == 2


def test_extra_field_inside_invoice_is_rejected_and_retried() -> None:
    invalid_result = json.loads(valid_result_json())
    invalid_result["invoices"][0]["unexpected_field"] = "must be rejected"
    invalid_schema_json = json.dumps(invalid_result)
    extractor, client = make_extractor([invalid_schema_json, valid_result_json()])

    result = extractor.extract([sample_page()])

    assert client.interactions.calls == 2
    assert result.invoices[0].invoice_number == "INV-1001"


def test_extra_field_inside_invoice_twice_raises_after_two_calls() -> None:
    invalid_first = json.loads(valid_result_json())
    invalid_first["invoices"][0]["unexpected_field"] = "must be rejected"
    invalid_second = json.loads(valid_result_json())
    invalid_second["invoices"][0]["another_unexpected_field"] = "must also be rejected"
    extractor, client = make_extractor(
        [json.dumps(invalid_first), json.dumps(invalid_second)]
    )

    with pytest.raises(ValueError, match="invalid invoice JSON after one retry"):
        extractor.extract([sample_page()])

    assert client.interactions.calls == 2


def test_gemini_call_uses_configured_timeout(monkeypatch) -> None:
    monkeypatch.setattr(
        gemini_extractor_module,
        "settings",
        SimpleNamespace(gemini_timeout_seconds=7.5),
    )
    extractor, client = make_extractor([valid_result_json()])

    extractor.extract([sample_page()])

    assert client.interactions.call_kwargs[0]["timeout"] == 7.5


def test_gemini_sdk_timeout_bounds_slow_local_http_call(monkeypatch) -> None:
    response_started = threading.Event()

    class QuietThreadingHTTPServer(ThreadingHTTPServer):
        def handle_error(self, _request, _client_address) -> None:
            return

    class SlowHandler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            self.rfile.read(int(self.headers.get("Content-Length", "0")))
            response_started.set()
            time.sleep(0.6)
            try:
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(b'{"status":"completed"}')
            except (BrokenPipeError, ConnectionResetError):
                pass

        def log_message(self, _format: str, *_args: object) -> None:
            return

        def handle_error(self, _request, _client_address) -> None:
            return

    server = QuietThreadingHTTPServer(("127.0.0.1", 0), SlowHandler)
    server_thread = threading.Thread(target=server.serve_forever, daemon=True)
    server_thread.start()
    client = genai.Client(
        api_key="unit-test-key",
        http_options={
            "base_url": f"http://127.0.0.1:{server.server_port}",
            "client_args": {"trust_env": False},
            "retry_options": {"attempts": 1},
        },
    )
    monkeypatch.setattr(
        gemini_extractor_module,
        "settings",
        SimpleNamespace(gemini_timeout_seconds=0.1),
    )
    extractor = GeminiExtractor(client=client, model="unit-test-model", prompt="Extract.")
    started = time.monotonic()

    try:
        with pytest.raises(genai_interactions.APITimeoutError):
            extractor.extract([sample_page()])
        elapsed = time.monotonic() - started
        assert response_started.is_set()
        assert elapsed < 0.5
    finally:
        client.close()
        server.shutdown()
        server.server_close()
        server_thread.join(timeout=1)


@pytest.mark.live
def test_live_gemini_extracts_synthetic_invoice() -> None:
    api_key = os.getenv("GEMINI_API_KEY")
    if not api_key:
        pytest.skip("GEMINI_API_KEY is unset; skipping the live Gemini integration test")

    model = os.getenv("GEMINI_MODEL") or "gemini-3.8-flash"
    extractor = GeminiExtractor(api_key=api_key, model=model)
    synthetic_page = PageContent(
        page_number=1,
        text=(
            "INVOICE\n"
            "Invoice No: SYNTHETIC-INV-001\n"
            "Invoice Date: 2026-11-15\n"
            "Supplier: Example Supplier Ltd\n"
            "Bill To: Example Customer Ltd\n"
            "Subtotal: BDT 100.00\n"
            "VAT: BDT 15.00\n"
            "Total Due: BDT 115.00\n"
        ),
        method=ExtractionMethod.DIGITAL,
    )

    result = extractor.extract([synthetic_page])

    assert result.model == model
    assert len(result.invoices) == 1
    invoice = result.invoices[0]
    assert invoice.invoice_number == "SYNTHETIC-INV-001"
    assert invoice.invoice_date.isoformat() == "2026-11-15"
    assert invoice.supplier_name == "Example Supplier Ltd"
    assert invoice.total == Decimal("115.00")
