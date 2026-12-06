import type { MetaResponse } from './domain'

export interface ExitInterpretationPolicy {
  guarded: boolean
  period: string
  tooltip: string
}

export interface Q2ReleaseView {
  visible: boolean
  title: string
  coverageAsOf: string
  exitPolicy: ExitInterpretationPolicy
}

const Q2_PERIOD_END = '2026-06-30'

export const quarterLabel = (period: string): string => {
  const match = /^(\d{4})-(\d{2})-\d{2}$/.exec(period)
  return match ? `${match[1]}Q${Math.ceil(Number(match[2]) / 3)}` : period
}

export const formatCoverageAsOf = (value: string): string => {
  if (!value) return '未返回'
  if (/(?:Z|[+-]\d{2}:?\d{2})$/.test(value.trim())) {
    const timestamp = new Date(value)
    if (!Number.isNaN(timestamp.getTime())) {
      const parts = new Intl.DateTimeFormat('zh-CN', {
        timeZone: 'Asia/Shanghai', year: 'numeric', month: '2-digit', day: '2-digit',
        hour: '2-digit', minute: '2-digit', hour12: false,
      }).formatToParts(timestamp)
      const part = (type: string) => parts.find((item) => item.type === type)?.value || ''
      return `${part('year')}-${part('month')}-${part('day')} ${part('hour')}:${part('minute')}`
    }
  }
  const normalized = value.trim().replace('T', ' ')
  return normalized.replace(/(?:\.\d+)?(?:Z|[+-]\d{2}:?\d{2})$/, '').slice(0, 16)
}

export const q2ReleaseView = (meta: MetaResponse | null, selectedPeriod: string): Q2ReleaseView => {
  const targetPeriod = selectedPeriod || meta?.maxPeriodEnd || ''
  const releasePeriod = meta?.maxPeriodEnd || Q2_PERIOD_END
  const isCurrentQuarter = targetPeriod === releasePeriod && targetPeriod >= Q2_PERIOD_END
  const label = quarterLabel(releasePeriod)
  const visible = Boolean(meta && isCurrentQuarter && (meta.isProvisional || meta.releaseStatus !== 'INTERIM_COMPLETE' || meta.coverageComplete === false))
  const guarded = Boolean(meta && isCurrentQuarter && !meta.exitInterpretationEnabled)
  const releaseStatus = meta?.releaseStatus || 'FETCHED_PARTIAL'
  return {
    visible,
    title: meta?.acquisitionComplete && meta.coverageComplete === false
      ? `${label} 取数完成 / 披露待核验`
      : `${label} 暂定/部分披露`,
    coverageAsOf: formatCoverageAsOf(meta?.coverageAsOf || ''),
    exitPolicy: {
      guarded,
      period: releasePeriod,
      tooltip: guarded
        ? `当前发布状态为 ${releaseStatus}，尚未达到 QUARTERLY_COMPLETE。未披露、空响应或失败均不得解释为退出或清仓。`
        : '',
    },
  }
}

export const isGuardedExitPeriod = (period: string, policy: ExitInterpretationPolicy): boolean => (
  policy.guarded && period === policy.period
)

