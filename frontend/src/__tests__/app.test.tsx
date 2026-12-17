import { render, screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, describe, expect, it, vi } from 'vitest'
import App from '../App'
import type { DocumentOut, InvoiceOut, Page, SearchResponse, UploadResponse } from '../types'

type FetchHandler = (input: RequestInfo | URL, init?: RequestInit) => Promise<Response>

const page = <T,>(items: T[]): Page<T> => ({
  page: 1,
  page_size: 100,
  total: items.length,
  items,
})

const documentRecord: DocumentOut = {
  id: 'document-1',
  filename: 'invoice-batch.pdf',
  file_type: 'pdf',
  size_bytes: 4096,
  sha256: 'abc123',
  status: 'processing',
  reject_reason: null,
  duplicate_of: null,
  page_count: 2,
  uploaded_at: '2026-12-17T10:00:00Z',
  latest_job: {
    id: 'job-1',
    document_id: 'document-1',
    status: 'running',
    attempts: 1,
    max_attempts: 3,
    error: null,
    progress: { stage: 'extracting', batches_done: 1, batches_total: 2 },
    created_at: '2026-12-17T10:00:00Z',
    started_at: '2026-12-17T10:00:01Z',
    finished_at: null,
  },
  invoice_ids: ['invoice-1'],
}

const invoiceRecord: InvoiceOut = {
  id: 'invoice-1',
  document_id: 'document-1',
  invoice_number: 'INV-100',
  invoice_date: '2026-11-02',
  supplier_name: 'Northwind Supply',
  customer_name: 'Contoso',
  subtotal: '100.0000',
  tax: '10.0000',
  total: '110.0000',
  currency: 'USD',
  line_items: [
    { line_no: 1, description: 'Paper', quantity: '2', unit_price: '50.0000', amount: '100.0000' },
  ],
  evidence: [
    {
      field: 'total',
      value: '110.0000',
      source_snippet: 'Total $110.00',
      page: 1,
      sheet: null,
      row: null,
      superseded: false,
    },
  ],
  uncertain_fields: [],
  page_start: 1,
  page_end: 1,
  status: 'needs_review',
  needs_review: true,
  issues: [
    {
      id: 'issue-1',
      rule_id: 'V015',
      severity: 'error',
      field: 'total',
      message: 'subtotal plus tax does not equal total',
      expected: '120.00',
      actual: '110.0000',
      triggers_review: true,
    },
  ],
  corrections: [],
  prompt_version: 'invoice-extraction-v1',
  created_at: '2026-12-17T10:00:02Z',
  updated_at: '2026-12-17T10:00:02Z',
}

function installFetch(handler: FetchHandler) {
  const fetchMock = vi.fn<FetchHandler>(handler)
  vi.stubGlobal('fetch', fetchMock)
  return fetchMock
}

function jsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json' },
  })
}

