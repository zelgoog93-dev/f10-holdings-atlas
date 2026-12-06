import type {
  ClassificationConfidence,
  DisclosureSemantics,
  InstitutionAggregateSummary,
  InstitutionApiAdapter,
  InstitutionCategoryRollup,
  InstitutionClassCode,
  InstitutionDetail,
  InstitutionFilters,
  InstitutionHoldingRow,
  InstitutionLookupRequest,
  InstitutionMeta,
  InstitutionQualityResponse,
  InstitutionQuadrantResponse,
  InstitutionQuadrantRow,
  InstitutionSearchItem,
  InstitutionSearchResponse,
  InstitutionTimelinePoint,
  InstitutionTypesResponse,
  StockInstitutionComposition,
  StockInstitutionResponse,
} from './features/institutions/types'
import {
  institutionClassLabel,
  institutionScopeFamilyLabel,
  institutionSubtypeLabel,
} from './features/institutions/model'

const DEFAULT_API_BASE = '/api/v1'

type JsonRecord = Record<string, unknown>
type FetchLike = (input: RequestInfo | URL, init?: RequestInit) => Promise<Response>

export interface InstitutionApiOptions {
  baseUrl?: string
  fetchImpl?: FetchLike
}

export interface InstitutionExportOptions extends InstitutionApiOptions {
  download?: boolean
}

const isRecord = (value: unknown): value is JsonRecord => typeof value === 'object' && value !== null && !Array.isArray(value)
const record = (value: unknown): JsonRecord => isRecord(value) ? value : {}
const rows = (value: unknown): JsonRecord[] => Array.isArray(value) ? value.filter(isRecord) : []
const text = (value: unknown, fallback = ''): string => typeof value === 'string' ? value : fallback
const optionalText = (value: unknown): string | null => typeof value === 'string' && value ? value : null
const numberOrNull = (value: unknown): number | null => typeof value === 'number' && Number.isFinite(value) ? value : null
const count = (value: unknown): number => numberOrNull(value) ?? 0
const bool = (value: unknown, fallback = false): boolean => typeof value === 'boolean' ? value : fallback
const values = (source: JsonRecord, ...keys: string[]): unknown => {
  for (const key of keys) if (key in source) return source[key]
  return undefined
}
const stringList = (value: unknown): string[] => Array.isArray(value) ? value.filter((item): item is string => typeof item === 'string') : []

const classCode = (value: unknown): InstitutionClassCode => {
  const candidate = text(value)
  const valid: InstitutionClassCode[] = [
    'PUBLIC_FUND', 'SOCIAL_PENSION', 'BANK_INSURANCE', 'PRIVATE_FUND',
    'EMPLOYEE_INTERNAL', 'OTHER_PROFESSIONAL', 'NOMINEE_CHANNEL', 'UNCLASSIFIED',
  ]
  return (valid as string[]).includes(candidate) ? candidate as InstitutionClassCode : 'UNCLASSIFIED'
}

const classPresentationLabel = (source: JsonRecord): string => {
  const code = classCode(values(source, 'class_code', 'institution_class', 'code'))
  return institutionClassLabel(code, text(values(source, 'class_label', 'label', 'institution_class', 'code')))
}

const confidence = (value: unknown): ClassificationConfidence => {
  const candidate = text(value)
  const valid: ClassificationConfidence[] = [
    'EXACT_REGISTRY', 'EXACT_ALIAS', 'RULE_HIGH', 'RULE_MEDIUM', 'MANUAL_VERIFIED', 'UNCLASSIFIED', 'MIXED',
  ]
  return (valid as string[]).includes(candidate) ? candidate as ClassificationConfidence : 'UNCLASSIFIED'
}

const semantics = (source: JsonRecord): DisclosureSemantics => {
  const scopeFamily = text(values(source, 'disclosure_scope_family', 'scope_family'))
  const scopeComparable = bool(values(source, 'effective_scope_comparable', 'scope_comparable'), false)
  return {
    disclosureScope: text(values(source, 'disclosure_scope')),
    disclosureScopeFamily: scopeFamily,
    // Missing comparability must fail closed: a disclosure is not made comparable by the adapter.
    scopeComparable,
    // Company top-ten data is an explicit lower-bound observation. Unknown scope remains conservative.
    lowerBound: bool(values(source, 'lower_bound'), scopeFamily !== 'PUBLIC_FUND'),
    classificationConfidence: confidence(values(source, 'classification_confidence')),
    observationStatus: text(values(source, 'observation_status'), 'UNKNOWN') as DisclosureSemantics['observationStatus'],
    sourceAuthority: text(values(source, 'source_authority')),
    ...(optionalText(values(source, 'action_null_reason', 'null_reason')) ? { nullReason: optionalText(values(source, 'action_null_reason', 'null_reason')) ?? undefined } : {}),
  }
}

