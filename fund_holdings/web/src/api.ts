import type {
  ApiFilters,
  CompanyHolderEvidence,
  ContinuityFields,
  CountUnit,
  EntityDetail,
  EntityType,
  F10Q2StockResponse,
  FacetResponse,
  FundHolding,
  HolderNumberEvidence,
  HolderNumberTracking,
  HolderTradeEvidence,
  MetaResponse,
  PostReportTracking,
  QualityResponse,
  QuadrantRow,
  TransitionMetric,
  TrackingSection,
  WatchPoolItem,
} from './domain'

type JsonRecord = Record<string, unknown>

const API_ROOT = '/api/v1'

const isRecord = (value: unknown): value is JsonRecord => typeof value === 'object' && value !== null && !Array.isArray(value)

const valueAt = (record: JsonRecord, keys: string[]): unknown => {
  for (const key of keys) {
    if (record[key] !== undefined && record[key] !== null) return record[key]
  }
  return undefined
}

const asString = (value: unknown): string => {
  if (typeof value === 'string') return value.trim()
  if (typeof value === 'number' || typeof value === 'boolean') return String(value)
  return ''
}

const asNumber = (value: unknown, fallback = 0): number => {
  if (typeof value === 'number' && Number.isFinite(value)) return value
  if (typeof value === 'string' && value.trim() !== '') {
    const parsed = Number(value)
    if (Number.isFinite(parsed)) return parsed
  }
  return fallback
}

const asNullableNumber = (value: unknown): number | null => {
  if (value === null || value === undefined || value === '') return null
  const parsed = asNumber(value, Number.NaN)
  return Number.isNaN(parsed) ? null : parsed
}

const asBoolean = (value: unknown): boolean => value === true || value === 1 || value === '1' || value === 'true'

const asNullableCount = (value: unknown): number | null => {
  const parsed = asNullableNumber(value)
  return parsed === null ? null : Math.max(0, Math.trunc(parsed))
}

const clampStrength = (value: number | null): number | null => value === null ? null : Math.max(-1, Math.min(1, value))

const asTags = (value: unknown): string => Array.isArray(value)
  ? value.map(asString).filter(Boolean).join('、')
  : asString(value)

const firstRecord = (value: unknown): JsonRecord => (isRecord(value) ? value : {})

const arrayFrom = (payload: unknown, keys: string[]): JsonRecord[] => {
  if (Array.isArray(payload)) return payload.filter(isRecord)
  if (!isRecord(payload)) return []
  for (const key of keys) {
    const candidate = payload[key]
    if (Array.isArray(candidate)) return candidate.filter(isRecord)
  }
  if (isRecord(payload.data)) return arrayFrom(payload.data, keys)
  return []
}

const dataRoot = (payload: unknown): unknown => {
  if (!isRecord(payload)) return payload
  return payload.data ?? payload
}

const normalizeEntityType = (value: unknown, fallback: EntityType): EntityType => {
  const type = asString(value).toLowerCase()
  if (type === 'industry' || type === 'stock' || type === 'fund') return type
  return fallback
}

const qualityFields = (record: JsonRecord) => {
  const legacy = asString(valueAt(record, ['quality_grade', 'quality']))
  const holdingQualityGrade = asString(valueAt(record, ['holding_quality_grade'])) || legacy
  const analysisReadyGrade = asString(valueAt(record, ['analysis_ready_grade'])) || legacy
  return {
    holdingQualityGrade,
    valuationQualityGrade: asString(valueAt(record, ['valuation_quality_grade'])),
    analysisReadyGrade,
    verificationStatus: asString(valueAt(record, ['verification_status', 'f10_verification_status'])),
  }
}

const deltaValue = (record: JsonRecord, cadence: 'qoq' | 'yoy', metricAliases: string[]): number | null => {
  const directKeys = metricAliases.flatMap((metric) => [
    `${metric}_${cadence}_delta`,
    `${cadence}_${metric}_delta`,
    `${metric}_${cadence}`,
  ])
  const direct = asNullableNumber(valueAt(record, directKeys))
  if (direct !== null) return direct
  const cadenceRoot = firstRecord(valueAt(record, [`${cadence}_deltas`, `${cadence}_delta`]))
  const nested = asNullableNumber(valueAt(cadenceRoot, metricAliases))
  if (nested !== null) return nested
  const deltas = firstRecord(record.deltas)
  return asNullableNumber(valueAt(firstRecord(deltas[cadence]), metricAliases))
}

interface ContinuityInputs {
  addProductCount: number | null
  reduceProductCount: number | null
  enteredProductCount: number | null
  exitedProductCount: number | null
  observableFlowProductCount: number | null
  continuousTop10ProductCount: number | null
}

