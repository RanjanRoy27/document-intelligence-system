from __future__ import annotations

from datetime import date
from decimal import Decimal

from backend.app.schemas.contracts import ExtractedInvoice, FieldEvidence, LineItem
from backend.app.validation.validator import InvoiceValidator


def _clean_invoice(**changes) -> ExtractedInvoice:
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


def _run(invoice: ExtractedInvoice, existing=None, *, today=date(2024, 1, 1)):
    return InvoiceValidator(today_provider=lambda: today).run(invoice, existing or [])


def _rules(invoice: ExtractedInvoice, existing=None, *, today=date(2024, 1, 1)) -> set[str]:
    return {issue.rule_id for issue in _run(invoice, existing, today=today)}


def test_V001_pass():
    assert "V001" not in _rules(_clean_invoice())


def test_V001_fail():
    assert "V001" in _rules(_clean_invoice(invoice_number="  "))


def test_V002_pass():
    assert "V002" not in _rules(_clean_invoice())


def test_V002_fail():
    assert "V002" in _rules(_clean_invoice(invoice_date=None))


def test_V003_pass():
    assert "V003" not in _rules(_clean_invoice())


def test_V003_fail():
    assert "V003" in _rules(_clean_invoice(supplier_name=" "))


def test_V004_pass():
    assert "V004" not in _rules(_clean_invoice())


def test_V004_fail():
    assert "V004" in _rules(_clean_invoice(total=None))


def test_V005_pass():
    assert "V005" not in _rules(_clean_invoice())


def test_V005_fail():
    assert "V005" in _rules(_clean_invoice(currency=None))


def test_V006_pass():
    assert "V006" not in _rules(_clean_invoice())


def test_V006_fail():
    assert "V006" in _rules(_clean_invoice(customer_name=""))


def test_V007_pass():
    assert "V007" not in _rules(_clean_invoice())


def test_V007_fail():
    assert "V007" in _rules(_clean_invoice(subtotal=None))


def test_V008_pass():
    assert "V008" not in _rules(_clean_invoice())


def test_V008_fail():
    assert "V008" in _rules(_clean_invoice(tax=None))


def test_V009_pass():
    assert "V009" not in _rules(_clean_invoice())


def test_V009_fail():
    assert "V009" in _rules(_clean_invoice(line_items=[]))


def test_V010_pass():
    assert "V010" not in _rules(_clean_invoice(), today=date(2024, 1, 1))


def test_V010_fail():
    assert "V010" in _rules(
        _clean_invoice(invoice_date=date(2024, 1, 2)), today=date(2024, 1, 1)
    )


def test_V011_pass():
    assert "V011" not in _rules(_clean_invoice())


def test_V011_fail():
    assert "V011" in _rules(_clean_invoice(total=Decimal("0")))


def test_V012_pass():
    assert "V012" not in _rules(_clean_invoice())


def test_V012_fail():
    assert "V012" in _rules(
        _clean_invoice(
            line_items=[LineItem(line_no=1, quantity="-1", unit_price="5", amount="10")]
        )
    )


def test_V013_pass():
    assert "V013" not in _rules(_clean_invoice())


def test_V013_fail():
    assert "V013" in _rules(
        _clean_invoice(
            line_items=[LineItem(line_no=1, quantity="2", unit_price="5", amount="10.02")]
        )
    )


def test_V014_pass():
    assert "V014" not in _rules(_clean_invoice())


def test_V014_fail():
    assert "V014" in _rules(_clean_invoice(subtotal=Decimal("12")))


def test_V015_pass():
    assert "V015" not in _rules(_clean_invoice())


def test_V015_fail():
    assert "V015" in _rules(_clean_invoice(total=Decimal("13")))


def test_V016_pass():
    duplicate = _clean_invoice(invoice_number="INV-8", supplier_name="ACME Corp")
    assert "V016" not in _rules(_clean_invoice(), [duplicate])


def test_V016_fail():
    duplicate = _clean_invoice(invoice_number="inv 0007", supplier_name=" acme, corp ")
    assert "V016" in _rules(_clean_invoice(), [duplicate])


def test_V017_pass():
    assert "V017" not in _rules(_clean_invoice())


def test_V017_fail():
    assert "V017" in _rules(_clean_invoice(uncertain_fields=["tax"]))


def test_V018_pass():
    assert "V018" not in _rules(_clean_invoice())


def test_V018_fail():
    invoice = _clean_invoice()
    invoice.evidence = [item for item in invoice.evidence if item.field != "total"]
    assert "V018" in _rules(invoice)


def test_V018_superseded_evidence_does_not_support_current_value():
    invoice = _clean_invoice()
    invoice.evidence = [
        item.model_copy(update={"superseded": True}) if item.field == "total" else item
        for item in invoice.evidence
    ]

    assert "V018" in _rules(invoice)


def test_V019_pass():
    assert "V019" not in _rules(_clean_invoice())


def test_V019_fail():
    assert "V019" in _rules(_clean_invoice(currency="ZZZ"))


def test_currency_tolerance_uses_yaml_currency_override():
    invoice = _clean_invoice(
        currency="JPY",
        total=Decimal("11.50"),
    )
    assert "V015" not in _rules(invoice)


def test_currency_tolerance_uses_yaml_default():
    invoice = _clean_invoice(total=Decimal("11.02"))
    assert "V015" in _rules(invoice)
