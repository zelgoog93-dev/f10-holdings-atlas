import { renderToStaticMarkup } from 'react-dom/server'
import { describe, expect, it, vi } from 'vitest'
import { buildInstitutionQuadrantOption } from './charts'
import {
  createInstitutionBootstrapFilters,
  DEFAULT_INSTITUTION_FILTERS,
  institutionClassLabel,
  institutionMetadataDisplay,
  institutionScopeFamilyLabel,
  institutionSubtypeLabel,
  QUALITY_FILTER_LABELS,
  partitionInstitutionRollups,
  quadrantSemantics,
  resolveInstitutionPeriod,
  selectExternalQuadrantRows,
} from './model'
import { InstitutionFiltersBar } from './InstitutionFilters'
import { InstitutionOverview } from './InstitutionOverview'
import { InstitutionQualityView } from './InstitutionQualityView'
import { InstitutionWorkspace } from './InstitutionWorkspace'
import type {
  InstitutionApiAdapter,
  InstitutionCategoryRollup,
  InstitutionClassCode,
  InstitutionMeta,
  InstitutionQualityResponse,
  InstitutionQuadrantRow,
  InstitutionQuadrantResponse,
  InstitutionResource,
  InstitutionTypesResponse,
} from './types'

const quadrantRow = (classCode: InstitutionClassCode, overrides: Partial<InstitutionQuadrantRow> = {}): InstitutionQuadrantRow => ({
  stockCode: '600000.SH',
  stockName: '浦发银行',
  period: '2026-03-31',
  industry: '银行',
  concepts: ['沪深300'],
  classCode,
  classLabel: classCode,
  subtype: 'TEST',
  managerCount: 2,
  vehicleCount: 3,
  increaseCount: 4,
  reduceCount: 1,
  netBreadth: 3,
  observedNetCapitalChange: 300_000_000,
  ownershipFloatRatio: 0.025,
  isExternal: classCode !== 'EMPLOYEE_INTERNAL' && classCode !== 'NOMINEE_CHANNEL' && classCode !== 'UNCLASSIFIED',
  isEmployeeInternal: classCode === 'EMPLOYEE_INTERNAL',
  countEligible: classCode !== 'NOMINEE_CHANNEL' && classCode !== 'UNCLASSIFIED',
  quality: 'PUBLISHABLE',
  disclosureScope: 'COMPANY_TOP10_FLOAT',
  disclosureScopeFamily: 'COMPANY_HOLDER',
  scopeComparable: true,
  lowerBound: true,
  classificationConfidence: 'EXACT_ALIAS',
  observationStatus: 'OBSERVED',
  sourceAuthority: 'company_holder',
  ...overrides,
})

const rollup = (classCode: InstitutionClassCode, overrides: Partial<InstitutionCategoryRollup> = {}): InstitutionCategoryRollup => ({
  classCode,
  classLabel: classCode,
  managerCount: 1,
  vehicleCount: 1,
  stockCount: 1,
  positionCount: 1,
  observedShares: 100,
  observedMarketValue: 1_000,
  ownershipFloatRatio: 0.01,
  isExternal: classCode !== 'EMPLOYEE_INTERNAL' && classCode !== 'NOMINEE_CHANNEL' && classCode !== 'UNCLASSIFIED',
  isLongTermCapital: false,
  isActiveSecondaryMarket: false,
  isEmployeeInternal: classCode === 'EMPLOYEE_INTERNAL',
  countEligible: classCode !== 'NOMINEE_CHANNEL' && classCode !== 'UNCLASSIFIED',
  lowerBound: true,
  scopeComparable: true,
  disclosureScopeFamilies: ['COMPANY_HOLDER'],
  classificationConfidence: 'EXACT_ALIAS',
  ...overrides,
})

const successfulResource = <T,>(data: T | null): InstitutionResource<T> => ({ status: 'success', data, error: null })

