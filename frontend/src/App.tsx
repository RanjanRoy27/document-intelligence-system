import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import type { FormEvent, RefObject } from 'react'
import {
  api,
  ApiError,
  type CorrectionRequest,
} from './api'
import type {
  DocumentOut,
  InvoiceOut,
  SearchHit,
  SearchMode,
  UploadItemResult,
} from './types'
import './App.css'

type View = 'documents' | 'review' | 'search'

type CorrectionForm = {
  invoice_number: string
  invoice_date: string
  supplier_name: string
  customer_name: string
  subtotal: string
  tax: string
  total: string
  currency: string
  reason: string
}

const EMPTY_CORRECTION: CorrectionForm = {
  invoice_number: '',
  invoice_date: '',
  supplier_name: '',
  customer_name: '',
  subtotal: '',
  tax: '',
  total: '',
  currency: '',
  reason: '',
}

function messageFrom(error: unknown): string {
  return error instanceof ApiError
    ? error.message
    : error instanceof Error
      ? error.message
      : 'Something went wrong. Please try again.'
}

function correctionFrom(invoice: InvoiceOut): CorrectionForm {
  return {
    invoice_number: invoice.invoice_number ?? '',
    invoice_date: invoice.invoice_date ?? '',
    supplier_name: invoice.supplier_name ?? '',
    customer_name: invoice.customer_name ?? '',
    subtotal: invoice.subtotal ?? '',
    tax: invoice.tax ?? '',
    total: invoice.total ?? '',
    currency: invoice.currency ?? '',
    reason: '',
  }
}

function formatDate(value: string | null): string {
  if (!value) return '—'
  const parsed = new Date(`${value}T00:00:00`)
  return Number.isNaN(parsed.getTime())
    ? value
    : parsed.toLocaleDateString(undefined, {
        year: 'numeric',
        month: 'short',
        day: 'numeric',
      })
}

function statusClass(status: string): string {
  return `status status-${status.replaceAll('_', '-')}`
}

function progressLabel(document: DocumentOut): string {
  const stage = document.latest_job?.progress?.stage
  if (typeof stage === 'string') return stage
  return document.latest_job?.status ?? '—'
}

