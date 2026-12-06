import { CircleSlash2, Search, UsersRound } from 'lucide-react'
import type { FormEvent } from 'react'
import { InstitutionBadges } from '../../components/InstitutionBadges'
import { InstitutionState } from '../../components/InstitutionState'
import { Chart } from '../../components/Chart'
import { formatPercent, formatPeriod } from '../../format'
import { buildInstitutionCompositionOption, buildInstitutionTimelineOption } from './charts'
import {
  formatCompactNumber,
  formatObservedYi,
  institutionClassLabel,
  institutionSubtypeLabel,
  quadrantSemantics,
} from './model'
import type { InstitutionFilters, InstitutionResource, StockInstitutionResponse } from './types'

interface InstitutionStockViewProps {
  filters: InstitutionFilters
  draftStockCode: string
  selectedStockCode: string
  resource: InstitutionResource<StockInstitutionResponse>
  onDraftChange: (stockCode: string) => void
  onSubmit: (stockCode: string) => void
  onOpenInstitution: (institutionId: string) => void
  onRetry: () => void
}

const actionLabel = (action: string): string => ({ NEW: '新建仓', ADD: '增持', REDUCE: '减持', FLAT: '持平', EXIT: '退出', UNKNOWN: '未知' })[action] ?? action

export const InstitutionStockView = ({ filters, draftStockCode, selectedStockCode, resource, onDraftChange, onSubmit, onOpenInstitution, onRetry }: InstitutionStockViewProps) => {
  const stock = resource.data
  const submit = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault()
    const next = draftStockCode.trim().toUpperCase()
    if (next) onSubmit(next)
  }
  const semantics = quadrantSemantics(stock?.positions ?? [])

  return <div className="institution-view-stack">
    <form className="institution-query-strip institution-stock-query" aria-label="个股机构查询" onSubmit={submit}>
      <label><span>股票</span><span className="institution-input-icon"><Search size={15} /><input value={draftStockCode} placeholder="股票代码" onChange={(event) => onDraftChange(event.target.value)} /></span></label>
      <button className="institution-command-button" type="submit" disabled={!draftStockCode.trim()}><Search size={16} /><span>查询</span></button>
    </form>

    {!selectedStockCode ? <section className="institution-state"><Search size={20} /><span><strong>个股机构结构</strong><small>尚未选择股票</small></span></section> : <InstitutionState status={resource.status} title="个股机构结构" error={resource.error} emptyMessage="当前筛选无个股机构持仓" onRetry={onRetry}>
      <>
        {stock && <section className="institution-panel institution-stock-summary">
          <header className="institution-panel-heading institution-entity-heading"><div><h2>{stock.stockName || stock.stockCode}</h2><p>{stock.stockCode} · {stock.industry || '-'} · {formatPeriod(stock.period)}</p></div><InstitutionBadges disclosureScopeFamily={semantics.scopeFamilies.join(' / ')} scopeComparable={semantics.comparable} lowerBound={semantics.lowerBound || !filters.scopeFamily} /></header>
          <div className="institution-detail-band institution-stock-metrics" aria-label="个股机构持仓摘要">
            <span><small>外部管理机构</small><strong>{formatCompactNumber(stock.externalTotals.managerCount)}</strong></span>
            <span><small>外部产品/组合</small><strong>{formatCompactNumber(stock.externalTotals.vehicleCount)}</strong></span>
            <span><small>外部已观察市值</small><strong>{formatObservedYi(stock.externalTotals.observedMarketValue)}</strong></span>
            <span><small>外部持股/流通股</small><strong>{formatPercent(stock.externalTotals.ownershipFloatRatio)}</strong></span>
            <span className="is-internal"><UsersRound size={15} /><small>员工/内部产品</small><strong>{formatCompactNumber(stock.employeeInternalTotals?.vehicleCount)}</strong></span>
            <span className="is-excluded"><CircleSlash2 size={15} /><small>通道/未知记录</small><strong>{formatCompactNumber(stock.excludedTotals?.positionCount)}</strong></span>
          </div>
        </section>}

        {stock && <div className="institution-stock-chart-grid">
          <section className="institution-panel">
            <header className="institution-panel-heading"><div><h2>机构类别构成</h2><p>名义持有人与未知主体不进入资金图</p></div></header>
            <div className="institution-chart-definition"><span><b>金额</b>规范产品/组合已观察市值</span><span><b>内部资金</b>独立颜色，不计外部合计</span></div>
            {stock.composition.some((row) => row.observedMarketValue !== null) ? <Chart className="institution-composition-chart" ariaLabel={`${stock.stockName || stock.stockCode}机构类别持仓构成图`} option={buildInstitutionCompositionOption(stock.composition, filters.countUnit)} /> : <div className="institution-chart-empty">暂无可绘制的机构类别金额</div>}
          </section>
          <section className="institution-panel">
            <header className="institution-panel-heading"><div><h2>机构持仓时间线</h2><p>{formatCompactNumber(new Set(stock.timeline.map((row) => row.period)).size)} 个报告期</p></div></header>
            <div className="institution-chart-definition"><span><b>纵轴</b>各类别已观察持仓市值</span><span><b>断点</b>未披露或不可比较</span></div>
            {stock.timeline.length ? <Chart className="institution-timeline-chart" ariaLabel={`${stock.stockName || stock.stockCode}机构持仓时间线`} option={buildInstitutionTimelineOption(stock.timeline)} /> : <div className="institution-chart-empty">暂无机构持仓时间线</div>}
          </section>
        </div>}

        {stock && <section className="institution-panel">
          <header className="institution-panel-heading"><div><h2>规范持仓明细</h2><p>{formatCompactNumber(stock.positions.length)} 条唯一产品/组合持仓</p></div><span className="institution-boundary-note">管理人不分摊产品金额</span></header>
          <div className="institution-table-scroll">
            <table className="institution-table institution-stock-table" aria-label="个股机构持仓明细">
              <thead><tr><th>机构产品/组合</th><th>一级/二级分类</th><th>管理人</th><th>已观察股数</th><th>已观察市值</th><th>持股/流通股</th><th>动作 / 范围事件</th><th>披露与置信度</th></tr></thead>
              <tbody>{stock.positions.length ? stock.positions.map((row) => <tr key={row.positionId} className={row.classCode === 'EMPLOYEE_INTERNAL' ? 'is-internal' : row.classCode === 'NOMINEE_CHANNEL' || row.classCode === 'UNCLASSIFIED' ? 'is-excluded' : ''}>
                <td><button className="institution-table-link" type="button" onClick={() => onOpenInstitution(row.vehicleId)}><strong>{row.vehicleName || row.vehicleId}</strong><small>{row.vehicleId}</small></button></td>
                <td>{institutionClassLabel(row.classCode, row.classLabel)}<small>{row.subtype ? institutionSubtypeLabel(row.subtype) : '-'}</small></td>
                <td>{row.managerNames.join(' / ') || '-'}</td>
                <td>{formatCompactNumber(row.observedShares)}</td>
                <td>{formatObservedYi(row.observedMarketValue)}</td>
                <td>{formatPercent(row.ownershipFloatRatio)}</td>
                <td><span className={`institution-action action-${row.positionAction.toLowerCase()}`}>{actionLabel(row.positionAction)}</span><small>{row.scopeEvent || '-'}</small></td>
                <td><InstitutionBadges compact disclosureScopeFamily={row.disclosureScopeFamily} scopeComparable={row.scopeComparable} lowerBound={row.lowerBound} confidence={row.classificationConfidence} observationStatus={row.observationStatus} /></td>
              </tr>) : <tr><td className="institution-table-empty" colSpan={8}>当前筛选无规范持仓</td></tr>}</tbody>
            </table>
          </div>
        </section>}
      </>
    </InstitutionState>}
  </div>
}
