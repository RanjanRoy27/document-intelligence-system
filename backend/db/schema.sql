-- Database schema (source of truth). PostgreSQL 15+ with the pgvector extension.
-- Money = NUMERIC(18,4), never float. Enum-like columns use CHECK constraints whose values
-- must equal the enums in backend/app/schemas/contracts.py (verified by scripts/check_contracts.py).
-- Embedding dimension 768: request it from the embedding model (output dimensionality) and keep it fixed.
-- Changing this file is a contract change: commit separately with prefix `contract:`.

CREATE EXTENSION IF NOT EXISTS vector;
CREATE EXTENSION IF NOT EXISTS pgcrypto;  -- gen_random_uuid()

-- ---------------------------------------------------------------- documents
CREATE TABLE documents (
    id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    filename        TEXT        NOT NULL,
    file_type       TEXT        CHECK (file_type IN ('pdf','jpg','png','tiff','xlsx','xls','csv')),
    size_bytes      BIGINT      NOT NULL,
    sha256          CHAR(64)    NOT NULL,
    storage_path    TEXT        NOT NULL,
    status          TEXT        NOT NULL CHECK (status IN ('queued','processing','processed','failed','rejected')),
    reject_reason   TEXT,
    duplicate_of    UUID        REFERENCES documents(id),
    page_count      INTEGER,
    uploaded_at     TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX idx_documents_sha256 ON documents (sha256);      -- non-unique: duplicates are flagged, not blocked
CREATE INDEX idx_documents_status ON documents (status);

-- ------------------------------------------------- processing_jobs (the queue)
-- Claim with: SELECT ... WHERE status='queued' AND available_at <= now()
--             ORDER BY created_at FOR UPDATE SKIP LOCKED LIMIT 1
CREATE TABLE processing_jobs (
    id            UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    document_id   UUID        NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
    status        TEXT        NOT NULL CHECK (status IN ('queued','running','succeeded','failed')),
    attempts      INTEGER     NOT NULL DEFAULT 0,
    max_attempts  INTEGER     NOT NULL DEFAULT 3,
    available_at  TIMESTAMPTZ NOT NULL DEFAULT now(),         -- backoff: set in the future on retry
    locked_by     TEXT,
    locked_at     TIMESTAMPTZ,
    checkpoint    JSONB,                                      -- e.g. {"batches_done":3,"batches_total":10}
    error         TEXT,
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    started_at    TIMESTAMPTZ,
    finished_at   TIMESTAMPTZ
);
CREATE INDEX idx_jobs_claim ON processing_jobs (available_at) WHERE status = 'queued';
CREATE INDEX idx_jobs_document ON processing_jobs (document_id);

-- -------------------------------------------- processing_events (history / audit)
CREATE TABLE processing_events (
    id          BIGSERIAL PRIMARY KEY,
    document_id UUID        NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
    job_id      UUID        REFERENCES processing_jobs(id) ON DELETE SET NULL,
    event       TEXT        NOT NULL,   -- uploaded, job_queued, job_started, page_ocr, extracted, validated, job_failed, job_retried ...
    detail      JSONB,
    at          TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX idx_events_document ON processing_events (document_id, at);

-- ------------------------------------------- document_pages (extracted text)
CREATE TABLE document_pages (
    id           BIGSERIAL PRIMARY KEY,
    document_id  UUID        NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
    page_number  INTEGER     NOT NULL,
    method       TEXT        NOT NULL CHECK (method IN ('digital','ocr','spreadsheet')),
    sheet_name   TEXT,
    row_start    INTEGER,
    row_end      INTEGER,
    text         TEXT        NOT NULL,
    warnings     TEXT[]      NOT NULL DEFAULT '{}',
    tsv          TSVECTOR GENERATED ALWAYS AS (to_tsvector('simple', text)) STORED,
    UNIQUE (document_id, page_number)
);
CREATE INDEX idx_pages_tsv ON document_pages USING GIN (tsv);

-- ------------------------------------------------------------------ invoices
CREATE TABLE invoices (
    id               UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    document_id      UUID        NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
    seq              INTEGER     NOT NULL DEFAULT 1,           -- Nth invoice found in the document
    invoice_number   TEXT,
    invoice_date     DATE,
    supplier_name    TEXT,
    customer_name    TEXT,
    subtotal         NUMERIC(18,4),
    tax              NUMERIC(18,4),
    total            NUMERIC(18,4),
    currency         CHAR(3),
    evidence         JSONB       NOT NULL DEFAULT '[]',        -- list[FieldEvidence]
    uncertain_fields TEXT[]      NOT NULL DEFAULT '{}',
    page_start       INTEGER,
    page_end         INTEGER,
    status           TEXT        NOT NULL CHECK (status IN ('extracted','needs_review','corrected')),
    needs_review     BOOLEAN     NOT NULL DEFAULT FALSE,
    prompt_version   TEXT,
    model            TEXT,
    search_text      TEXT        NOT NULL DEFAULT '',          -- denormalised text for FTS + embedding
    tsv              TSVECTOR GENERATED ALWAYS AS (to_tsvector('simple', search_text)) STORED,
    embedding        VECTOR(768),
    created_at       TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at       TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (document_id, seq)                                  -- makes job retries idempotent
);
CREATE INDEX idx_invoices_dupe    ON invoices (lower(supplier_name), invoice_number);  -- non-unique: duplicates are flagged
CREATE INDEX idx_invoices_review  ON invoices (needs_review);
CREATE INDEX idx_invoices_date    ON invoices (invoice_date);
CREATE INDEX idx_invoices_tsv     ON invoices USING GIN (tsv);
CREATE INDEX idx_invoices_embed   ON invoices USING hnsw (embedding vector_cosine_ops);

CREATE TABLE invoice_line_items (
    id          BIGSERIAL PRIMARY KEY,
    invoice_id  UUID        NOT NULL REFERENCES invoices(id) ON DELETE CASCADE,
    line_no     INTEGER     NOT NULL,
    description TEXT,
    quantity    NUMERIC(18,4),
    unit_price  NUMERIC(18,4),
    amount      NUMERIC(18,4),
    UNIQUE (invoice_id, line_no)
);

-- ---------------------------------------------------------- validation_issues
CREATE TABLE validation_issues (
    id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    invoice_id      UUID        NOT NULL REFERENCES invoices(id) ON DELETE CASCADE,
    rule_id         TEXT        NOT NULL,
    severity        TEXT        NOT NULL CHECK (severity IN ('info','warning','error')),
    field           TEXT,
    message         TEXT        NOT NULL,
    expected        TEXT,
    actual          TEXT,
    triggers_review BOOLEAN     NOT NULL,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX idx_issues_invoice ON validation_issues (invoice_id);

-- ------------------------------------------------------- invoice_corrections
CREATE TABLE invoice_corrections (
    id           UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    invoice_id   UUID        NOT NULL REFERENCES invoices(id) ON DELETE CASCADE,
    field        TEXT        NOT NULL,
    old_value    TEXT,
    new_value    TEXT,
    reason       TEXT,
    source       TEXT        NOT NULL DEFAULT 'user_correction',
    corrected_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX idx_corrections_invoice ON invoice_corrections (invoice_id);
