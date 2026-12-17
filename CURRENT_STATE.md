# CURRENT_STATE

Update at the end of every slice. Keep it short.

## Done
- Contract package and contract checker.
- S0 configuration and Docker services.
- Step 2: PDF processor, Gemini structured extraction, pipeline, and unit/live tests.
- Step 3A: PostgreSQL job queue, transactional state changes, ownership checks, lease recovery, and integration tests.
- Step 3B: transactional result persistence, pipeline orchestration, and background worker with heartbeat and graceful shutdown.
- Step 4A: Five S0 API endpoints; per-file upload validation and storage cleanup; document insertion and job enqueue in one transaction.
- Step 4B: API integration coverage for uploads, retrieval, and health; 14 API integration tests pass.
- Step 1: PDF OCR fallback plus JPG, PNG, TIFF, XLSX, XLS, and CSV processing; pages retain extraction method and spreadsheet source ranges.
- Step 2 validation implementation: V001-V019 rules, persisted validation issues, review flags, and focused unit/integration tests.
- Step 5 API implementation: documented result retrieval, keyword/semantic/hybrid search, audited corrections with deterministic revalidation, and queue-backed retry routes; PostgreSQL integration coverage added.
- R5 OCR quality assessment: configurable Tesseract word-confidence threshold, page warnings, evidence-bound V017 uncertainty, and PostgreSQL persistence coverage.
- Evaluation: five synthetic labeled text samples were measured against the configured Gemini model; detailed metrics and scope limitations are recorded in the evaluation report and JSON results.

## In progress
- S0 Docker/Gemini end-to-end verification remains incomplete.
- Frontend, limited extraction evaluation, README, architecture diagram, test-results record, and AI disclosure are complete; the recorded walkthrough remains outstanding.
- Contract checker through S7 reports 26 passed, 1 failed, 0 pending. Twelve due-proof files remain: the S1-S7 slice specifications, walkthrough link, security-limits test, large-PDF test, and two cross-verification tests. S1-S5 remain intentionally unwritten.

## Known issues / open questions
- A live structured Gemini extraction test passed previously, taking approximately 80 seconds.
- Docker services started successfully; database health check and API health endpoint passed.
- A synthetic PDF upload returned HTTP 202 and created a document and job successfully.
- The Docker worker reached Gemini extraction but encountered APITimeoutError after 120 seconds. The job exhausted its three attempts and failed.
- Independent model probes showed intermittent timeouts and HTTP 503 service overload responses. A smaller model previously passed basic generation and Interactions API tests.
- The complete live Docker/Gemini workflow has NOT been verified successfully end to end.
- `main.py` registers concrete router routes because the installed FastAPI version defers included-router entries that the contract checker does not recognize.
- OCR requires Tesseract and English trained data. The Docker image includes both; OCR was verified there against synthetic PDF, PNG, JPG, and TIFF files. Other OCR languages are not installed.

## Next
- Record a real walkthrough if continuing deliverables. Do not reconstruct or write S1-S5 slice specifications.
- Revisit live Docker/Gemini end-to-end verification before Slice 3.
- For Slice 3, improve provider reliability: distinguish transient 429/503 errors, implement exponential backoff with jitter, limit concurrent Gemini calls, and record request latency.

## Manual testing
- Step 2: unit tests and live structured Gemini extraction test passed.
- Step 3A: 11 queue integration tests passed; full test suite passed.
- Step 3B: worker and persistence integration tests plus unit tests passed.
- Step 4B: 14 API integration tests passed.
- Latest full PostgreSQL test suite: 137 passed, 4 skipped, 1 deselected.
- Frontend: 6 Vitest tests passed; TypeScript/Vite production build passed; lint exited 0 with one `react(set-state-in-effect)` warning. Live browser smoke check passed against the rebuilt API retrieval and search routes.
- Evaluation harness unit coverage passed as part of the full suite. Live five-sample synthetic evaluation: 31/40 core fields exact (77.5%), 4/5 schema-valid documents (80%), mean extraction latency 9.3908 s; not end-to-end or production-representative.
- Latest queue integration tests: 11 passed.
- `git diff --check`: clean.
- Docker: database healthy, API and worker running; upload accepted, but live extraction failed due to Gemini timeout.
- Contract checker through S0: 26 passed, 0 failed, 3 pending (future-slice requirements; last recorded result).
- Step 1 processor tests: 24 passed, 4 host OCR tests skipped because Tesseract is absent.
- Step 1 API integration tests: 15 passed against temporary PostgreSQL, including all supported upload types.
- Step 1 Docker OCR smoke check: synthetic scanned PDF, PNG, JPG, and TIFF each returned `INVOICE 9876` using method `ocr`.
- Step 2 Docker validation/worker tests: 57 passed, including every V001-V019 pass/fail case and PostgreSQL persistence/review coverage.
- API image build passed; the container loaded `docs/validation_rules.yaml` with PyYAML 6.0.4 and found all 19 rules.
- Contract checker through S0: 27 passed, 0 failed, 1 pending.
- Contract checker through S7: 26 passed, 1 failed, 0 pending. Traceability IDs, routes, and schemas pass; the due-proof check reports 12 missing files. Preserve historical S0 scope.
- R5 OCR quality tests and full Docker/PostgreSQL test suite passed: 139 passed, 1 deselected. Host `pytest` is unavailable; the complete pytest suite was run in the project container.
