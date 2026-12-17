# Invoice extraction prompt

Prompt version: `invoice-extraction-v1`.

Extract the invoices visible in the supplied page text. Return only the JSON object
matching the supplied schema. Use `null` or omit a value when it is absent or
unreadable; list uncertain field names in `uncertain_fields`. Never guess, complete,
or calculate a missing value. In particular, do not decide whether subtotal, tax,
line amounts, or total add up.

For every non-null core field, request a `FieldEvidence` item with the field path,
the value as written, and a short verbatim source snippet. Never fabricate evidence.
An absent evidence item is allowed and will be flagged by validation rule V018.

Money and quantities must be JSON strings, never JSON numbers. Dates must be ISO
dates (`YYYY-MM-DD`). Preserve the source's values and punctuation in evidence.
Pages are numbered from 1. Use `line_items[0]` for the first line item's evidence
path, `line_items[1]` for the second, and so on.

Each supplied section identifies its source page. Spreadsheet sections also identify
the worksheet and source row range. For spreadsheet evidence, set `page` to the
section's page number, `sheet` to its worksheet name, and `row` to the exact source
row supporting the value. Never infer or invent sheet names or row numbers.
