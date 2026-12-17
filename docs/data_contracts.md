# Data contracts — how the pieces fit

This file explains; it does not restate. Field lists live in `backend/app/schemas/contracts.py`, tables in `backend/db/schema.sql`, routes in `docs/api_routes.yaml`, rules in `docs/validation_rules.yaml`. `python scripts/check_contracts.py` keeps them consistent.

## Pipeline

```
POST /documents (sync)            Worker (async, claims job from Postgres)
 ├ magic-byte type check           ├ Processor.process(file) -> list[PageContent]      (digital text, else OCR per page; sheets)
 ├ size limit, SHA-256             ├ store document_pages (text, tsvector)
 ├ save original to disk           ├ plan page batches (segmentation), checkpoint after each batch
 ├ documents row                   ├ Extractor.extract(batch pages) -> ExtractionResult (Gemini, structured JSON, evidence)
 ├ processing_jobs row (queued)    ├ merge/dedupe invoices across batch boundaries, assign seq
 └ 202 + UploadResponse(job_id per file)           ├ Validator.run(invoice, existing) -> list[ValidationIssue]
                                   ├ upsert invoices (UNIQUE document_id+seq), line items, issues, search_text, embedding
                                   └ job succeeded / failed; processing_events appended at every step
```
Sync = validate + store + enqueue. Everything slow (OCR, LLM, embeddings) is async.

## Conventions
- Money: `Decimal` in Python, `NUMERIC(18,4)` in DB, **string** in JSON. Dates ISO-8601. Ids UUID.
- Money precision: values with more than 4 decimal places are rounded half-up to 4; `|value| >= 1e14` is rejected (matches `NUMERIC(18,4)`; Postgres never rounds or overflows silently). Implemented once in `_to_decimal`.
- Currency: the model checks format only (3 letters, upper-cased). Unknown codes are flagged by V019 against `allowed_currencies` in `docs/validation_rules.yaml`, the only place the list lives.
- Missing = `null`. Unsure = value kept + field name in `uncertain_fields`. Never guess, never compute a missing figure.
- Evidence is requested, not enforced by the model. Absence is rule V018 (review), not a parse error.
- `FieldEvidence.superseded` marks retained extraction evidence that no longer supports a corrected current value. The original snippet remains available for audit and is not replacement evidence.
- Pages are 1-based. Images are page 1. For spreadsheets one sheet = one `PageContent` (`sheet_name`, `row_start/end`); very large sheets are split by row range.
- Errors: `{"error": {"code", "message", "details"}}` (`ErrorResponse`). Per-file upload problems go inside `UploadResponse`, status stays 202.
- Pagination: `page`, `page_size` (max 100), responses carry `total`.

## Segmentation and checkpoints (SC1)
A large PDF usually contains many invoices. The worker splits pages into batches (default 10 pages, overlap 1 page so an invoice straddling a boundary is seen whole), calls the Extractor per batch, and writes `checkpoint = {"batches_done": n, "batches_total": N}` after each. A retry resumes at `batches_done`. Invoices that appear in two overlapping batches are merged by (invoice_number, supplier, page range). `invoice.seq` is assigned in page order after merging. Concurrency to the LLM is capped, and 429s use exponential backoff.

## Job state machine
`queued -> running -> succeeded | failed`; `running -> queued` (automatic retry with backoff while attempts < max); `failed -> queued` (manual `POST /jobs/{id}/retry`). Anything else raises `InvalidTransition` (HTTP 409). Document status mirrors the latest job: queued / processing / processed / failed; `rejected` = never entered the pipeline.

## Crash recovery (job lease)
A worker `heartbeat`s `locked_at` every 60 s. Each poll loop first calls `reap_expired`: any `running` job whose `locked_at` is older than 300 s goes back to `queued` (attempts preserved; `claim` increments them) or, if `attempts >= max_attempts`, to `failed` with error "lease expired". Because processing is idempotent (`UNIQUE(document_id, seq)`, batch checkpoints), a reclaimed job is safe to rerun.

## Queue semantics
Every job transition happens inside the queue method, in ONE transaction that also updates
documents.status and appends a processing_events row. Nothing else may change job or document status.

| Call | Job | Document | Event |
|---|---|---|---|
| enqueue | new row queued | queued | job_queued |
| claim | queued->running, attempts+1, locked_by/at, started_at | processing | job_started |
| heartbeat | locked_at=now (only if running AND locked_by=worker, else LeaseLostError) | - | - |
| complete | running->succeeded, finished_at, checkpoint (ownership checked) | processed | job_succeeded |
| fail(retryable, attempts<max) | running->queued, available_at = now + 5s * 2^attempts, lease cleared | queued | job_retry_scheduled |
| fail(non-retryable or attempts>=max) | running->failed, error, finished_at | failed | job_failed |
| retry (manual) | failed->queued, available_at=now, attempts reset to 0 | queued | job_retried |
| reap_expired | expired running -> queued (attempts<max) or failed "lease expired" | queued / failed | job_lease_expired |
A zombie worker that lost its lease gets LeaseLostError on its next heartbeat/complete/fail and must stop without writing results.

## Review policy
`needs_review = any ValidationIssue with triggers_review`. Every `PATCH /invoices/{id}` appends one `invoice_corrections` row per changed field with source `user_correction`, re-runs all rules, rebuilds `search_text` + embedding, and sets status `corrected` if no review-triggering issue remains, else `needs_review`. Original evidence is retained and marked superseded for the changed field; without new source-document evidence, V018 still requires review.

## OCR page quality and field uncertainty
The following is the user-approved R5 policy dated 2026-12-17, not a reconstruction of the original historical requirement. OCR remains best-effort using the existing Tesseract path. Page quality uses the mean of valid word-level confidence scores on a 0–100 scale, with `OCR_LOW_CONFIDENCE_THRESHOLD=60`; unavailable confidence is recorded as unavailable, not high quality. Low-quality classifications produce page-level warnings carried by `PageContent.warnings` and persisted with the source document and page in `document_pages.warnings`. This policy adds no automatic retry or OCR-provider fallback.

Field-level uncertainty remains in `ExtractedInvoice.uncertain_fields`. An OCR quality assessment may add a field only when that field's `FieldEvidence.page` points to a page classified as low quality. It must not infer fields or mark unrelated invoice fields uncertain. Extractor-reported uncertainty is preserved. V017 turns each listed field into a review-triggering issue; invoice-level `needs_review` follows the existing review policy above. A page warning alone is not a field-level V017 issue. No new database column or public API field is part of this policy.

Existing Compose database volumes do not rerun initialization SQL. Apply the idempotent correction-provenance migration from the repository root in PowerShell:

```powershell
Get-Content -Raw backend/db/migrations/0001_correction_provenance.sql |
  docker compose exec -T db psql -U docsys -d docsys -v ON_ERROR_STOP=1 -1
```

The migration preserves correction rows and assigns `user_correction` to existing rows. It is safe to rerun.

## Search
- Keyword: Postgres FTS on `invoices.tsv` / `document_pages.tsv` plus structured filters (supplier, number, currency, date range, status, needs_review).
- Semantic: cosine distance on `invoices.embedding`; Gemini `gemini-embedding-001` stores and embeds queries at 768 dimensions to match `VECTOR(768)`.
- Hybrid: reciprocal-rank fusion of the two lists. `search_text` = invoice number, supplier, customer, currency, line item descriptions, and totals as text.

## Security baseline (NF1)
Magic-byte detection; size and page-count limits; stored filename is a UUID (original name kept only as metadata); uploads dir not served statically; parameterised SQL only; secrets from env; upload rate limit; CORS limited to the frontend origin.