const normalizeContinuity = (record: JsonRecord, inputs: ContinuityInputs): ContinuityFields => {
  // F-04: derived values are computed only from real numbers; a missing contract
  // field must never be fabricated into a zero.
  const netBreadthProduct = asNullableNumber(valueAt(record, ['net_breadth_product', 'x_product']))
    ?? (inputs.addProductCount !== null && inputs.reduceProductCount !== null
      ? inputs.addProductCount - inputs.reduceProductCount
      : null)
  const grossActionProduct = asNullableNumber(valueAt(record, ['gross_action_product']))
    ?? (inputs.addProductCount !== null && inputs.reduceProductCount !== null
      ? inputs.addProductCount + inputs.reduceProductCount
      : null)
  const enteredProduct = inputs.enteredProductCount
  const exitedProduct = inputs.exitedProductCount
  const grossMigrationProduct = enteredProduct !== null && exitedProduct !== null ? enteredProduct + exitedProduct : null
  const grossObservedCapitalFlowQfq = asNullableNumber(valueAt(record, ['gross_observed_capital_flow_qfq']))
  const netCapital = asNullableNumber(valueAt(record, ['net_observed_capital_flow_qfq']))
  const explicitCoverage = asNullableNumber(valueAt(record, ['observable_flow_coverage']))
  const observableFlowCoverage = explicitCoverage !== null
    ? (explicitCoverage > 1 && explicitCoverage <= 100 ? explicitCoverage / 100 : explicitCoverage)
    : inputs.continuousTop10ProductCount !== null && inputs.continuousTop10ProductCount > 0 && inputs.observableFlowProductCount !== null
      ? inputs.observableFlowProductCount / inputs.continuousTop10ProductCount
      : null
  const explicitBreadthStrength = asNullableNumber(valueAt(record, ['breadth_strength']))
  const explicitAmountStrength = asNullableNumber(valueAt(record, ['amount_strength']))
  const explicitMigrationStrength = asNullableNumber(valueAt(record, ['migration_strength']))
  const explicitReportPeriodPrice = asNullableNumber(valueAt(record, ['report_period_price', 'report_period_qfq_price', 'report_period_qfq_close']))
  const disclosureImpliedMedianClose = asNullableNumber(valueAt(record, ['disclosure_implied_median_close']))
  const legacyAnnouncementPrice = asNullableNumber(valueAt(record, ['qfq_close']))
  const reportPeriodPrice = explicitReportPeriodPrice ?? disclosureImpliedMedianClose ?? legacyAnnouncementPrice
  const explicitObservationType = asString(valueAt(record, ['price_observation_type']))
  const priceObservationType = explicitObservationType || (
    disclosureImpliedMedianClose !== null
      ? 'disclosure_implied_median_close'
      : explicitReportPeriodPrice !== null
        ? 'report_period_qfq_close'
        : legacyAnnouncementPrice !== null
          ? 'announcement_qfq_close'
          : ''
  )
  const quality = qualityFields(record)
  return {
    netBreadthProduct,
    grossActionProduct,
    breadthStrength: clampStrength(explicitBreadthStrength ?? (
      grossActionProduct !== null && grossActionProduct > 0 && netBreadthProduct !== null
        ? netBreadthProduct / grossActionProduct
        : null
    )),
    grossObservedCapitalFlowQfq,
    amountStrength: clampStrength(explicitAmountStrength ?? (
      grossObservedCapitalFlowQfq !== null && grossObservedCapitalFlowQfq > 0 && netCapital !== null
        ? netCapital / grossObservedCapitalFlowQfq
        : null
    )),
    migrationStrength: clampStrength(explicitMigrationStrength ?? (
      grossMigrationProduct !== null && grossMigrationProduct > 0 && enteredProduct !== null && exitedProduct !== null
        ? (enteredProduct - exitedProduct) / grossMigrationProduct
        : null
    )),
    breadthQoqDelta: deltaValue(record, 'qoq', ['net_breadth_product', 'x_product', 'breadth']),
    breadthYoyDelta: deltaValue(record, 'yoy', ['net_breadth_product', 'x_product', 'breadth']),
    netAmountQoqDelta: deltaValue(record, 'qoq', ['net_observed_capital_flow_qfq', 'net_capital_flow_qfq', 'net_amount']),
    netAmountYoyDelta: deltaValue(record, 'yoy', ['net_observed_capital_flow_qfq', 'net_capital_flow_qfq', 'net_amount']),
    grossAmountQoqDelta: deltaValue(record, 'qoq', ['gross_observed_capital_flow_qfq', 'gross_capital_flow_qfq', 'gross_amount']),
    grossAmountYoyDelta: deltaValue(record, 'yoy', ['gross_observed_capital_flow_qfq', 'gross_capital_flow_qfq', 'gross_amount']),
    holderQoqDelta: deltaValue(record, 'qoq', ['holder_product_count', 'holder_count']),
    holderYoyDelta: deltaValue(record, 'yoy', ['holder_product_count', 'holder_count']),
    ownershipQoqDelta: deltaValue(record, 'qoq', ['top10_disclosed_shares_pct_circulating_shares', 'ownership']),
    ownershipYoyDelta: deltaValue(record, 'yoy', ['top10_disclosed_shares_pct_circulating_shares', 'ownership']),
    priceQoqDelta: deltaValue(record, 'qoq', ['report_period_price', 'report_period_qfq_price', 'qfq_close', 'price']),
    priceYoyDelta: deltaValue(record, 'yoy', ['report_period_price', 'report_period_qfq_price', 'qfq_close', 'price']),
    positiveStreakQuarters: asNullableCount(valueAt(record, ['positive_streak_quarters'])),
    positivePeriodsLatest4: asNullableCount(valueAt(record, ['positive_periods_latest4', 'recent_4_positive_period_count'])),
    observableFlowCoverage,
    reportPeriodReturnPct: asNullableNumber(valueAt(record, ['report_period_return_pct', 'report_period_qfq_return_pct', 'quarter_return_pct'])),
    reportPeriodYoyReturnPct: asNullableNumber(valueAt(record, ['report_period_yoy_return_pct', 'yoy_return_pct'])),
    announcementIntervalReturnPct: asNullableNumber(valueAt(record, ['announcement_interval_return_pct', 'announcement_snapshot_return_pct'])),
    constituentMedianReportPeriodReturnPct: asNullableNumber(valueAt(record, ['constituent_median_report_period_return_pct'])),
    disclosedValueWeightedReportPeriodReturnPct: asNullableNumber(valueAt(record, ['disclosed_value_weighted_report_period_return_pct'])),
    reportPeriodPrice,
    reportPeriodPriceDate: asString(valueAt(record, ['report_period_price_trade_date', 'report_period_price_date', 'price_trade_date', 'report_period_date'])),
    reportPeriodPriceSource: asString(valueAt(record, ['report_period_price_source', 'disclosure_implied_price_source', 'price_source'])),
    priceObservationType,
    priceIsDerived: asBoolean(valueAt(record, ['price_is_derived'])) || disclosureImpliedMedianClose !== null,
    ...quality,
  }
}

