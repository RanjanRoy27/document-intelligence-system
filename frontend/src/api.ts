import type {
  DocumentOut,
  InvoiceOut,
  Page,
  SearchMode,
  SearchResponse,
  UploadResponse,
} from './types'

export type CorrectionRequest = {
  invoice_number?: string | null
  invoice_date?: string | null
  supplier_name?: string | null
  customer_name?: string | null
  subtotal?: string | null
  tax?: string | null
  total?: string | null
  currency?: string | null
  reason?: string | null
}

export class ApiError extends Error {
  readonly status: number

  constructor(
    message: string,
    status: number,
  ) {
    super(message)
    this.name = 'ApiError'
    this.status = status
  }
}

const configuredBase = import.meta.env.VITE_API_BASE_URL ?? '/api/v1'
const baseUrl = configuredBase.replace(/\/+$/, '')

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  let response: Response
  try {
    response = await fetch(`${baseUrl}${path}`, init)
  } catch {
    throw new ApiError('Cannot reach the API. Check the backend connection and try again.', 0)
  }

  if (!response.ok) {
    let message = `Request failed (${response.status}).`
    try {
      const body: unknown = await response.json()
      if (typeof body === 'object' && body !== null && 'error' in body) {
        const error = body.error
        if (typeof error === 'object' && error !== null && 'message' in error && typeof error.message === 'string') {
          message = error.message
        }
      } else if (typeof body === 'object' && body !== null && 'detail' in body) {
        const detail = body.detail
        if (typeof detail === 'string') message = detail
      }
    } catch {
      // The response body may not contain JSON.
    }
    throw new ApiError(message, response.status)
  }
  return response.json() as Promise<T>
}

function queryString(values: Record<string, string | boolean | undefined>): string {
  const params = new URLSearchParams()
  for (const [key, value] of Object.entries(values)) {
    if (value !== undefined) params.set(key, String(value))
  }
  const query = params.toString()
  return query ? `?${query}` : ''
}

export const api = {
  baseUrl,

  listDocuments(): Promise<Page<DocumentOut>> {
    return request(`/documents${queryString({ page: '1', page_size: '100' })}`)
  },

  getDocument(documentId: string): Promise<DocumentOut> {
    return request(`/documents/${encodeURIComponent(documentId)}`)
  },

  listInvoices(filters: {
    needs_review?: boolean
    document_id?: string
  } = {}): Promise<Page<InvoiceOut>> {
    return request(`/invoices${queryString({
      page: '1',
      page_size: '100',
      needs_review: filters.needs_review,
      document_id: filters.document_id,
    })}`)
  },

  uploadDocuments(files: File[]): Promise<UploadResponse> {
    const body = new FormData()
    files.forEach((file) => body.append('files[]', file))
    return request('/documents', { method: 'POST', body })
  },

  retryJob(jobId: string): Promise<unknown> {
    return request(`/jobs/${encodeURIComponent(jobId)}/retry`, { method: 'POST' })
  },

  correctInvoice(invoiceId: string, correction: CorrectionRequest): Promise<InvoiceOut> {
    return request(`/invoices/${encodeURIComponent(invoiceId)}`, {
      method: 'PATCH',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(correction),
    })
  },

  search(query: string, mode: SearchMode): Promise<SearchResponse> {
    return request(`/search${queryString({ q: query.trim(), mode, page: '1', page_size: '50' })}`)
  },
}
