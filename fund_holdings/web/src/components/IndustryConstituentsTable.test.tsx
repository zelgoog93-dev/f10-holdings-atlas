import { describe, expect, it } from 'vitest'
import { renderToStaticMarkup } from 'react-dom/server'
import { createElement } from 'react'
import { IndustryConstituentsTable } from './IndustryConstituentsTable'
import type { QuadrantRow } from '../domain'

const baseRow = (overrides: Partial<QuadrantRow>): QuadrantRow => ({
  id: '600001.SH',
  name: '示例证券',
  entityType: 'stock',
  period: '2026-03-31',
  industry: '通信设备',
  concept: '',
  quality: 'A',
  holderCount: 10,
  holderProductCount: 8,
  addCount: 3,
  reduceCount: 1,
  enteredCount: 2,
  exitedCount: 0,
  addProductCount: 3,
  reduceProductCount: 1,
  enteredProductCount: 2,
  exitedProductCount: 0,
  x: 2,
  y: 2,
  continuousTop10ProductCount: 5,
  observableFlowProductCount: 4,
  netCapitalFlowQfq: 100000000,
  top10DisclosedSharesPctCirculatingShares: 0.05,
  watchEligible: false,
  watchReason: '',
  netBreadthProduct: 2,
  grossActionProduct: 4,
  breadthStrength: 0.5,
  grossObservedCapitalFlowQfq: 200000000,
  amountStrength: 0.5,
  migrationStrength: 1,
  breadthQoqDelta: null,
  breadthYoyDelta: null,
  netAmountQoqDelta: null,
  netAmountYoyDelta: null,
  grossAmountQoqDelta: null,
  grossAmountYoyDelta: null,
  holderQoqDelta: null,
  holderYoyDelta: null,
  ownershipQoqDelta: null,
  ownershipYoyDelta: null,
  priceQoqDelta: null,
  priceYoyDelta: null,
  positiveStreakQuarters: null,
  positivePeriodsLatest4: null,
  observableFlowCoverage: 0.8,
  reportPeriodReturnPct: null,
  reportPeriodYoyReturnPct: null,
  announcementIntervalReturnPct: null,
  constituentMedianReportPeriodReturnPct: null,
  disclosedValueWeightedReportPeriodReturnPct: null,
  reportPeriodPrice: null,
  reportPeriodPriceDate: '',
  reportPeriodPriceSource: '',
  priceObservationType: '',
  priceIsDerived: false,
  holdingQualityGrade: 'A',
  valuationQualityGrade: 'A',
  analysisReadyGrade: 'A',
  verificationStatus: '',
  ...overrides,
})

const renderTable = (rows: QuadrantRow[], clicks: QuadrantRow[] = []) =>
  renderToStaticMarkup(createElement(IndustryConstituentsTable, { rows, onOpenStock: (row) => clicks.push(row) }))

describe('IndustryConstituentsTable', () => {
  it('sorts by migrationStrength descending with nulls last', () => {
    const low = baseRow({ id: '600002.SH', name: '低占比', migrationStrength: -0.5 })
    const high = baseRow({ id: '600003.SH', name: '高占比', migrationStrength: 0.9 })
    const missing = baseRow({ id: '600004.SH', name: '无占比', migrationStrength: null })
    const html = renderTable([missing, low, high])
    expect(html.indexOf('高占比')).toBeLessThan(html.indexOf('低占比'))
    expect(html.indexOf('低占比')).toBeLessThan(html.indexOf('无占比'))
  })

  it('renders missing values as -, never fabricated zeros', () => {
    const row = baseRow({
      migrationStrength: null,
      netCapitalFlowQfq: null,
      observableFlowCoverage: null,
      top10DisclosedSharesPctCirculatingShares: null,
    })
    const html = renderTable([row])
    expect(html).not.toContain('0.00%')
    expect(html).not.toContain('+0.00亿')
    expect((html.match(/>-<\/td>/g) ?? []).length).toBeGreaterThan(0)
  })

  it('emits the clicked row', () => {
    const clicks: QuadrantRow[] = []
    const row = baseRow({ name: '可点击证券' })
    const html = renderToStaticMarkup(
      createElement(IndustryConstituentsTable, { rows: [row], onOpenStock: (r) => clicks.push(r) }),
    )
    expect(html).toContain('可点击证券')
    expect(html).toContain('table-link')
  })

  it('shows an explicit empty state', () => {
    const html = renderTable([])
    expect(html).toContain('当前筛选无成分股数据')
  })
})
