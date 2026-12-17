"""Canonical text used by keyword and semantic invoice search."""

from backend.app.schemas.contracts import ExtractedInvoice


def build_search_text(invoice: ExtractedInvoice) -> str:
    values = [
        invoice.invoice_number,
        invoice.supplier_name,
        invoice.customer_name,
        invoice.currency,
        *(str(value) for value in (invoice.subtotal, invoice.tax, invoice.total) if value is not None),
        *(item.description for item in invoice.line_items),
    ]
    return " ".join(value.strip() for value in values if value and value.strip())
