# Decisions (ADR table)

| # | Decision | Reason | Revisit if |
|---|---|---|---|
| 1 | Python + FastAPI backend (not Node/NestJS) | Existing Python skills; best OCR/PDF/pandas ecosystem. Assignment allows alternatives. | — |
| 2 | PostgreSQL only (relational + FTS + pgvector) | One datastore; financial data is relational; satisfies keyword + semantic search without a separate vector DB. | >1M vectors |
| 3 | Postgres-backed job queue (`SKIP LOCKED`), no Redis/RQ | One fewer service; RQ needs fork (poor on Windows); jobs table doubles as processing history. | Need >~100 jobs/s or cross-service queues: swap `JobQueue` impl for Redis/BullMQ |
| 4 | LLM extracts, Python validates (Decimal) | LLMs are unreliable at arithmetic; deterministic rules are testable. | — |
| 5 | Field-level evidence on every extracted value | Lets a human verify instead of trusting the model; supports "no invention". | — |
| 6 | Page-range segmentation: one PDF may hold many invoices; process in page batches with per-batch checkpoint | The "~1000 pages" in the scenario implies many invoices per file. Retry resumes from checkpoint. | — |
| 7 | No Alembic; `schema.sql` applied at DB init | 5-day scope; schema is contract-checked. | Schema must change on live data |
| 8 | Gemini for extraction and embeddings (gemini-embedding-001 with 768-dimensional output) | Existing integration; one vendor key. | — |
| 9 | Synthetic labeled dataset (generated, with injected errors) plus a few realistic samples; disclosed as such | Hand-labeling is too slow for 5 days; gives exact ground truth. | — |
| 10 | Tesseract in the Docker image | Avoids native OCR install on the dev machine. | — |
| 11 | Duplicates are flagged, never blocked (non-unique indexes) | Humans decide; assignment says "flag for manual review". | — |
| 12 | PDF↔PDF and PDF↔Excel cross-verification scheduled last (S7, stretch) | Named only in the scenario, not in Tasks 1–7. | Core slices finish early |
| 13 | Job lease: 300 s timeout, 60 s heartbeat, `reap_expired` on every poll | A crashed worker must not strand a job in `running`. | Jobs legitimately run >5 min between heartbeats |
| 14 | Money: round half-up to 4 dp, reject >= 1e14, in the model layer | One explicit rule instead of silent DB rounding. | Currencies needing >4 dp |
| 15 | Currency format checked in model, membership checked by V019 | Unknown code should flag for review, not fail the extraction. | — |

| 16 | Pin `fastapi==0.168.0` | API framework for the HTTP service. | â€” |
| 17 | Pin `pydantic==2.14.4` | Runtime validation and serialization for the shared contracts. | â€” |
| 18 | Pin `SQLAlchemy==2.0.54` | SQLAlchemy 2.0 database engine and session management. | â€” |
| 19 | Pin `psycopg[binary]==3.3.10` | PostgreSQL driver for the API and worker processes. | â€” |
| 20 | Pin `uvicorn==0.56.0` | ASGI server for the FastAPI service. | â€” |
| 21 | Pin `setuptools==80.9.0` | Build backend required to install the application package in Docker. | â€” |
| 22 | Pin `google-genai==3.9.0` | Official Google SDK for Gemini structured invoice extraction. | â€” |
| 23 | Pin `PyMuPDF==2.2` | Read digital PDF text layers and page numbers. | â€” |
| 24 | Pin `pytest==9.2.0` as the `test` extra | Run the project unit and integration tests without adding a production runtime dependency. | â€” |
| 25 | Pin `python-multipart==0.0.34` | Parse FastAPI multipart file upload requests. | â€” |
| 26 | Pin `openpyxl==3.1.5` | Read XLSX workbooks and preserve worksheet rows. | â€” |
| 27 | Pin `xlrd==2.0.2` | Read legacy XLS workbooks and preserve worksheet rows. | â€” |
| 28 | Install `tesseract-ocr` and `tesseract-ocr-eng` in the Docker image | PyMuPDF invokes Tesseract for OCR; the configured OCR language is English. Host runs need the Tesseract executable and English trained data too. | Additional OCR languages are required |
| 29 | Pin `xlwt==1.3.0` as a test extra | Generate deterministic legacy XLS fixtures for processor tests. | â€” |
| 30 | Pin `et-xmlfile==2.0.0` | Keep openpyxl's XML streaming dependency deterministic. | â€” |
| 31 | Pin `PyYAML==6.0.4` | Safely load validation tolerances, severities, review flags, and the currency allow-list from the source-of-truth YAML. | - |
| 32 | React + Vite + TypeScript frontend with Vitest and Testing Library | Implement the upload, progress, invoice review/correction, and search UI against the documented FastAPI routes; keep UI tests deterministic and local. | — |

Add a row for every new dependency (rule 7 in AGENTS.md).
