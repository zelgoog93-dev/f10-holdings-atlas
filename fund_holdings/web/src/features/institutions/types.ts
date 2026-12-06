export type InstitutionView = 'overview' | 'institution' | 'stock' | 'quality'

export type InstitutionCountUnit = 'manager' | 'vehicle'

export type InstitutionClassCode =
  | 'PUBLIC_FUND'
  | 'SOCIAL_PENSION'
  | 'BANK_INSURANCE'
  | 'PRIVATE_FUND'
  | 'EMPLOYEE_INTERNAL'
  | 'OTHER_PROFESSIONAL'
  | 'NOMINEE_CHANNEL'
  | 'UNCLASSIFIED'

export type ClassificationConfidence =
  | 'EXACT_REGISTRY'
  | 'EXACT_ALIAS'
  | 'RULE_HIGH'
  | 'RULE_MEDIUM'
  | 'MANUAL_VERIFIED'
  | 'UNCLASSIFIED'
  | 'MIXED'

export type InstitutionObservationStatus =
  | 'OBSERVED'
  | 'OUT_OF_DISCLOSED_SCOPE'
  | 'NOT_DISCLOSED'
  | 'UNKNOWN'

// Authoritative holdings endpoints accept only the publishable filter (plus explicit
// classification_confidence codes that the UI never exposes). REVIEW_REQUIRED /
// QUARANTINED / UNCLASSIFIED are queue semantics and return 422 there; they belong
// to the queue_status parameter of the institution-quality workbench endpoint.
export type InstitutionQualityFilter =
  | ''
  | 'PUBLISHABLE'

export type InstitutionQueueStatus =
  | 'REVIEW_REQUIRED'
  | 'QUARANTINED'
  | 'UNCLASSIFIED'

export interface InstitutionFilters {
  period: string
  classCode: InstitutionClassCode | ''
  subtype: string
  scopeFamily: string
  countUnit: InstitutionCountUnit
  minimumCount: number
  quality: InstitutionQualityFilter
  industry: string
  concept: string
  comparableOnly: boolean
}

export interface InstitutionClassOption {
  code: InstitutionClassCode
  label: string
  subtypes: Array<{ code: string; label: string }>
}

export interface InstitutionScopeOption {
  code: string
  label: string
  alwaysLowerBound?: boolean
}

export interface InstitutionQualityOption {
  code: Exclude<InstitutionQualityFilter, ''>
  label: string
}

export interface InstitutionMeta {
  periods: string[]
  classes: InstitutionClassOption[]
  scopeFamilies: InstitutionScopeOption[]
  qualities?: InstitutionQualityOption[]
  industries: string[]
  concepts: string[]
  defaultScopeFamily?: string
  runId: string
  status: string
  baseSchemaVersion: string
  institutionSchemaVersion: string
  maxFormalPeriod: string
}

export interface InstitutionMetadataSnapshot {
  meta: InstitutionMeta | null
  status: InstitutionResourceStatus
  error: string | null
}

export interface DisclosureSemantics {
  disclosureScope: string
  disclosureScopeFamily: string
  scopeComparable: boolean
  lowerBound: boolean
  classificationConfidence: ClassificationConfidence
  observationStatus: InstitutionObservationStatus
  sourceAuthority: string
  nullReason?: string
}

export interface InstitutionAggregateSummary {
  managerCount: number
  vehicleCount: number
  stockCount: number
  positionCount: number
  observedShares: number | null
  observedMarketValue: number | null
  ownershipFloatRatio: number | null
  lowerBound: boolean
}

export interface InstitutionCategoryRollup {
  classCode: InstitutionClassCode
  classLabel: string
  managerCount: number
  vehicleCount: number
  stockCount: number
  positionCount: number
  observedShares: number | null
  observedMarketValue: number | null
  ownershipFloatRatio: number | null
  isExternal: boolean
  isLongTermCapital: boolean
  isActiveSecondaryMarket: boolean
  isEmployeeInternal: boolean
  countEligible: boolean
  lowerBound: boolean
  scopeComparable: boolean
  disclosureScopeFamilies: string[]
  classificationConfidence: ClassificationConfidence
}

export interface InstitutionTypesResponse {
  meta: InstitutionMeta
  externalTotals: InstitutionAggregateSummary
  employeeInternalTotals?: InstitutionAggregateSummary
  excludedTotals?: InstitutionAggregateSummary
  rollups: InstitutionCategoryRollup[]
}

export interface InstitutionQuadrantRow extends DisclosureSemantics {
  stockCode: string
  stockName: string
  period: string
  industry: string
  concepts: string[]
  classCode: InstitutionClassCode
  classLabel: string
  subtype: string
  managerCount: number
  vehicleCount: number
  increaseCount: number
  reduceCount: number
  netBreadth: number
  observedNetCapitalChange: number | null
  ownershipFloatRatio: number | null
  isExternal: boolean
  isEmployeeInternal: boolean
  countEligible: boolean
  quality: InstitutionQualityFilter | string
}

export interface InstitutionQuadrantResponse {
  rows: InstitutionQuadrantRow[]
  total: number
}

export interface InstitutionSearchItem extends DisclosureSemantics {
  institutionId: string
  institutionName: string
  entityKind: 'OWNER' | 'MANAGER' | 'VEHICLE'
  classCode: InstitutionClassCode
  classLabel: string
  subtype: string
  roles: string[]
  managerCount: number
  vehicleCount: number
  stockCount: number
  positionCount: number
  observedMarketValue: number | null
}