const filterQuery = (filters: InstitutionFilters, { includeSubtype = true }: { includeSubtype?: boolean } = {}): URLSearchParams => {
  const params = new URLSearchParams()
  if (filters.period) params.set('period', filters.period)
  if (filters.classCode) params.set('class', filters.classCode)
  if (includeSubtype && filters.subtype) params.set('subtype', filters.subtype)
  if (filters.scopeFamily) params.set('disclosure_scope_family', filters.scopeFamily)
  params.set('count_unit', filters.countUnit)
  if (filters.minimumCount > 0) params.set('min_count', String(filters.minimumCount))
  if (filters.quality) params.set('quality', filters.quality)
  if (filters.industry) params.set('industry', filters.industry)
  if (filters.concept) params.set('concept', filters.concept)
  // The sidecar query layer has no comparable-scope predicate. The workspace applies this
  // visible, row-level filter after receiving explicit scope flags instead of faking a server filter.
  return params
}

const endpoint = (baseUrl: string, path: string, params?: URLSearchParams): string => {
  const base = baseUrl.replace(/\/$/, '')
  const query = params?.toString()
  return `${base}${path}${query ? `?${query}` : ''}`
}

const requestJson = async <T,>(fetchImpl: FetchLike, url: string, signal?: AbortSignal): Promise<T> => {
  const response = await fetchImpl(url, { signal, headers: { Accept: 'application/json' } })
  if (!response.ok) {
    let message = `${response.status} ${response.statusText}`
    try {
      const body = record(await response.json())
      const detail = values(body, 'detail', 'message', 'error')
      message = typeof detail === 'string' ? detail : message
    } catch {
      // Preserve the HTTP response when a proxy returns a non-JSON failure.
    }
    throw new Error(message)
  }
  return response.json() as Promise<T>
}

const normalizeAggregate = (raw: unknown): InstitutionAggregateSummary => {
  const source = record(raw)
  return {
    managerCount: count(values(source, 'manager_count')),
    vehicleCount: count(values(source, 'vehicle_count')),
    stockCount: count(values(source, 'stock_count')),
    positionCount: count(values(source, 'position_count')),
    observedShares: numberOrNull(values(source, 'observed_shares')),
    observedMarketValue: numberOrNull(values(source, 'observed_market_value')),
    ownershipFloatRatio: numberOrNull(values(source, 'ownership_float_ratio')),
    lowerBound: bool(values(source, 'lower_bound'), true),
  }
}

const normalizeRollup = (raw: JsonRecord): InstitutionCategoryRollup => ({
  classCode: classCode(values(raw, 'class_code', 'institution_class')),
  classLabel: classPresentationLabel(raw),
  managerCount: count(values(raw, 'manager_count')),
  vehicleCount: count(values(raw, 'vehicle_count')),
  stockCount: count(values(raw, 'stock_count')),
  positionCount: count(values(raw, 'position_count')),
  observedShares: numberOrNull(values(raw, 'observed_shares')),
  observedMarketValue: numberOrNull(values(raw, 'observed_market_value')),
  ownershipFloatRatio: numberOrNull(values(raw, 'ownership_float_ratio')),
  isExternal: bool(values(raw, 'is_external', 'is_external_institution')),
  isLongTermCapital: bool(values(raw, 'is_long_term_capital')),
  isActiveSecondaryMarket: bool(values(raw, 'is_active_secondary_market')),
  isEmployeeInternal: bool(values(raw, 'is_employee_internal', 'is_employee_internal_capital')),
  countEligible: bool(values(raw, 'count_eligible', 'is_count_eligible')),
  lowerBound: bool(values(raw, 'lower_bound'), true),
  scopeComparable: bool(values(raw, 'scope_comparable'), false),
  disclosureScopeFamilies: stringList(values(raw, 'disclosure_scope_families')),
  classificationConfidence: confidence(values(raw, 'classification_confidence')),
})

