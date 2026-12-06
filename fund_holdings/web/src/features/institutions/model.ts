import type {
  ClassificationConfidence,
  InstitutionCategoryRollup,
  InstitutionClassCode,
  InstitutionFilters,
  InstitutionMeta,
  InstitutionQuadrantRow,
  InstitutionQualityFilter,
  InstitutionQueueStatus,
  InstitutionResourceStatus,
} from './types'
import { formatPeriod } from '../../format'

export const INSTITUTION_CLASS_LABELS: Record<InstitutionClassCode, string> = {
  PUBLIC_FUND: '公募基金',
  SOCIAL_PENSION: '社保养老',
  BANK_INSURANCE: '银行保险',
  PRIVATE_FUND: '私募基金',
  EMPLOYEE_INTERNAL: '员工持股与内部资金',
  OTHER_PROFESSIONAL: '其他专业机构',
  NOMINEE_CHANNEL: '名义持有人与通道',
  UNCLASSIFIED: '未识别主体',
}

export const INSTITUTION_SUBTYPE_LABELS: Readonly<Record<string, string>> = {
  ACTIVE_PUBLIC_FUND: '主动公募基金',
  INDEX_ETF_PUBLIC_FUND: '指数/ETF 公募基金',
  OTHER_PUBLIC_FUND: '其他公募基金',
  NATIONAL_SOCIAL_SECURITY_PORTFOLIO: '全国社保组合',
  BASIC_PENSION_PORTFOLIO: '基本养老组合',
  ENTERPRISE_ANNUITY: '企业年金',
  OCCUPATIONAL_ANNUITY: '职业年金',
  PENSION_PRODUCT: '养老金产品',
  BANK_WEALTH_MANAGEMENT_PRODUCT: '银行理财产品',
  BANK_PROPRIETARY_OR_STRATEGIC_ACCOUNT: '银行自营/战略账户',
  INSURANCE_OWN_FUNDS_ACCOUNT: '保险自有资金账户',
  INSURANCE_AM_VERIFIED_INSURANCE_CAPITAL: '保险资管产品（保险资本已核验）',
  INSURANCE_AM_THIRD_PARTY_OR_UNKNOWN_CAPITAL: '保险资管产品（第三方或资本未知）',
  PRIVATE_SECURITIES_FUND: '私募证券基金',
  PRIVATE_SECURITIES_FOF: '私募证券 FOF',
  PRIVATE_EQUITY_FUND: '私募股权基金',
  VENTURE_CAPITAL_FUND: '创业投资基金',
  ACTIVE_BROKER_ASSET_MANAGEMENT_PLAN: '主动券商资管计划',
  BROKER_ASSET_MANAGEMENT_PLAN: '券商资管计划',
  ACTIVE_FUND_SEGREGATED_ACCOUNT: '主动基金专户',
  FUND_SEGREGATED_ACCOUNT: '基金专户',
  TRUST_PLAN: '信托计划',
  QFII_RQFII: 'QFII/RQFII',
  SOVEREIGN_STATE_INVESTMENT_INSTITUTION: '主权/国家投资机构',
  EMPLOYEE_STOCK_OWNERSHIP_PLAN: '员工持股计划',
  EQUITY_INCENTIVE_ACCOUNT: '股权激励账户',
  REPURCHASE_OR_OTHER_INTERNAL_ACCOUNT: '回购或其他内部账户',
  CUSTODIAN: '托管人',
  TRUSTEE: '受托人',
  NOMINEE: '名义持有人',
  REGISTRATION_ACCOUNT: '登记结算账户',
  UNKNOWN: '未知',
}

export const INSTITUTION_SCOPE_FAMILY_LABELS: Readonly<Record<string, string>> = {
  PUBLIC_FUND: '公募基金披露',
  COMPANY_TOP10_TOTAL: '公司前十大股东',
  COMPANY_TOP10_FLOAT: '公司前十大流通股东',
  MIXED: '混合披露范围',
  // Compatibility aliases retained by older fixtures and sidecars.
  FUND_REPORT: '公募基金披露',
  COMPANY_HOLDER: '公司股东披露',
}

export const INSTITUTION_DISCLOSURE_SCOPE_LABELS: Readonly<Record<string, string>> = {
  PUBLIC_FUND_PRODUCT_DISCLOSURE: '公募基金产品披露',
  PUBLIC_FUND_QUARTERLY_TOP10: '公募季度前十大持仓',
  PUBLIC_FUND_FULL_HOLDINGS: '公募完整持仓',
  COMPANY_TOP10_HOLDERS: '公司前十大股东',
  COMPANY_TOP10_FLOAT_HOLDERS: '公司前十大流通股东',
  COMPANY_TOP10_FLOAT: '公司前十大流通股东',
  COMPANY_HOLDER_TRADE_OR_ANNOUNCEMENT: '重要股东交易/公告证据',
  OTHER_AUTHORIZED_SCOPE: '其他已授权范围',
  MIXED_SCOPE: '混合披露范围',
}

