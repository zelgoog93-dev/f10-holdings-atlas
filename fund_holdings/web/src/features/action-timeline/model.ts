import type { CountUnit, TransitionMetric } from '../../domain'

/**
 * ActionTimeline pure model (SOL: stock continuity chart).
 *
 * Contract:
 * - All quarters use the unified top-10 migration semantics.
 * - Bars use directly disclosed share quantities, never market-value estimates.
 * - Enter/exit use current/previous disclosed shares as boundary scale; they
 *   are not interpreted as actual purchases or sales.
 * - The strict observable amount covers only products in the top-10 in both
 *   consecutive periods.
 * - Nulls never become zero: missing values produce no bar segment, no point,
 *   and no line.
 */

export interface ActionTimelinePoint {
  period: string
  enteredBoundaryShares: number | null
  addedShares: number | null
  reducedShares: number | null
  exitedBoundaryShares: number | null
  netObservedSharesDelta: number | null
  top10DisclosedShares: number | null
  enteredProductCount: number | null
  addProductCount: number | null
  reduceProductCount: number | null
  exitedProductCount: number | null
  holderProductCount: number | null
  ownershipPct: number | null
  ownershipDeltaPctPoints: number | null
  observableNetYi: number | null
  reportPeriodReturnPct: number | null
  observableFlowCoverage: number | null
  circulatingShareDenominator: number | null
  priceIsDerived: boolean
  priceSource: string
  priceTradeDate: string
  priceNullReason: string
}

export type RightAxisKey = 'top10Shares' | 'ownershipDelta' | 'observableNet' | 'reportPeriodReturn'

export const RIGHT_AXIS_OPTIONS: Array<{ key: RightAxisKey; label: string; unit: string }> = [
  { key: 'top10Shares', label: '前十大披露持股', unit: '亿股' },
  { key: 'ownershipDelta', label: '占流通股本环比', unit: 'pp' },
  { key: 'observableNet', label: '严格可观测净额', unit: '亿元' },
  { key: 'reportPeriodReturn', label: '报告期前复权收益', unit: '%' },
]

const toPctPoints = (fraction: number | null): number | null => (fraction === null ? null : fraction * 100)

export const buildActionTimelineModel = (metrics: TransitionMetric[], _unit: CountUnit): ActionTimelinePoint[] => {
  const ordered = [...metrics].sort((left, right) => left.period.localeCompare(right.period))
  const points: ActionTimelinePoint[] = []
  ordered.forEach((item, index) => {
    const previous = index > 0 ? ordered[index - 1] : null
    const ownershipPct = item.top10DisclosedSharesPctCirculatingShares
    const ownershipDeltaPctPoints = previous && ownershipPct !== null && previous.top10DisclosedSharesPctCirculatingShares !== null
      ? (ownershipPct - previous.top10DisclosedSharesPctCirculatingShares) * 100
      : null
    const missingReasons: string[] = []
    if (ownershipDeltaPctPoints === null && previous) missingReasons.push('占流通股本环比缺少可比分母')
    points.push({
      period: item.period,
      enteredBoundaryShares: item.enteredTop10CurrentShares,
      addedShares: item.addedObservedShares,
      reducedShares: item.reducedObservedShares,
      exitedBoundaryShares: item.exitedTop10PreviousShares,
      netObservedSharesDelta: item.netObservedSharesDelta,
      top10DisclosedShares: item.top10DisclosedShares,
      enteredProductCount: item.enteredProductCount,
      addProductCount: item.addProductCount,
      reduceProductCount: item.reduceProductCount,
      exitedProductCount: item.exitedProductCount,
      holderProductCount: item.holderProductCount,
      ownershipPct: toPctPoints(ownershipPct),
      ownershipDeltaPctPoints,
      observableNetYi: item.netCapitalFlowQfq === null ? null : item.netCapitalFlowQfq / 100_000_000,
      reportPeriodReturnPct: toPctPoints(item.reportPeriodReturnPct),
      observableFlowCoverage: item.observableFlowCoverage,
      circulatingShareDenominator: item.circulatingShareDenominator,
      priceIsDerived: item.priceIsDerived,
      priceSource: item.reportPeriodPriceSource,
      priceTradeDate: item.reportPeriodPriceDate,
      priceNullReason: missingReasons.join('；'),
    })
  })
  return points
}

export interface AxisDomains {
  leftMax: number
  rightMax: number
}

/** Round a domain maximum up to the next 1-2-5 ladder step for clean ticks. */
export const niceAxisMax = (value: number): number => {
  if (!(value > 0)) return 1
  const magnitude = 10 ** Math.floor(Math.log10(value))
  const normalized = value / magnitude
  const step = normalized > 5 ? 10 : normalized > 2 ? 5 : normalized > 1 ? 2 : 1
  return step * magnitude
}

/**
 * Symmetric domains around zero for both axes.  With both ranges centered on
 * zero the zero lines align pixel-perfectly; the caller asserts < 1px drift.
 */
