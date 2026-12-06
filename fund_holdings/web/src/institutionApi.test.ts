import { describe, expect, it, vi } from 'vitest'
import { createInstitutionApiAdapter, downloadInstitutionCsv } from './institutionApi'
import type { InstitutionFilters } from './features/institutions/types'

const filters: InstitutionFilters = {
  period: '2026-03-31',
  classCode: '',
  subtype: '',
  scopeFamily: '',
  countUnit: 'vehicle',
  minimumCount: 0,
  quality: '',
  industry: '',
  concept: '',
  comparableOnly: true,
}

const jsonResponse = (payload: unknown, status = 200): Response => new Response(JSON.stringify(payload), {
  status,
  headers: { 'Content-Type': 'application/json' },
})

describe('Institution API adapter', () => {
  it('uses one paginated quadrant request rather than an all-universe client scan', async () => {
    const fetchImpl = vi.fn(async (_input: RequestInfo | URL, _init?: RequestInit): Promise<Response> => jsonResponse({
      base_schema_version: '2.1.0',
      institution_schema_version: '2.2.0',
      total: 1001,
      rows: [{
        stock_code: '600001.SH', stock_name: '示例证券', report_period_end: '2026-03-31',
        institution_class: 'SOCIAL_PENSION', manager_count: 3, vehicle_count: 4,
        add_vehicle_count: 2, reduce_vehicle_count: 1, net_breadth: 1,
        observed_net_capital_change: null, ownership_float_ratio: null,
        is_external_institution: true, is_employee_internal_capital: false, is_count_eligible: true,
        disclosure_scope_family: 'COMPANY_TOP10_TOTAL', scope_comparable: false, lower_bound: true,
        classification_confidence: 'EXACT_ALIAS', observation_status: 'OBSERVED', source_authority: 'company_holder',
      }],
    }))
    const adapter = createInstitutionApiAdapter({ baseUrl: '/api/v1', fetchImpl })

    const result = await adapter.getQuadrant(filters)

    expect(fetchImpl).toHaveBeenCalledTimes(1)
    expect(String(fetchImpl.mock.calls[0]?.[0])).toContain('/institution-quadrant?period=2026-03-31&count_unit=vehicle')
    expect(String(fetchImpl.mock.calls[0]?.[0])).not.toContain('scope_comparable')
    expect(result.total).toBe(1001)
    expect(result.rows[0]?.observedNetCapitalChange).toBeNull()
    expect(result.rows[0]?.ownershipFloatRatio).toBeNull()
    expect(result.rows[0]?.lowerBound).toBe(true)
  })

  it('normalizes dual schema versions, six-digit stock routes, and company lower-bound nulls', async () => {
    const fetchImpl = vi.fn(async (_input: RequestInfo | URL, _init?: RequestInit): Promise<Response> => jsonResponse({
      base_schema_version: '2.1.0',
      institution_schema_version: '2.2.0',
      stock_header: { stock_code: '600001.SH', stock_name: '示例证券', industry_l2_name: '软件开发', period: '2026-03-31' },
      external_totals: { manager_count: 2, vehicle_count: 3, stock_count: 1, position_count: 3, observed_market_value: null, ownership_float_ratio: null, lower_bound: true },
      composition: [], timeline: [],
      current_positions: [{
        position_id: 'P1', report_period_end: '2026-03-31', stock_code: '600001.SH', stock_name: '示例证券',
        vehicle_id: 'social-1', vehicle_name: '社保组合', institution_class: 'SOCIAL_PENSION',
        institution_subtype: 'NATIONAL_SOCIAL_SECURITY_PORTFOLIO', observed_shares: null, observed_market_value: null,
        ownership_float_ratio: null, position_action: 'UNKNOWN', scope_event: 'SCOPE_NOT_COMPARABLE',
        disclosure_scope_family: 'COMPANY_TOP10_TOTAL', scope_comparable: false, lower_bound: true,
        classification_confidence: 'EXACT_ALIAS', observation_status: 'OBSERVED', source_authority: 'company_holder',
      }],
    }))
    const adapter = createInstitutionApiAdapter({ fetchImpl })

    const result = await adapter.getStockInstitutions('600001', filters)

    expect(String(fetchImpl.mock.calls[0]?.[0])).toContain('/stocks/600001/institutions')
    expect(result.stockCode).toBe('600001.SH')
    expect(result.positions[0]?.observedMarketValue).toBeNull()
    expect(result.positions[0]?.ownershipFloatRatio).toBeNull()
    expect(result.positions[0]?.lowerBound).toBe(true)
    expect(result.positions[0]?.scopeComparable).toBe(false)
  })

  it('keeps manager coverage separate from vehicle amounts and preserves manager labels', async () => {
    const fetchImpl = vi.fn(async (_input: RequestInfo | URL, _init?: RequestInit): Promise<Response> => jsonResponse({
      total: 2, page: 1, page_size: 100,
      rows: [
        { institution_id: 'manager-1', institution_name: '管理人甲', entity_kind: 'MANAGER', institution_class: 'PRIVATE_FUND', roles: ['MANAGER'], manager_count: 1, vehicle_count: 2, stock_count: 5, position_count: 8, observed_market_value: 999, disclosure_scope_family: 'COMPANY_TOP10_TOTAL' },
        { institution_id: 'vehicle-1', institution_name: '私募产品甲', entity_kind: 'VEHICLE', institution_class: 'PRIVATE_FUND', roles: ['BENEFICIAL_OWNER'], manager_count: 1, vehicle_count: 1, stock_count: 2, position_count: 2, observed_market_value: 456, disclosure_scope_family: 'COMPANY_TOP10_TOTAL' },
      ],
    }))
    const adapter = createInstitutionApiAdapter({ fetchImpl })

    const result = await adapter.getInstitutions(filters, { query: '管理', page: 1, pageSize: 100 })

    expect(String(fetchImpl.mock.calls[0]?.[0])).toContain('q=%E7%AE%A1%E7%90%86')
    expect(result.rows[0]).toMatchObject({ entityKind: 'MANAGER', roles: ['MANAGER'], observedMarketValue: null })
    expect(result.rows[1]).toMatchObject({ entityKind: 'VEHICLE', roles: ['BENEFICIAL_OWNER'], observedMarketValue: 456 })
  })

  it('sends queue_status to the institution quality workbench endpoint', async () => {
    const fetchImpl = vi.fn(async (_input: RequestInfo | URL, _init?: RequestInit): Promise<Response> => jsonResponse({
      total_classified: 100,
      publishable_count: 80,
      review_required_count: 20,
      queue: [],
    }))
    const adapter = createInstitutionApiAdapter({ baseUrl: '/api/v1', fetchImpl })

    await adapter.getQuality(filters, 'QUARANTINED')
    expect(String(fetchImpl.mock.calls[0]?.[0])).toContain('/institution-quality?queue_status=QUARANTINED')

    await adapter.getQuality(filters, 'REVIEW_REQUIRED')
    expect(String(fetchImpl.mock.calls[1]?.[0])).toContain('queue_status=REVIEW_REQUIRED')

    // Queue semantics live on queue_status only; the authoritative quality filter must not leak in.
    expect(String(fetchImpl.mock.calls[0]?.[0])).not.toContain('quality=')
  })

  it('keeps only authoritative quality codes when normalizing meta.qualities', async () => {
    const fetchImpl = vi.fn(async (_input: RequestInfo | URL, _init?: RequestInit): Promise<Response> => jsonResponse({
      meta: {
        periods: ['2026-03-31'],
        classes: [],
        scope_families: [],
        qualities: [
          { code: 'PUBLISHABLE', label: '可发布' },
          { code: 'REVIEW_REQUIRED', label: '待复核' },
          { code: 'QUARANTINED', label: '已隔离' },
          { code: 'UNCLASSIFIED', label: '未分类' },
        ],
        industries: [],
        concepts: [],
        run_id: 'run-1',
        status: 'PASSED',
      },
      external_totals: {},
      rollups: [],
    }))
    const adapter = createInstitutionApiAdapter({ fetchImpl })

    const result = await adapter.getTypes(filters)

    expect(result.meta.qualities).toEqual([{ code: 'PUBLISHABLE', label: '可发布' }])
  })

  it('localizes canonical metadata labels without changing their API codes', async () => {
    const fetchImpl = vi.fn(async (): Promise<Response> => jsonResponse({
      meta: {
        periods: ['2026-03-31'],
        classes: [{
          code: 'SOCIAL_PENSION',
          label: 'SOCIAL_PENSION',
          subtypes: [{
            code: 'NATIONAL_SOCIAL_SECURITY_PORTFOLIO',
            label: 'NATIONAL_SOCIAL_SECURITY_PORTFOLIO',
          }],
        }],
        scope_families: [
          { code: 'PUBLIC_FUND', label: 'PUBLIC_FUND' },
          { code: 'COMPANY_TOP10_FLOAT', label: 'COMPANY_TOP10_FLOAT', always_lower_bound: true },
        ],
        industries: [],
        concepts: [],
        run_id: 'institution-v22-run',
        status: 'WITH_COMPANY_EVIDENCE',
      },
      external_totals: {},
      rollups: [{
        class_code: 'SOCIAL_PENSION',
        class_label: 'SOCIAL_PENSION',
        disclosure_scope_families: ['COMPANY_TOP10_FLOAT'],
      }],
    }))
    const adapter = createInstitutionApiAdapter({ fetchImpl })

    const result = await adapter.getTypes(filters)

    expect(result.meta.classes[0]).toEqual({
      code: 'SOCIAL_PENSION',
      label: '社保养老',
      subtypes: [{
        code: 'NATIONAL_SOCIAL_SECURITY_PORTFOLIO',
        label: '全国社保组合',
      }],
    })
    expect(result.meta.scopeFamilies).toEqual([
      { code: 'PUBLIC_FUND', label: '公募基金披露', alwaysLowerBound: false },
      { code: 'COMPANY_TOP10_FLOAT', label: '公司前十大流通股东', alwaysLowerBound: true },
    ])
    expect(result.meta.status).toBe('WITH_COMPANY_EVIDENCE')
    expect(result.rollups[0]).toMatchObject({ classCode: 'SOCIAL_PENSION', classLabel: '社保养老' })
  })

  it('keeps localized filter values canonical on institution requests', async () => {
    const fetchImpl = vi.fn(async (_input: RequestInfo | URL, _init?: RequestInit): Promise<Response> => jsonResponse({ total: 0, page: 1, page_size: 100, rows: [] }))
    const adapter = createInstitutionApiAdapter({ fetchImpl })
    const canonicalFilters: InstitutionFilters = {
      ...filters,
      classCode: 'SOCIAL_PENSION',
      subtype: 'NATIONAL_SOCIAL_SECURITY_PORTFOLIO',
      scopeFamily: 'COMPANY_TOP10_FLOAT',
    }

    await adapter.getInstitutions(canonicalFilters, { query: '', page: 1, pageSize: 100 })

    const url = String(fetchImpl.mock.calls[0]?.[0])
    expect(url).toContain('class=SOCIAL_PENSION')
    expect(url).toContain('subtype=NATIONAL_SOCIAL_SECURITY_PORTFOLIO')
    expect(url).toContain('disclosure_scope_family=COMPANY_TOP10_FLOAT')
    expect(url).not.toContain('%E7%A4%BE%E4%BF%9D%E5%85%BB%E8%80%81')
  })

  it('omits meta.qualities when the server does not advertise them', async () => {
    const fetchImpl = vi.fn(async (_input: RequestInfo | URL, _init?: RequestInit): Promise<Response> => jsonResponse({
      meta: { periods: ['2026-03-31'], classes: [], scope_families: [], industries: [], concepts: [], run_id: 'run-1', status: 'PASSED' },
      external_totals: {},
      rollups: [],
    }))
    const adapter = createInstitutionApiAdapter({ fetchImpl })

    const result = await adapter.getTypes(filters)

    expect(result.meta.qualities).toBeUndefined()
  })

  it('uses the additive institution export view and can safely skip DOM download', async () => {
    const fetchImpl = vi.fn(async (_input: RequestInfo | URL, _init?: RequestInit): Promise<Response> => new Response('a,b\n1,2\n', {
      status: 200,
      headers: { 'Content-Type': 'text/csv', 'Content-Disposition': "attachment; filename*=UTF-8''institution.csv" },
    }))

    await downloadInstitutionCsv(filters, { fetchImpl, download: false })

    expect(String(fetchImpl.mock.calls[0]?.[0])).toContain('/export?period=2026-03-31&count_unit=vehicle&view=institution')
  })
})
