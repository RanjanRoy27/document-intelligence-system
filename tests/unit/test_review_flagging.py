from datetime import date
from decimal import Decimal

from backend.app.schemas.contracts import ExtractedInvoice, FieldEvidence, LineItem, ValidationIssue
from backend.app.validation.validator import InvoiceValidator


def _clean_invoice(**changes):
    values = {
        "invoice_number": "INV-7",
        "invoice_date": date(2020, 1, 1),
        "supplier_name": "ACME Corp",
        "customer_name": "Northwind",
        "subtotal": Decimal("10"),
        "tax": Decimal("1"),
        "total": Decimal("11"),
        "currency": "USD",
        "line_items": [
            LineItem(line_no=1, description="Widget", quantity="2", unit_price="5", amount="10")
        ],
        "uncertain_fields": [],
    }
    values.update(changes)
    values["evidence"] = [
        FieldEvidence(
            field=field,
            value=str(value),
            source_snippet=f"{field}: {value}",
            page=1,
        )
        for field in (
            "invoice_number", "invoice_date", "supplier_name", "subtotal", "tax", "total", "currency"
        )
        if (value := values.get(field)) is not None
    ]
    return ExtractedInvoice.model_validate(values)


def test_invoice_with_review_triggering_missing_evidence_is_marked_for_review():
    invoice = _clean_invoice()
    invoice.evidence = []
    issues = InvoiceValidator(today_provider=lambda: date(2024, 1, 1)).run(invoice, [])

    assert len([issue for issue in issues if issue.rule_id == "V018"]) == 7
    assert InvoiceValidator.requires_review(issues) is True


def test_non_review_warning_does_not_mark_invoice_for_review():
    invoice = _clean_invoice(customer_name=None)
    issues = InvoiceValidator(today_provider=lambda: date(2024, 1, 1)).run(invoice, [])
    customer_issue = next(issue for issue in issues if issue.rule_id == "V006")

    assert customer_issue.severity.value == "warning"
    assert customer_issue.triggers_review is False
    assert InvoiceValidator.requires_review(issues) is False


def test_review_flagging_uses_rule_trigger_metadata():
    issue = ValidationIssue(
        rule_id="V006",
        severity="warning",
        field="customer_name",
        message="missing customer name",
        triggers_review=False,
    )

    assert InvoiceValidator.requires_review([issue]) is False


def test_missing_currency_warning_triggers_review():
    invoice = _clean_invoice(currency=None)
    issues = InvoiceValidator(today_provider=lambda: date(2024, 1, 1)).run(invoice, [])
    currency_issue = next(issue for issue in issues if issue.rule_id == "V005")

    assert currency_issue.severity.value == "warning"
    assert currency_issue.triggers_review is True
    assert InvoiceValidator.requires_review(issues) is True
