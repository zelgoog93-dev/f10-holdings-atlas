import { Download, RotateCcw } from 'lucide-react'
import { formatPeriod } from '../../format'
import {
  institutionClassLabel,
  institutionScopeFamilyLabel,
  institutionSubtypeLabel,
  QUALITY_FILTER_LABELS,
  QUEUE_ONLY_QUALITY_CODES,
} from './model'
import type { InstitutionFilters, InstitutionMeta } from './types'

interface InstitutionFiltersBarProps {
  filters: InstitutionFilters
  meta: InstitutionMeta | null
  disabled: boolean
  isExporting: boolean
  onChange: (patch: Partial<InstitutionFilters>) => void
  onReset: () => void
  onExport: () => void
}

const optionsWithCurrent = (values: string[], current: string): string[] =>
  current && !values.includes(current) ? [current, ...values] : values

export const InstitutionFiltersBar = ({ filters, meta, disabled, isExporting, onChange, onReset, onExport }: InstitutionFiltersBarProps) => {
  const selectedClass = meta?.classes.find((item) => item.code === filters.classCode)
  const subtypeOptions = selectedClass?.subtypes ?? []
  const periods = optionsWithCurrent(meta?.periods ?? [], filters.period)
  const industries = optionsWithCurrent(meta?.industries ?? [], filters.industry)
  const concepts = optionsWithCurrent(meta?.concepts ?? [], filters.concept)
  // meta.qualities is authoritative when the server advertises it; otherwise fall back to the
  // hardcoded publishable-only list. Queue-only statuses are dropped defensively either way,
  // because the authoritative endpoints now reject them with 422.
  const qualityOptions = (meta?.qualities ?? Object.entries(QUALITY_FILTER_LABELS).map(([code, label]) => ({
    code: code as Exclude<InstitutionFilters['quality'], ''>,
    label,
  }))).filter((item) => !QUEUE_ONLY_QUALITY_CODES.has(item.code))

  return <section className="institution-filter-bar" aria-label="机构持仓筛选" aria-busy={disabled}>
    <label className="institution-filter-period">
      <span>报告期</span>
      <select value={filters.period} disabled={disabled} onChange={(event) => onChange({ period: event.target.value })}>
        {!periods.length && <option value="">载入中</option>}
        {periods.map((period) => <option key={period} value={period}>{formatPeriod(period)}</option>)}
      </select>
    </label>
    <fieldset className="institution-count-field" disabled={disabled}>
      <legend>计数口径</legend>
      <div className="institution-segmented">
        <label className={filters.countUnit === 'manager' ? 'is-selected' : ''}><input type="radio" name="institution-count-unit" value="manager" checked={filters.countUnit === 'manager'} onChange={() => onChange({ countUnit: 'manager' })} /><span>管理机构</span></label>
        <label className={filters.countUnit === 'vehicle' ? 'is-selected' : ''}><input type="radio" name="institution-count-unit" value="vehicle" checked={filters.countUnit === 'vehicle'} onChange={() => onChange({ countUnit: 'vehicle' })} /><span>产品/组合</span></label>
      </div>
    </fieldset>
    <label>
      <span>一级分类</span>
      <select value={filters.classCode} disabled={disabled} onChange={(event) => onChange({ classCode: event.target.value as InstitutionFilters['classCode'], subtype: '' })}>
        <option value="">外部机构合计</option>
        {(meta?.classes ?? []).map((item) => <option key={item.code} value={item.code}>{institutionClassLabel(item.code, item.label)}</option>)}
      </select>
    </label>
    <label>
      <span>二级分类</span>
      <select value={filters.subtype} disabled={disabled || !filters.classCode} onChange={(event) => onChange({ subtype: event.target.value })}>
        <option value="">全部</option>
        {subtypeOptions.map((item) => <option key={item.code} value={item.code}>{institutionSubtypeLabel(item.code, item.label)}</option>)}
      </select>
    </label>
    <label className="institution-filter-scope">
      <span>披露范围</span>
      <select value={filters.scopeFamily} disabled={disabled} onChange={(event) => onChange({ scopeFamily: event.target.value })}>
        <option value="">全部范围（下限）</option>
        {(meta?.scopeFamilies ?? []).map((item) => <option key={item.code} value={item.code}>{institutionScopeFamilyLabel(item.code, item.label)}</option>)}
      </select>
    </label>
    <label>
      <span>质量状态</span>
      <select value={filters.quality} disabled={disabled} onChange={(event) => onChange({ quality: event.target.value as InstitutionFilters['quality'] })}>
        <option value="">全部</option>
        {qualityOptions.map((item) => <option key={item.code} value={item.code}>{item.label}</option>)}
      </select>
    </label>
    <label>
      <span>二级行业</span>
      <select value={filters.industry} disabled={disabled} onChange={(event) => onChange({ industry: event.target.value })}>
        <option value="">全部</option>
        {industries.map((item) => <option key={item} value={item}>{item}</option>)}
      </select>
    </label>
    <label>
      <span>概念</span>
      <select value={filters.concept} disabled={disabled} onChange={(event) => onChange({ concept: event.target.value })}>
        <option value="">全部</option>
        {concepts.map((item) => <option key={item} value={item}>{item}</option>)}
      </select>
    </label>
    <label className="institution-minimum-count">
      <span>最少数量</span>
      <input type="number" min="0" step="1" value={filters.minimumCount || ''} disabled={disabled} onChange={(event) => onChange({ minimumCount: Math.max(0, Number(event.target.value) || 0) })} />
    </label>
    <label className="institution-comparable-toggle">
      <input type="checkbox" checked={filters.comparableOnly} disabled={disabled} onChange={(event) => onChange({ comparableOnly: event.target.checked })} />
      <span className="institution-switch" aria-hidden="true" />
      <span>仅同口径可比</span>
    </label>
    <div className="institution-filter-actions">
      <button className="institution-icon-button" type="button" title="重置筛选" aria-label="重置筛选" disabled={disabled} onClick={onReset}><RotateCcw size={17} /></button>
      <button className="institution-command-button" type="button" title="导出当前机构筛选 CSV" disabled={disabled || isExporting} onClick={onExport}><Download size={17} /><span>{isExporting ? '导出中' : '导出 CSV'}</span></button>
    </div>
  </section>
}
