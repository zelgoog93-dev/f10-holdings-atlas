import { DatabaseZap, Search } from 'lucide-react'
import { InstitutionBadges } from '../../components/InstitutionBadges'
import { InstitutionState } from '../../components/InstitutionState'
import { formatPercent, formatPeriod } from '../../format'
import {
  formatCompactNumber,
  formatObservedYi,
  institutionClassLabel,
  institutionSubtypeLabel,
} from './model'
import type {
  InstitutionDetail,
  InstitutionResource,
  InstitutionSearchResponse,
} from './types'

interface InstitutionLookupProps {
  query: string
  selectedInstitutionId: string
  searchResource: InstitutionResource<InstitutionSearchResponse>
  detailResource: InstitutionResource<InstitutionDetail>
  onQueryChange: (query: string) => void
  onSelectInstitution: (institutionId: string) => void
  onOpenStock: (stockCode: string) => void
  onRetry: () => void
}

const entityKindLabel = (kind: InstitutionDetail['entityKind']): string => ({ OWNER: '资金主体', MANAGER: '管理机构', VEHICLE: '产品/组合' })[kind]

const actionLabel = (action: string): string => ({ NEW: '新建仓', ADD: '增持', REDUCE: '减持', FLAT: '持平', EXIT: '退出', UNKNOWN: '未知' })[action] ?? action

export const InstitutionLookup = ({ query, selectedInstitutionId, searchResource, detailResource, onQueryChange, onSelectInstitution, onOpenStock, onRetry }: InstitutionLookupProps) => {
  const results = searchResource.data?.rows ?? []
  const detail = detailResource.data

  return <div className="institution-view-stack">
    <section className="institution-query-strip" aria-label="机构反查">
      <label><span>机构、管理人或产品/组合</span><span className="institution-input-icon"><Search size={15} /><input value={query} placeholder="名称或规范标识" onChange={(event) => onQueryChange(event.target.value)} /></span></label>
      <span className="institution-query-count">{searchResource.status === 'success' ? `${formatCompactNumber(searchResource.data?.total)} 条` : ' '}</span>
    </section>

    <div className="institution-lookup-layout">
      <InstitutionState status={searchResource.status} title="机构检索结果" error={searchResource.error} emptyMessage="没有匹配的机构、管理人或产品/组合" onRetry={onRetry}>
        <section className="institution-panel institution-result-panel">
          <header className="institution-panel-heading"><div><h2>机构检索结果</h2><p>{formatCompactNumber(searchResource.data?.total)} 条规范实体</p></div></header>
          <div className="institution-table-scroll institution-result-scroll">
            <table className="institution-table institution-result-table" aria-label="机构反查结果">
              <thead><tr><th>机构实体</th><th>分类</th><th>管理机构</th><th>产品/组合</th><th>股票</th><th>观察口径</th></tr></thead>
              <tbody>{results.map((item) => <tr key={item.institutionId} className={selectedInstitutionId === item.institutionId ? 'is-selected' : ''}>
                <td><button className="institution-table-link" type="button" aria-pressed={selectedInstitutionId === item.institutionId} onClick={() => onSelectInstitution(item.institutionId)}><strong>{item.institutionName}</strong><small>{entityKindLabel(item.entityKind)} · {item.institutionId}</small></button></td>
                <td>{institutionClassLabel(item.classCode, item.classLabel)}<small>{item.subtype ? institutionSubtypeLabel(item.subtype) : '-'}</small></td>
                <td>{formatCompactNumber(item.managerCount)}</td>
                <td>{formatCompactNumber(item.vehicleCount)}</td>
                <td>{formatCompactNumber(item.stockCount)}</td>
                <td><InstitutionBadges compact disclosureScopeFamily={item.disclosureScopeFamily} scopeComparable={item.scopeComparable} lowerBound={item.lowerBound} confidence={item.classificationConfidence} /></td>
              </tr>)}</tbody>
            </table>
          </div>
        </section>
      </InstitutionState>

      {!selectedInstitutionId ? <section className="institution-state"><DatabaseZap size={20} /><span><strong>机构持仓明细</strong><small>尚未选择规范实体</small></span></section> : <InstitutionState status={detailResource.status} title="机构持仓明细" error={detailResource.error} emptyMessage="当前筛选无机构持仓明细" onRetry={onRetry}>
        <section className="institution-panel institution-detail-panel">
          <header className="institution-panel-heading institution-entity-heading"><div><h2>{detail?.institutionName || selectedInstitutionId}</h2><p>{detail ? `${entityKindLabel(detail.entityKind)} · ${institutionClassLabel(detail.classCode, detail.classLabel)}${detail.subtype ? ` / ${institutionSubtypeLabel(detail.subtype)}` : ''}` : ''}</p></div>{detail && <InstitutionBadges disclosureScope={detail.disclosureScope} disclosureScopeFamily={detail.disclosureScopeFamily} scopeComparable={detail.scopeComparable} lowerBound={detail.lowerBound} confidence={detail.classificationConfidence} observationStatus={detail.observationStatus} />}</header>
          {detail && <>
            <div className="institution-detail-band" aria-label="机构实体摘要">
              <span><small>管理机构</small><strong>{formatCompactNumber(detail.managerCount)}</strong></span>
              <span><small>产品/组合</small><strong>{formatCompactNumber(detail.vehicleCount)}</strong></span>
              <span><small>持仓股票</small><strong>{formatCompactNumber(detail.stockCount)}</strong></span>
              <span><small>已观察市值</small><strong>{formatObservedYi(detail.observedMarketValue)}</strong></span>
            </div>
            <div className="institution-identity-strip"><span><b>角色</b>{detail.roles.join(' / ') || '-'}</span><span><b>别名</b>{detail.aliases.join(' / ') || '-'}</span><span><b>主源</b>{detail.sourceAuthority || '-'}</span></div>
            <div className="institution-table-scroll institution-detail-scroll">
              <table className="institution-table institution-holdings-table" aria-label="机构持仓反查明细">
                <thead><tr><th>股票</th><th>产品/组合</th><th>管理人</th><th>已观察市值</th><th>持股/流通股</th><th>动作</th><th>报告期</th><th>披露与置信度</th></tr></thead>
                <tbody>{detail.holdings.length ? detail.holdings.map((row) => <tr key={row.positionId}>
                  <td><button className="institution-table-link" type="button" onClick={() => onOpenStock(row.stockCode)}><strong>{row.stockName || row.stockCode}</strong><small>{row.stockCode} · {row.industry || '-'}</small></button></td>
                  <td>{row.vehicleName || row.vehicleId}<small>{row.subtype ? institutionSubtypeLabel(row.subtype) : '-'}</small></td>
                  <td>{row.managerNames.join(' / ') || '-'}</td>
                  <td>{formatObservedYi(row.observedMarketValue)}</td>
                  <td>{formatPercent(row.ownershipFloatRatio)}</td>
                  <td><span className={`institution-action action-${row.positionAction.toLowerCase()}`}>{actionLabel(row.positionAction)}</span></td>
                  <td>{formatPeriod(row.period)}</td>
                  <td><InstitutionBadges compact disclosureScopeFamily={row.disclosureScopeFamily} scopeComparable={row.scopeComparable} lowerBound={row.lowerBound} confidence={row.classificationConfidence} observationStatus={row.observationStatus} /></td>
                </tr>) : <tr><td className="institution-table-empty" colSpan={8}>当前筛选无持仓明细</td></tr>}</tbody>
              </table>
            </div>
          </>}
        </section>
      </InstitutionState>}
    </div>
  </div>
}
