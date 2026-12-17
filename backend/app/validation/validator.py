"""Deterministic invoice checks driven by ``docs/validation_rules.yaml``."""

from __future__ import annotations

from datetime import date, datetime, timezone
from decimal import Decimal
from functools import lru_cache
from pathlib import Path
import re
import unicodedata
from typing import Callable

import yaml

from backend.app.schemas.contracts import (
    ExtractedInvoice,
    Severity,
    ValidationIssue,
)

RULES_PATH = Path(__file__).resolve().parents[3] / "docs" / "validation_rules.yaml"
CORE_FIELDS = (
    "invoice_number",
    "invoice_date",
    "supplier_name",
    "subtotal",
    "tax",
    "total",
    "currency",
)


def _utc_today() -> date:
    return datetime.now(timezone.utc).date()


@lru_cache(maxsize=1)
def _rules_document() -> dict:
    with RULES_PATH.open("r", encoding="utf-8") as stream:
        document = yaml.safe_load(stream)
    if not isinstance(document, dict) or not isinstance(document.get("rules"), list):
        raise RuntimeError(f"invalid validation rules document: {RULES_PATH}")
    return document


class InvoiceValidator:
    """Evaluate V001–V019 without mutating invoice data or using float arithmetic."""

    def __init__(self, today_provider: Callable[[], date] = _utc_today) -> None:
        self._today_provider = today_provider
        document = _rules_document()
        self._rules = {item["id"]: item for item in document["rules"]}
        self._tolerances = {
            currency: Decimal(value)
            for currency, value in document["tolerance"].items()
        }
        self._allowed_currencies = frozenset(document["allowed_currencies"])

    def run(
        self,
        invoice: ExtractedInvoice,
        existing: list[ExtractedInvoice],
    ) -> list[ValidationIssue]:
        issues: list[ValidationIssue] = []
        number = invoice.invoice_number
        supplier = invoice.supplier_name
        currency = invoice.currency
        tolerance = self._tolerances.get(currency or "", self._tolerances["default"])

        if number is None or not number.strip():
            issues.append(self._issue("V001", actual=number))
        if invoice.invoice_date is None:
            issues.append(self._issue("V002", actual=None))
        if supplier is None or not supplier.strip():
            issues.append(self._issue("V003", actual=supplier))
        if invoice.total is None:
            issues.append(self._issue("V004", actual=None))
        if currency is None:
            issues.append(self._issue("V005", actual=None))
        if invoice.customer_name is None or not invoice.customer_name.strip():
            issues.append(self._issue("V006", actual=invoice.customer_name))
        if invoice.subtotal is None:
            issues.append(self._issue("V007", actual=None))
        if invoice.tax is None:
            issues.append(self._issue("V008", actual=None))
        if not invoice.line_items:
            issues.append(self._issue("V009", actual="empty"))

        today = self._today_provider()
        if invoice.invoice_date is not None and invoice.invoice_date > today:
            issues.append(
                self._issue(
                    "V010",
                    expected=f"on or before {today.isoformat()}",
                    actual=invoice.invoice_date.isoformat(),
                )
            )
        if invoice.total is not None and invoice.total <= Decimal("0"):
            issues.append(self._issue("V011", expected="greater than 0", actual=str(invoice.total)))

        if any(item.quantity is not None and item.quantity < Decimal("0") for item in invoice.line_items):
            issues.append(self._issue("V012", expected="all quantities >= 0", actual="negative quantity"))

        for item in invoice.line_items:
            if item.quantity is None or item.unit_price is None or item.amount is None:
                continue
            difference = abs(item.quantity * item.unit_price - item.amount)
            if difference > tolerance:
                issues.append(
                    self._issue(
                        "V013",
                        expected=f"line {item.line_no} amount within {tolerance}",
                        actual=str(difference),
                    )
                )

        if (
            invoice.subtotal is not None
            and invoice.line_items
            and all(item.amount is not None for item in invoice.line_items)
        ):
            line_sum = sum((item.amount for item in invoice.line_items), Decimal("0"))
            difference = abs(line_sum - invoice.subtotal)
            if difference > tolerance:
                issues.append(
                    self._issue(
                        "V014",
                        expected=str(invoice.subtotal),
                        actual=str(line_sum),
                    )
                )

        if invoice.subtotal is not None and invoice.tax is not None and invoice.total is not None:
            expected_total = invoice.subtotal + invoice.tax
            difference = abs(expected_total - invoice.total)
            if difference > tolerance:
                issues.append(
                    self._issue("V015", expected=str(expected_total), actual=str(invoice.total))
                )

        if number and supplier:
            normalized_supplier = _normalize_supplier(supplier)
            normalized_number = _normalize_invoice_number(number)
            if normalized_supplier and normalized_number and any(
                other.invoice_number
                and other.supplier_name
                and _normalize_supplier(other.supplier_name) == normalized_supplier
                and _normalize_invoice_number(other.invoice_number) == normalized_number
                for other in existing
            ):
                issues.append(self._issue("V016", expected="unique supplier and invoice number", actual=number))

        for field in dict.fromkeys(invoice.uncertain_fields):
            issues.append(self._issue("V017", field=field, actual="uncertain"))

        evidence_fields = {
            item.field for item in invoice.evidence if not item.superseded
        }
        for field in CORE_FIELDS:
            if getattr(invoice, field) is not None and field not in evidence_fields:
                issues.append(self._issue("V018", field=field, actual="evidence missing"))

        if currency is not None and currency not in self._allowed_currencies:
            issues.append(
                self._issue("V019", expected="listed ISO 4217 currency", actual=currency)
            )

        return issues

    @staticmethod
    def requires_review(issues: list[ValidationIssue]) -> bool:
        return any(issue.triggers_review for issue in issues)

    def _issue(
        self,
        rule_id: str,
        *,
        field: str | None = None,
        expected: str | None = None,
        actual: str | None = None,
    ) -> ValidationIssue:
        rule = self._rules[rule_id]
        issue_field = field if field is not None else rule.get("field")
        name = rule["name"].replace("_", " ")
        return ValidationIssue(
            rule_id=rule_id,
            severity=Severity(rule["severity"]),
            field=issue_field,
            message=name,
            expected=expected,
            actual=actual,
            triggers_review=bool(rule["review"]),
        )


def _normalize_supplier(value: str) -> str:
    without_punctuation = "".join(
        char for char in value.casefold() if not unicodedata.category(char).startswith("P")
    )
    return " ".join(without_punctuation.split())


def _normalize_invoice_number(value: str) -> str:
    compact = re.sub(r"[\s-]+", "", value.casefold())
    return re.sub(
        r"\d+",
        lambda match: match.group().lstrip("0") or "0",
        compact,
    )
