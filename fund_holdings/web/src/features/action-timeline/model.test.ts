import { describe, expect, it } from 'vitest'
import { buildActionTimelineModel, computeSymmetricDomains, evaluateEvidenceRules, rightAxisValue } from './model'
import type { TransitionMetric } from '../../domain'

const metric = (overrides: Partial<TransitionMetric>): TransitionMetric => ({
  period: '2026-03-31',
  holderCount: null,
  holderProductCount: null,
  addCount: null,
  reduceCount: null,
  enteredCount: null,
  exitedCount: null,
  addProductCount: null,
  reduceProductCount: null,
  enteredProductCount: null,
  exitedProductCount: null,
  circulatingShareDenominator: null,
  addedObservedShares: null,
  reducedObservedShares: null,
  enteredTop10CurrentShares: null,
  exitedTop10PreviousShares: null,
  netObservedSharesDelta: null,
  grossObservedSharesDelta: null,
  top10DisclosedShares: null,
  netCapitalFlowQfq: null,
  top10DisclosedSharesPctCirculatingShares: null,
  netBreadthProduct: null,
  grossActionProduct: null,
  breadthStrength: null,
  grossObservedCapitalFlowQfq: null,
  amountStrength: null,
  migrationStrength: null,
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
  observableFlowCoverage: null,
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
  holdingQualityGrade: '',
  valuationQualityGrade: '',
  analysisReadyGrade: '',
  verificationStatus: '',
  ...overrides,
})

// Frozen acceptance sample (docs/f10_holdings_refactor_audit_verification_20260722.md §6).
const TIANFU = [
  metric({
    period: '2025-09-30',
    addedObservedShares: 19_924_629,
    reducedObservedShares: 7_657_767,
    enteredTop10CurrentShares: 16_594_836,
    exitedTop10PreviousShares: 11_572_089,
    netObservedSharesDelta: 12_266_862,
    top10DisclosedShares: 55_196_551,
    top10DisclosedSharesPctCirculatingShares: 0.07114310917386288,
    circulatingShareDenominator: 775_852_386,
  }),
  metric({
    period: '2025-12-31',
    enteredProductCount: 157,
    addProductCount: 26,
    reduceProductCount: 54,
    exitedProductCount: 48,
    addedObservedShares: 4_237_351,
    reducedObservedShares: 8_758_454,
    enteredTop10CurrentShares: 37_036_356,
    exitedTop10PreviousShares: 11_128_434,
    netObservedSharesDelta: -4_521_103,
    top10DisclosedShares: 76_583_370,
    top10DisclosedSharesPctCirculatingShares: 0.09870868657739747,
    netCapitalFlowQfq: -1_074_296_653.83,
    reportPeriodReturnPct: 0.20995232419547083,
    observableFlowCoverage: 1.0,
    circulatingShareDenominator: 775_852_386,
    priceIsDerived: true,
    reportPeriodPriceSource: 'tushare_pre_close_derived_next_open',
  }),
  metric({
    period: '2026-03-31',
    enteredProductCount: 146,
    addProductCount: 35,
    reduceProductCount: 107,
    exitedProductCount: 91,
    addedObservedShares: 2_867_276,
    reducedObservedShares: 15_730_220,
    enteredTop10CurrentShares: 12_947_019,
    exitedTop10PreviousShares: 22_708_055,
    netObservedSharesDelta: -12_862_944,
    top10DisclosedShares: 53_959_390,
    top10DisclosedSharesPctCirculatingShares: 0.06954852620637555,
    netCapitalFlowQfq: -4_759_944_276.19,
    reportPeriodReturnPct: 0.48549475446978296,
    observableFlowCoverage: 1.0,
    circulatingShareDenominator: 775_852_386,
    priceIsDerived: false,
    reportPeriodPriceSource: 'tushare_complete_csv_cache',
  }),
]

