export type JobStatus = 'queued' | 'running' | 'succeeded' | 'failed'
export type DocumentStatus = 'queued' | 'processing' | 'processed' | 'failed' | 'rejected'
export type InvoiceStatus = 'extracted' | 'needs_review' | 'corrected'
export type SearchMode = 'keyword' | 'semantic' | 'hybrid'

export type Page<T> = {
  page: number
  page_size: number
  total: number
  items: T[]
}

export type JobOut = {
  id: string
  document_id: string
  status: JobStatus
  attempts: number
  max_attempts: number
  error: string | null
  progress: Record<string, unknown> | null
  created_at: string
  started_at: string | null
  finished_at: string | null
}

export type DocumentOut = {
  id: string
  filename: string
  file_type: 'pdf' | 'jpg' | 'png' | 'tiff' | 'xlsx' | 'xls' | 'csv' | null
  size_bytes: number
  sha256: string
  status: DocumentStatus
  reject_reason: string | null
  duplicate_of: string | null
  page_count: number | null
  uploaded_at: string
  latest_job: JobOut | null
  invoice_ids: string[]
}

export type UploadItemResult = {
  filename: string
  accepted: boolean
  document: DocumentOut | null
  job_id: string | null
  error: { code: string; message: string; details?: Record<string, unknown> | null } | null
}

export type UploadResponse = { results: UploadItemResult[] }

export type FieldEvidence = {
  field: string
  value: string | null
  source_snippet: string
  page: number | null
  sheet: string | null
  row: number | null
  superseded: boolean
}

export type LineItem = {
  line_no: number
  description: string | null
  quantity: string | null
  unit_price: string | null
  amount: string | null
}

export type ValidationIssue = {
  id: string
  rule_id: string
  severity: 'info' | 'warning' | 'error'
  field: string | null
  message: string
  expected: string | null
  actual: string | null
  triggers_review: boolean
}

export type Correction = {
  id: string
  field: string
  old_value: string | null
  new_value: string | null
  reason: string | null
  corrected_at: string
  source: string
}

export type InvoiceOut = {
  id: string
  document_id: string
  invoice_number: string | null
  invoice_date: string | null
  supplier_name: string | null
  customer_name: string | null
  subtotal: string | null
  tax: string | null
  total: string | null
  currency: string | null
  line_items: LineItem[]
  evidence: FieldEvidence[]
  uncertain_fields: string[]
  page_start: number | null
  page_end: number | null
  status: InvoiceStatus
  needs_review: boolean
  issues: ValidationIssue[]
  corrections: Correction[]
  prompt_version: string | null
  created_at: string
  updated_at: string
}

export type SearchHit = {
  kind: 'invoice' | 'document'
  id: string
  document_id: string
  score: number
  snippet: string | null
  invoice: InvoiceOut | null
}

export type SearchResponse = Page<SearchHit> & { mode: SearchMode }
