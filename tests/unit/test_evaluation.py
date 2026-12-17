from datetime import date
from decimal import Decimal
from types import SimpleNamespace

from scripts.evaluate_extraction import CORE_FIELDS, evaluate_samples


class FakeExtractor:
    def __init__(self, results):
        self.results = iter(results)

    def extract(self, _pages):
        result = next(self.results)
        if isinstance(result, Exception):
            raise result
        return result


def sample():
    return {
        "id": "labeled-1",
        "text": "Synthetic invoice text",
        "expected": {
            "invoice_number": "TEST-1",
            "invoice_date": "2026-01-02",
            "supplier_name": "Example Supplier",
            "customer_name": None,
            "subtotal": "10.00",
            "tax": None,
            "total": "10.00",
            "currency": "USD",
            "line_items": [],
        },
    }


def invoice():
    return SimpleNamespace(
        invoice_number="TEST-1",
        invoice_date=date(2026, 1, 2),
        supplier_name="Example Supplier",
        customer_name=None,
        subtotal=Decimal("10.0000"),
        tax=None,
        total=Decimal("10.0000"),
        currency="USD",
        line_items=[],
    )


def test_evaluation_scores_correct_core_fields_nulls_and_empty_line_items():
    result = SimpleNamespace(invoices=[invoice()])

    metrics = evaluate_samples([sample()], FakeExtractor([result]), "fake-model")

    assert metrics["document_success_rate"] == 1
    assert metrics["document_failure_rate"] == 0
    assert metrics["core_field_accuracy"] == {
        "correct": len(CORE_FIELDS),
        "total": len(CORE_FIELDS),
        "rate": 1,
    }
    assert metrics["line_items_exact_match_rate"] == 1
    assert metrics["exact_invoice_match_rate"] == 1


def test_evaluation_counts_extractor_failure_as_document_and_field_failure():
    metrics = evaluate_samples(
        [sample()],
        FakeExtractor([RuntimeError("provider unavailable")]),
        "fake-model",
    )

    assert metrics["document_success_rate"] == 0
    assert metrics["document_failure_rate"] == 1
    assert metrics["core_field_accuracy"]["correct"] == 0
    assert metrics["line_items_exact_match_rate"] == 0
    assert metrics["samples"][0]["error_type"] == "RuntimeError"