describe('institution period and metadata presentation boundary', () => {
  it('falls back from a mismatched Q2 request to the latest formal institution period', () => {
    expect(resolveInstitutionPeriod('2026-06-30', ['2025-12-31', '2026-03-31'])).toBe('2026-03-31')
    expect(resolveInstitutionPeriod('2025-12-31', ['2025-12-31', '2026-03-31'])).toBe('2025-12-31')
  })

  it('keeps an unvalidated fund route period out of the institution metadata bootstrap', () => {
    const filters = createInstitutionBootstrapFilters({
      period: '2026-06-30',
      classCode: 'SOCIAL_PENSION',
    })

    expect(filters.period).toBe('')
    expect(filters.classCode).toBe('SOCIAL_PENSION')
  })

  it('presents the company-evidence release as a healthy Chinese status', () => {
    const display = institutionMetadataDisplay({
      periods: ['2025-12-31', '2026-03-31'],
      classes: [],
      scopeFamilies: [],
      industries: [],
      concepts: [],
      runId: 'institution-v22-run',
      status: 'WITH_COMPANY_EVIDENCE',
      baseSchemaVersion: '2.1.0',
      institutionSchemaVersion: '2.2.0',
      maxFormalPeriod: '2026-03-31',
    }, 'success')

    expect(display).toMatchObject({
      periodRange: '2025Q4 - 2026Q1',
      statusLabel: '已发布（含公司侧证据）',
      statusClass: 'is-passed',
      runId: 'institution-v22-run',
    })
    expect(display.diagnosticTitle).toContain('WITH_COMPANY_EVIDENCE')
  })

  it('maps canonical presentation codes and preserves unknown-code fallbacks', () => {
    expect(institutionClassLabel('SOCIAL_PENSION', 'SOCIAL_PENSION')).toBe('社保养老')
    expect(institutionSubtypeLabel('NATIONAL_SOCIAL_SECURITY_PORTFOLIO')).toBe('全国社保组合')
    expect(institutionScopeFamilyLabel('COMPANY_TOP10_FLOAT')).toBe('公司前十大流通股东')
    expect(institutionSubtypeLabel('FUTURE_SUBTYPE')).toBe('FUTURE_SUBTYPE')
  })
})

const renderOverview = (rows: InstitutionQuadrantRow[]) => renderToStaticMarkup(
  <InstitutionOverview
    filters={DEFAULT_INSTITUTION_FILTERS}
    typesResource={successfulResource<InstitutionTypesResponse>(null)}
    quadrantResource={successfulResource<InstitutionQuadrantResponse>({ rows, total: rows.length })}
    onRetry={vi.fn()}
    onOpenStock={vi.fn()}
  />,
)

