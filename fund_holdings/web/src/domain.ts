export type ViewId = 'overview' | 'industry' | 'stock' | 'fund' | 'institutions' | 'quality'
export type CountUnit = 'product' | 'share'
export type QualityFilter = '' | 'A' | 'B' | 'C' | 'D' | 'E'
export type DirectionFilter = '' | 'positive' | 'negative'
export type AmountCoverageFilter = '' | 'covered' | 'high'

export interface DashboardRoute {
  view: ViewId
  period: string
  countUnit: CountUnit
  stock: string
  industry: string
  concept: string
  quality: QualityFilter
  minFundCount: number
  watchPoolOnly: boolean
  fund: string
  minPositiveStreak: number
  qoqDirection: DirectionFilter
  yoyDirection: DirectionFilter
  amountCoverage: AmountCoverageFilter
}

export interface ApiFilters {
  period: string
  countUnit: CountUnit
  industry: string
  concept: string
  quality: QualityFilter
  minFundCount: number
  watchPool: boolean
}

export interface MetaResponse {
  periods: string[]
  industries: string[]
  concepts: string[]
  runId: string
  schemaVersion: string
  status: string
  releaseStatus: string
  maxPeriodEnd: string
  isProvisional: boolean
  coverageAsOf: string
  exitInterpretationEnabled: boolean
  shareUniverseCount: number
  productUniverseCount: number
  confirmedCount: number
  confirmedRatio: number
  disclosedWithAShareCount: number
  disclosedWithAShareRatio: number
  notAvailableCount: number
  notAvailableRatio: number
  failedCount: number
  failedRatio: number
  acquisitionComplete?: boolean
  coverageComplete?: boolean
  unrequestedCount?: number
  emptyUnconfirmedCount?: number
  mappedUnconfirmedCount?: number
  productUnconfirmedCount?: number
  productIdentityPendingShareCount?: number
  identifiedProductUniverseCount?: number
}

export interface FacetResponse {
  period: string
  industries: string[]
  concepts: string[]
  selectedIndustry: string
  selectedConcept: string
}

export type EntityType = 'stock' | 'industry' | 'fund'

export interface ContinuityFields {
  netBreadthProduct: number | null
  grossActionProduct: number | null
  breadthStrength: number | null
  grossObservedCapitalFlowQfq: number | null
  amountStrength: number | null
  migrationStrength: number | null
  breadthQoqDelta: number | null
  breadthYoyDelta: number | null
  netAmountQoqDelta: number | null
  netAmountYoyDelta: number | null
  grossAmountQoqDelta: number | null
  grossAmountYoyDelta: number | null
  holderQoqDelta: number | null
  holderYoyDelta: number | null
  ownershipQoqDelta: number | null
  ownershipYoyDelta: number | null
  priceQoqDelta: number | null
  priceYoyDelta: number | null
  positiveStreakQuarters: number | null
  positivePeriodsLatest4: number | null
  observableFlowCoverage: number | null
  reportPeriodReturnPct: number | null
  reportPeriodYoyReturnPct: number | null
  announcementIntervalReturnPct: number | null
  constituentMedianReportPeriodReturnPct: number | null
  disclosedValueWeightedReportPeriodReturnPct: number | null
  reportPeriodPrice: number | null
  reportPeriodPriceDate: string
  reportPeriodPriceSource: string
  priceObservationType: string
  priceIsDerived: boolean
  holdingQualityGrade: string
  valuationQualityGrade: string
  analysisReadyGrade: string
  verificationStatus: string
}

export interface QuadrantRow extends ContinuityFields {
  id: string
  name: string
  entityType: EntityType
  period: string
  industry: string
  concept: string
  quality: string
  holderCount: number | null
  holderProductCount: number | null
  addCount: number | null
  reduceCount: number | null
  enteredCount: number | null
  exitedCount: number | null
  addProductCount: number | null
  reduceProductCount: number | null
  enteredProductCount: number | null
  exitedProductCount: number | null
  x: number | null
  y: number | null
  continuousTop10ProductCount: number | null
  observableFlowProductCount: number | null
  netCapitalFlowQfq: number | null
  top10DisclosedSharesPctCirculatingShares: number | null
  watchEligible: boolean
  watchReason: string
}