export const INSTITUTION_RELEASE_STATUS_LABELS: Readonly<Record<string, string>> = {
  WITH_COMPANY_EVIDENCE: '已发布（含公司侧证据）',
  PASSED: '已发布',
  QUARTERLY_COMPLETE: '季度正式发布',
  PUBLIC_ONLY: '仅公募基金披露',
  NOT_BUILT: '尚未构建',
  BUILDING: '正在构建',
  QUARANTINED: '已隔离',
  FAILED: '构建失败',
  INTERIM_COMPLETE: '中期正式发布',
  FETCHED_PARTIAL: '部分入库',
}

const HEALTHY_INSTITUTION_RELEASE_STATUSES: ReadonlySet<string> = new Set([
  'WITH_COMPANY_EVIDENCE',
  'PASSED',
  'QUARTERLY_COMPLETE',
])

const presentationLabel = (
  code: string,
  advertisedLabel: string | null | undefined,
  labels: Readonly<Record<string, string>>,
): string => {
  const label = advertisedLabel?.trim() ?? ''
  if (label && label !== code) return label
  return (labels[code] ?? label) || code
}

export const institutionClassLabel = (
  code: InstitutionClassCode,
  advertisedLabel?: string | null,
): string => presentationLabel(code, advertisedLabel, INSTITUTION_CLASS_LABELS)

export const institutionSubtypeLabel = (
  code: string,
  advertisedLabel?: string | null,
): string => presentationLabel(code, advertisedLabel, INSTITUTION_SUBTYPE_LABELS)

export const institutionScopeFamilyLabel = (
  code: string,
  advertisedLabel?: string | null,
): string => presentationLabel(code, advertisedLabel, INSTITUTION_SCOPE_FAMILY_LABELS)

export const institutionDisclosureScopeLabel = (
  code: string,
  advertisedLabel?: string | null,
): string => presentationLabel(
  code,
  advertisedLabel,
  { ...INSTITUTION_SCOPE_FAMILY_LABELS, ...INSTITUTION_DISCLOSURE_SCOPE_LABELS },
)

export const resolveInstitutionPeriod = (requestedPeriod: string, periods: string[]): string => {
  if (!periods.length) return ''
  return periods.includes(requestedPeriod) ? requestedPeriod : periods[periods.length - 1]
}

export const createInstitutionBootstrapFilters = (
  initialFilters: Partial<InstitutionFilters> = {},
): InstitutionFilters => ({
  ...DEFAULT_INSTITUTION_FILTERS,
  ...initialFilters,
  // A requested period is untrusted until institution metadata advertises it.
  period: '',
})

export interface InstitutionMetadataDisplay {
  periodRange: string
  statusLabel: string
  statusClass: string
  runId: string
  diagnosticTitle: string | undefined
}

export const institutionMetadataDisplay = (
  meta: InstitutionMeta | null,
  resourceStatus: InstitutionResourceStatus,
): InstitutionMetadataDisplay => {
  const periods = meta?.periods ?? []
  const rawStatus = meta?.status ?? ''
  const periodRange = periods.length
    ? `${formatPeriod(periods[0])} - ${formatPeriod(periods[periods.length - 1])}`
    : resourceStatus === 'error' ? '正式范围不可用' : '正式范围加载中'
  const statusLabel = rawStatus
    ? INSTITUTION_RELEASE_STATUS_LABELS[rawStatus] ?? rawStatus
    : resourceStatus === 'error' ? '元数据异常' : '加载中'
  const statusClass = resourceStatus === 'error'
    ? 'is-error'
    : HEALTHY_INSTITUTION_RELEASE_STATUSES.has(rawStatus) ? 'is-passed' : ''
  const runId = meta?.runId ?? ''
  const diagnosticTitle = [runId, rawStatus].filter(Boolean).join(' · ') || undefined
  return { periodRange, statusLabel, statusClass, runId, diagnosticTitle }
}

export const INSTITUTION_CLASS_COLORS: Record<InstitutionClassCode, string> = {
  PUBLIC_FUND: '#147d73',
  SOCIAL_PENSION: '#4d6fa8',
  BANK_INSURANCE: '#7a5c91',
  PRIVATE_FUND: '#b16c32',
  EMPLOYEE_INTERNAL: '#b34f4f',
  OTHER_PROFESSIONAL: '#617a48',
  NOMINEE_CHANNEL: '#6f7c78',
  UNCLASSIFIED: '#a27b2e',
}

