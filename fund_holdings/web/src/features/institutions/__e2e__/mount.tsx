import { createRoot } from 'react-dom/client'
import { InstitutionWorkspace } from '../InstitutionWorkspace'
import type {
  InstitutionApiAdapter,
  InstitutionFilters,
  InstitutionLookupRequest,
} from '../types'

const API_BASE = '/api/v1'

const filterQuery = (filters: InstitutionFilters): URLSearchParams => {
  const params = new URLSearchParams()
  if (filters.period) params.set('period', filters.period)
  if (filters.classCode) params.set('class', filters.classCode)
  if (filters.subtype) params.set('subtype', filters.subtype)
  if (filters.scopeFamily) params.set('disclosure_scope_family', filters.scopeFamily)
  params.set('count_unit', filters.countUnit)
  if (filters.minimumCount > 0) params.set('minimum_count', String(filters.minimumCount))
  if (filters.quality) params.set('quality', filters.quality)
  if (filters.industry) params.set('industry', filters.industry)
  if (filters.concept) params.set('concept', filters.concept)
  params.set('scope_comparable', String(filters.comparableOnly))
  return params
}

const request = async <T,>(path: string, params: URLSearchParams, signal?: AbortSignal): Promise<T> => {
  const response = await fetch(`${API_BASE}${path}?${params.toString()}`, { signal, headers: { Accept: 'application/json' } })
  if (!response.ok) throw new Error(`${response.status} ${response.statusText}`)
  return response.json() as Promise<T>
}

const adapter: InstitutionApiAdapter = {
  getTypes: (filters, signal) => request('/institution-types', filterQuery(filters), signal),
  getQuadrant: (filters, signal) => request('/institution-quadrant', filterQuery(filters), signal),
  getInstitutions: (filters, lookup: InstitutionLookupRequest, signal) => {
    const params = filterQuery(filters)
    if (lookup.query) params.set('query', lookup.query)
    params.set('page', String(lookup.page))
    params.set('page_size', String(lookup.pageSize))
    return request('/institutions', params, signal)
  },
  getInstitution: (institutionId, filters, signal) => request(`/institutions/${encodeURIComponent(institutionId)}`, filterQuery(filters), signal),
  getStockInstitutions: (stockCode, filters, signal) => request(`/stocks/${encodeURIComponent(stockCode)}/institutions`, filterQuery(filters), signal),
  getQuality: (_filters, queueStatus, signal) => {
    const params = new URLSearchParams()
    if (queueStatus) params.set('queue_status', queueStatus)
    return request('/institution-quality', params, signal)
  },
}

const exportCsv = async (filters: InstitutionFilters): Promise<void> => {
  const params = filterQuery(filters)
  params.set('view', 'institution')
  const response = await fetch(`${API_BASE}/export?${params.toString()}`, { headers: { Accept: 'text/csv' } })
  if (!response.ok) throw new Error(`${response.status} ${response.statusText}`)
}

export const mountInstitutionWorkspaceHarness = (): void => {
  const rootElement = document.createElement('div')
  rootElement.id = 'institution-e2e-root'
  document.body.replaceChildren(rootElement)
  document.body.style.margin = '0'
  document.body.style.padding = '12px'
  createRoot(rootElement).render(<InstitutionWorkspace api={adapter} onExportCsv={exportCsv} initialStockCode="600000.SH" />)
  document.documentElement.dataset.institutionHarness = 'mounted'
}