function App() {
  const [view, setView] = useState<View>('documents')
  const [documents, setDocuments] = useState<DocumentOut[]>([])
  const [documentsLoading, setDocumentsLoading] = useState(true)
  const [apiConnected, setApiConnected] = useState(false)
  const [invoiceRows, setInvoiceRows] = useState<InvoiceOut[]>([])
  const [invoicesLoading, setInvoicesLoading] = useState(false)
  const [selectedDocumentId, setSelectedDocumentId] = useState<string | undefined>()
  const [selectedInvoice, setSelectedInvoice] = useState<InvoiceOut | null>(null)
  const [correction, setCorrection] = useState<CorrectionForm>(EMPTY_CORRECTION)
  const [query, setQuery] = useState('')
  const [searchMode, setSearchMode] = useState<SearchMode>('keyword')
  const [searchResults, setSearchResults] = useState<SearchHit[]>([])
  const [searchLoading, setSearchLoading] = useState(false)
  const [files, setFiles] = useState<File[]>([])
  const [uploading, setUploading] = useState(false)
  const [uploadResults, setUploadResults] = useState<UploadItemResult[]>([])
  const [error, setError] = useState('')
  const [notice, setNotice] = useState('')
  const [savingCorrection, setSavingCorrection] = useState(false)
  const fileInput = useRef<HTMLInputElement>(null)

  const refreshDocuments = useCallback(async () => {
    try {
      const response = await api.listDocuments()
      setDocuments(response.items)
      setApiConnected(true)
      setError('')
    } catch (requestError) {
      setApiConnected(false)
      setError(messageFrom(requestError))
    } finally {
      setDocumentsLoading(false)
    }
  }, [])

  const loadInvoices = useCallback(async (needsReview?: boolean, documentId?: string) => {
    setInvoicesLoading(true)
    setError('')
    try {
      const response = await api.listInvoices({ needs_review: needsReview, document_id: documentId })
      setInvoiceRows(response.items)
      const nextInvoice = selectedInvoice
        ? response.items.find((invoice) => invoice.id === selectedInvoice.id) ?? null
        : response.items[0] ?? null
      setSelectedInvoice(nextInvoice)
      setCorrection(nextInvoice ? correctionFrom(nextInvoice) : EMPTY_CORRECTION)
    } catch (requestError) {
      setError(messageFrom(requestError))
    } finally {
      setInvoicesLoading(false)
    }
  }, [selectedInvoice])

  useEffect(() => {
    void refreshDocuments()
    const timer = window.setInterval(() => {
      void refreshDocuments()
    }, 5000)
    return () => window.clearInterval(timer)
  }, [refreshDocuments])

  const activeJobs = useMemo(
    () => documents.filter((document) => ['queued', 'processing'].includes(document.status)).length,
    [documents],
  )

  function selectInvoice(invoice: InvoiceOut) {
    setSelectedInvoice(invoice)
    setCorrection(correctionFrom(invoice))
  }
  async function openReviewQueue() {
    setView('review')
    setSelectedDocumentId(undefined)
    await loadInvoices(true)
  }

  async function openDocumentInvoices(document: DocumentOut) {
    setView('documents')
    setSelectedDocumentId(document.id)
    await loadInvoices(undefined, document.id)
  }

  function chooseView(nextView: View) {
    setView(nextView)
    setError('')
    setNotice('')
    setSelectedDocumentId(undefined)
    setSelectedInvoice(null)
    if (nextView === 'review') void loadInvoices(true)
  }

  function selectFiles(selected: FileList | File[]) {
    setFiles(Array.from(selected))
    setUploadResults([])
    setError('')
  }

  async function uploadSelectedFiles() {
    if (!files.length) return
    setUploading(true)
    setError('')
    setNotice('')
    try {
      const response = await api.uploadDocuments(files)
      setUploadResults(response.results)
      setFiles([])
      setNotice(`${response.results.filter((item) => item.accepted).length} file(s) queued for processing.`)
      await refreshDocuments()
    } catch (requestError) {
      setError(messageFrom(requestError))
    } finally {
      setUploading(false)
    }
  }

  async function retryDocument(document: DocumentOut) {
    if (!document.latest_job) return
    setError('')
    setNotice('')
    try {
      await api.retryJob(document.latest_job.id)
      setNotice(`Retry queued for ${document.filename}.`)
      await refreshDocuments()
    } catch (requestError) {
      setError(messageFrom(requestError))
    }
  }

  async function runSearch(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    setSearchLoading(true)
    setError('')
    try {
      const response = await api.search(query, searchMode)
      setSearchResults(response.items)
    } catch (requestError) {
      setError(messageFrom(requestError))
      setSearchResults([])
    } finally {
      setSearchLoading(false)
    }
  }

  async function openSearchHit(hit: SearchHit) {
    if (hit.kind === 'invoice' && hit.invoice) {
      setSelectedDocumentId(undefined)
      setInvoiceRows([hit.invoice])
      selectInvoice(hit.invoice)
      setView('review')
      return
    }
    const document = documents.find((item) => item.id === hit.document_id)
    if (document) {
      await openDocumentInvoices(document)
      return
    }
    try {
      const loadedDocument = await api.getDocument(hit.document_id)
      setDocuments((current) => [loadedDocument, ...current.filter((item) => item.id !== loadedDocument.id)])
      await openDocumentInvoices(loadedDocument)
    } catch (requestError) {
      setError(messageFrom(requestError))
    }
  }

  async function saveCorrection(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (!selectedInvoice) return
    setSavingCorrection(true)
    setError('')
    setNotice('')
    const payload: CorrectionRequest = {
      invoice_number: correction.invoice_number || null,
      invoice_date: correction.invoice_date || null,
      supplier_name: correction.supplier_name || null,
      customer_name: correction.customer_name || null,
      subtotal: correction.subtotal || null,
      tax: correction.tax || null,
      total: correction.total || null,
      currency: correction.currency || null,
      reason: correction.reason || null,
    }
    try {
      const updated = await api.correctInvoice(selectedInvoice.id, payload)
      setSelectedInvoice(updated)
      setCorrection(correctionFrom(updated))
      setInvoiceRows((rows) => rows.map((row) => row.id === updated.id ? updated : row))
      setNotice('Correction saved and validation rules rerun.')
      if (view === 'review' && selectedDocumentId === undefined && updated.needs_review === false) {
        await loadInvoices(true)
      }
    } catch (requestError) {
      setError(messageFrom(requestError))
    } finally {
      setSavingCorrection(false)
    }
  }

  const pageTitle = view === 'review' ? 'Invoice review' : view === 'search' ? 'Search' : 'Documents'

  return (
    <div className="app-shell">
      <aside className="sidebar">
        <a className="brand" href="#" onClick={(event) => { event.preventDefault(); chooseView('documents') }}>
          <span className="brand-mark" aria-hidden="true">D</span>
          <span><strong>Ledgerline</strong><small>DOCUMENT INTELLIGENCE</small></span>
        </a>
        <div className="workspace-label">WORKSPACE</div>
        <nav className="primary-nav" aria-label="Primary navigation">
          <button className={view === 'documents' ? 'nav-item active' : 'nav-item'} onClick={() => chooseView('documents')}>
            <span className="nav-icon" aria-hidden="true">▤</span> Documents
            <span className="nav-count">{documents.length}</span>
          </button>
          <button className={view === 'review' ? 'nav-item active' : 'nav-item'} onClick={() => void openReviewQueue()}>
            <span className="nav-icon" aria-hidden="true">◉</span> Review queue
          </button>
          <button className={view === 'search' ? 'nav-item active' : 'nav-item'} onClick={() => chooseView('search')}>
            <span className="nav-icon" aria-hidden="true">⌕</span> Search
          </button>
        </nav>
        <div className="sidebar-bottom">
          <span className={apiConnected ? 'connection-dot' : 'connection-dot disconnected'} />
          <span><strong>{apiConnected ? 'API connected' : 'API unavailable'}</strong><small>Polling every 5 seconds</small></span>
        </div>
      </aside>

      <main className="main-area">
        <header className="topbar">
          <div className="breadcrumbs">Workspace <span>/</span> {pageTitle}</div>
          <div className="topbar-actions">
            <span className={apiConnected ? 'live-indicator' : 'live-indicator offline'}><i /> {!apiConnected ? 'API unavailable' : activeJobs ? `${activeJobs} processing` : 'All systems ready'}</span>
            <button className="avatar" aria-label="User account">JL</button>
          </div>
        </header>

        <div className="page-content">
          <div className="page-heading">
            <div>
              <p className="eyebrow">{view === 'review' ? 'QUALITY CONTROL' : view === 'search' ? 'FIND A RECORD' : 'YOUR WORKSPACE'}</p>
              <h1>{view === 'review' ? 'Invoice review' : view === 'search' ? 'Search records' : 'Documents'}</h1>
              <p className="page-subtitle">
                {view === 'review'
                  ? 'Review extracted details, resolve validation flags, and save corrections.'
                  : view === 'search'
                    ? 'Search extracted invoices and source document text.'
                    : 'Upload, monitor, and review your incoming documents.'}
              </p>
            </div>
            {view !== 'search' && (
              <button className="button button-primary" onClick={() => chooseView('documents')}>
                <span aria-hidden="true">＋</span> Upload documents
              </button>
            )}
          </div>

          {error && <div className="alert alert-error" role="alert">{error}</div>}
          {notice && <div className="alert alert-success" role="status">{notice}</div>}

          {view === 'documents' && (
            <section aria-label="Document workspace">
              <div className="stats-grid">
                <article className="stat-card"><span className="stat-label">Total documents</span><strong>{documents.length}</strong><span className="stat-foot">In your workspace</span></article>
                <article className="stat-card"><span className="stat-label">Processing</span><strong>{activeJobs}</strong><span className="stat-foot">Updates automatically</span></article>
                <article className="stat-card"><span className="stat-label">Processed</span><strong>{documents.filter((document) => document.status === 'processed').length}</strong><span className="stat-foot">Ready to review</span></article>
                <article className="stat-card"><span className="stat-label">Needs attention</span><strong>{documents.filter((document) => document.status === 'failed').length}</strong><span className="stat-foot">Failed jobs can be retried</span></article>
              </div>

              <UploadPanel
                fileInput={fileInput}
                files={files}
                uploading={uploading}
                results={uploadResults}
                onSelectFiles={selectFiles}
                onUpload={() => void uploadSelectedFiles()}
              />

              <div className="section-heading">
                <div><h2>{selectedDocumentId ? 'Document invoices' : 'Recent documents'}</h2><p>{selectedDocumentId ? 'Extracted results for the selected source.' : 'Processing status refreshes automatically.'}</p></div>
                <button className="button button-secondary" onClick={() => void refreshDocuments()}>Refresh</button>
              </div>
              <DocumentTable
                documents={documents.filter((document) => !selectedDocumentId || document.id === selectedDocumentId)}
                loading={documentsLoading}
                onOpenInvoices={(document) => void openDocumentInvoices(document)}
                onRetry={(document) => void retryDocument(document)}
                onViewJob={(document) => setNotice(document.latest_job?.progress ? `Progress: ${JSON.stringify(document.latest_job.progress)}` : `Job status: ${document.latest_job?.status ?? 'not available'}`)}
              />
              {selectedDocumentId && <button className="text-button back-link" onClick={() => { setSelectedDocumentId(undefined); setInvoiceRows([]) }}>← Back to all documents</button>}
              {selectedDocumentId && <InvoiceRows invoices={invoiceRows} loading={invoicesLoading} selectedId={selectedInvoice?.id} onSelect={selectInvoice} />}
              {selectedInvoice && selectedDocumentId && <InvoiceDetail invoice={selectedInvoice} documents={documents} correction={correction} saving={savingCorrection} onCorrectionChange={setCorrection} onSubmit={saveCorrection} />}
            </section>
          )}

          {view === 'review' && (
            <div className="review-layout">
              <section className="panel invoice-list-panel">
                <div className="panel-heading"><div><h2>Needs review</h2><p>{invoiceRows.length} invoice(s)</p></div><button className="icon-button" aria-label="Refresh review queue" onClick={() => void loadInvoices(true)}>↻</button></div>
                <InvoiceRows invoices={invoiceRows} loading={invoicesLoading} selectedId={selectedInvoice?.id} onSelect={selectInvoice} />
              </section>
              <section className="review-detail">
                {selectedInvoice
                  ? <InvoiceDetail invoice={selectedInvoice} documents={documents} correction={correction} saving={savingCorrection} onCorrectionChange={setCorrection} onSubmit={saveCorrection} />
                  : <div className="empty-state panel"><div className="empty-icon">✓</div><h2>Queue is clear</h2><p>Invoices that need attention will appear here.</p></div>}
              </section>
            </div>
          )}

          {view === 'search' && (
            <section>
              <form className="search-form panel" aria-label="Search records" onSubmit={(event) => void runSearch(event)}>
                <label className="search-input-wrap"><span aria-hidden="true">⌕</span><input aria-label="Search query" value={query} onChange={(event) => setQuery(event.target.value)} placeholder="Try a supplier, invoice number, or phrase" /></label>
                <label className="mode-select-label">Search type
                  <select aria-label="Search type" value={searchMode} onChange={(event) => setSearchMode(event.target.value as SearchMode)}>
                    <option value="keyword">Keyword</option><option value="semantic">Semantic</option><option value="hybrid">Hybrid</option>
                  </select>
                </label>
                <button className="button button-primary" type="submit" disabled={!query.trim() || searchLoading}>{searchLoading ? 'Searching…' : 'Search'}</button>
              </form>
              <div className="section-heading search-results-heading"><div><h2>Results</h2><p>{searchResults.length ? `${searchResults.length} matching records` : 'Run a search to find matching records.'}</p></div></div>
              <SearchResults results={searchResults} loading={searchLoading} onOpen={(hit) => void openSearchHit(hit)} />
            </section>
          )}
        </div>
      </main>
    </div>
  )
}