export const DEFAULT_INSTITUTION_FILTERS: InstitutionFilters = {
  period: '',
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

export const QUALITY_FILTER_LABELS: Record<Exclude<InstitutionQualityFilter, ''>, string> = {
  PUBLISHABLE: '可发布',
}

// Queue-only statuses must never be sent to the authoritative holdings endpoints
// (they 422 there). They are legal solely as queue_status on the quality workbench.
export const QUEUE_ONLY_QUALITY_CODES: ReadonlySet<string> = new Set(['REVIEW_REQUIRED', 'QUARANTINED', 'UNCLASSIFIED'])

export const QUEUE_STATUS_LABELS: Record<InstitutionQueueStatus, string> = {
  REVIEW_REQUIRED: '全部',
  QUARANTINED: '已隔离',
  UNCLASSIFIED: '未分类',
}

export const CONFIDENCE_LABELS: Record<ClassificationConfidence, string> = {
  EXACT_REGISTRY: '注册标识',
  EXACT_ALIAS: '核准别名',
  RULE_HIGH: '高精规则',
  RULE_MEDIUM: '中等规则',
  MANUAL_VERIFIED: '人工核验',
  UNCLASSIFIED: '未分类',
  MIXED: '混合置信度',
}

export const isExcludedInstitutionClass = (classCode: InstitutionClassCode): boolean =>
  classCode === 'NOMINEE_CHANNEL' || classCode === 'UNCLASSIFIED'

export const isEmployeeInternalClass = (classCode: InstitutionClassCode): boolean =>
  classCode === 'EMPLOYEE_INTERNAL'

export interface InstitutionRollupGroups {
  external: InstitutionCategoryRollup[]
  employeeInternal: InstitutionCategoryRollup[]
  excluded: InstitutionCategoryRollup[]
}

export const partitionInstitutionRollups = (rollups: InstitutionCategoryRollup[]): InstitutionRollupGroups => ({
  external: rollups.filter((row) => row.isExternal && !isEmployeeInternalClass(row.classCode) && !isExcludedInstitutionClass(row.classCode)),
  employeeInternal: rollups.filter((row) => row.isEmployeeInternal || isEmployeeInternalClass(row.classCode)),
  excluded: rollups.filter((row) => isExcludedInstitutionClass(row.classCode) || (!row.isExternal && !row.isEmployeeInternal)),
})

export const countForUnit = (
  row: Pick<InstitutionQuadrantRow, 'managerCount' | 'vehicleCount'>,
  countUnit: InstitutionFilters['countUnit'],
): number => countUnit === 'manager' ? row.managerCount : row.vehicleCount

export const selectExternalQuadrantRows = (
  rows: InstitutionQuadrantRow[],
  filters: InstitutionFilters,
): InstitutionQuadrantRow[] => rows.filter((row) => {
  if (!row.isExternal || row.isEmployeeInternal || !row.countEligible || isExcludedInstitutionClass(row.classCode)) return false
  if (filters.classCode && row.classCode !== filters.classCode) return false
  if (filters.subtype && row.subtype !== filters.subtype) return false
  if (filters.scopeFamily && row.disclosureScopeFamily !== filters.scopeFamily) return false
  if (filters.comparableOnly && !row.scopeComparable) return false
  if (filters.minimumCount > 0 && countForUnit(row, filters.countUnit) < filters.minimumCount) return false
  // row.quality carries classification_quality (HIGH/MEDIUM/LOW), not the filter code.
  // PUBLISHABLE maps to HIGH/MEDIUM (server applies the same predicate); never compare verbatim.
  if (filters.quality === 'PUBLISHABLE' && row.quality !== 'HIGH' && row.quality !== 'MEDIUM') return false
  if (filters.industry && row.industry !== filters.industry) return false
  if (filters.concept && !row.concepts.includes(filters.concept)) return false
  return true
})

export interface QuadrantSemantics {
  scopeFamilies: string[]
  mixedScope: boolean
  lowerBound: boolean
  comparable: boolean
}

export const quadrantSemantics = (
  rows: Array<Pick<InstitutionQuadrantRow, 'disclosureScopeFamily' | 'lowerBound' | 'scopeComparable'>>,
): QuadrantSemantics => {
  const scopeFamilies = [...new Set(rows.map((row) => row.disclosureScopeFamily).filter(Boolean))]
  return {
    scopeFamilies,
    mixedScope: scopeFamilies.length > 1,
    lowerBound: scopeFamilies.length > 1 || rows.some((row) => row.lowerBound),
    comparable: rows.length > 0 && rows.every((row) => row.scopeComparable) && scopeFamilies.length <= 1,
  }
}

export const formatObservedYi = (value: number | null | undefined, signed = false): string => {
  if (value === null || value === undefined || Number.isNaN(value)) return '-'
  const prefix = signed && value > 0 ? '+' : ''
  return `${prefix}${new Intl.NumberFormat('zh-CN', { minimumFractionDigits: 2, maximumFractionDigits: 2 }).format(value / 100_000_000)}亿`
}

export const formatCompactNumber = (value: number | null | undefined): string => {
  if (value === null || value === undefined || Number.isNaN(value)) return '-'
  return new Intl.NumberFormat('zh-CN', { maximumFractionDigits: 0 }).format(value)
}

export const escapeInstitutionHtml = (value: string): string => value.replace(
  /[&<>\"]/g,
  (character) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '\"': '&quot;' })[character] ?? character,
)
