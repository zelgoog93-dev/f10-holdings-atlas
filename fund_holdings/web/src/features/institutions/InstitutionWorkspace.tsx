import { useDeferredValue, useEffect, useMemo, useRef, useState } from 'react'
import { BarChart3, Building2, FileSearch, RefreshCw, ShieldCheck, TrendingUp, X } from 'lucide-react'
import { InstitutionFiltersBar } from './InstitutionFilters'
import { InstitutionLookup } from './InstitutionLookup'
import { InstitutionOverview } from './InstitutionOverview'
import { InstitutionQualityView } from './InstitutionQualityView'
import { InstitutionStockView } from './InstitutionStockView'
import {
  createInstitutionBootstrapFilters,
  DEFAULT_INSTITUTION_FILTERS,
  institutionMetadataDisplay,
  resolveInstitutionPeriod,
} from './model'
import type {
  InstitutionDetail,
  InstitutionFilters,
  InstitutionQuadrantResponse,
  InstitutionQueueStatus,
  InstitutionSearchResponse,
  InstitutionTypesResponse,
  InstitutionView,
  InstitutionWorkspaceProps,
  StockInstitutionResponse,
  InstitutionQualityResponse,
} from './types'
import { useInstitutionResource } from './useInstitutionResource'
import './institutions.css'

interface InstitutionTab {
  id: InstitutionView
  label: string
  icon: typeof BarChart3
}

const tabs: InstitutionTab[] = [
  { id: 'overview', label: '机构全景', icon: BarChart3 },
  { id: 'institution', label: '机构反查', icon: FileSearch },
  { id: 'stock', label: '个股结构', icon: TrendingUp },
  { id: 'quality', label: '分类质量', icon: ShieldCheck },
]

const resourceIsEmpty = {
  quadrant: (data: InstitutionQuadrantResponse) => data.rows.length === 0,
  institutions: (data: InstitutionSearchResponse) => data.rows.length === 0,
  quality: (data: InstitutionQualityResponse) => data.totalClassified === 0 && data.queue.length === 0,
}