const normalizeTypes = (payload: unknown): InstitutionTypesResponse => {
  const source = record(payload)
  const rawMeta = record(values(source, 'meta'))
  // meta.qualities is authoritative when advertised, but only PUBLISHABLE may ever
  // reach the authoritative holdings endpoints from the UI (queue-only statuses 422
  // there and confidence codes are fact-side-only API values); keep nothing else.
  const qualityOptions = rows(values(rawMeta, 'qualities'))
    .map((item) => ({ code: text(values(item, 'code')), label: text(values(item, 'label', 'code')) }))
    .filter((item): item is { code: 'PUBLISHABLE'; label: string } => item.code === 'PUBLISHABLE')
  const meta: InstitutionMeta = {
    periods: stringList(values(rawMeta, 'periods', 'published_period_ends')),
    classes: rows(values(rawMeta, 'classes')).map((item) => {
      const code = classCode(values(item, 'code', 'institution_class'))
      return {
        code,
        label: institutionClassLabel(code, text(values(item, 'label', 'code', 'institution_class'))),
        subtypes: rows(values(item, 'subtypes')).map((subtype) => {
          const subtypeCode = text(values(subtype, 'code', 'institution_subtype'))
          return {
            code: subtypeCode,
            label: institutionSubtypeLabel(subtypeCode, text(values(subtype, 'label', 'code', 'institution_subtype'))),
          }
        }),
      }
    }),
    scopeFamilies: rows(values(rawMeta, 'scope_families')).map((item) => {
      const code = text(values(item, 'code', 'disclosure_scope_family'))
      return {
        code,
        label: institutionScopeFamilyLabel(code, text(values(item, 'label', 'code', 'disclosure_scope_family'))),
        alwaysLowerBound: bool(values(item, 'always_lower_bound'), false),
      }
    }),
    industries: stringList(values(rawMeta, 'industries')),
    concepts: stringList(values(rawMeta, 'concepts')),
    ...(qualityOptions.length ? { qualities: qualityOptions } : {}),
    ...(optionalText(values(rawMeta, 'default_scope_family')) ? { defaultScopeFamily: optionalText(values(rawMeta, 'default_scope_family')) ?? undefined } : {}),
    runId: text(values(rawMeta, 'run_id', 'runId', 'run_id'), text(values(source, 'run_id'))),
    status: text(values(rawMeta, 'status', 'release_status'), text(values(source, 'release_status'))),
    baseSchemaVersion: text(values(rawMeta, 'base_schema_version'), text(values(source, 'base_schema_version'))),
    institutionSchemaVersion: text(values(rawMeta, 'institution_schema_version'), text(values(source, 'institution_schema_version'))),
    maxFormalPeriod: text(values(rawMeta, 'max_formal_period')),
  }
  return {
    meta,
    externalTotals: normalizeAggregate(values(source, 'external_totals')),
    employeeInternalTotals: normalizeAggregate(values(source, 'employee_internal_totals')),
    excludedTotals: normalizeAggregate(values(source, 'excluded_totals')),
    rollups: rows(values(source, 'rollups', 'class_rollups')).map(normalizeRollup),
  }
}

const normalizeQuadrantRow = (raw: JsonRecord): InstitutionQuadrantRow => ({
  ...semantics(raw),
  stockCode: text(values(raw, 'stock_code')),
  stockName: text(values(raw, 'stock_name')),
  period: text(values(raw, 'report_period_end', 'period')),
  industry: text(values(raw, 'industry_l2_name', 'industry')),
  concepts: text(values(raw, 'concept_tags')).split(';').map((item) => item.trim()).filter(Boolean),
  classCode: classCode(values(raw, 'institution_class', 'class_code')),
  classLabel: classPresentationLabel(raw),
  subtype: text(values(raw, 'institution_subtype', 'subtype')),
  managerCount: count(values(raw, 'manager_count')),
  vehicleCount: count(values(raw, 'vehicle_count')),
  increaseCount: count(values(raw, 'add_vehicle_count', 'increase_count')),
  reduceCount: count(values(raw, 'reduce_vehicle_count')),
  netBreadth: count(values(raw, 'net_breadth', 'x')),
  observedNetCapitalChange: numberOrNull(values(raw, 'observed_net_capital_change', 'net_observed_capital_flow_qfq')),
  ownershipFloatRatio: numberOrNull(values(raw, 'ownership_float_ratio', 'top10_disclosed_shares_pct_circulating_shares')),
  isExternal: bool(values(raw, 'is_external_institution', 'is_external')),
  isEmployeeInternal: bool(values(raw, 'is_employee_internal_capital', 'is_employee_internal')),
  countEligible: bool(values(raw, 'is_count_eligible', 'count_eligible')),
  quality: text(values(raw, 'classification_quality', 'quality')),
})

