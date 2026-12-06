import { BadgeCheck, CircleHelp, CircleSlash2, Eye, GitCompareArrows, Layers3, TriangleAlert } from 'lucide-react'
import { CONFIDENCE_LABELS, institutionDisclosureScopeLabel } from '../features/institutions/model'
import type { ClassificationConfidence, InstitutionObservationStatus } from '../features/institutions/types'

const observationLabels: Record<InstitutionObservationStatus, string> = {
  OBSERVED: '已观察',
  OUT_OF_DISCLOSED_SCOPE: '超出披露范围',
  NOT_DISCLOSED: '未披露',
  UNKNOWN: '观察状态未知',
}

export interface InstitutionBadgesProps {
  disclosureScope?: string
  disclosureScopeFamily?: string
  scopeComparable?: boolean
  lowerBound?: boolean
  confidence?: ClassificationConfidence
  observationStatus?: InstitutionObservationStatus
  compact?: boolean
}

export const InstitutionBadges = ({
  disclosureScope,
  disclosureScopeFamily,
  scopeComparable,
  lowerBound,
  confidence,
  observationStatus,
  compact = false,
}: InstitutionBadgesProps) => {
  const rawScope = disclosureScope || disclosureScopeFamily
  const scope = rawScope?.split(' / ').map((item) => institutionDisclosureScopeLabel(item)).join(' / ')
  const ConfidenceIcon = confidence === 'UNCLASSIFIED' || confidence === 'RULE_MEDIUM' ? TriangleAlert : BadgeCheck
  const ObservationIcon = observationStatus === 'OBSERVED' ? Eye : observationStatus === 'OUT_OF_DISCLOSED_SCOPE' ? CircleSlash2 : CircleHelp

  return <span className={`institution-badges${compact ? ' is-compact' : ''}`}>
    {scope && <span className="institution-badge is-scope" title={`披露范围：${scope}`}><Layers3 size={12} /><span>{scope}</span></span>}
    {typeof scopeComparable === 'boolean' && <span className={`institution-badge ${scopeComparable ? 'is-comparable' : 'is-warning'}`} title={scopeComparable ? '与上一报告期同披露范围且可比' : '与上一报告期不可作同口径比较'}><GitCompareArrows size={12} /><span>{scopeComparable ? '同口径可比' : '口径不可比'}</span></span>}
    {lowerBound && <span className="institution-badge is-lower-bound" title="公司股东等范围只代表已披露、已观察的持仓下限"><Eye size={12} /><span>已观察下限</span></span>}
    {confidence && <span className={`institution-badge is-confidence confidence-${confidence.toLowerCase().replace('_', '-')}`} title={`分类置信度：${CONFIDENCE_LABELS[confidence]}`}><ConfidenceIcon size={12} /><span>{CONFIDENCE_LABELS[confidence]}</span></span>}
    {observationStatus && observationStatus !== 'OBSERVED' && <span className="institution-badge is-observation" title={`观察状态：${observationLabels[observationStatus]}`}><ObservationIcon size={12} /><span>{observationLabels[observationStatus]}</span></span>}
  </span>
}
