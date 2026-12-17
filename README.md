# AI-Powered Document Intelligence System

A local-development document processing system with a FastAPI API, a separate
PostgreSQL-backed worker, PostgreSQL full-text/vector search, and a React/Vite
review interface. The API accepts uploads and enqueues work; OCR and extraction
run asynchronously.

## Quick start (Windows / Docker Desktop)

1. Copy `.env.example` to `.env`, set `GEMINI_API_KEY` to a valid key, and keep
   `.env` local:

   ```powershell
   Copy-Item .env.example .env
   notepad .env
   ```
2. From the repository root, start the services:

   ```powershell
   docker compose up --build
   ```

3. Open the API documentation at <http://localhost:8000/docs>.
4. In another terminal, start the frontend:

   ```powershell
   Set-Location frontend
   npm ci
   npm run dev
   ```

   Open the Vite URL printed in the terminal. The development server proxies
   `/api` requests to `http://localhost:8000`.

The Compose stack runs PostgreSQL with pgvector, the FastAPI API, and a separate
worker. The API and worker share the `uploads` volume. The database initializes
from [`backend/db/schema.sql`](backend/db/schema.sql) when its data volume is
first created. Existing volumes do not automatically apply later schema changes.

## Backend tests

Install Python 3.11 and the test extra, then start the database:

```powershell
py -3.11 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e ".[test]"
docker compose up -d db
$env:TEST_DATABASE_URL = "postgresql+psycopg://docsys:docsys-local-only@localhost:5432/docsys"
.\.venv\Scripts\python.exe -m pytest -q
```

Adjust the test database URL if the Compose credentials were changed. The pytest
configuration excludes `@pytest.mark.live` tests by default; ordinary automated
tests use fake extractors and do not call Gemini. OCR-specific tests may skip on
hosts without Tesseract and English trained data; the Docker image includes
both.

## Frontend checks

From `frontend/`, run:

```powershell
npm ci
npm test
npm run build
npm run lint
```

## Contracts and project references

- [API routes](docs/api_routes.yaml), [validation rules](docs/validation_rules.yaml),
  [data contracts](docs/data_contracts.md), and
  [requirement traceability](docs/traceability.yaml) define the system contracts.
- [Architecture](docs/architecture.md) describes the runtime components.
- [Evaluation report](docs/evaluation_report.md) records measured synthetic
  extraction results and their limitations.
- [AI-assisted development disclosure](docs/ai_usage.md) and
  [decisions](docs/decisions.md) record project decisions and assistance.

## Evaluation limitations

The checked-in evaluation uses five synthetic, already-extracted invoice text
samples. It is an extraction smoke evaluation, not a production accuracy or
end-to-end processing benchmark. See the [report](docs/evaluation_report.md)
before interpreting its metrics.