const normalizeQuadrant = (payload: unknown): InstitutionQuadrantResponse => {
  const source = record(payload)
  const sourceRows = rows(values(source, 'rows', 'items'))
  return { rows: sourceRows.map(normalizeQuadrantRow), total: count(values(source, 'total')) }
}

const normalizeSearchItem = (raw: JsonRecord): InstitutionSearchItem => {
  const entityKind = text(values(raw, 'entity_kind'), 'OWNER') as InstitutionSearchItem['entityKind']
  return {
    ...semantics(raw),
    institutionId: text(values(raw, 'institution_id')),
    institutionName: text(values(raw, 'institution_name')),
    entityKind: ['OWNER', 'MANAGER', 'VEHICLE'].includes(entityKind) ? entityKind : 'OWNER',
    classCode: classCode(values(raw, 'institution_class', 'class_code')),
    classLabel: classPresentationLabel(raw),
    subtype: text(values(raw, 'institution_subtype', 'subtype')),
    roles: stringList(values(raw, 'roles')),
    managerCount: count(values(raw, 'manager_count')),
    vehicleCount: count(values(raw, 'vehicle_count')),
    stockCount: count(values(raw, 'stock_count')),
    positionCount: count(values(raw, 'position_count')),
    // Managers aggregate coverage/counts only. Never allocate a vehicle amount to them in the UI.
    observedMarketValue: entityKind === 'MANAGER' ? null : numberOrNull(values(raw, 'observed_market_value')),
  }
}

const normalizeSearch = (payload: unknown): InstitutionSearchResponse => {
  const source = record(payload)
  return {
    rows: rows(values(source, 'rows', 'items')).map(normalizeSearchItem),
    total: count(values(source, 'total')),
    page: count(values(source, 'page')) || 1,
    pageSize: count(values(source, 'page_size')),
  }
}

const normalizeHolding = (raw: JsonRecord): InstitutionHoldingRow => {
  const action = text(values(raw, 'position_action'), 'UNKNOWN')
  const scopeEvent = text(values(raw, 'scope_event'))
  return {
    ...semantics(raw),
    positionId: text(values(raw, 'position_id')),
    period: text(values(raw, 'report_period_end', 'period')),
    stockCode: text(values(raw, 'stock_code')),
    stockName: text(values(raw, 'stock_name')),
    industry: text(values(raw, 'industry_l2_name', 'industry')),
    vehicleId: text(values(raw, 'vehicle_id')),
    vehicleName: text(values(raw, 'vehicle_name')),
    managerNames: stringList(values(raw, 'manager_names')),
    classCode: classCode(values(raw, 'institution_class', 'class_code')),
    classLabel: classPresentationLabel(raw),
    subtype: text(values(raw, 'institution_subtype', 'subtype')),
    observedShares: numberOrNull(values(raw, 'observed_shares')),
    observedMarketValue: numberOrNull(values(raw, 'observed_market_value')),
    ownershipFloatRatio: numberOrNull(values(raw, 'ownership_float_ratio')),
    positionAction: ['NEW', 'ADD', 'REDUCE', 'FLAT', 'EXIT', 'UNKNOWN'].includes(action) ? action as InstitutionHoldingRow['positionAction'] : 'UNKNOWN',
    scopeEvent: ['ENTERED_TOP10', 'CONTINUED_TOP10', 'EXITED_TOP10', 'SCOPE_NOT_COMPARABLE'].includes(scopeEvent) ? scopeEvent as InstitutionHoldingRow['scopeEvent'] : '',
  }
}

const normalizeTimeline = (raw: JsonRecord): InstitutionTimelinePoint => ({
  period: text(values(raw, 'report_period_end', 'period')),
  classCode: classCode(values(raw, 'institution_class', 'class_code')),
  classLabel: classPresentationLabel(raw),
  managerCount: count(values(raw, 'manager_count')),
  vehicleCount: count(values(raw, 'vehicle_count')),
  observedMarketValue: numberOrNull(values(raw, 'observed_market_value')),
  observedNetCapitalChange: numberOrNull(values(raw, 'observed_net_capital_change', 'net_observed_capital_flow_qfq')),
  ownershipFloatRatio: numberOrNull(values(raw, 'ownership_float_ratio')),
  lowerBound: bool(values(raw, 'lower_bound'), true),
  scopeComparable: bool(values(raw, 'scope_comparable'), false),
})

