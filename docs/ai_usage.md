# AI-assisted development log (deliverable D9)

Disclosure: Contracts and slice specs were drafted with Claude acting as architect/reviewer and reviewed by the author. Code was implemented by Codex (version not recorded) one slice at a time from those specs. The evaluation dataset is synthetic (see decisions.md #9). Runtime LLM: Gemini (gemini-3.8-flash), prompts in `prompts/`.

Fill one row per slice as you finish it (not on Day 5).

| Date | Slice | Tool | Prompt (path or paste) | What I changed or rejected by hand |
| :--- | :--- | :--- | :--- | :--- |
| 2026-12-13 | S0 Step 2 — PDF processor and Gemini extraction | Codex (version not recorded) | Implementation prompt from ChatGPT conversation | Reviewed implementation, tests, and scope; recorded the live Gemini test result. |
| 2026-12-14 | S0 Step 3A — PostgreSQL job queue | Codex (version not recorded) | Implementation prompt from ChatGPT conversation | Reviewed queue ownership, lease handling, concurrency, and integration tests. |
| 2026-12-15 | S0 Step 3B-2 — background worker | Codex (version not recorded) | Implementation prompt from ChatGPT conversation | Reviewed heartbeat ownership checks, lease-loss persistence guard, timeout behavior, and real-Postgres worker tests. |
| 2026-12-16 | S0 Step 4A - API and document ingestion | Codex (version not recorded) | Implementation prompt from ChatGPT conversation | Reviewed multipart PDF ingestion, database dependency injection, API responses, atomic document/job creation, and error handling. |
| 2026-12-16 | S0 Step 4B - API integration tests | Codex (version not recorded) | Implementation prompt from ChatGPT conversation | Added 14 PostgreSQL-backed API integration tests for upload validation, transaction rollback, retrieval, and health; documented the FastAPI deferred-router registration workaround. No Docker/Gemini end-to-end verification was run. |
| 2026-12-17 | Step 1 - document ingestion expansion | Codex (version not recorded) | Full build execution prompt from ChatGPT conversation | Added scanned-PDF/image OCR and spreadsheet ingestion with source metadata. Verified API uploads against PostgreSQL and ran synthetic OCR smoke checks in the Docker image; no real Gemini call was made. |
| 2026-12-17 | Step 2 - invoice validation V001-V019 | Copilot SDK in VS Code | Implementation and review request in the current conversation | Reviewed the rule implementation and tests; verified Docker build, YAML/PyYAML availability, and PostgreSQL-backed persistence/review behavior. Kept the outstanding Step 3 API route and unrelated contract-check failures out of scope. |
| 2026-12-17 | Steps 3-5 - results, search, corrections, retry, and OCR quality | Copilot SDK in VS Code | Implementation and verification requests in the current conversation | Implemented documented results/search/correction/retry routes, PostgreSQL persistence and fake-embedder tests, plus R5 Tesseract confidence assessment and evidence-bound V017 review. Full Docker/PostgreSQL suite: 139 passed, 1 deselected; no real Gemini call was made. The S5 checker still reports the five intentionally unwritten S1-S5 slice specifications; 20 later-slice proofs are pending. |