export interface InstitutionSearchResponse {
  rows: InstitutionSearchItem[]
  total: number
  page: number
  pageSize: number
}

export interface InstitutionHoldingRow extends DisclosureSemantics {
  positionId: string
  period: string
  stockCode: string
  stockName: string
  industry: string
  vehicleId: string
  vehicleName: string
  managerNames: string[]
  classCode: InstitutionClassCode
  classLabel: string
  subtype: string
  observedShares: number | null
  observedMarketValue: number | null
  ownershipFloatRatio: number | null
  positionAction: 'NEW' | 'ADD' | 'REDUCE' | 'FLAT' | 'EXIT' | 'UNKNOWN'
  scopeEvent: 'ENTERED_TOP10' | 'CONTINUED_TOP10' | 'EXITED_TOP10' | 'SCOPE_NOT_COMPARABLE' | ''
}

export interface InstitutionTimelinePoint {
  period: string
  classCode: InstitutionClassCode
  classLabel: string
  managerCount: number
  vehicleCount: number
  observedMarketValue: number | null
  observedNetCapitalChange: number | null
  ownershipFloatRatio: number | null
  lowerBound: boolean
  scopeComparable: boolean
}

export interface InstitutionDetail extends DisclosureSemantics {
  institutionId: string
  institutionName: string
  entityKind: 'OWNER' | 'MANAGER' | 'VEHICLE'
  classCode: InstitutionClassCode
  classLabel: string
  subtype: string
  roles: string[]
  aliases: string[]
  managerCount: number
  vehicleCount: number
  stockCount: number
  positionCount: number
  observedMarketValue: number | null
  holdings: InstitutionHoldingRow[]
  timeline: InstitutionTimelinePoint[]
}

export interface StockInstitutionComposition {
  classCode: InstitutionClassCode
  classLabel: string
  managerCount: number
  vehicleCount: number
  positionCount: number
  observedMarketValue: number | null
  ownershipFloatRatio: number | null
  isExternal: boolean
  isEmployeeInternal: boolean
  countEligible: boolean
  lowerBound: boolean
}

export interface StockInstitutionResponse {
  stockCode: string
  stockName: string
  industry: string
  period: string
  externalTotals: InstitutionAggregateSummary
  employeeInternalTotals?: InstitutionAggregateSummary
  excludedTotals?: InstitutionAggregateSummary
  composition: StockInstitutionComposition[]
  timeline: InstitutionTimelinePoint[]
  positions: InstitutionHoldingRow[]
}

export interface InstitutionQualityBucket {
  code: string
  label: string
  count: number
}

export interface InstitutionQualityQueueItem {
  queueId: string
  rawHolderName: string
  normalizedHolderName: string
  suggestedClass: InstitutionClassCode | ''
  suggestedSubtype: string
  confidence: ClassificationConfidence
  reason: string
  evidenceSource: string
  reviewStatus: string
  period: string
}

export interface InstitutionQualityResponse {
  totalClassified: number
  publishableCount: number
  reviewRequiredCount: number
  unclassifiedCount: number
  quarantinedCount: number
  conflictCount: number
  confidenceSummary: InstitutionQualityBucket[]
  queue: InstitutionQualityQueueItem[]
  // Total rows of the currently selected queue_status (classification_queue.total),
  // not just the current page length.
  queueTotal: number
}

export interface InstitutionLookupRequest {
  query: string
  page: number
  pageSize: number
}

export interface InstitutionApiAdapter {
  getTypes: (filters: InstitutionFilters, signal?: AbortSignal) => Promise<InstitutionTypesResponse>
  getQuadrant: (filters: InstitutionFilters, signal?: AbortSignal) => Promise<InstitutionQuadrantResponse>
  getInstitutions: (filters: InstitutionFilters, request: InstitutionLookupRequest, signal?: AbortSignal) => Promise<InstitutionSearchResponse>
  getInstitution: (institutionId: string, filters: InstitutionFilters, signal?: AbortSignal) => Promise<InstitutionDetail>
  getStockInstitutions: (stockCode: string, filters: InstitutionFilters, signal?: AbortSignal) => Promise<StockInstitutionResponse>
  getQuality: (filters: InstitutionFilters, queueStatus: InstitutionQueueStatus, signal?: AbortSignal) => Promise<InstitutionQualityResponse>
}

export type InstitutionExportHandler = (filters: InstitutionFilters) => void | Promise<void>

export interface InstitutionWorkspaceProps {
  api: InstitutionApiAdapter
  onExportCsv: InstitutionExportHandler
  initialView?: InstitutionView
  initialFilters?: Partial<InstitutionFilters>
  initialStockCode?: string
  refreshToken?: number
  className?: string
  onFiltersChange?: (filters: InstitutionFilters) => void
  onMetadataChange?: (snapshot: InstitutionMetadataSnapshot) => void
  onOpenInstitution?: (institutionId: string) => void
  onOpenStock?: (stockCode: string) => void
}

export type InstitutionResourceStatus = 'idle' | 'loading' | 'success' | 'empty' | 'error'

export interface InstitutionResource<T> {
  status: InstitutionResourceStatus
  data: T | null
  error: string | null
}