export const buildFilterQuery = (filters: ApiFilters): string => {
  const params = new URLSearchParams()
  if (filters.period) params.set('period', filters.period)
  params.set('count_unit', filters.countUnit)
  if (filters.industry) params.set('industry', filters.industry)
  if (filters.concept) params.set('concept', filters.concept)
  if (filters.quality) params.set('quality', filters.quality)
  if (filters.minFundCount > 0) params.set('min_fund_count', String(filters.minFundCount))
  if (filters.watchPool) params.set('watch_pool', 'true')
  return params.toString()
}

const buildPagedQuery = (filters: ApiFilters, page: number, pageSize = 500): string => {
  const params = new URLSearchParams(buildFilterQuery(filters))
  params.set('page', String(page))
  params.set('page_size', String(pageSize))
  return params.toString()
}

const endpoint = (path: string, query = ''): string => `${API_ROOT}${path}${query ? `?${query}` : ''}`

export const filenameFromDisposition = (disposition: string, fallback: string): string => {
  const encoded = disposition.match(/filename\*=UTF-8''([^;]+)/i)?.[1]
  if (encoded) return decodeURIComponent(encoded.trim())
  const plain = disposition.match(/filename="?([^;"]+)/i)?.[1]
  return plain?.trim() || fallback
}

const request = async (path: string, signal?: AbortSignal): Promise<unknown> => {
  const response = await fetch(path, { headers: { Accept: 'application/json' }, signal })
  if (!response.ok) {
    let message = `${response.status} ${response.statusText}`
    try {
      const body: unknown = await response.json()
      if (isRecord(body)) message = asString(valueAt(body, ['detail', 'message', 'error'])) || message
    } catch {
      // The HTTP status remains the useful failure when the body is not JSON.
    }
    throw new Error(message)
  }
  return response.json() as Promise<unknown>
}

interface CountColumns {
  holder: string
  add: string
  reduce: string
  entered: string
  exited: string
  x: string
  y: string
}

const countColumns = (countUnit: CountUnit): CountColumns => countUnit === 'product'
  ? {
      holder: 'holder_product_count',
      add: 'add_product_count',
      reduce: 'reduce_product_count',
      entered: 'entered_top10_product_count',
      exited: 'exited_top10_product_count',
      x: 'x_product',
      y: 'y_product',
    }
  : {
      holder: 'holder_share_count',
      add: 'add_share_count',
      reduce: 'reduce_share_count',
      entered: 'entered_top10_share_count',
      exited: 'exited_top10_share_count',
      x: 'x_share',
      y: 'y_share',
    }

