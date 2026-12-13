# AGENTS.md — read this first, every session

Project: AI-Powered Document Intelligence System (recruiter assignment; see `TASK.md`).
Flow: upload -> background job -> read pages (digital / OCR / spreadsheet) -> LLM extracts invoices -> Python validates -> Postgres -> search + review UI.

## Stack (decided; see docs/decisions.md — do not re-litigate)
- Backend: Python 3.11+, FastAPI, SQLAlchemy 2.0, Pydantic v2. Worker: same image, separate process.
- DB: PostgreSQL + pgvector. The job queue is a Postgres table (`processing_jobs`, `FOR UPDATE SKIP LOCKED`). No Redis.
- OCR: Tesseract + OpenCV, installed in the Docker image. PDFs: PyMuPDF. Sheets: openpyxl, pandas (+xlrd for .xls).
- LLM: Gemini (model name from env). Embeddings: Gemini, 768 dims. Frontend: React + Vite + TypeScript.

## Source-of-truth files (never restate their contents; link to them)
- `backend/app/schemas/contracts.py` — models, enums, job state machine, interfaces
- `backend/db/schema.sql` — tables (applied at DB init; no Alembic)
- `docs/api_routes.yaml` — routes, `docs/validation_rules.yaml` — rules, `docs/traceability.yaml` — R-id -> slice -> tests
- `docs/data_contracts.md` — how the pieces fit; `docs/slices/NN-*.md` — your task for the current slice

## Hard rules
1. The LLM extracts; Python verifies. No LLM call may decide whether numbers add up.
2. All money is `Decimal` (NUMERIC in DB, string in JSON). Never `float`.
3. Never invent values: unknown = `null`, plus `uncertain_fields` when unsure. Prompts must request `FieldEvidence` for every non-null core field, and the extractor never fabricates it. A missing one is accepted at extraction and flagged later by rule V018, never rejected or retried.
4. No business logic in route handlers. Routes call services; services call processors/extractor/validator.
5. All job status changes go through `assert_transition`. Job processing must be idempotent (retry never duplicates invoices: `UNIQUE(document_id, seq)`). Workers heartbeat and call `reap_expired` (lease in `contracts.py`).
6. Magic-byte file detection, size limits, never trust filename or client content-type. A bad file never fails the batch.
7. No new dependency without a one-line entry in `docs/decisions.md`.
8. Touch only files named in the current slice spec. If something else must change, stop and ask.
9. If a contract looks ambiguous or wrong: STOP AND ASK. Do not invent or silently "fix" it. Contract edits are separate commits prefixed `contract:`.
10. No secrets, uploaded documents or `.env` in git. Config via environment variables (`.env.example` lists them).

## Commands (Windows-friendly; `make` targets are aliases)
- Contracts: `python scripts/check_contracts.py --through S<n>`   (make check-contracts)
- Tests: `pytest -q`    Stack: `docker compose up --build`
- Tests must not call the real Gemini API; use a fake `Extractor`. Real-API smoke tests are marked `@pytest.mark.live`.

## Definition of done (per slice)
- Acceptance criteria in the slice spec all met; listed tests exist and pass (run them, paste output).
- `python scripts/check_contracts.py --through S<n>` exits 0.
- `git diff --stat` touches only allowed files.
- `CURRENT_STATE.md` and `docs/ai_usage.md` updated.
- Final message = changed files, test output, remaining limitations. Never claim a test passed without running it.