describe('institution rollup and quadrant boundaries', () => {
  it('keeps employee/internal and nominee/unknown outside the external group', () => {
    const groups = partitionInstitutionRollups([
      rollup('PUBLIC_FUND'),
      rollup('SOCIAL_PENSION'),
      rollup('EMPLOYEE_INTERNAL'),
      rollup('NOMINEE_CHANNEL'),
      rollup('UNCLASSIFIED'),
    ])

    expect(groups.external.map((row) => row.classCode)).toEqual(['PUBLIC_FUND', 'SOCIAL_PENSION'])
    expect(groups.employeeInternal.map((row) => row.classCode)).toEqual(['EMPLOYEE_INTERNAL'])
    expect(groups.excluded.map((row) => row.classCode)).toEqual(['NOMINEE_CHANNEL', 'UNCLASSIFIED'])
  })

  it('enforces external, count-eligible, comparable-scope filters before charting', () => {
    const rows = [
      quadrantRow('PUBLIC_FUND'),
      quadrantRow('PRIVATE_FUND', { stockCode: '600001.SH', scopeComparable: false }),
      quadrantRow('EMPLOYEE_INTERNAL', { stockCode: '600002.SH' }),
      quadrantRow('NOMINEE_CHANNEL', { stockCode: '600003.SH' }),
      quadrantRow('UNCLASSIFIED', { stockCode: '600004.SH' }),
    ]

    expect(selectExternalQuadrantRows(rows, DEFAULT_INSTITUTION_FILTERS).map((row) => row.stockCode)).toEqual(['600000.SH'])
    expect(selectExternalQuadrantRows(rows, { ...DEFAULT_INSTITUTION_FILTERS, comparableOnly: false }).map((row) => row.stockCode)).toEqual(['600000.SH', '600001.SH'])
    expect(selectExternalQuadrantRows(rows, { ...DEFAULT_INSTITUTION_FILTERS, minimumCount: 3, countUnit: 'manager' })).toEqual([])
    expect(selectExternalQuadrantRows(rows, { ...DEFAULT_INSTITUTION_FILTERS, minimumCount: 3, countUnit: 'vehicle' })).toHaveLength(1)
  })

  it('maps the PUBLISHABLE quality filter to HIGH/MEDIUM classification_quality rows', () => {
    const rows = [
      quadrantRow('PUBLIC_FUND', { stockCode: '600010.SH', quality: 'HIGH' }),
      quadrantRow('PUBLIC_FUND', { stockCode: '600011.SH', quality: 'MEDIUM' }),
      quadrantRow('PUBLIC_FUND', { stockCode: '600012.SH', quality: 'LOW' }),
    ]

    // row.quality carries classification_quality (HIGH/MEDIUM/LOW), never the filter code itself:
    // a verbatim row.quality !== filters.quality comparison would silently empty the overview.
    expect(selectExternalQuadrantRows(rows, { ...DEFAULT_INSTITUTION_FILTERS, quality: 'PUBLISHABLE' }).map((row) => row.stockCode))
      .toEqual(['600010.SH', '600011.SH'])
    expect(selectExternalQuadrantRows(rows, DEFAULT_INSTITUTION_FILTERS)).toHaveLength(3)
  })

  it('narrows the authoritative quality filter contract to publishable only', () => {
    expect(Object.keys(QUALITY_FILTER_LABELS)).toEqual(['PUBLISHABLE'])
  })

  it('marks mixed disclosure families and company-holder rows as observed lower bounds', () => {
    expect(quadrantSemantics([
      quadrantRow('PUBLIC_FUND', { disclosureScopeFamily: 'FUND_REPORT', lowerBound: false }),
      quadrantRow('SOCIAL_PENSION', { disclosureScopeFamily: 'COMPANY_HOLDER', lowerBound: true }),
    ])).toEqual({
      scopeFamilies: ['FUND_REPORT', 'COMPANY_HOLDER'],
      mixedScope: true,
      lowerBound: true,
      comparable: false,
    })
  })

  it('renders a public-fund-only unfiltered overview as one comparable scope', () => {
    const html = renderOverview([
      quadrantRow('PUBLIC_FUND', { disclosureScopeFamily: 'FUND_REPORT', lowerBound: false, scopeComparable: true }),
    ])

    expect(html).toContain('单一可比范围')
    expect(html).toContain('institution-scope-banner is-comparable')
    expect(html).not.toContain('institution-scope-banner is-lower-bound')
  })

  it('renders company-holder-only and mixed rows as observed lower bounds', () => {
    const companyOnly = renderOverview([
      quadrantRow('SOCIAL_PENSION', { disclosureScopeFamily: 'COMPANY_HOLDER', lowerBound: true, scopeComparable: true }),
    ])
    const mixed = renderOverview([
      quadrantRow('PUBLIC_FUND', { disclosureScopeFamily: 'FUND_REPORT', lowerBound: false, scopeComparable: true }),
      quadrantRow('SOCIAL_PENSION', { stockCode: '600001.SH', disclosureScopeFamily: 'COMPANY_HOLDER', lowerBound: true, scopeComparable: true }),
    ])

    expect(companyOnly).toContain('已观察下限')
    expect(mixed).toContain('已观察下限')
  })

  it('encodes the required axes, ownership bubble and lower-bound point style', () => {
    const option = buildInstitutionQuadrantOption([quadrantRow('PUBLIC_FUND')], 'vehicle')
    const xAxis = option.xAxis as { name?: string }
    const yAxis = option.yAxis as { name?: string }
    const series = option.series as Array<{ data?: Array<{ value?: unknown[]; symbol?: string }> }>
    const point = series.flatMap((item) => item.data ?? [])[0]

    expect(xAxis.name).toContain('产品/组合净增持广度')
    expect(yAxis.name).toBe('已观察净资本变动（亿元）')
    expect(point.value).toEqual([3, 3, 0.025])
    expect(point.symbol).toBe('emptyCircle')
  })
})

const filterMeta: InstitutionMeta = {
  periods: ['2026-03-31'],
  classes: [],
  scopeFamilies: [],
  industries: [],
  concepts: [],
  runId: 'run-1',
  status: 'PASSED',
  baseSchemaVersion: '2.1.0',
  institutionSchemaVersion: '2.2.0',
  maxFormalPeriod: '2026-03-31',
}