describe('buildActionTimelineModel (300394 acceptance)', () => {
  const points = buildActionTimelineModel(TIANFU, 'product')
  const [q3, q4, q1] = points

  it('uses exact disclosed share quantities for the action bars', () => {
    expect([q4.enteredBoundaryShares, q4.addedShares, q4.reducedShares, q4.exitedBoundaryShares])
      .toEqual([37_036_356, 4_237_351, 8_758_454, 11_128_434])
    expect([q1.enteredBoundaryShares, q1.addedShares, q1.reducedShares, q1.exitedBoundaryShares])
      .toEqual([12_947_019, 2_867_276, 15_730_220, 22_708_055])
    expect(q1.netObservedSharesDelta).toBe(-12_862_944)
  })

  it('computes ownership deltas in percentage points', () => {
    expect(q4.ownershipDeltaPctPoints).toBeCloseTo(2.76, 2)
    expect(q1.ownershipDeltaPctPoints).toBeCloseTo(-2.92, 2)
    expect(q3.ownershipDeltaPctPoints).toBeNull()
  })

  it('converts strict observable amounts to yi without fabrication', () => {
    expect(q4.observableNetYi).toBeCloseTo(-10.74, 2)
    expect(q1.observableNetYi).toBeCloseTo(-47.60, 2)
  })

  it('keeps report-period returns as percent numbers', () => {
    expect(q4.reportPeriodReturnPct).toBeCloseTo(21.0, 1)
    expect(q1.reportPeriodReturnPct).toBeCloseTo(48.55, 2)
  })

  it('preserves provenance and identical denominators', () => {
    expect(q4.priceIsDerived).toBe(true)
    expect(q1.priceIsDerived).toBe(false)
    expect(q4.circulatingShareDenominator).toBe(775_852_386)
    expect(q1.circulatingShareDenominator).toBe(775_852_386)
  })

  it('the global count-unit selector does not change disclosed share quantities', () => {
    const sample = metric({ period: '2026-03-31', enteredTop10CurrentShares: 5_000_000, addedObservedShares: 2_000_000 })
    expect(buildActionTimelineModel([sample], 'share')[0].enteredBoundaryShares).toBe(5_000_000)
    expect(buildActionTimelineModel([sample], 'product')[0].addedShares).toBe(2_000_000)
  })
})

describe('computeSymmetricDomains', () => {
  it('centers both axes on zero from actual maxima, rounded to nice ticks', () => {
    const points = buildActionTimelineModel(TIANFU, 'product')
    const domains = computeSymmetricDomains(points, 'ownershipDelta')
    expect(domains.leftMax).toBe(0.5) // largest signed share stack is 0.413 亿股
    expect(domains.rightMax).toBe(5) // 2.92pp rounded to the 1-2-5 ladder
    const netDomains = computeSymmetricDomains(points, 'observableNet')
    expect(netDomains.rightMax).toBe(50) // 47.6 亿 rounded up
    expect(computeSymmetricDomains(points, 'top10Shares').rightMax).toBe(1)
  })
})

describe('evaluateEvidenceRules (300394)', () => {
  const rules = evaluateEvidenceRules(buildActionTimelineModel(TIANFU, 'product'))
  const byId = Object.fromEntries(rules.map((rule) => [rule.id, rule.fired]))

  it('fires the expected divergences', () => {
    // Q1 2026: net breadth negative (-198) and amount negative — Q3 2025 breadth positive with amount negative
    expect(byId.breadth_vs_amount).toBe(true)
    // Q4 2025: amount negative while ownership rose
    expect(byId.amount_vs_ownership).toBe(true)
    // Q1 2026: ownership fell while the return was positive
    expect(byId.ownership_vs_return).toBe(true)
    // Identical denominators across all periods
    expect(byId.denominator_changed).toBe(false)
    // Migration is more than half of gross actions in both periods
    expect(byId.boundary_heavy).toBe(true)
    // Full coverage => low-coverage rule stays quiet
    expect(byId.migration_low_coverage).toBe(false)
  })

  it('emits no scores or causal claims', () => {
    expect(rules.every((rule) => typeof rule.text === 'string' && !rule.text.includes('导致'))).toBe(true)
  })
})

describe('null discipline', () => {
  it('missing inputs stay null end to end', () => {
    const [point] = buildActionTimelineModel([metric({ period: '2026-03-31' })], 'product')
    expect(point.enteredBoundaryShares).toBeNull()
    expect(point.netObservedSharesDelta).toBeNull()
    expect(point.observableNetYi).toBeNull()
    expect(point.ownershipDeltaPctPoints).toBeNull()
    expect(point.reportPeriodReturnPct).toBeNull()
    expect(rightAxisValue(point, 'observableNet')).toBeNull()
  })
})