const normalizeTransition = (record: JsonRecord, countUnit: CountUnit): TransitionMetric => {
  const columns = countColumns(countUnit)
  const addCount = asNullableCount(valueAt(record, [columns.add, 'add_count']))
  const reduceCount = asNullableCount(valueAt(record, [columns.reduce, 'reduce_count']))
  const enteredCount = asNullableCount(valueAt(record, [columns.entered, 'entered_top10_count']))
  const exitedCount = asNullableCount(valueAt(record, [columns.exited, 'exited_top10_count']))
  const addProductCount = countUnit === 'product' ? addCount : asNullableCount(valueAt(record, ['add_product_count']))
  const reduceProductCount = countUnit === 'product' ? reduceCount : asNullableCount(valueAt(record, ['reduce_product_count']))
  const enteredProductCount = countUnit === 'product' ? enteredCount : asNullableCount(valueAt(record, ['entered_top10_product_count']))
  const exitedProductCount = countUnit === 'product' ? exitedCount : asNullableCount(valueAt(record, ['exited_top10_product_count']))
  const holderCount = asNullableCount(valueAt(record, [columns.holder, 'holder_count']))
  const holderProductCount = countUnit === 'product' ? holderCount : asNullableCount(valueAt(record, ['holder_product_count']))
  const continuousTop10ProductCount = asNullableCount(record.continuous_top10_product_count)
  const observableFlowProductCount = asNullableCount(record.observable_flow_product_count)
  return {
    period: asString(valueAt(record, ['report_period_end'])),
    holderCount,
    holderProductCount,
    addCount,
    reduceCount,
    enteredCount,
    exitedCount,
    addProductCount,
    reduceProductCount,
    enteredProductCount,
    exitedProductCount,
    circulatingShareDenominator: asNullableNumber(valueAt(record, ['circulating_share_denominator'])),
    addedObservedShares: asNullableNumber(valueAt(record, ['added_observed_shares'])),
    reducedObservedShares: asNullableNumber(valueAt(record, ['reduced_observed_shares'])),
    enteredTop10CurrentShares: asNullableNumber(valueAt(record, ['entered_top10_current_shares'])),
    exitedTop10PreviousShares: asNullableNumber(valueAt(record, ['exited_top10_previous_shares'])),
    netObservedSharesDelta: asNullableNumber(valueAt(record, ['net_observed_shares_delta'])),
    grossObservedSharesDelta: asNullableNumber(valueAt(record, ['gross_observed_shares_delta'])),
    top10DisclosedShares: asNullableNumber(valueAt(record, ['top10_disclosed_shares'])),
    netCapitalFlowQfq: asNullableNumber(valueAt(record, ['net_observed_capital_flow_qfq'])),
    top10DisclosedSharesPctCirculatingShares: asNullableNumber(record.top10_disclosed_shares_pct_circulating_shares),
    ...normalizeContinuity(record, {
      addProductCount,
      reduceProductCount,
      enteredProductCount,
      exitedProductCount,
      observableFlowProductCount,
      continuousTop10ProductCount,
    }),
  }
}

const normalizeHolding = (record: JsonRecord): FundHolding => ({
  productId: asString(record.product_id),
  productName: asString(record.product_name),
  representativeShareCode: asString(record.representative_share_code),
  representativeShareName: asString(record.representative_share_name),
  stockCode: asString(record.stock_code),
  stockName: asString(record.stock_name),
  industry: asString(record.industry_l2_name),
  action: asString(record.top10_action),
  previousShares: asNullableNumber(record.previous_shares),
  currentShares: asNullableNumber(record.current_shares),
  previousMarketValue: asNullableNumber(record.previous_market_value),
  currentMarketValue: asNullableNumber(record.current_market_value),
  observedSharesDelta: asNullableNumber(record.observed_shares_delta),
  observedCapitalFlowQfq: asNullableNumber(record.observed_capital_flow_qfq),
  reportPeriod: asString(record.report_period_end),
  quality: qualityFields(record).analysisReadyGrade || qualityFields(record).holdingQualityGrade,
  ...qualityFields(record),
  reason: asString(record.watch_reason),
})

export const normalizeQuadrantPayload = (payload: unknown, fallbackType: EntityType, countUnit: CountUnit): QuadrantRow[] =>
  arrayFrom(dataRoot(payload), ['rows', 'items', 'results', 'quadrant']).map((record) => {
    const columns = countColumns(countUnit)
    const addCount = asNullableCount(valueAt(record, [columns.add, 'add_count']))
    const reduceCount = asNullableCount(valueAt(record, [columns.reduce, 'reduce_count']))
    const enteredCount = asNullableCount(valueAt(record, [columns.entered, 'entered_top10_count']))
    const exitedCount = asNullableCount(valueAt(record, [columns.exited, 'exited_top10_count']))
    const addProductCount = countUnit === 'product' ? addCount : asNullableCount(valueAt(record, ['add_product_count']))
    const reduceProductCount = countUnit === 'product' ? reduceCount : asNullableCount(valueAt(record, ['reduce_product_count']))
    const enteredProductCount = countUnit === 'product' ? enteredCount : asNullableCount(valueAt(record, ['entered_top10_product_count']))
    const exitedProductCount = countUnit === 'product' ? exitedCount : asNullableCount(valueAt(record, ['exited_top10_product_count']))
    const holderCount = asNullableCount(valueAt(record, [columns.holder, 'holder_count']))
    const holderProductCount = countUnit === 'product' ? holderCount : asNullableCount(valueAt(record, ['holder_product_count']))
    const continuousTop10ProductCount = asNullableCount(record.continuous_top10_product_count)
    const observableFlowProductCount = asNullableCount(record.observable_flow_product_count)
    const continuity = normalizeContinuity(record, {
      addProductCount,
      reduceProductCount,
      enteredProductCount,
      exitedProductCount,
      observableFlowProductCount,
      continuousTop10ProductCount,
    })
    return {
      id: asString(fallbackType === 'stock' ? record.stock_code : record.industry_l2_name),
      name: asString(fallbackType === 'stock' ? record.stock_name : record.industry_l2_name),
      entityType: normalizeEntityType(record.entity_type, fallbackType),
      period: asString(valueAt(record, ['report_period_end', 'period'])),
      industry: asString(record.industry_l2_name),
      concept: asTags(record.concept_tags),
      quality: continuity.analysisReadyGrade || continuity.holdingQualityGrade,
      holderCount,
      holderProductCount,
      addCount,
      reduceCount,
      enteredCount,
      exitedCount,
      addProductCount,
      reduceProductCount,
      enteredProductCount,
      exitedProductCount,
      x: asNullableNumber(valueAt(record, [columns.x, 'x'])) ?? (addCount !== null && reduceCount !== null ? addCount - reduceCount : null),
      y: asNullableNumber(valueAt(record, [columns.y, 'y'])) ?? (enteredCount !== null && exitedCount !== null ? enteredCount - exitedCount : null),
      continuousTop10ProductCount,
      observableFlowProductCount,
      netCapitalFlowQfq: asNullableNumber(record.net_observed_capital_flow_qfq),
      top10DisclosedSharesPctCirculatingShares: asNullableNumber(record.top10_disclosed_shares_pct_circulating_shares),
      watchEligible: asBoolean(record.watch_pool_eligible),
      watchReason: asString(record.watch_reason),
      ...continuity,
    }
  }).filter((row) => row.id || row.name)