const renderFiltersBar = (meta: InstitutionMeta | null) => renderToStaticMarkup(
  <InstitutionFiltersBar
    filters={DEFAULT_INSTITUTION_FILTERS}
    meta={meta}
    disabled={false}
    isExporting={false}
    onChange={vi.fn()}
    onReset={vi.fn()}
    onExport={vi.fn()}
  />,
)

const qualitySelectMarkup = (html: string): string => html.match(/质量状态[\s\S]*?<\/select>/)?.[0] ?? ''

const qualityPayload: InstitutionQualityResponse = {
  totalClassified: 100,
  publishableCount: 80,
  reviewRequiredCount: 20,
  unclassifiedCount: 10,
  quarantinedCount: 5,
  conflictCount: 0,
  confidenceSummary: [],
  queue: [{
    queueId: 'queue-1',
    rawHolderName: '某银行-未知计划',
    normalizedHolderName: '某银行 未知计划',
    suggestedClass: '',
    suggestedSubtype: '',
    confidence: 'UNCLASSIFIED',
    reason: '缺少可发布的产品标识',
    evidenceSource: 'top10_floatholders',
    reviewStatus: 'PENDING',
    period: '2026-03-31',
  }],
  queueTotal: 1,
}

describe('institution quality filter contract (F-02)', () => {
  it('exposes only 全部/可发布 in the authoritative quality dropdown', () => {
    const select = qualitySelectMarkup(renderFiltersBar(filterMeta))

    expect(select).toContain('>全部</option>')
    expect(select).toContain('可发布')
    expect(select).not.toContain('待复核')
    expect(select).not.toContain('已隔离')
    expect(select).not.toContain('未分类')
  })

  it('drops queue-only statuses even when meta.qualities still advertises them', () => {
    const staleQualities = [
      { code: 'PUBLISHABLE', label: '可发布' },
      { code: 'REVIEW_REQUIRED', label: '待复核' },
      { code: 'QUARANTINED', label: '已隔离' },
      { code: 'UNCLASSIFIED', label: '未分类' },
    ] as unknown as InstitutionMeta['qualities']
    const select = qualitySelectMarkup(renderFiltersBar({ ...filterMeta, qualities: staleQualities }))

    expect(select).toContain('可发布')
    expect(select).not.toContain('待复核')
    expect(select).not.toContain('已隔离')
    expect(select).not.toContain('未分类')
  })

  it('marks the review queue as excluded from holdings, quadrant, amount and count statistics', () => {
    const html = renderToStaticMarkup(
      <InstitutionQualityView
        resource={successfulResource(qualityPayload)}
        queueStatus="REVIEW_REQUIRED"
        onQueueStatusChange={vi.fn()}
        onRetry={vi.fn()}
      />,
    )

    expect(html).toContain('不计入持仓、四象限、金额、家数统计')
    expect(html).toContain('机构分类复核队列')
  })

  it('offers queue_status choices mapped to the queue endpoint contract', () => {
    const html = renderToStaticMarkup(
      <InstitutionQualityView
        resource={successfulResource(qualityPayload)}
        queueStatus="QUARANTINED"
        onQueueStatusChange={vi.fn()}
        onRetry={vi.fn()}
      />,
    )
    const select = html.match(/队列状态[\s\S]*?<\/select>/)?.[0] ?? ''

    expect(select).toContain('value="REVIEW_REQUIRED"')
    expect(select).toContain('value="QUARANTINED"')
    expect(select).toContain('value="UNCLASSIFIED"')
    expect(select).not.toContain('PUBLISHABLE')
  })
})

describe('InstitutionWorkspace mount contract', () => {
  it('server-renders a stable loading shell without invoking the adapter', () => {
    const api: InstitutionApiAdapter = {
      getTypes: vi.fn(),
      getQuadrant: vi.fn(),
      getInstitutions: vi.fn(),
      getInstitution: vi.fn(),
      getStockInstitutions: vi.fn(),
      getQuality: vi.fn(),
    }
    const html = renderToStaticMarkup(<InstitutionWorkspace api={api} onExportCsv={vi.fn()} />)

    expect(html).toContain('机构持仓 V2.2')
    expect(html).toContain('机构全景')
    expect(html).toContain('计数口径')
    expect(html).toContain('机构分类汇总')
    expect(api.getTypes).not.toHaveBeenCalled()
  })
})
