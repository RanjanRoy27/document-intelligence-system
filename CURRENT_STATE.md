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

## In progress
- S0 Docker/Gemini end-to-end verification remains pending.

## Known issues / open questions
- Live Gemini extraction took approximately 80 seconds; model response latency remains variable, with calls bounded by the configured 120-second timeout.
- `main.py` registers concrete router routes because the installed FastAPI version defers included-router entries that the contract checker does not recognize.
- No real Docker/Gemini end-to-end verification has been completed.

## Next
Complete Docker end-to-end verification.

## Manual testing
- Step 2: unit tests and live Gemini test passed.
- Step 3A: 10 integration tests, 17 unit tests, and full test suite passed.
- Step 3B: worker and persistence integration tests plus unit tests passed.
- Step 4B: 14 API integration tests passed; full suite: 56 passed, 1 deselected.
- Contract checker through S0: 26 passed, 0 failed, 3 pending (future-slice requirements).
