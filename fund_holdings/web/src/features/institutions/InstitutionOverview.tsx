import { BriefcaseBusiness, Building2, CircleSlash2, Landmark, LineChart, UsersRound } from 'lucide-react'
import { InstitutionBadges } from '../../components/InstitutionBadges'
import { InstitutionState } from '../../components/InstitutionState'
import { Chart, type ChartClick } from '../../components/Chart'
import { formatPercent } from '../../format'
import { buildInstitutionQuadrantOption } from './charts'
import {
  formatCompactNumber,
  formatObservedYi,
  institutionClassLabel,
  institutionScopeFamilyLabel,
  partitionInstitutionRollups,
  quadrantSemantics,
  selectExternalQuadrantRows,
} from './model'
import type {
  InstitutionCategoryRollup,
  InstitutionFilters,
  InstitutionQuadrantResponse,
  InstitutionResource,
  InstitutionTypesResponse,
} from './types'

interface InstitutionOverviewProps {
  filters: InstitutionFilters
  typesResource: InstitutionResource<InstitutionTypesResponse>
  quadrantResource: InstitutionResource<InstitutionQuadrantResponse>
  onRetry: () => void
  onOpenStock: (stockCode: string) => void
}

const rollupGroup = (label: string, detail: string, kind: string, rows: InstitutionCategoryRollup[]) => <>
  <tr className={`institution-rollup-group is-${kind}`}><th colSpan={9}><strong>{label}</strong><span>{detail}</span></th></tr>
  {rows.map((row) => <tr key={row.classCode} className={`institution-rollup-row is-${kind}`}>
    <td><span className={`institution-class-key class-${row.classCode.toLowerCase().replace('_', '-')}`} aria-hidden="true" /><strong>{institutionClassLabel(row.classCode, row.classLabel)}</strong></td>
    <td>{formatCompactNumber(row.managerCount)}</td>
    <td>{formatCompactNumber(row.vehicleCount)}</td>
    <td>{formatCompactNumber(row.stockCount)}</td>
    <td>{formatCompactNumber(row.positionCount)}</td>
    <td>{formatObservedYi(row.observedMarketValue)}</td>
    <td>{formatPercent(row.ownershipFloatRatio)}</td>
    <td>{row.isLongTermCapital ? '长期' : row.isActiveSecondaryMarket ? '活跃' : row.isEmployeeInternal ? '内部' : '-'}</td>
    <td><InstitutionBadges compact disclosureScopeFamily={row.disclosureScopeFamilies.map((scope) => institutionScopeFamilyLabel(scope)).join(' / ')} scopeComparable={row.scopeComparable} lowerBound={row.lowerBound} confidence={row.classificationConfidence} /></td>
  </tr>)}
</>