export const normalizeMetaPayload = (payload: unknown): MetaResponse => {
  const root = firstRecord(dataRoot(payload))
  const coverage = firstRecord(root.coverage)
  const coverageMetric = (name: string): JsonRecord => firstRecord(coverage[name])
  const numeric = (keys: string[], nestedName?: string, nestedKey?: string): number => {
    const direct = asNullableNumber(valueAt(root, keys))
    if (direct !== null) return direct
    return nestedName && nestedKey ? asNumber(coverageMetric(nestedName)[nestedKey]) : 0
  }
  const strings = (keys: string[]): string[] => {
    const values = valueAt(root, keys)
    if (!Array.isArray(values)) return []
    return [...new Set(values.map((item) => (isRecord(item) ? asString(valueAt(item, ['value', 'name', 'period'])) : asString(item))).filter(Boolean))]
  }
  const periods = strings(['periods', 'published_periods', 'report_periods']).sort()
  const releaseStatus = asString(valueAt(root, ['release_status', 'releaseStatus'])) || 'INTERIM_COMPLETE'
  const isProvisional = asBoolean(valueAt(root, ['is_provisional', 'isProvisional']))
  const explicitExitInterpretation = valueAt(root, ['exit_interpretation_enabled', 'exitInterpretationEnabled'])
  return {
    periods,
    industries: strings(['industries', 'industry_l2_values']).sort((left, right) => left.localeCompare(right, 'zh-CN')),
    concepts: strings(['concepts', 'concept_values']).sort((left, right) => left.localeCompare(right, 'zh-CN')),
    runId: asString(valueAt(root, ['run_id', 'runId'])),
    schemaVersion: asString(valueAt(root, ['schema_version', 'schemaVersion'])),
    status: asString(valueAt(root, ['status', 'manifest_status', 'publication_status'])),
    releaseStatus,
    maxPeriodEnd: asString(valueAt(root, ['max_period_end', 'maxPeriodEnd'])) || periods.at(-1) || '',
    isProvisional,
    coverageAsOf: asString(valueAt(root, ['coverage_as_of', 'coverageAsOf'])) || asString(coverage.as_of),
    exitInterpretationEnabled: explicitExitInterpretation === undefined
      ? !isProvisional || ['QUARTERLY_COMPLETE', 'INTERIM_COMPLETE'].includes(releaseStatus)
      : asBoolean(explicitExitInterpretation),
    shareUniverseCount: numeric(['share_universe_count', 'shareUniverseCount'], undefined, undefined) || asNumber(coverage.share_universe_count),
    productUniverseCount: numeric(['product_universe_count', 'productUniverseCount'], undefined, undefined) || asNumber(coverage.product_universe_count),
    confirmedCount: numeric(['confirmed_count', 'confirmed_coverage_count'], 'confirmed', 'count'),
    confirmedRatio: numeric(['confirmed_ratio', 'confirmed_coverage_ratio'], 'confirmed', 'ratio'),
    disclosedWithAShareCount: numeric(['disclosed_with_a_share_count'], 'disclosed_with_a_share', 'count'),
    disclosedWithAShareRatio: numeric(['disclosed_with_a_share_ratio'], 'disclosed_with_a_share', 'ratio'),
    notAvailableCount: numeric(['not_available_count'], 'not_available', 'count'),
    notAvailableRatio: numeric(['not_available_ratio'], 'not_available', 'ratio'),
    failedCount: numeric(['failed_count'], 'failed', 'count'),
    failedRatio: numeric(['failed_ratio'], 'failed', 'ratio'),
    acquisitionComplete: root.acquisition_complete === undefined ? undefined : asBoolean(root.acquisition_complete),
    coverageComplete: root.coverage_complete === undefined ? undefined : asBoolean(root.coverage_complete),
    unrequestedCount: asNullableNumber(root.unrequested_count) ?? undefined,
    emptyUnconfirmedCount: asNullableNumber(root.empty_unconfirmed_count) ?? undefined,
    mappedUnconfirmedCount: asNullableNumber(root.mapped_unconfirmed_count) ?? undefined,
    productUnconfirmedCount: asNullableNumber(root.product_unconfirmed_count) ?? undefined,
    productIdentityPendingShareCount: asNullableNumber(root.product_identity_pending_share_count) ?? undefined,
    identifiedProductUniverseCount: asNullableNumber(root.identified_product_universe_count) ?? undefined,
  }
}