export const computeSymmetricDomains = (points: ActionTimelinePoint[], key: RightAxisKey): AxisDomains => {
  let leftMax = 0
  let rightMax = 0
  for (const point of points) {
    const positive = ((point.enteredBoundaryShares ?? 0) + (point.addedShares ?? 0)) / 100_000_000
    const negative = ((point.reducedShares ?? 0) + (point.exitedBoundaryShares ?? 0)) / 100_000_000
    leftMax = Math.max(leftMax, positive, negative)
    const value = rightAxisValue(point, key)
    if (value !== null) rightMax = Math.max(rightMax, Math.abs(value))
  }
  return { leftMax: niceAxisMax(leftMax), rightMax: niceAxisMax(rightMax) }
}

export const rightAxisValue = (point: ActionTimelinePoint, key: RightAxisKey): number | null => {
  if (key === 'top10Shares') return point.top10DisclosedShares === null ? null : point.top10DisclosedShares / 100_000_000
  if (key === 'ownershipDelta') return point.ownershipDeltaPctPoints
  if (key === 'observableNet') return point.observableNetYi
  return point.reportPeriodReturnPct
}

const sign = (value: number | null): number => (value === null || value === 0 ? 0 : value > 0 ? 1 : -1)

export interface EvidenceRule {
  id: string
  fired: boolean
  text: string
}

/**
 * Evidence-only rules.  No scores, no causal claims — each rule reports a
 * factual divergence (or data caveat) visible in the chart.
 */
export const evaluateEvidenceRules = (points: ActionTimelinePoint[]): EvidenceRule[] => {
  const netBreadthSign = (point: ActionTimelinePoint): number => {
    const total = (point.enteredProductCount ?? 0) + (point.addProductCount ?? 0)
      - (point.reduceProductCount ?? 0) - (point.exitedProductCount ?? 0)
    return sign(total)
  }
  const holderDeltaSign = (index: number): number => {
    if (index === 0) return 0
    const current = points[index].holderProductCount
    const previous = points[index - 1].holderProductCount
    if (current === null || previous === null) return 0
    return sign(current - previous)
  }

  const breadthVsAmount = points.some((point) => {
    const a = netBreadthSign(point)
    const b = sign(point.observableNetYi)
    return a !== 0 && b !== 0 && a !== b
  })
  const sharesVsAmount = points.some((point) => {
    const a = sign(point.netObservedSharesDelta)
    const b = sign(point.observableNetYi)
    return a !== 0 && b !== 0 && a !== b
  })
  const amountVsOwnership = points.some((point) => {
    const a = sign(point.observableNetYi)
    const b = sign(point.ownershipDeltaPctPoints)
    return a !== 0 && b !== 0 && a !== b
  })
  const ownershipVsReturn = points.some((point) => {
    const a = sign(point.ownershipDeltaPctPoints)
    const b = sign(point.reportPeriodReturnPct)
    return a !== 0 && b !== 0 && a !== b
  })
  const holdersVsOwnership = points.some((_, index) => {
    const a = holderDeltaSign(index)
    const b = sign(points[index].ownershipDeltaPctPoints)
    return a !== 0 && b !== 0 && a !== b
  })
  const denominators = points.map((point) => point.circulatingShareDenominator).filter((value): value is number => value !== null)
  const denominatorChanged = new Set(denominators).size > 1
  const migrationDominatedLowCoverage = points.some((point) => {
    const migration = (point.enteredProductCount ?? 0) + (point.exitedProductCount ?? 0)
    const actions = (point.addProductCount ?? 0) + (point.reduceProductCount ?? 0)
    return migration > actions && point.observableFlowCoverage !== null && point.observableFlowCoverage < 0.8
  })
  const boundaryHeavy = points.some((point) => {
    const migration = (point.enteredBoundaryShares ?? 0) + (point.exitedBoundaryShares ?? 0)
    const gross = migration + (point.addedShares ?? 0) + (point.reducedShares ?? 0)
    return gross > 0 && migration / gross > 0.5
  })

  return [
    { id: 'breadth_vs_amount', fired: breadthVsAmount, text: '家数方向与严格金额方向相反' },
    { id: 'shares_vs_amount', fired: sharesVsAmount, text: '严格股数方向与严格金额方向相反（价格权重影响）' },
    { id: 'amount_vs_ownership', fired: amountVsOwnership, text: '严格金额与持股比例方向相反' },
    { id: 'ownership_vs_return', fired: ownershipVsReturn, text: '持股比例与股价收益方向相反' },
    { id: 'holders_vs_ownership', fired: holdersVsOwnership, text: '持有产品数与持股比例方向相反' },
    { id: 'denominator_changed', fired: denominatorChanged, text: '流通股本分母发生变化' },
    { id: 'migration_low_coverage', fired: migrationDominatedLowCoverage, text: '新进/退出主导但严格金额覆盖率偏低' },
    { id: 'boundary_heavy', fired: boundaryHeavy, text: '新进/退出边界持股规模大，不能解释为真实买卖量' },
  ]
}