const normalizeDetail = (payload: unknown): InstitutionDetail => {
  const source = record(payload)
  const rawInstitution = record(values(source, 'institution'))
  const entityKind = text(values(source, 'entity_kind'), 'OWNER') as InstitutionDetail['entityKind']
  const summary = record(values(source, 'summary'))
  const holdings = rows(values(source, 'holdings', 'current_holdings')).map(normalizeHolding)
  return {
    ...semantics(source),
    institutionId: text(values(source, 'institution_id')),
    institutionName: text(values(source, 'institution_name', 'name'), text(values(rawInstitution, 'entity_name', 'vehicle_name'))),
    entityKind: ['OWNER', 'MANAGER', 'VEHICLE'].includes(entityKind) ? entityKind : 'OWNER',
    classCode: classCode(values(source, 'institution_class', 'class_code')),
    classLabel: classPresentationLabel(source),
    subtype: text(values(source, 'institution_subtype', 'subtype')),
    roles: rows(values(source, 'roles')).map((item) => text(values(item, 'party_role'))).filter(Boolean),
    aliases: rows(values(source, 'aliases')).map((item) => text(values(item, 'raw_holder_name', 'normalized_holder_name'))).filter(Boolean),
    managerCount: count(values(summary, 'manager_count')),
    vehicleCount: count(values(summary, 'vehicle_count')),
    stockCount: count(values(summary, 'stock_count')),
    positionCount: count(values(summary, 'position_count')),
    observedMarketValue: entityKind === 'MANAGER' ? null : numberOrNull(values(summary, 'observed_market_value')),
    holdings,
    timeline: rows(values(source, 'timeline')).map(normalizeTimeline),
  }
}

const normalizeComposition = (raw: JsonRecord): StockInstitutionComposition => ({
  classCode: classCode(values(raw, 'institution_class', 'class_code')),
  classLabel: classPresentationLabel(raw),
  managerCount: count(values(raw, 'manager_count')),
  vehicleCount: count(values(raw, 'vehicle_count')),
  positionCount: count(values(raw, 'position_count')),
  observedMarketValue: numberOrNull(values(raw, 'observed_market_value')),
  ownershipFloatRatio: numberOrNull(values(raw, 'ownership_float_ratio')),
  isExternal: bool(values(raw, 'is_external_institution', 'is_external')),
  isEmployeeInternal: bool(values(raw, 'is_employee_internal_capital', 'is_employee_internal')),
  countEligible: bool(values(raw, 'is_count_eligible', 'count_eligible')),
  lowerBound: bool(values(raw, 'lower_bound'), true),
})

const normalizeStock = (payload: unknown): StockInstitutionResponse => {
  const source = record(payload)
  const header = record(values(source, 'stock_header'))
  return {
    stockCode: text(values(header, 'stock_code'), text(values(source, 'stock_code'))),
    stockName: text(values(header, 'stock_name')),
    industry: text(values(header, 'industry_l2_name', 'industry')),
    period: text(values(header, 'period'), text(values(source, 'applied_filters'))),
    externalTotals: normalizeAggregate(values(source, 'external_totals')),
    employeeInternalTotals: normalizeAggregate(values(source, 'employee_internal_totals')),
    excludedTotals: normalizeAggregate(values(source, 'excluded_totals')),
    composition: rows(values(source, 'composition')).map(normalizeComposition),
    timeline: rows(values(source, 'timeline')).map(normalizeTimeline),
    positions: rows(values(source, 'current_positions', 'positions', 'items')).map(normalizeHolding),
  }
}

const normalizeQuality = (payload: unknown): InstitutionQualityResponse => {
  const source = record(payload)
  const queueItems = rows(values(source, 'queue')).map((item) => ({
    queueId: text(values(item, 'queue_id')),
    rawHolderName: text(values(item, 'raw_holder_name')),
    normalizedHolderName: text(values(item, 'normalized_holder_name')),
    suggestedClass: classCode(values(item, 'proposed_class', 'suggested_class')),
    suggestedSubtype: text(values(item, 'proposed_subtype', 'suggested_subtype')),
    confidence: confidence(values(item, 'classification_confidence', 'confidence')),
    reason: text(values(item, 'queue_reason', 'reason')),
    evidenceSource: text(values(item, 'evidence_source')),
    reviewStatus: text(values(item, 'manual_review_status', 'review_status')),
    period: text(values(item, 'report_period_end', 'period')),
  }))
  return {
    totalClassified: count(values(source, 'total_classified')),
    publishableCount: count(values(source, 'publishable_count')),
    reviewRequiredCount: count(values(source, 'review_required_count')),
    unclassifiedCount: count(values(source, 'unclassified_count')),
    quarantinedCount: count(values(source, 'quarantined_count')),
    conflictCount: count(values(source, 'conflict_count')),
    confidenceSummary: rows(values(source, 'confidence_summary')).map((item) => ({
      code: text(values(item, 'code')),
      label: text(values(item, 'label', 'code')),
      count: count(values(item, 'count')),
    })),
    queue: queueItems,
    queueTotal: numberOrNull(values(record(values(source, 'classification_queue')), 'total')) ?? queueItems.length,
  }
}

