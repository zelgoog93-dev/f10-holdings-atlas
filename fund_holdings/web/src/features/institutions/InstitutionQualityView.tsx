import { BadgeCheck, CircleAlert, CircleSlash2, ListChecks, ShieldCheck, TriangleAlert } from 'lucide-react'
import { InstitutionState } from '../../components/InstitutionState'
import { formatPeriod } from '../../format'
import {
  CONFIDENCE_LABELS,
  QUEUE_STATUS_LABELS,
  formatCompactNumber,
  institutionClassLabel,
  institutionSubtypeLabel,
} from './model'
import type { InstitutionQualityResponse, InstitutionQueueStatus, InstitutionResource } from './types'

interface InstitutionQualityViewProps {
  resource: InstitutionResource<InstitutionQualityResponse>
  queueStatus: InstitutionQueueStatus
  onQueueStatusChange: (status: InstitutionQueueStatus) => void
  onRetry: () => void
}

export const InstitutionQualityView = ({ resource, queueStatus, onQueueStatusChange, onRetry }: InstitutionQualityViewProps) => {
  const quality = resource.data
  return <div className="institution-view-stack">
    <InstitutionState status={resource.status} title="机构分类质量" error={resource.error} emptyMessage="当前筛选无质量记录" onRetry={onRetry}>
      <>
        <div className="institution-scope-banner is-lower-bound" role="note">
          <TriangleAlert size={15} aria-hidden="true" />
          <span>队列为待复核/隔离观测，不计入持仓、四象限、金额、家数统计</span>
        </div>

        {quality && <section className="institution-metric-band institution-quality-band" aria-label="机构分类质量摘要">
          <span><ShieldCheck size={17} /><small>已分类</small><strong>{formatCompactNumber(quality.totalClassified)}</strong></span>
          <span><BadgeCheck size={17} /><small>可发布</small><strong>{formatCompactNumber(quality.publishableCount)}</strong></span>
          <span className="is-review"><ListChecks size={17} /><small>待复核</small><strong>{formatCompactNumber(quality.reviewRequiredCount)}</strong></span>
          <span className="is-warning"><TriangleAlert size={17} /><small>未分类</small><strong>{formatCompactNumber(quality.unclassifiedCount)}</strong></span>
          <span className="is-excluded"><CircleSlash2 size={17} /><small>已隔离</small><strong>{formatCompactNumber(quality.quarantinedCount)}</strong></span>
          <span className="is-conflict"><CircleAlert size={17} /><small>去重冲突</small><strong>{formatCompactNumber(quality.conflictCount)}</strong></span>
        </section>}

        {quality && <section className="institution-panel institution-confidence-panel">
          <header className="institution-panel-heading"><div><h2>分类置信度</h2><p>未分类记录保留在复核队列</p></div></header>
          <div className="institution-confidence-strip">{quality.confidenceSummary.map((bucket) => <span key={bucket.code} className={`confidence-${bucket.code.toLowerCase().replace('_', '-')}`}><small>{bucket.label || CONFIDENCE_LABELS[bucket.code as keyof typeof CONFIDENCE_LABELS] || bucket.code}</small><strong>{formatCompactNumber(bucket.count)}</strong></span>)}</div>
        </section>}

        {quality && <section className="institution-panel institution-quality-queue-panel">
          <header className="institution-panel-heading"><div><h2>分类复核队列</h2><p>共 {formatCompactNumber(quality.queueTotal)} 条{quality.queueTotal !== quality.queue.length ? `（本页 ${quality.queue.length} 条）` : ''}</p></div><span className="institution-boundary-note">模糊匹配候选不可直接发布</span></header>
          <label className="institution-queue-status-filter">
            <span>队列状态</span>
            <select value={queueStatus} onChange={(event) => onQueueStatusChange(event.target.value as InstitutionQueueStatus)}>
              {(Object.entries(QUEUE_STATUS_LABELS) as Array<[InstitutionQueueStatus, string]>).map(([code, label]) => <option key={code} value={code}>{label}</option>)}
            </select>
          </label>
          <div className="institution-table-scroll">
            <table className="institution-table institution-quality-table" aria-label="机构分类复核队列">
              <thead><tr><th>原始持有人</th><th>规范化名称</th><th>建议分类</th><th>置信度</th><th>原因</th><th>证据源</th><th>复核状态</th><th>报告期</th></tr></thead>
              <tbody>{quality.queue.length ? quality.queue.map((item) => <tr key={item.queueId}>
                <td><strong>{item.rawHolderName}</strong><small>{item.queueId}</small></td>
                <td>{item.normalizedHolderName || '-'}</td>
                <td>{institutionClassLabel(item.suggestedClass || 'UNCLASSIFIED')}<small>{item.suggestedSubtype ? institutionSubtypeLabel(item.suggestedSubtype) : '-'}</small></td>
                <td><span className={`institution-confidence-text confidence-${item.confidence.toLowerCase().replace('_', '-')}`}>{CONFIDENCE_LABELS[item.confidence]}</span></td>
                <td className="institution-reason-cell">{item.reason}</td>
                <td>{item.evidenceSource || '-'}</td>
                <td>{item.reviewStatus || '-'}</td>
                <td>{formatPeriod(item.period)}</td>
              </tr>) : <tr><td className="institution-table-empty" colSpan={8}>当前筛选无待复核记录</td></tr>}</tbody>
            </table>
          </div>
        </section>}
      </>
    </InstitutionState>
  </div>
}
