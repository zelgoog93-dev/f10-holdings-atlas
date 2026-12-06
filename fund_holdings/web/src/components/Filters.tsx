import { AlertTriangle, Download, LoaderCircle, RefreshCw, RotateCcw } from 'lucide-react'
import type { DashboardRoute, FacetResponse, MetaResponse, Resource } from '../domain'
import { formatPeriod } from '../format'
import { StockSearchInput } from './StockSearchInput'

interface FiltersProps {
  route: DashboardRoute
  meta: MetaResponse | null
  metaStatus: Resource<MetaResponse>['status']
  metaError: string | null
  facets: FacetResponse | null
  facetStatus: Resource<FacetResponse>['status']
  facetError: string | null
  isExporting: boolean
  onChange: (patch: Partial<DashboardRoute>) => void
  onReset: () => void
  onExport: () => void
  onRetry: () => void
}

const selectOptions = (items: string[], label: (value: string) => string = (value) => value): JSX.Element[] => items.map((item) => <option key={item} value={item}>{label(item)}</option>)

const optionsWithSelection = (items: string[], current: string): string[] => current && !items.includes(current) ? [current, ...items] : items

export const Filters = ({ route, meta, metaStatus, metaError, facets, facetStatus, facetError, isExporting, onChange, onReset, onExport, onRetry }: FiltersProps) => {
  const isMetaLoading = metaStatus === 'idle' || metaStatus === 'loading'
  const isMetaUnavailable = metaStatus !== 'success'
  const isFacetLoading = facetStatus === 'idle' || facetStatus === 'loading'
  const periodPlaceholder = isMetaLoading ? '载入中' : metaStatus === 'error' ? '不可用' : '全部'
  const hasCurrentPeriod = Boolean(route.period && !(meta?.periods ?? []).includes(route.period))
  const industryOptions = optionsWithSelection(facets?.industries ?? meta?.industries ?? [], route.industry)
  const conceptOptions = optionsWithSelection(facets?.concepts ?? meta?.concepts ?? [], route.concept)

  return <section className="filter-bar" aria-label="研究筛选" aria-busy={isMetaLoading}>
    <label className="period-filter">
      <span>报告期</span>
      <select value={route.period} disabled={isMetaUnavailable} onChange={(event) => onChange({ period: event.target.value })}>
        <option value="">{periodPlaceholder}</option>
        {hasCurrentPeriod && <option value={route.period}>{formatPeriod(route.period)}</option>}
        {selectOptions(meta?.periods ?? [], formatPeriod)}
      </select>
    </label>
    <fieldset className="mode-field" disabled={isMetaUnavailable}>
      <legend>计数口径</legend>
      <div className="mode-control">
        <label className={route.countUnit === 'product' ? 'is-selected' : ''}><input type="radio" name="count-unit" checked={route.countUnit === 'product'} onChange={() => onChange({ countUnit: 'product' })} /><span>产品</span></label>
        <label className={route.countUnit === 'share' ? 'is-selected' : ''}><input type="radio" name="count-unit" checked={route.countUnit === 'share'} onChange={() => onChange({ countUnit: 'share' })} /><span>份额</span></label>
      </div>
    </fieldset>
    <label className="stock-filter">
      <span>股票</span>
      <StockSearchInput value={route.stock} disabled={isMetaUnavailable} onChange={(stock) => onChange({ stock })} />
    </label>
    <label className="industry-filter">
      <span>二级行业</span>
      <select value={route.industry} disabled={isMetaUnavailable || isFacetLoading} aria-busy={isFacetLoading} onChange={(event) => onChange({ industry: event.target.value })}>
        <option value="">全部</option>
        {selectOptions(industryOptions)}
      </select>
    </label>
    <label className="concept-filter">
      <span>概念</span>
      <select value={route.concept} disabled={isMetaUnavailable || isFacetLoading} aria-busy={isFacetLoading} onChange={(event) => onChange({ concept: event.target.value })}>
        <option value="">全部</option>
        {selectOptions(conceptOptions)}
      </select>
    </label>
    <label className="quality-filter">
      <span>质量</span>
      <select value={route.quality} disabled={isMetaUnavailable} onChange={(event) => onChange({ quality: event.target.value as DashboardRoute['quality'] })}>
        <option value="">全部</option><option value="A">A</option><option value="B">B</option><option value="C">C</option><option value="D">D</option><option value="E">E 不可用/排除</option>
      </select>
    </label>
    <label className="min-fund">
      <span>最少基金数</span>
      <input type="number" min="0" step="1" value={route.minFundCount || ''} disabled={isMetaUnavailable} onChange={(event) => onChange({ minFundCount: Math.max(0, Number(event.target.value) || 0) })} />
    </label>
    <label className="continuity-filter">
      <span>连续正向</span>
      <select value={route.minPositiveStreak || ''} disabled={isMetaUnavailable} onChange={(event) => onChange({ minPositiveStreak: Number(event.target.value) || 0 })}>
        <option value="">全部</option><option value="2">至少 2 季</option><option value="3">至少 3 季</option><option value="4">至少 4 季</option>
      </select>
    </label>
    <label className="continuity-filter">
      <span>环比净额</span>
      <select value={route.qoqDirection} disabled={isMetaUnavailable} onChange={(event) => onChange({ qoqDirection: event.target.value as DashboardRoute['qoqDirection'] })}>
        <option value="">全部</option><option value="positive">正向 +</option><option value="negative">负向 -</option>
      </select>
    </label>
    <label className="continuity-filter">
      <span>同比净额</span>
      <select value={route.yoyDirection} disabled={isMetaUnavailable} onChange={(event) => onChange({ yoyDirection: event.target.value as DashboardRoute['yoyDirection'] })}>
        <option value="">全部</option><option value="positive">正向 +</option><option value="negative">负向 -</option>
      </select>
    </label>
    <label className="continuity-filter coverage-filter">
      <span>金额覆盖</span>
      <select value={route.amountCoverage} disabled={isMetaUnavailable} onChange={(event) => onChange({ amountCoverage: event.target.value as DashboardRoute['amountCoverage'] })}>
        <option value="">全部</option><option value="covered">有覆盖</option><option value="high">至少 80%</option>
      </select>
    </label>
    <label className="watch-toggle">
      <input className="switch-input" type="checkbox" checked={route.watchPoolOnly} disabled={isMetaUnavailable} onChange={(event) => onChange({ watchPoolOnly: event.target.checked })} />
      <span className="switch-track" aria-hidden="true" />
      <span>观察池</span>
    </label>
    <div className="filter-actions">
      <button className="icon-button" type="button" title="重置筛选" aria-label="重置筛选" disabled={isMetaUnavailable} onClick={onReset}><RotateCcw size={17} /></button>
      <button className="command-button" type="button" title="导出当前筛选 CSV" onClick={onExport} disabled={isExporting || isMetaUnavailable}><Download size={17} />{isExporting ? '导出中' : '导出 CSV'}</button>
    </div>
    {isMetaLoading && <div className="filter-state" role="status"><LoaderCircle className="spinner" size={15} /><span>筛选项加载中</span></div>}
    {metaStatus === 'error' && <div className="filter-state is-error" role="alert"><AlertTriangle size={15} /><span>{metaError || '筛选项加载失败'}</span><button className="retry-button" type="button" onClick={onRetry}><RefreshCw size={14} />重新加载</button></div>}
    {metaStatus === 'success' && facetStatus === 'error' && <div className="filter-state is-error" role="alert"><AlertTriangle size={15} /><span>{facetError || '行业与概念联动加载失败'}</span><button className="retry-button" type="button" onClick={onRetry}><RefreshCw size={14} />重新加载</button></div>}
  </section>
}
