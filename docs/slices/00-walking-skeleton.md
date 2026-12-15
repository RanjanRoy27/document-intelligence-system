# Slice 0 — Walking skeleton

**Goal.** One digital PDF goes upload -> job -> text -> Gemini JSON -> Postgres -> `GET /invoices/{id}`, in Docker, with a smoke test. Prove the contracts work before building anything wide.

**Requirements.** R2 (digital PDF only), R6, R7, R11 (upload, job status, invoice result), R12, R13 (persist), D1, D9.

**Files you may create or change.**
`docker-compose.yml`, `Dockerfile`, `.env.example`, `pyproject.toml`, `README.md` (stub), `prompts/invoice_extraction.md`,
`backend/app/main.py`, `backend/app/config.py`, `backend/app/db.py`,
`backend/app/api/{documents,jobs,invoices,health}.py`,
`backend/app/services/{ingest,pipeline}.py`, `backend/app/services/persistence.py`,
`backend/app/processors/pdf_processor.py`, `backend/app/extraction/gemini_extractor.py`,
`backend/app/queue/pg_queue.py`, `backend/app/worker.py`,
`tests/unit/test_contracts.py`, `tests/unit/test_pdf_processor.py`, `tests/unit/test_extraction.py`, `tests/integration/test_walking_skeleton.py`, `tests/integration/test_job_queue.py`, `tests/integration/test_worker.py`, `tests/fixtures/sample_invoice.pdf`,
`tests/conftest.py`, `.gitattributes`, `CURRENT_STATE.md`, `docs/ai_usage.md`, `docs/decisions.md` (append dependency rows only, nothing else).
Do not edit contract files (`contracts.py`, `schema.sql`, `docs/*.yaml`); if one is wrong, stop and ask.

Pin every new dependency to an exact version in `pyproject.toml` and append a matching dependency row to `docs/decisions.md`.

**Interfaces to implement.** `Processor` (PyMuPDF, text layer only), `Extractor` (Google Gen AI SDK package `google-genai`; Gemini structured output validated into `ExtractionResult`; retry once on invalid JSON), `JobQueue` (Postgres, `SKIP LOCKED`, `assert_transition`, all seven methods including `heartbeat` and `reap_expired`). Heartbeat, complete, and fail check that the job is running and owned by `worker_id`; otherwise they raise `LeaseLostError`. Every queue transition updates the job and document and appends its `processing_events` row in one transaction. A worker that loses its lease stops without writing results. Routes: `POST /api/v1/documents`, `GET /api/v1/documents/{id}`, `GET /api/v1/jobs/{id}`, `GET /api/v1/invoices/{id}`, `GET /api/v1/health` exactly as in `docs/api_routes.yaml`.

Confirm the Google Gen AI SDK package, call syntax, and a current Flash model against official Google documentation. Configure the model through `GEMINI_MODEL` in `.env.example` using the verified model name.

**Acceptance criteria.**
1. `docker compose up --build` starts api, worker and postgres (pgvector image); `schema.sql` is applied at DB init.
2. Uploading `sample_invoice.pdf` returns 202 with `results[0].accepted == true` and an explicit `results[0].job_id`; polling `/jobs/{job_id}` reaches `succeeded` within the test timeout.
3. `GET /invoices/{id}` returns an `InvoiceOut`-shaped body, with money as strings and at least one `FieldEvidence`.
4. Pipeline uses a fake `Extractor` in tests (no network). One `@pytest.mark.live` test uses the real Gemini key and is skipped without `GEMINI_API_KEY`.
5. Queue safety, three tests: (a) two concurrent claimers never get the same job; (b) crash recovery: claim a job, never complete it, backdate `locked_at` beyond `JOB_LEASE_SECONDS`, call `reap_expired` -> job is `queued` with `attempts` preserved and a second worker claims it; (c) same setup with `attempts == max_attempts` -> job becomes `failed` with error "lease expired". The worker loop calls `reap_expired` on every poll and `heartbeat` every `JOB_HEARTBEAT_SECONDS`.
   (d) a zombie worker that calls `complete` after its job was reaped and reclaimed gets `LeaseLostError`, and the reclaimed job is untouched. Apply the same ownership protection to `heartbeat` and `fail`.
6. Uploading a non-PDF returns a per-file error inside `UploadResponse` (`accepted=false`, `error` set, no `job_id`); full type handling arrives in S1.
7. `python scripts/check_contracts.py --through S0` exits 0: the app serves the S0 routes and no undocumented `/api/v1` routes (later-slice routes are reported as pending).

**Tests.** `test_contracts.py` (examples round-trip through models; precision policy); `test_walking_skeleton.py` (upload -> succeeded -> invoice); `test_job_queue.py` is S3's proof file but write the three queue tests from criterion 5 there now; illegal transition through the queue raises `InvalidTransition`.

Integration tests use the real Postgres fixture in `tests/conftest.py` (see data_contracts.md Queue semantics). It connects to the Compose `db` service through `TEST_DATABASE_URL`, creates a uniquely named temporary database per test session, applies `backend/db/schema.sql`, then drops the temporary database. If PostgreSQL is unreachable, the fixture fails with instructions to run `docker compose up -d db`; it must not skip. Concurrency tests use separate connections or threads; do not mock PostgreSQL.

**Out of scope.** OCR, images, spreadsheets, validation rules, search, corrections, retry endpoint, frontend, segmentation, embeddings.

**Risks.** Gemini structured-output schema may reject Decimal/date types: send a JSON schema of strings and validate into the Pydantic model afterwards. Check the current SDK docs for the model name and call syntax rather than guessing.