export const normalizeFacetPayload = (payload: unknown): FacetResponse => {
  const root = firstRecord(dataRoot(payload))
  const strings = (key: string): string[] => {
    const values = root[key]
    if (!Array.isArray(values)) return []
    return [...new Set(values.map(asString).filter(Boolean))].sort((left, right) => left.localeCompare(right, 'zh-CN'))
  }
  return {
    period: asString(valueAt(root, ['period', 'report_period_end'])),
    industries: strings('industries'),
    concepts: strings('concepts'),
    selectedIndustry: asString(valueAt(root, ['selected_industry', 'selectedIndustry'])),
    selectedConcept: asString(valueAt(root, ['selected_concept', 'selectedConcept'])),
  }
}

const normalizeCompanyHolder = (record: JsonRecord): CompanyHolderEvidence => ({
  holderName: asString(valueAt(record, ['holder_name', 'name'])),
  holderType: asString(valueAt(record, ['holder_type', 'type'])),
  announcementDate: asString(valueAt(record, ['ann_date', 'announcement_date'])),
  periodEnd: asString(valueAt(record, ['end_date', 'report_period_end'])),
  holdAmount: asNullableNumber(valueAt(record, ['hold_amount', 'holding_amount'])),
  holdRatio: asNullableNumber(valueAt(record, ['hold_ratio', 'holding_ratio'])),
  floatRatio: asNullableNumber(valueAt(record, ['hold_float_ratio', 'float_ratio'])),
  holdChange: asNullableNumber(valueAt(record, ['hold_change', 'holding_change'])),
})

const normalizeHolderNumber = (record: JsonRecord): HolderNumberEvidence => ({
  announcementDate: asString(valueAt(record, ['ann_date', 'announcement_date'])),
  periodEnd: asString(valueAt(record, ['end_date', 'report_period_end'])),
  holderNumber: asNullableNumber(valueAt(record, ['holder_num', 'holder_number'])),
})

const normalizeHolderTrade = (record: JsonRecord): HolderTradeEvidence => ({
  holderName: asString(valueAt(record, ['holder_name', 'name'])),
  holderType: asString(valueAt(record, ['holder_type', 'type'])),
  direction: asString(valueAt(record, ['in_de', 'direction'])),
  announcementDate: asString(valueAt(record, ['ann_date', 'announcement_date'])),
  beginDate: asString(record.begin_date),
  closeDate: asString(record.close_date),
  changeVolume: asNullableNumber(valueAt(record, ['change_vol', 'change_volume'])),
  changeRatio: asNullableNumber(record.change_ratio),
  afterShares: asNullableNumber(valueAt(record, ['after_share', 'after_shares'])),
  afterRatio: asNullableNumber(record.after_ratio),
  averagePrice: asNullableNumber(valueAt(record, ['avg_price', 'average_price'])),
})

const normalizeTrackingSection = <T,>(payload: unknown, mapper: (record: JsonRecord) => T): TrackingSection<T> => {
  const root = firstRecord(payload)
  return {
    status: asString(root.status),
    reason: asString(root.reason),
    sourceRelation: asString(valueAt(root, ['source_relation', 'sourceRelation'])),
    rowCount: asNumber(valueAt(root, ['row_count', 'rowCount'])),
    asOf: asString(valueAt(root, ['as_of', 'asOf'])),
    evidenceOnly: asBoolean(valueAt(root, ['evidence_only', 'evidenceOnly'])),
    items: arrayFrom(root, ['items', 'rows']).map(mapper),
  }
}

const normalizePostReportTracking = (payload: unknown): PostReportTracking | null => {
  const root = firstRecord(payload)
  if (!Object.keys(root).length) return null
  const top10Holders = normalizeTrackingSection(root.top10_holders, normalizeCompanyHolder)
  const top10FloatHolders = normalizeTrackingSection(root.top10_floatholders, normalizeCompanyHolder)
  const holderNumberBase = normalizeTrackingSection(root.holder_number, normalizeHolderNumber)
  const holderNumberRoot = firstRecord(root.holder_number)
  const currentRecord = firstRecord(holderNumberRoot.current)
  const previousRecord = firstRecord(holderNumberRoot.previous)
  const holderNumber: HolderNumberTracking = {
    ...holderNumberBase,
    current: Object.keys(currentRecord).length ? normalizeHolderNumber(currentRecord) : holderNumberBase.items[0] ?? null,
    previous: Object.keys(previousRecord).length ? normalizeHolderNumber(previousRecord) : holderNumberBase.items[1] ?? null,
    qoqChange: asNullableNumber(valueAt(holderNumberRoot, ['qoq_change', 'qoqChange'])),
    qoqRatio: asNullableNumber(valueAt(holderNumberRoot, ['qoq_ratio', 'qoqRatio'])),
    qoqStatus: asString(valueAt(holderNumberRoot, ['qoq_status', 'qoqStatus'])),
  }
  return {
    status: asString(root.status),
    reason: asString(root.reason),
    stockCode: asString(valueAt(root, ['stock_code', 'stockCode'])),
    reportPeriodEnd: asString(valueAt(root, ['report_period_end', 'reportPeriodEnd'])),
    asOf: asString(valueAt(root, ['as_of', 'asOf'])),
    evidenceOnly: asBoolean(valueAt(root, ['evidence_only', 'evidenceOnly'])),
    top10Holders,
    top10FloatHolders,
    holderNumber,
    holderTrades: normalizeTrackingSection(root.holder_trades, normalizeHolderTrade),
  }
}