export interface TransitionMetric extends ContinuityFields {
  period: string
  holderCount: number | null
  holderProductCount: number | null
  addCount: number | null
  reduceCount: number | null
  enteredCount: number | null
  exitedCount: number | null
  addProductCount: number | null
  reduceProductCount: number | null
  enteredProductCount: number | null
  exitedProductCount: number | null
  circulatingShareDenominator: number | null
  addedObservedShares: number | null
  reducedObservedShares: number | null
  enteredTop10CurrentShares: number | null
  exitedTop10PreviousShares: number | null
  netObservedSharesDelta: number | null
  grossObservedSharesDelta: number | null
  top10DisclosedShares: number | null
  netCapitalFlowQfq: number | null
  top10DisclosedSharesPctCirculatingShares: number | null
}

// F10 Q2 stock-side evidence (verification tier, Eastmoney datacenter).
export interface F10Q2OrgSummary {
  orgTypeName: string
  houldNum: number | null
  holdValue: number | null
  totalsharesRatio: number | null
  freesharesRatio: number | null
  holdcha: string
  holdchaNum: number | null
  holdchaRatio: number | null
  holdchaValue: number | null
  qchangeRate: number | null
  freeMarketCap: number | null
}

export interface F10Q2Holder {
  holderCode: string
  holderName: string
  parentOrgName: string
  orgType: string
  totalShares: number | null
  holdValue: number | null
  netvalueRatio: number | null
  freesharesRatio: number | null
  totalsharesRatio: number | null
}

export interface F10Q2StockResponse {
  authorityTier: string
  source: string
  reportDate: string
  stockCode: string
  orgSummary: F10Q2OrgSummary[]
  hasFundDetail: boolean
  fundHoldersTotal: number
  fundHolders: F10Q2Holder[]
}

export interface FundHolding {  productId: string
  productName: string
  representativeShareCode: string
  representativeShareName: string
  stockCode: string
  stockName: string
  industry: string
  action: string
  previousShares: number | null
  currentShares: number | null
  previousMarketValue: number | null
  currentMarketValue: number | null
  observedSharesDelta: number | null
  observedCapitalFlowQfq: number | null
  reportPeriod: string
  quality: string
  holdingQualityGrade: string
  valuationQualityGrade: string
  analysisReadyGrade: string
  verificationStatus: string
  reason: string
}

export interface TrackingSection<T> {
  status: string
  reason: string
  sourceRelation: string
  rowCount: number
  asOf: string
  evidenceOnly: boolean
  items: T[]
}

export interface CompanyHolderEvidence {
  holderName: string
  holderType: string
  announcementDate: string
  periodEnd: string
  holdAmount: number | null
  holdRatio: number | null
  floatRatio: number | null
  holdChange: number | null
}

export interface HolderNumberEvidence {
  announcementDate: string
  periodEnd: string
  holderNumber: number | null
}

export interface HolderNumberTracking extends TrackingSection<HolderNumberEvidence> {
  current: HolderNumberEvidence | null
  previous: HolderNumberEvidence | null
  qoqChange: number | null
  qoqRatio: number | null
  qoqStatus: string
}

export interface HolderTradeEvidence {
  holderName: string
  holderType: string
  direction: string
  announcementDate: string
  beginDate: string
  closeDate: string
  changeVolume: number | null
  changeRatio: number | null
  afterShares: number | null
  afterRatio: number | null
  averagePrice: number | null
}

export interface PostReportTracking {
  status: string
  reason: string
  stockCode: string
  reportPeriodEnd: string
  asOf: string
  evidenceOnly: boolean
  top10Holders: TrackingSection<CompanyHolderEvidence>
  top10FloatHolders: TrackingSection<CompanyHolderEvidence>
  holderNumber: HolderNumberTracking
  holderTrades: TrackingSection<HolderTradeEvidence>
}

export interface EntityDetail {
  id: string
  name: string
  quality: string
  holdingQualityGrade: string
  valuationQualityGrade: string
  analysisReadyGrade: string
  verificationStatus: string
  timeline: TransitionMetric[]
  funds: FundHolding[]
  postReportTracking: PostReportTracking | null
}

export interface QualityBucket {
  grade: string
  count: number
  eligibleCount: number | null
}

export interface WatchPoolItem {
  id: string
  name: string
  industry: string
  quality: string
  holdingQualityGrade: string
  valuationQualityGrade: string
  analysisReadyGrade: string
  verificationStatus: string
  reason: string
  period: string
}

export interface VerificationBucket {
  status: string
  count: number
}

export interface QualityResponse {
  summary: QualityBucket[]
  holdingSummary: QualityBucket[]
  valuationSummary: QualityBucket[]
  analysisReadySummary: QualityBucket[]
  verificationSummary: VerificationBucket[]
  watchPool: WatchPoolItem[]
}

export interface Resource<T> {
  status: 'idle' | 'loading' | 'success' | 'empty' | 'error'
  data: T | null
  error: string | null
}