export const InstitutionOverview = ({ filters, typesResource, quadrantResource, onRetry, onOpenStock }: InstitutionOverviewProps) => {
  const types = typesResource.data
  const groups = partitionInstitutionRollups(types?.rollups ?? [])
  const external = types?.externalTotals
  const internal = types?.employeeInternalTotals
  const excluded = types?.excludedTotals
  const chartRows = selectExternalQuadrantRows(quadrantResource.data?.rows ?? [], filters)
  const chartSemantics = quadrantSemantics(chartRows)
  const scopeLabel = filters.scopeFamily
    ? institutionScopeFamilyLabel(
      filters.scopeFamily,
      types?.meta.scopeFamilies.find((item) => item.code === filters.scopeFamily)?.label,
    )
    : chartSemantics.scopeFamilies.length
      ? chartSemantics.scopeFamilies.map((scope) => institutionScopeFamilyLabel(scope)).join(' / ')
      : '全部披露范围'
  // Disclosure status is derived solely from the rows currently plotted. An
  // unfiltered, public-fund-only response is a single comparable scope.
  const lowerBound = chartSemantics.lowerBound
  const chartOption = buildInstitutionQuadrantOption(chartRows, filters.countUnit)
  const chartKey = JSON.stringify(filters)
  const chartClick = (event: ChartClick) => {
    const row = (event.data as { row?: { stockCode?: string } } | undefined)?.row
    if (row?.stockCode) onOpenStock(row.stockCode)
  }

  return <div className="institution-view-stack">
    <InstitutionState status={typesResource.status} title="机构分类汇总" error={typesResource.error} onRetry={onRetry}>
      <section className="institution-metric-band" aria-label="外部机构指标">
        <span><Building2 size={17} /><small>外部管理机构</small><strong>{formatCompactNumber(external?.managerCount)}</strong></span>
        <span><BriefcaseBusiness size={17} /><small>外部产品/组合</small><strong>{formatCompactNumber(external?.vehicleCount)}</strong></span>
        <span><Landmark size={17} /><small>外部已观察市值</small><strong>{formatObservedYi(external?.observedMarketValue)}</strong></span>
        <span><LineChart size={17} /><small>外部覆盖股票</small><strong>{formatCompactNumber(external?.stockCount)}</strong></span>
        <span className="is-internal"><UsersRound size={17} /><small>员工/内部产品</small><strong>{formatCompactNumber(internal?.vehicleCount)}</strong></span>
        <span className="is-excluded"><CircleSlash2 size={17} /><small>通道/未知记录</small><strong>{formatCompactNumber(excluded?.positionCount)}</strong></span>
      </section>
    </InstitutionState>

    <section className={`institution-scope-banner ${lowerBound ? 'is-lower-bound' : 'is-comparable'}`} aria-label="披露口径">
      <Landmark size={17} />
      <strong>{lowerBound ? '已观察下限' : '单一可比范围'}</strong>
      <span>{scopeLabel}</span>
      <small>{lowerBound ? '不同披露范围不合并为完整持仓；公司股东口径始终为已观察下限。' : '当前散点仅包含同一披露范围且连续可比的观察。'}</small>
    </section>

    <InstitutionState status={quadrantResource.status} title="外部机构持仓象限" error={quadrantResource.error} emptyMessage="当前筛选无外部机构金额可观测个股" onRetry={onRetry}>
      <section className="institution-panel institution-quadrant-panel">
        <header className="institution-panel-heading"><div><h2>外部机构持仓象限</h2><p>{formatCompactNumber(chartRows.length)} / {formatCompactNumber(quadrantResource.data?.total)} 个股可视</p></div><InstitutionBadges disclosureScopeFamily={scopeLabel} scopeComparable={chartSemantics.comparable} lowerBound={lowerBound} /></header>
        <div className="institution-chart-definition">
          <span><b>横轴</b>{filters.countUnit === 'manager' ? '净增持管理机构数' : '净增持产品/组合数'}</span>
          <span><b>纵轴</b>已观察净资本变动</span>
          <span><b>气泡</b>机构持股 / 流通股本</span>
          <span><b>空心点</b>已观察下限</span>
        </div>
        {chartRows.length ? <Chart className="institution-quadrant-chart" ariaLabel="外部机构净增持广度、已观察净资本变动与持股比例象限图" interactionKey={chartKey} resetZoomOnDoubleClick option={chartOption} onClick={chartClick} /> : <div className="institution-chart-empty">当前筛选无外部机构金额可观测个股</div>}
      </section>
    </InstitutionState>

    <InstitutionState status={typesResource.status} title="一级分类归总" error={typesResource.error} onRetry={onRetry}>
      <section className="institution-panel institution-rollup-panel">
        <header className="institution-panel-heading"><div><h2>一级分类归总</h2><p>管理机构与产品/组合双口径</p></div><span className="institution-boundary-note">金额仅按规范产品/组合持仓计一次</span></header>
        <div className="institution-table-scroll">
          <table className="institution-table institution-rollup-table" aria-label="机构一级分类归总">
            <thead><tr><th>一级分类</th><th>管理机构</th><th>产品/组合</th><th>股票</th><th>持仓</th><th>已观察市值</th><th>持股/流通股</th><th>资金属性</th><th>披露与置信度</th></tr></thead>
            <tbody>
              {rollupGroup('外部机构', '纳入外部机构归总', 'external', groups.external)}
              {rollupGroup('员工持股与内部资金', '单独列示，不计入外部机构与活跃资金', 'internal', groups.employeeInternal)}
              {rollupGroup('名义持有人、通道与未知', '不参与机构家数和资金归总', 'excluded', groups.excluded)}
            </tbody>
          </table>
        </div>
      </section>
    </InstitutionState>
  </div>
}