export const normalizeDetailPayload = (payload: unknown, entityType: EntityType, countUnit: CountUnit): EntityDetail => {
  const root = firstRecord(dataRoot(payload))
  const entity = firstRecord(valueAt(root, [entityType, 'entity', 'summary']))
  const source = Object.keys(entity).length > 0 ? entity : root
  const quality = qualityFields(source)
  return {
    id: asString(valueAt(source, ['stock_code', 'industry_l2_name', 'product_id'])),
    name: asString(valueAt(source, ['stock_name', 'industry_name', 'industry_l2_name', 'product_name'])),
    quality: quality.analysisReadyGrade || quality.holdingQualityGrade,
    ...quality,
    timeline: arrayFrom(root, ['timeline', 'quarterly', 'history', 'metrics']).map((record) => normalizeTransition(record, countUnit)).filter((entry) => entry.period),
    funds: arrayFrom(root, ['funds', 'holdings', 'reverse_lookup', 'items']).map(normalizeHolding),
    postReportTracking: normalizePostReportTracking(root.post_report_tracking),
  }
}

export const normalizeQualityPayload = (payload: unknown): QualityResponse => {
  const root = firstRecord(dataRoot(payload))
  const bucketRows = (keys: string[]) => arrayFrom(root, keys).map((record) => ({
    grade: asString(valueAt(record, ['grade', 'quality', 'quality_grade'])),
    count: asNumber(valueAt(record, ['count', 'row_count', 'stock_count'])),
    eligibleCount: asNullableNumber(valueAt(record, ['eligible_count', 'candidate_count'])),
  })).filter((bucket) => bucket.grade)
  const combined = arrayFrom(root, ['dimension_summary', 'quality_dimensions'])
  const combinedBuckets = (dimensions: string[]) => combined.filter((record) => dimensions.includes(asString(valueAt(record, ['dimension', 'quality_dimension', 'type'])).toLowerCase())).map((record) => ({
    grade: asString(valueAt(record, ['grade', 'quality', 'quality_grade'])),
    count: asNumber(valueAt(record, ['count', 'row_count', 'stock_count'])),
    eligibleCount: asNullableNumber(valueAt(record, ['eligible_count', 'candidate_count'])),
  })).filter((bucket) => bucket.grade)
  const summary = bucketRows(['summary', 'quality_summary', 'grades'])
  const explicitHolding = bucketRows(['holding_quality_summary', 'holding_summary'])
  const holdingSummary = explicitHolding.length ? explicitHolding : (combinedBuckets(['holding', 'holding_quality']).length ? combinedBuckets(['holding', 'holding_quality']) : summary)
  const explicitValuation = bucketRows(['valuation_quality_summary', 'valuation_summary'])
  const valuationSummary = explicitValuation.length ? explicitValuation : combinedBuckets(['valuation', 'valuation_quality'])
  const explicitAnalysis = bucketRows(['analysis_ready_summary', 'analysis_summary'])
  const analysisReadySummary = explicitAnalysis.length ? explicitAnalysis : combinedBuckets(['analysis', 'analysis_ready'])
  const verificationSummary = arrayFrom(root, ['verification_summary', 'f10_verification_summary']).map((record) => ({
    status: asString(valueAt(record, ['status', 'verification_status', 'grade', 'name'])),
    count: asNumber(valueAt(record, ['count', 'row_count', 'stock_count'])),
  })).filter((bucket) => bucket.status)
  const watchPool: WatchPoolItem[] = arrayFrom(root, ['watch_pool', 'watchlist', 'items', 'exceptions']).map((record) => ({
    id: asString(valueAt(record, ['stock_code', 'entity_id', 'id', 'code'])),
    name: asString(valueAt(record, ['stock_name', 'entity_name', 'name'])),
    industry: asString(valueAt(record, ['industry_l2_name', 'industry_l2', 'industry'])),
    quality: qualityFields(record).analysisReadyGrade || qualityFields(record).holdingQualityGrade,
    ...qualityFields(record),
    reason: asString(valueAt(record, ['watch_reason', 'reason', 'data_quality_reason', 'missing_reason'])),
    period: asString(valueAt(record, ['report_period', 'period', 'report_period_end'])),
  })).filter((item) => item.id || item.name || item.reason)
  return { summary: holdingSummary, holdingSummary, valuationSummary, analysisReadySummary, verificationSummary, watchPool }
}

