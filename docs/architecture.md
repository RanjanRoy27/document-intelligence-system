# Architecture

The deployed development stack separates interactive API work from slower
document processing. PostgreSQL owns both application state and the job queue;
there is no Redis service.

```mermaid
flowchart LR
    Browser["React + Vite review UI"]
    API["FastAPI API"]
    Files[("Compose uploads volume")]
    DB[("PostgreSQL + pgvector")]
    Queue["processing_jobs queue"]
    Worker["Background worker"]
    Processors["PDF / image / spreadsheet processors"]
    OCR["Tesseract OCR"]
    Gemini["Gemini extraction + embeddings"]
    Search["PostgreSQL FTS + vector search"]

    Browser -->|"Upload, status, results, corrections, search"| API
    API -->|"Store original"| Files
    API -->|"Transaction: document + job"| DB
    DB --> Queue
    Queue -->|"Claim with SKIP LOCKED"| Worker
    Worker --> Processors
    Processors -->|"Scanned pages"| OCR
    Processors -->|"PageContent"| Worker
    Worker -->|"Structured extraction"| Gemini
    Worker -->|"Deterministic validation and persistence"| DB
    Worker -->|"Invoice embeddings"| Gemini
    API -->|"Correction and query embeddings"| Gemini
    DB --> Search
    Search --> API
    API --> Browser
    API -->|"Stream original file"| Files
```

## Component responsibilities

- **React/Vite UI:** uploads multiple documents, polls job status, reviews invoice
  fields and source evidence, submits corrections, and displays keyword,
  semantic, or hybrid search results.
- **FastAPI:** validates and stores uploaded files, creates document/job records
  transactionally, and serves the documented retrieval, retry, correction, and
  search interfaces.
- **Worker:** claims jobs from PostgreSQL, processes extracted pages, invokes
  Gemini for structured extraction and embeddings, applies Python validation,
  and persists results while maintaining queue lease ownership.
- **Processors:** read digital PDF text, use OCR for image-based pages, and
  parse spreadsheet rows into page-like content.
- **PostgreSQL:** stores documents, jobs/events, page text, invoices, line items,
  evidence, corrections, and validation issues. Generated full-text vectors and
  the `VECTOR(768)` invoice embedding support search.
- **Gemini:** supplies extraction and embedding output. It does not decide
  whether invoice arithmetic is valid; deterministic Python rules do.

The source-of-truth details remain in [the API route contract](api_routes.yaml),
[the data contract guide](data_contracts.md), [the database schema](../backend/db/schema.sql),
and [the validation rules](validation_rules.yaml).
