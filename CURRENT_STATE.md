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

## In progress
- S0 Docker/Gemini end-to-end verification remains incomplete.
- Proceeding to Step 2 validation and review while retaining live Gemini verification as an outstanding item.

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
- Implement V001–V019 validation and review behavior.
- Revisit live Docker/Gemini end-to-end verification before Slice 3.
- For Slice 3, improve provider reliability: distinguish transient 429/503 errors, implement exponential backoff with jitter, limit concurrent Gemini calls, and record request latency.

## Manual testing
- Step 2: unit tests and live structured Gemini extraction test passed.
- Step 3A: 11 queue integration tests passed; full test suite passed.
- Step 3B: worker and persistence integration tests plus unit tests passed.
- Step 4B: 14 API integration tests passed.
- Latest full test suite: 56 passed, 1 deselected.
- Latest queue integration tests: 11 passed.
- `git diff --check`: clean.
- Docker: database healthy, API and worker running; upload accepted, but live extraction failed due to Gemini timeout.
- Contract checker through S0: 26 passed, 0 failed, 3 pending (future-slice requirements; last recorded result).
- Step 1 processor tests: 24 passed, 4 host OCR tests skipped because Tesseract is absent.
- Step 1 API integration tests: 15 passed against temporary PostgreSQL, including all supported upload types.
- Step 1 Docker OCR smoke check: synthetic scanned PDF, PNG, JPG, and TIFF each returned `INVOICE 9876` using method `ocr`.