export const normalizeF10Q2StockPayload = (payload: unknown): F10Q2StockResponse => {
  const root = firstRecord(dataRoot(payload))
  return {
    authorityTier: asString(root.authority_tier),
    source: asString(root.source),
    reportDate: asString(root.report_date),
    stockCode: asString(root.stock_code),
    orgSummary: arrayFrom(root, ['org_summary']).map((record) => ({
      orgTypeName: asString(record.org_type_name),
      houldNum: asNullableNumber(record.hould_num),
      holdValue: asNullableNumber(record.hold_value),
      totalsharesRatio: asNullableNumber(record.totalshares_ratio),
      freesharesRatio: asNullableNumber(record.freeshares_ratio),
      holdcha: asString(record.holdcha),
      holdchaNum: asNullableNumber(record.holdcha_num),
      holdchaRatio: asNullableNumber(record.holdcha_ratio),
      holdchaValue: asNullableNumber(record.holdcha_value),
      qchangeRate: asNullableNumber(record.qchange_rate),
      freeMarketCap: asNullableNumber(record.free_market_cap),
    })),
    hasFundDetail: asBoolean(root.has_fund_detail),
    fundHoldersTotal: asNumber(root.fund_holders_total),
    fundHolders: arrayFrom(root, ['fund_holders']).map((record) => ({
      holderCode: asString(record.holder_code),
      holderName: asString(record.holder_name),
      parentOrgName: asString(record.parent_org_name),
      orgType: asString(record.org_type),
      totalShares: asNullableNumber(record.total_shares),
      holdValue: asNullableNumber(record.hold_value),
      netvalueRatio: asNullableNumber(record.netvalue_ratio),
      freesharesRatio: asNullableNumber(record.freeshares_ratio),
      totalsharesRatio: asNullableNumber(record.totalshares_ratio),
    })),
  }
}

export interface StockSearchItem {
  stockCode: string
  stockName: string
  matchType: 'code' | 'name' | 'pinyin'
}

export const normalizeStockSearchPayload = (payload: unknown): StockSearchItem[] =>
  arrayFrom(dataRoot(payload), ['items', 'results']).map((record) => ({
    stockCode: asString(record.stock_code),
    stockName: asString(record.stock_name),
    matchType: (['code', 'name', 'pinyin'].includes(asString(record.match_type)) ? asString(record.match_type) : 'name') as StockSearchItem['matchType'],
  })).filter((item) => item.stockCode)

export const api = {
  getMeta: async (): Promise<MetaResponse> => normalizeMetaPayload(await request(endpoint('/meta'))),
  getFacets: async (period: string, industry: string, concept: string): Promise<FacetResponse> => {
    const params = new URLSearchParams()
    if (period) params.set('period', period)
    if (industry) params.set('industry', industry)
    if (concept) params.set('concept', concept)
    return normalizeFacetPayload(await request(endpoint('/facets', params.toString())))
  },
  getQuadrant: async (entity: 'stock' | 'industry', filters: ApiFilters): Promise<QuadrantRow[]> => {
    const params = new URLSearchParams(buildPagedQuery(filters, 1))
    params.set('entity', entity)
    const firstPayload = await request(endpoint('/quadrant', params.toString()))
    const firstRows = normalizeQuadrantPayload(firstPayload, entity, filters.countUnit)
    const root = firstRecord(dataRoot(firstPayload))
    const total = asNumber(valueAt(root, ['total']), firstRows.length)
    const pageCount = Math.ceil(total / 500)
    if (pageCount <= 1) return firstRows
    const remaining = await Promise.all(Array.from({ length: pageCount - 1 }, async (_, index) => {
      const pageParams = new URLSearchParams(buildPagedQuery(filters, index + 2))
      pageParams.set('entity', entity)
      const payload = await request(endpoint('/quadrant', pageParams.toString()))
      return normalizeQuadrantPayload(payload, entity, filters.countUnit)
    }))
    return firstRows.concat(...remaining)
  },
  getStock: async (stockCode: string, filters: ApiFilters): Promise<EntityDetail> =>
    normalizeDetailPayload(await request(endpoint(`/stocks/${encodeURIComponent(stockCode)}`, buildPagedQuery(filters, 1))), 'stock', filters.countUnit),
  getIndustry: async (industryName: string, filters: ApiFilters): Promise<EntityDetail> =>
    normalizeDetailPayload(await request(endpoint(`/industries/${encodeURIComponent(industryName)}`, buildPagedQuery(filters, 1))), 'industry', filters.countUnit),
  getFund: async (productId: string, filters: ApiFilters): Promise<EntityDetail> =>
    normalizeDetailPayload(await request(endpoint(`/funds/${encodeURIComponent(productId)}`, buildPagedQuery(filters, 1))), 'fund', filters.countUnit),
  getQuality: async (filters: ApiFilters): Promise<QualityResponse> =>
    normalizeQualityPayload(await request(endpoint('/quality', buildPagedQuery(filters, 1)))),
  getF10Q2Stock: async (stockCode: string): Promise<F10Q2StockResponse> =>
    normalizeF10Q2StockPayload(await request(endpoint(`/f10/q2/stocks/${encodeURIComponent(stockCode)}`))),
  searchStocks: async (query: string, signal?: AbortSignal): Promise<StockSearchItem[]> =>
    normalizeStockSearchPayload(await request(endpoint(`/stock-search?q=${encodeURIComponent(query)}`), signal)),
  exportCsv: async (filters: ApiFilters): Promise<void> => {
    const response = await fetch(endpoint('/export', buildFilterQuery(filters)), { headers: { Accept: 'text/csv' } })
    if (!response.ok) throw new Error(`${response.status} ${response.statusText}`)
    const blob = await response.blob()
    const disposition = response.headers.get('content-disposition') ?? ''
    const filename = filenameFromDisposition(disposition, `基金持仓筛选_${filters.period || '全部期间'}.csv`)
    const link = document.createElement('a')
    link.href = URL.createObjectURL(blob)
    link.download = filename
    document.body.append(link)
    link.click()
    link.remove()
    URL.revokeObjectURL(link.href)
  },
}
