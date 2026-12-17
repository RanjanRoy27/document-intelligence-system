"""Run a live Gemini extraction evaluation against the synthetic labeled dataset."""

from __future__ import annotations

import argparse
import json
import os
import statistics
import sys
import time
from datetime import date, datetime, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backend.app.extraction.gemini_extractor import PROMPT_VERSION, GeminiExtractor
from backend.app.schemas.contracts import (
    ExtractionMethod,
    ExtractedInvoice,
    Extractor,
    LineItem,
    PageContent,
)

CORE_FIELDS = (
    "invoice_number",
    "invoice_date",
    "supplier_name",
    "customer_name",
    "subtotal",
    "tax",
    "total",
    "currency",
)
LINE_ITEM_FIELDS = ("description", "quantity", "unit_price", "amount")
MONEY_FIELDS = {"subtotal", "tax", "total", "quantity", "unit_price", "amount"}


def _normalize(field: str, value: Any) -> Any:
    if value is None:
        return None
    if field in MONEY_FIELDS:
        return Decimal(str(value))
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, str):
        return " ".join(value.split())
    return value


def _normalized_line_items(items: list[LineItem]) -> list[dict[str, Any]]:
    return [
        {
            field: _normalize(field, getattr(item, field))
            for field in LINE_ITEM_FIELDS
        }
        for item in items
    ]


def _expected_line_items(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [
        {
            field: _normalize(field, item.get(field))
            for field in LINE_ITEM_FIELDS
        }
        for item in items
    ]


def evaluate_samples(
    samples: list[dict[str, Any]],
    extractor: Extractor,
    model: str,
) -> dict[str, Any]:
    field_totals = {field: {"correct": 0, "total": len(samples)} for field in CORE_FIELDS}
    field_correct = 0
    line_item_matches = 0
    exact_invoice_matches = 0
    successful_documents = 0
    latencies: list[float] = []
    sample_results: list[dict[str, Any]] = []

    for sample in samples:
        started = time.perf_counter()
        error_type: str | None = None
        invoice: ExtractedInvoice | None = None
        try:
            result = extractor.extract(
                [
                    PageContent(
                        page_number=1,
                        text=sample["text"],
                        method=ExtractionMethod.DIGITAL,
                    )
                ]
            )
            if len(result.invoices) != 1:
                error_type = f"unexpected_invoice_count:{len(result.invoices)}"
            else:
                invoice = result.invoices[0]
                successful_documents += 1
        except Exception as exc:
            error_type = type(exc).__name__
        latency = time.perf_counter() - started
        latencies.append(latency)

        expected = sample["expected"]
        field_results: dict[str, bool] = {}
        predictions: dict[str, Any] = {}
        if invoice is not None:
            for field in CORE_FIELDS:
                actual = _normalize(field, getattr(invoice, field))
                wanted = _normalize(field, expected.get(field))
                predictions[field] = (
                    actual.isoformat() if isinstance(actual, date) else
                    str(actual) if isinstance(actual, Decimal) else actual
                )
                correct = actual == wanted
                field_results[field] = correct
                field_totals[field]["correct"] += int(correct)
                field_correct += int(correct)
            actual_items = _normalized_line_items(invoice.line_items)
            expected_items = _expected_line_items(expected.get("line_items", []))
            line_items_match = actual_items == expected_items
        else:
            field_results = {field: False for field in CORE_FIELDS}
            actual_items = []
            line_items_match = False
            predictions = {field: None for field in CORE_FIELDS}

        line_item_matches += int(line_items_match)
        exact_match = invoice is not None and all(field_results.values()) and line_items_match
        exact_invoice_matches += int(exact_match)
        sample_results.append(
            {
                "id": sample["id"],
                "success": invoice is not None,
                "latency_seconds": round(latency, 4),
                "error_type": error_type,
                "core_field_matches": field_results,
                "predicted_core_fields": predictions,
                "line_items_exact_match": line_items_match,
                "invoice_exact_match": exact_match,
            }
        )

    total = len(samples)
    if not total:
        raise ValueError("evaluation dataset must contain at least one sample")
    sorted_latencies = sorted(latencies)
    p95_index = max(0, min(total - 1, (95 * total + 99) // 100 - 1))
    return {
        "model": model,
        "prompt_version": PROMPT_VERSION,
        "sample_count": total,
        "successful_documents": successful_documents,
        "document_success_rate": successful_documents / total,
        "failed_documents": total - successful_documents,
        "document_failure_rate": (total - successful_documents) / total,
        "core_field_accuracy": {
            "correct": field_correct,
            "total": total * len(CORE_FIELDS),
            "rate": field_correct / (total * len(CORE_FIELDS)),
        },
        "per_field_accuracy": {
            field: {
                **counts,
                "rate": counts["correct"] / counts["total"],
            }
            for field, counts in field_totals.items()
        },
        "line_items_exact_match_rate": line_item_matches / total,
        "exact_invoice_match_rate": exact_invoice_matches / total,
        "latency_seconds": {
            "total": round(sum(latencies), 4),
            "mean_per_document": round(statistics.mean(latencies), 4),
            "median_per_document": round(statistics.median(latencies), 4),
            "p95_per_document": round(sorted_latencies[p95_index], 4),
        },
        "samples": sample_results,
    }


def run_evaluation(dataset_path: Path, output_path: Path) -> dict[str, Any]:
    if not os.getenv("GEMINI_API_KEY"):
        raise RuntimeError("GEMINI_API_KEY must be configured for a live evaluation")
    dataset = json.loads(dataset_path.read_text(encoding="utf-8"))
    samples = dataset["samples"]
    model = os.getenv("GEMINI_MODEL") or "gemini-3.8-flash"
    metrics = evaluate_samples(samples, GeminiExtractor(model=model), model)
    metrics.update(
        {
            "dataset_id": dataset["dataset_id"],
            "dataset_description": dataset["description"],
            "measured_at": datetime.now(timezone.utc).isoformat(),
            "scope": (
                "One Gemini extraction request per synthetic, already-extracted text sample. "
                "This does not measure OCR, upload, queue, persistence, or production-document performance."
            ),
        }
    )
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(
        json.dumps(metrics, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    return metrics


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--dataset",
        type=Path,
        default=ROOT / "data" / "evaluation_dataset.json",
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=ROOT / "data" / "evaluation_results" / "metrics.json",
    )
    args = parser.parse_args()
    metrics = run_evaluation(args.dataset, args.output)
    print(json.dumps({key: value for key, value in metrics.items() if key != "samples"}, indent=2))
    print(f"Per-sample results written to {args.output}")


if __name__ == "__main__":
    main()