type UploadPanelProps = {
  fileInput: RefObject<HTMLInputElement | null>
  files: File[]
  uploading: boolean
  results: UploadItemResult[]
  onSelectFiles: (files: FileList | File[]) => void
  onUpload: () => void
}

function UploadPanel({ fileInput, files, uploading, results, onSelectFiles, onUpload }: UploadPanelProps) {
  return (
    <div className="upload-panel">
      <input
        ref={fileInput}
        className="visually-hidden"
        aria-label="Choose documents"
        type="file"
        multiple
        accept=".pdf,.jpg,.jpeg,.png,.tif,.tiff,.xlsx,.xls,.csv"
        onChange={(event) => { if (event.target.files) onSelectFiles(event.target.files) }}
      />
      <div
        className="dropzone"
        onDragOver={(event) => event.preventDefault()}
        onDrop={(event) => { event.preventDefault(); onSelectFiles(event.dataTransfer.files) }}
      >
        <div className="upload-icon" aria-hidden="true">↑</div>
        <div><strong>Drop documents here</strong><span>PDF, images, Excel, or CSV · select multiple files</span></div>
        <button className="button button-secondary" onClick={() => fileInput.current?.click()}>Browse files</button>
      </div>
      {files.length > 0 && (
        <div className="selected-files">
          <div className="selected-files-heading"><strong>{files.length} selected</strong><button className="text-button" onClick={() => onSelectFiles([])}>Clear</button></div>
          {files.map((file) => <div className="selected-file" key={`${file.name}-${file.size}`}><span>▧</span>{file.name}<small>{(file.size / 1024).toFixed(0)} KB</small></div>)}
          <button className="button button-primary" onClick={onUpload} disabled={uploading}>{uploading ? 'Uploading…' : 'Upload and process'}</button>
        </div>
      )}
      {results.length > 0 && <div className="upload-results" aria-label="Upload results">{results.map((result, index) => <div key={`${result.filename}-${index}`} className={result.accepted ? 'upload-result accepted' : 'upload-result rejected'}><span>{result.accepted ? '✓' : '!'}</span><strong>{result.filename}</strong><span>{result.accepted ? `Queued · job ${result.job_id?.slice(0, 8)}` : result.error?.message}</span></div>)}</div>}
    </div>
  )
}