export const InstitutionWorkspace = ({
  api,
  onExportCsv,
  initialView = 'overview',
  initialFilters,
  initialStockCode = '',
  refreshToken = 0,
  className = '',
  onFiltersChange,
  onMetadataChange,
  onOpenInstitution,
  onOpenStock,
}: InstitutionWorkspaceProps) => {
  const [view, setView] = useState<InstitutionView>(initialView)
  const [requestedPeriod, setRequestedPeriod] = useState(initialFilters?.period ?? '')
  const [filters, setFilters] = useState<InstitutionFilters>(() => createInstitutionBootstrapFilters(initialFilters))
  const [refreshTick, setRefreshTick] = useState(0)
  const [institutionQuery, setInstitutionQuery] = useState('')
  const deferredInstitutionQuery = useDeferredValue(institutionQuery.trim())
  const [selectedInstitutionId, setSelectedInstitutionId] = useState('')
  const [draftStockCode, setDraftStockCode] = useState(initialStockCode)
  const [selectedStockCode, setSelectedStockCode] = useState(initialStockCode.trim().toUpperCase())
  const [isExporting, setIsExporting] = useState(false)
  const [exportError, setExportError] = useState('')
  const [queueStatus, setQueueStatus] = useState<InstitutionQueueStatus>('REVIEW_REQUIRED')
  const onFiltersChangeRef = useRef(onFiltersChange)
  onFiltersChangeRef.current = onFiltersChange
  const onMetadataChangeRef = useRef(onMetadataChange)
  onMetadataChangeRef.current = onMetadataChange

  const filterKey = useMemo(() => JSON.stringify(filters), [filters])
  const refreshKey = `${refreshToken}:${refreshTick}`
  const typesResource = useInstitutionResource<InstitutionTypesResponse>(
    true,
    `institution-types:${filters.period}:${refreshKey}`,
    (signal) => api.getTypes(filters, signal),
  )
  const meta = typesResource.data?.meta ?? null
  const isReady = Boolean(filters.period)
  const quadrantResource = useInstitutionResource<InstitutionQuadrantResponse>(
    view === 'overview' && isReady,
    `institution-quadrant:${filterKey}:${refreshKey}`,
    (signal) => api.getQuadrant(filters, signal),
    resourceIsEmpty.quadrant,
  )
  const institutionSearchResource = useInstitutionResource<InstitutionSearchResponse>(
    view === 'institution' && isReady,
    `institutions:${filterKey}:${deferredInstitutionQuery}:${refreshKey}`,
    (signal) => api.getInstitutions(filters, { query: deferredInstitutionQuery, page: 1, pageSize: 100 }, signal),
    resourceIsEmpty.institutions,
  )
  const institutionDetailResource = useInstitutionResource<InstitutionDetail>(
    view === 'institution' && isReady && Boolean(selectedInstitutionId),
    `institution:${selectedInstitutionId}:${filterKey}:${refreshKey}`,
    (signal) => api.getInstitution(selectedInstitutionId, filters, signal),
  )
  const stockResource = useInstitutionResource<StockInstitutionResponse>(
    view === 'stock' && isReady && Boolean(selectedStockCode),
    `stock-institutions:${selectedStockCode}:${filterKey}:${refreshKey}`,
    (signal) => api.getStockInstitutions(selectedStockCode, filters, signal),
  )
  const qualityResource = useInstitutionResource<InstitutionQualityResponse>(
    view === 'quality' && isReady,
    `institution-quality:${filterKey}:${queueStatus}:${refreshKey}`,
    (signal) => api.getQuality(filters, queueStatus, signal),
    resourceIsEmpty.quality,
  )

  useEffect(() => {
    if (!meta?.periods.length) return
    const period = resolveInstitutionPeriod(requestedPeriod, meta.periods)
    setFilters((current) => current.period === period ? current : { ...current, period })
  }, [meta, requestedPeriod])

  useEffect(() => {
    const period = initialFilters?.period ?? ''
    setRequestedPeriod((current) => current === period ? current : period)
  }, [initialFilters?.period])

  useEffect(() => {
    if (filters.period) onFiltersChangeRef.current?.(filters)
  }, [filterKey, filters])

  useEffect(() => {
    onMetadataChangeRef.current?.({
      meta,
      status: typesResource.status,
      error: typesResource.error,
    })
  }, [meta, typesResource.error, typesResource.status])

  useEffect(() => {
    if (view !== 'institution' || institutionSearchResource.status !== 'success') return
    const rows = institutionSearchResource.data?.rows ?? []
    if (!rows.some((row) => row.institutionId === selectedInstitutionId)) setSelectedInstitutionId(rows[0]?.institutionId ?? '')
  }, [institutionSearchResource.data, institutionSearchResource.status, selectedInstitutionId, view])

  const updateFilters = (patch: Partial<InstitutionFilters>) => {
    if (patch.period !== undefined) {
      setRequestedPeriod(patch.period)
      return
    }
    setFilters((current) => ({ ...current, ...patch }))
  }
  const refresh = () => setRefreshTick((value) => value + 1)
  const reset = () => {
    const period = meta?.periods.at(-1) ?? ''
    setRequestedPeriod(period)
    setFilters({ ...DEFAULT_INSTITUTION_FILTERS, period })
  }
  const selectInstitution = (institutionId: string) => {
    setSelectedInstitutionId(institutionId)
    onOpenInstitution?.(institutionId)
  }
  const openInstitution = (institutionId: string) => {
    setInstitutionQuery(institutionId)
    setView('institution')
    selectInstitution(institutionId)
  }
  const openStock = (stockCode: string) => {
    const normalized = stockCode.trim().toUpperCase()
    setDraftStockCode(normalized)
    setSelectedStockCode(normalized)
    setView('stock')
    onOpenStock?.(normalized)
  }
  const changeInstitutionQuery = (query: string) => {
    setInstitutionQuery(query)
    setSelectedInstitutionId('')
  }
  const exportCsv = async () => {
    setExportError('')
    setIsExporting(true)
    try {
      await onExportCsv(filters)
    } catch (error) {
      setExportError(error instanceof Error ? error.message : '导出失败')
    } finally {
      setIsExporting(false)
    }
  }

  const content = (() => {
    if (view === 'institution') return <InstitutionLookup query={institutionQuery} selectedInstitutionId={selectedInstitutionId} searchResource={institutionSearchResource} detailResource={institutionDetailResource} onQueryChange={changeInstitutionQuery} onSelectInstitution={selectInstitution} onOpenStock={openStock} onRetry={refresh} />
    if (view === 'stock') return <InstitutionStockView filters={filters} draftStockCode={draftStockCode} selectedStockCode={selectedStockCode} resource={stockResource} onDraftChange={setDraftStockCode} onSubmit={openStock} onOpenInstitution={openInstitution} onRetry={refresh} />
    if (view === 'quality') return <InstitutionQualityView resource={qualityResource} queueStatus={queueStatus} onQueueStatusChange={setQueueStatus} onRetry={refresh} />
    return <InstitutionOverview filters={filters} typesResource={typesResource} quadrantResource={quadrantResource} onRetry={refresh} onOpenStock={openStock} />
  })()

  const metadataDisplay = institutionMetadataDisplay(meta, typesResource.status)
  const workspaceClassName = `institution-workspace${className ? ` ${className}` : ''}`

  return <section className={workspaceClassName} aria-label="机构持仓工作台">
    <header className="institution-workspace-header">
      <div className="institution-workspace-title"><span className="institution-workspace-mark"><Building2 size={19} /></span><div><h1>机构持仓 V2.2</h1><p>{metadataDisplay.periodRange}</p></div></div>
      <div className="institution-run-meta" aria-live="polite" title={metadataDisplay.diagnosticTitle}><span className={`institution-status-dot ${metadataDisplay.statusClass}`} aria-hidden="true" /><span>{metadataDisplay.statusLabel}</span>{metadataDisplay.runId && <small>{metadataDisplay.runId}{meta?.institutionSchemaVersion && <> · Institution {meta.institutionSchemaVersion} · Base {meta.baseSchemaVersion}</>}</small>}</div>
      <button className="institution-icon-button" type="button" title="刷新机构数据" aria-label="刷新机构数据" onClick={refresh}><RefreshCw size={17} /></button>
    </header>

    <nav className="institution-tabs" role="tablist" aria-label="机构持仓视图">
      {tabs.map((tab) => { const Icon = tab.icon; return <button key={tab.id} className={view === tab.id ? 'is-active' : ''} type="button" role="tab" aria-selected={view === tab.id} onClick={() => setView(tab.id)}><Icon size={16} /><span>{tab.label}</span></button> })}
    </nav>

    <InstitutionFiltersBar filters={filters} meta={meta} disabled={!meta || typesResource.status === 'error'} isExporting={isExporting} onChange={updateFilters} onReset={reset} onExport={exportCsv} />
    {exportError && <div className="institution-inline-error" role="alert"><span>{exportError}</span><button className="institution-icon-button" type="button" title="关闭" aria-label="关闭" onClick={() => setExportError('')}><X size={15} /></button></div>}
    <div className="institution-workspace-content">{content}</div>
  </section>
}

export default InstitutionWorkspace