export const createInstitutionApiAdapter = (options: InstitutionApiOptions = {}): InstitutionApiAdapter => {
  const baseUrl = options.baseUrl ?? DEFAULT_API_BASE
  const fetchImpl = options.fetchImpl ?? fetch
  return {
    getTypes: async (filters, signal) => normalizeTypes(await requestJson(fetchImpl, endpoint(baseUrl, '/institution-types', (() => {
      const params = new URLSearchParams()
      if (filters.period) params.set('period', filters.period)
      return params
    })()), signal)),
    getQuadrant: async (filters, signal) => normalizeQuadrant(await requestJson(fetchImpl, endpoint(baseUrl, '/institution-quadrant', filterQuery(filters, { includeSubtype: false })), signal)),
    getInstitutions: async (filters, lookup: InstitutionLookupRequest, signal) => {
      const params = filterQuery(filters)
      if (lookup.query) params.set('q', lookup.query)
      params.set('page', String(lookup.page))
      params.set('page_size', String(lookup.pageSize))
      return normalizeSearch(await requestJson(fetchImpl, endpoint(baseUrl, '/institutions', params), signal))
    },
    getInstitution: async (institutionId, filters, signal) => {
      const params = new URLSearchParams()
      if (filters.period) params.set('period', filters.period)
      return normalizeDetail(await requestJson(fetchImpl, endpoint(baseUrl, `/institutions/${encodeURIComponent(institutionId)}`, params), signal))
    },
    getStockInstitutions: async (stockCode, filters, signal) => {
      const params = filterQuery(filters)
      return normalizeStock(await requestJson(fetchImpl, endpoint(baseUrl, `/stocks/${encodeURIComponent(stockCode.trim().toUpperCase())}/institutions`, params), signal))
    },
    getQuality: async (_filters, queueStatus, signal) => normalizeQuality(await requestJson(fetchImpl, endpoint(baseUrl, '/institution-quality', (() => {
      const params = new URLSearchParams()
      // Queue semantics live exclusively on queue_status; the authoritative quality filter
      // (PUBLISHABLE-only) is never forwarded to the workbench endpoint.
      if (queueStatus) params.set('queue_status', queueStatus)
      return params
    })()), signal)),
  }
}

export const downloadInstitutionCsv = async (filters: InstitutionFilters, options: InstitutionExportOptions = {}): Promise<void> => {
  const baseUrl = options.baseUrl ?? DEFAULT_API_BASE
  const fetchImpl = options.fetchImpl ?? fetch
  const params = filterQuery(filters)
  params.set('view', 'institution')
  const response = await fetchImpl(endpoint(baseUrl, '/export', params), { headers: { Accept: 'text/csv' } })
  if (!response.ok) throw new Error(`${response.status} ${response.statusText}`)
  const blob = await response.blob()
  if (options.download === false || typeof document === 'undefined' || typeof URL.createObjectURL !== 'function') return
  const disposition = response.headers.get('content-disposition') ?? ''
  const filename = filenameFromDisposition(disposition, `机构持仓_${filters.period || '最新报告期'}.csv`)
  const url = URL.createObjectURL(blob)
  const link = document.createElement('a')
  link.href = url
  link.download = filename
  link.style.display = 'none'
  document.body.append(link)
  link.click()
  link.remove()
  URL.revokeObjectURL(url)
}

export const filenameFromDisposition = (value: string, fallback: string): string => {
  const encoded = value.match(/filename\*=UTF-8''([^;]+)/i)?.[1]
  if (encoded) {
    try {
      return decodeURIComponent(encoded.trim())
    } catch {
      return fallback
    }
  }
  return value.match(/filename="?([^;"]+)/i)?.[1]?.trim() || fallback
}

export const institutionApi = createInstitutionApiAdapter()