type DocumentTableProps = {
  documents: DocumentOut[]
  loading: boolean
  onOpenInvoices: (document: DocumentOut) => void
  onRetry: (document: DocumentOut) => void
  onViewJob: (document: DocumentOut) => void
}

function DocumentTable({ documents, loading, onOpenInvoices, onRetry, onViewJob }: DocumentTableProps) {
  if (loading) return <div className="empty-state panel">Loading documents…</div>
  if (!documents.length) return <div className="empty-state panel"><div className="empty-icon">▤</div><h2>No documents yet</h2><p>Upload a PDF, image, spreadsheet, or CSV to get started.</p></div>
  return (
    <div className="table-wrap panel">
      <table>
        <thead><tr><th>Document</th><th>Uploaded</th><th>Pages</th><th>Status</th><th>Progress</th><th /></tr></thead>
        <tbody>
          {documents.map((document) => (
            <tr key={document.id}>
              <td><div className="document-cell"><span className="file-icon">{document.file_type?.toUpperCase().slice(0, 3) ?? 'DOC'}</span><span><strong>{document.filename}</strong><small>{document.file_type?.toUpperCase() ?? 'Document'} · {(document.size_bytes / 1024).toFixed(0)} KB</small></span></div></td>
              <td>{new Date(document.uploaded_at).toLocaleDateString()}</td>
              <td>{document.page_count ?? '—'}</td>
              <td><span className={statusClass(document.status)}>{document.status.replaceAll('_', ' ')}</span></td>
              <td><button className="text-button progress-button" onClick={() => onViewJob(document)}>{progressLabel(document)}</button></td>
              <td className="row-actions">
                {document.invoice_ids.length > 0 && <button className="text-button" onClick={() => onOpenInvoices(document)}>View results</button>}
                {document.status === 'failed' && document.latest_job && <button className="text-button retry-button" onClick={() => onRetry(document)}>Retry</button>}
                {document.file_type && <a className="file-link" href={`${api.baseUrl}/documents/${document.id}/file`} target="_blank" rel="noreferrer">Source</a>}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  )
}

type InvoiceRowsProps = {
  invoices: InvoiceOut[]
  loading: boolean
  selectedId?: string
  onSelect: (invoice: InvoiceOut) => void
}

function InvoiceRows({ invoices, loading, selectedId, onSelect }: InvoiceRowsProps) {
  if (loading) return <div className="empty-state compact">Loading invoices…</div>
  if (!invoices.length) return <div className="empty-state compact">No invoices found.</div>
  return (
    <div className="invoice-row-list">
      {invoices.map((invoice) => (
        <button key={invoice.id} className={selectedId === invoice.id ? 'invoice-row selected' : 'invoice-row'} onClick={() => onSelect(invoice)}>
          <span className="invoice-row-top"><strong>{invoice.invoice_number ?? 'Untitled invoice'}</strong><span className={statusClass(invoice.status)}>{invoice.status.replaceAll('_', ' ')}</span></span>
          <span>{invoice.supplier_name ?? 'Unknown supplier'}</span>
          <span className="invoice-row-foot"><small>{formatDate(invoice.invoice_date)}</small><small>{invoice.currency ?? ''} {invoice.total ?? '—'}</small></span>
          {invoice.issues.filter((issue) => issue.triggers_review).length > 0 && <span className="issue-count">{invoice.issues.filter((issue) => issue.triggers_review).length} review flags</span>}
        </button>
      ))}
    </div>
  )
}

type InvoiceDetailProps = {
  invoice: InvoiceOut
  documents: DocumentOut[]
  correction: CorrectionForm
  saving: boolean
  onCorrectionChange: (value: CorrectionForm) => void
  onSubmit: (event: FormEvent<HTMLFormElement>) => void
}

function InvoiceDetail({ invoice, documents, correction, saving, onCorrectionChange, onSubmit }: InvoiceDetailProps) {
  const sourceDocument = documents.find((document) => document.id === invoice.document_id)
  const reviewIssues = invoice.issues.filter((issue) => issue.triggers_review)
  const field = (name: keyof Omit<CorrectionForm, 'reason'>, label: string, type = 'text') => (
    <label className="form-field">{label}<input type={type} value={correction[name]} onChange={(event) => onCorrectionChange({ ...correction, [name]: event.target.value })} /></label>
  )

  return (
    <article className="invoice-detail panel">
      <div className="invoice-detail-header">
        <div><p className="eyebrow">INVOICE {invoice.id.slice(0, 8).toUpperCase()}</p><h2>{invoice.invoice_number ?? 'Invoice details'}</h2><p>{invoice.supplier_name ?? 'Supplier not identified'} · {formatDate(invoice.invoice_date)}</p></div>
        {sourceDocument && <a className="button button-secondary" href={`${api.baseUrl}/documents/${sourceDocument.id}/file`} target="_blank" rel="noreferrer">Open source ↗</a>}
      </div>
      {reviewIssues.length > 0 && <section className="validation-section"><div className="subsection-title"><h3>Validation issues</h3><span className="flag-count">{reviewIssues.length}</span></div>{reviewIssues.map((issue) => <div className="validation-issue" key={issue.id}><span className="issue-marker">!</span><span><strong>{issue.field ?? issue.rule_id}</strong><small>{issue.rule_id} · {issue.message}{issue.actual ? ` · ${issue.actual}` : ''}</small></span></div>)}</section>}
      {invoice.evidence.length > 0 && <section className="evidence-section"><div className="subsection-title"><h3>Source evidence</h3><span>{invoice.evidence.length} fields</span></div><div className="evidence-list">{invoice.evidence.map((evidence, index) => <div className={evidence.superseded ? 'evidence-item superseded' : 'evidence-item'} key={`${evidence.field}-${index}`}><strong>{evidence.field}</strong><span>{evidence.source_snippet || 'No source snippet'}</span><small>{evidence.page ? `Page ${evidence.page}` : 'Page not recorded'}{evidence.superseded ? ' · superseded' : ''}</small></div>)}</div></section>}
      <section className="correction-section"><div className="subsection-title"><h3>Extracted values</h3><span>{invoice.needs_review ? 'Review required' : 'Validated'}</span></div>
        <form className="correction-form" onSubmit={onSubmit}>
          <div className="form-grid">
            {field('invoice_number', 'Invoice number')}
            {field('invoice_date', 'Invoice date', 'date')}
            {field('supplier_name', 'Supplier')}
            {field('customer_name', 'Customer')}
            {field('subtotal', 'Subtotal')}
            {field('tax', 'Tax')}
            {field('total', 'Total')}
            {field('currency', 'Currency')}
          </div>
          {invoice.uncertain_fields.length > 0 && <p className="uncertainty-note">Uncertain: {invoice.uncertain_fields.join(', ')}</p>}
          {invoice.line_items.length > 0 && <div className="line-items"><strong>Line items</strong>{invoice.line_items.map((item) => <div key={item.line_no}><span>{item.description ?? `Line ${item.line_no}`}</span><span>{item.amount ?? '—'}</span></div>)}</div>}
          <label className="form-field reason-field">Correction reason<input value={correction.reason} onChange={(event) => onCorrectionChange({ ...correction, reason: event.target.value })} placeholder="Why is this value being changed?" /></label>
          <div className="form-actions"><span>Saving reruns deterministic validation.</span><button className="button button-primary" type="submit" disabled={saving}>{saving ? 'Saving…' : 'Save correction'}</button></div>
        </form>
      </section>
      {invoice.corrections.length > 0 && <section className="correction-history"><div className="subsection-title"><h3>Correction history</h3><span>{invoice.corrections.length}</span></div>{invoice.corrections.map((item) => <div className="history-item" key={item.id}><strong>{item.field}</strong><span>{item.old_value ?? '—'} → {item.new_value ?? '—'}</span><small>{item.reason ?? 'No reason recorded'} · {item.source}</small></div>)}</section>}
    </article>
  )
}

type SearchResultsProps = {
  results: SearchHit[]
  loading: boolean
  onOpen: (hit: SearchHit) => void
}

function SearchResults({ results, loading, onOpen }: SearchResultsProps) {
  if (loading) return <div className="empty-state panel">Searching records…</div>
  if (!results.length) return <div className="empty-state panel"><div className="empty-icon">⌕</div><h2>No results yet</h2><p>Search across invoice fields and source document text.</p></div>
  return <div className="search-result-list">{results.map((hit) => <button className="search-result panel" key={`${hit.kind}-${hit.id}`} onClick={() => onOpen(hit)}><span className="result-kind">{hit.kind === 'invoice' ? 'INVOICE' : 'DOCUMENT'}</span><strong>{hit.invoice?.invoice_number ?? hit.invoice?.supplier_name ?? hit.snippet ?? 'Source document'}</strong><span>{hit.snippet ?? 'Open matching record'}</span><small>Relevance {hit.score.toFixed(3)} · {hit.kind === 'invoice' ? hit.invoice?.supplier_name ?? 'Invoice' : 'Source text'}</small><span className="result-arrow">Open →</span></button>)}</div>
}

export default App