describe('document intelligence workspace', () => {
  afterEach(() => {
    vi.restoreAllMocks()
  })

  it('uploads multiple documents and reports per-file acceptance', async () => {
    const fetchMock = installFetch(async (_input, init) => {
      if (init?.method === 'POST') {
        const upload: UploadResponse = {
          results: [
            { filename: 'first.pdf', accepted: true, document: documentRecord, job_id: 'job-1', error: null },
            { filename: 'second.png', accepted: true, document: documentRecord, job_id: 'job-2', error: null },
          ],
        }
        return jsonResponse(upload, 202)
      }
      return jsonResponse(page([]))
    })
    const user = userEvent.setup()
    render(<App />)
    await screen.findByText('No documents yet')

    const input = screen.getByLabelText('Choose documents')
    await user.upload(input, [
      new File(['pdf'], 'first.pdf', { type: 'application/pdf' }),
      new File(['image'], 'second.png', { type: 'image/png' }),
    ])
    expect(screen.getByText('first.pdf')).toBeInTheDocument()
    expect(screen.getByText('second.png')).toBeInTheDocument()
    await user.click(screen.getByRole('button', { name: 'Upload and process' }))

    expect(await screen.findByText('Queued · job job-1')).toBeInTheDocument()
    const uploadCall = fetchMock.mock.calls.find(([, init]) => init?.method === 'POST')
    expect(uploadCall?.[1]?.body).toBeInstanceOf(FormData)
    if (uploadCall?.[1]?.body instanceof FormData) {
      expect(uploadCall[1].body.getAll('files[]')).toHaveLength(2)
    }
  })

  it('shows processing status and background job progress', async () => {
    installFetch(async () => jsonResponse(page([documentRecord])))
    render(<App />)

    const row = await screen.findByText('invoice-batch.pdf')
    const tableRow = row.closest('tr')
    expect(tableRow).not.toBeNull()
    expect(within(tableRow as HTMLElement).getByText('processing')).toBeInTheDocument()
    expect(within(tableRow as HTMLElement).getByText('extracting')).toBeInTheDocument()
  })

  it('reports an unavailable API instead of showing a false connected state', async () => {
    installFetch(async () => jsonResponse({ detail: 'Backend unavailable' }, 503))
    render(<App />)

    expect(await screen.findAllByText('API unavailable')).toHaveLength(2)
    expect(screen.getByRole('alert')).toHaveTextContent('Backend unavailable')
  })

  it('shows validation evidence and submits corrections to the documented invoice route', async () => {
    const fetchMock = installFetch(async (input, init) => {
      const url = String(input)
      if (url.includes('/invoices/') && init?.method === 'PATCH') {
        const body = JSON.parse(String(init.body)) as Record<string, unknown>
        return jsonResponse({
          ...invoiceRecord,
          total: body.total,
          needs_review: true,
          updated_at: '2026-12-17T10:01:00Z',
        })
      }
      if (url.includes('/invoices')) return jsonResponse(page([invoiceRecord]))
      return jsonResponse(page([documentRecord]))
    })
    const user = userEvent.setup()
    render(<App />)
    await screen.findByText('invoice-batch.pdf')
    await user.click(screen.getByRole('button', { name: /Review queue/ }))
    await user.click(await screen.findByRole('button', { name: /INV-100/ }))

    expect(screen.getByText(/V015/)).toBeInTheDocument()
    expect(screen.getByText('Total $110.00')).toBeInTheDocument()
    await user.clear(screen.getByLabelText('Total'))
    await user.type(screen.getByLabelText('Total'), '120.00')
    await user.type(screen.getByLabelText('Correction reason'), 'Verified against source')
    await user.click(screen.getByRole('button', { name: 'Save correction' }))

    expect(await screen.findByText('Correction saved and validation rules rerun.')).toBeInTheDocument()
    const patchCall = fetchMock.mock.calls.find(([, init]) => init?.method === 'PATCH')
    expect(patchCall?.[0]).toContain('/api/v1/invoices/invoice-1')
    expect(JSON.parse(String(patchCall?.[1]?.body))).toMatchObject({
      total: '120.00',
      reason: 'Verified against source',
    })
    expect(JSON.parse(String(patchCall?.[1]?.body))).not.toHaveProperty('evidence')
  })

  it('searches by mode and opens the returned invoice for review', async () => {
    const response: SearchResponse = {
      ...page([
        {
          kind: 'invoice',
          id: invoiceRecord.id,
          document_id: invoiceRecord.document_id,
          score: 0.91,
          snippet: 'Northwind Supply INV-100',
          invoice: invoiceRecord,
        },
      ]),
      mode: 'semantic',
    }
    const fetchMock = installFetch(async (input) => {
      if (String(input).includes('/search')) return jsonResponse(response)
      return jsonResponse(page([documentRecord]))
    })
    const user = userEvent.setup()
    render(<App />)
    await screen.findByText('invoice-batch.pdf')
    await user.click(screen.getByRole('button', { name: 'Search' }))
    await user.type(screen.getByRole('textbox', { name: 'Search query' }), 'Northwind')
    await user.selectOptions(screen.getByRole('combobox', { name: 'Search type' }), 'semantic')
    const searchForm = within(screen.getByRole('form', { name: 'Search records' }))
    await user.click(searchForm.getByRole('button', { name: 'Search' }))

    const result = await screen.findByRole('button', { name: /Northwind Supply INV-100/ })
    expect(result).toBeInTheDocument()
    expect(fetchMock.mock.calls.some(([input]) => String(input).includes('mode=semantic'))).toBe(true)
    await user.click(result)
    expect(await screen.findByText('Total $110.00')).toBeInTheDocument()
    expect(screen.getByRole('heading', { name: 'Invoice review' })).toBeInTheDocument()
  })

  it('fetches a document search result that is not in the loaded document page', async () => {
    const olderDocument = {
      ...documentRecord,
      id: 'document-older',
      filename: 'older-invoice.pdf',
    }
    const response: SearchResponse = {
      ...page([
        {
          kind: 'document',
          id: olderDocument.id,
          document_id: olderDocument.id,
          score: 0.82,
          snippet: 'Northwind invoice from last year',
          invoice: null,
        },
      ]),
      mode: 'keyword',
    }
    const fetchMock = installFetch(async (input) => {
      const url = String(input)
      if (url.includes('/search')) return jsonResponse(response)
      if (url.includes(`/documents/${olderDocument.id}`)) return jsonResponse(olderDocument)
      if (url.includes('/invoices')) return jsonResponse(page([invoiceRecord]))
      return jsonResponse(page([]))
    })
    const user = userEvent.setup()
    render(<App />)
    await screen.findByText('No documents yet')
    await user.click(screen.getByRole('button', { name: 'Search' }))
    await user.type(screen.getByRole('textbox', { name: 'Search query' }), 'Northwind')
    await user.click(within(screen.getByRole('form', { name: 'Search records' })).getByRole('button', { name: 'Search' }))
    await user.click(await screen.findByRole('button', { name: /Northwind invoice from last year/ }))

    expect(await screen.findByText('older-invoice.pdf')).toBeInTheDocument()
    expect(fetchMock.mock.calls.some(([input]) => String(input).includes(`/documents/${olderDocument.id}`))).toBe(true)
  })
})
