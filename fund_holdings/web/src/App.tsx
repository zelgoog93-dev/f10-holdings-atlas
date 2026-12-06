import { useCallback, useEffect, useMemo, useState } from 'react'
import type { EChartsOption } from 'echarts'
import { BarChart3, Building2, CircleAlert, CircleSlash2, Database, FileSearch, Info, Landmark, LayoutDashboard, LockKeyhole, RefreshCw, ShieldCheck, TrendingUp, X } from 'lucide-react'
import { api } from './api'
import { Chart, type ChartClick } from './components/Chart'
import { Filters } from './components/Filters'
import { IndustryConstituentsTable } from './components/IndustryConstituentsTable'
import { StatePanel } from './components/StatePanel'
import { InstitutionWorkspace } from './features/institutions/InstitutionWorkspace'
import { institutionMetadataDisplay } from './features/institutions/model'
import type { InstitutionFilters, InstitutionMetadataSnapshot } from './features/institutions/types'
import { ActionTimelineChart } from './features/action-timeline/ActionTimelineChart'
import type { CompanyHolderEvidence, DashboardRoute, EntityDetail, HolderTradeEvidence, MetaResponse, PostReportTracking, QualityBucket, QualityResponse, QuadrantRow, Resource, TrackingSection, TransitionMetric, VerificationBucket, ViewId } from './domain'
import { actionLabel, formatCurrencyYi, formatNumber, formatPercent, formatPeriod, formatPrice, qualityLabel, signedNumber, signedPercent } from './format'
import { useResource } from './hooks'
import { downloadInstitutionCsv, institutionApi } from './institutionApi'
import { apiFilters, defaultRoute, routeFromSearch, routeToSearch } from './query'
import { isGuardedExitPeriod, q2ReleaseView, quarterLabel, type ExitInterpretationPolicy, type Q2ReleaseView } from './release'

interface ViewTab {
  id: ViewId
  label: string
  icon: typeof LayoutDashboard
}

const tabs: ViewTab[] = [
  { id: 'overview', label: '全景', icon: LayoutDashboard },
  { id: 'industry', label: '二级行业', icon: Building2 },
  { id: 'stock', label: '个股', icon: TrendingUp },
  { id: 'fund', label: '基金反查', icon: FileSearch },
  { id: 'institutions', label: '机构持仓', icon: Landmark },
  { id: 'quality', label: '数据质量', icon: ShieldCheck },
]

const chartPalette = {
  teal: '#087c72',
  positive: '#c63f36',
  positiveDark: '#9f2f2a',
  positiveSoft: '#e07b70',
  negative: '#178252',
  negativeDark: '#0f6841',
  negativeSoft: '#62a77f',
  coral: '#c63f36',
  amber: '#bd8413',
  blue: '#3f70aa',
  green: '#64824f',
  ink: '#172824',
  grid: '#d9e3df',
  muted: '#667973',
}

const escapeHtml = (value: string): string => value.replace(/[&<>"]/g, (character) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' })[character] ?? character)

const emptyResource = <T,>(): Resource<T> => ({ status: 'idle', data: null, error: null })

const visibleRows = (rows: QuadrantRow[], route: DashboardRoute, matchStock = true): QuadrantRow[] => {
  const needle = route.stock.trim().toLowerCase()
  return rows.filter((row) => {
    const matchesStock = !matchStock || !needle || `${row.id} ${row.name}`.toLowerCase().includes(needle)
    const matchesWatch = !route.watchPoolOnly || row.watchEligible
    const matchesStreak = route.minPositiveStreak <= 0 || (row.positiveStreakQuarters !== null && row.positiveStreakQuarters >= route.minPositiveStreak)
    const matchesQoq = !route.qoqDirection || (row.netAmountQoqDelta !== null && (route.qoqDirection === 'positive' ? row.netAmountQoqDelta > 0 : row.netAmountQoqDelta < 0))
    const matchesYoy = !route.yoyDirection || (row.netAmountYoyDelta !== null && (route.yoyDirection === 'positive' ? row.netAmountYoyDelta > 0 : row.netAmountYoyDelta < 0))
    const matchesCoverage = !route.amountCoverage || (row.observableFlowCoverage !== null && (route.amountCoverage === 'high' ? row.observableFlowCoverage >= 0.8 : row.observableFlowCoverage > 0))
    return matchesStock && matchesWatch && matchesStreak && matchesQoq && matchesYoy && matchesCoverage
  })
}

const panelHeading = (title: string, meta?: string) => <header className="panel-heading"><h2>{title}</h2>{meta && <span>{meta}</span>}</header>

const tableEmpty = (columns: number) => <tr><td className="table-empty" colSpan={columns}>当前筛选无数据</td></tr>

const rangeValue = (previous: number | null, current: number | null): string => previous === null || current === null ? '-' : `${formatNumber(previous)} → ${formatNumber(current)}`

const countUnitLabel = (countUnit: DashboardRoute['countUnit']): string => countUnit === 'product' ? '产品数' : '份额数'

const delta = (current: number | null, previous: number | null): number | null => current === null || previous === null ? null : current - previous

const withDerivedContinuity = (timeline: TransitionMetric[]): TransitionMetric[] => {
  const ordered = [...timeline].sort((left, right) => left.period.localeCompare(right.period))
  return ordered.map((item, index) => {
    const previous = ordered[index - 1]
    const priorYear = ordered[index - 4]
    return {
      ...item,
      breadthQoqDelta: item.breadthQoqDelta ?? (previous ? delta(item.netBreadthProduct, previous.netBreadthProduct) : null),
      breadthYoyDelta: item.breadthYoyDelta ?? (priorYear ? delta(item.netBreadthProduct, priorYear.netBreadthProduct) : null),
      netAmountQoqDelta: item.netAmountQoqDelta ?? (previous ? delta(item.netCapitalFlowQfq, previous.netCapitalFlowQfq) : null),
      netAmountYoyDelta: item.netAmountYoyDelta ?? (priorYear ? delta(item.netCapitalFlowQfq, priorYear.netCapitalFlowQfq) : null),
      grossAmountQoqDelta: item.grossAmountQoqDelta ?? (previous ? delta(item.grossObservedCapitalFlowQfq, previous.grossObservedCapitalFlowQfq) : null),
      grossAmountYoyDelta: item.grossAmountYoyDelta ?? (priorYear ? delta(item.grossObservedCapitalFlowQfq, priorYear.grossObservedCapitalFlowQfq) : null),
      holderQoqDelta: item.holderQoqDelta ?? (previous ? delta(item.holderProductCount, previous.holderProductCount) : null),
      holderYoyDelta: item.holderYoyDelta ?? (priorYear ? delta(item.holderProductCount, priorYear.holderProductCount) : null),
      ownershipQoqDelta: item.ownershipQoqDelta ?? (previous ? delta(item.top10DisclosedSharesPctCirculatingShares, previous.top10DisclosedSharesPctCirculatingShares) : null),
      ownershipYoyDelta: item.ownershipYoyDelta ?? (priorYear ? delta(item.top10DisclosedSharesPctCirculatingShares, priorYear.top10DisclosedSharesPctCirculatingShares) : null),
      priceQoqDelta: item.priceQoqDelta ?? (previous ? delta(item.reportPeriodPrice, previous.reportPeriodPrice) : null),
      priceYoyDelta: item.priceYoyDelta ?? (priorYear ? delta(item.reportPeriodPrice, priorYear.reportPeriodPrice) : null),
    }
  })
}

const trendClass = (value: number | null): string => value === null || value === 0 ? 'is-neutral' : value > 0 ? 'is-positive' : 'is-negative'

const signedMaybe = (value: number | null, digits = 0): string => value === null ? '-' : signedNumber(value, digits)

const signedPrice = (value: number | null): string => value === null ? '-' : `${signedNumber(value, 2)}元`

const priceObservationLabel = (type: string): string => {
  const normalized = type.toLowerCase()
  if (normalized.includes('disclosure_implied_median')) return '披露隐含中位价'
  if (normalized.includes('announcement')) return '公告快照前复权价'
  if (normalized.includes('report_period') || normalized.includes('quarter_end')) return '报告期前复权价'
  return '观测价格'
}

interface ContinuitySnapshot {
  netBreadthProduct: number | null
  breadthQoqDelta: number | null
  breadthYoyDelta: number | null
  netCapitalFlowQfq: number | null
  netAmountQoqDelta: number | null
  netAmountYoyDelta: number | null
  holderProductCount: number | null
  holderQoqDelta: number | null
  holderYoyDelta: number | null
  top10DisclosedSharesPctCirculatingShares: number | null
  ownershipQoqDelta: number | null
  ownershipYoyDelta: number | null
  reportPeriodPrice: number | null
  priceQoqDelta: number | null
  priceYoyDelta: number | null
  reportPeriodPriceDate: string
  reportPeriodPriceSource: string
  priceObservationType: string
  priceIsDerived: boolean
  constituentMedianReportPeriodReturnPct: number | null
  disclosedValueWeightedReportPeriodReturnPct: number | null
}

const tooltipCell = (value: number | null, text: string): string => `<td class="${trendClass(value)}">${escapeHtml(text)}</td>`

const continuityTooltip = (item: ContinuitySnapshot): string => {
  const provenance = item.priceIsDerived ? '<span class="provenance-tag">基准推导</span>' : ''
  const priceLabel = priceObservationLabel(item.priceObservationType)
  const priceEvidence = [item.reportPeriodPriceDate, item.reportPeriodPriceSource, item.priceObservationType].filter(Boolean).map(escapeHtml).join(' · ')
  const industryReturns = [
    ['行业收益中位数', item.constituentMedianReportPeriodReturnPct],
    ['前期披露市值加权（次）', item.disclosedValueWeightedReportPeriodReturnPct],
  ].filter((entry) => entry[1] !== null).map(([label, value]) => `<tr><th>${escapeHtml(String(label))}</th>${tooltipCell(Number(value), signedPercent(Number(value)))}<td>-</td><td>-</td></tr>`).join('')
  return `<table class="tooltip-matrix"><thead><tr><th>指标</th><th>当前</th><th>环比</th><th>同比</th></tr></thead><tbody><tr><th>广度</th>${tooltipCell(item.netBreadthProduct, signedMaybe(item.netBreadthProduct))}${tooltipCell(item.breadthQoqDelta, signedMaybe(item.breadthQoqDelta))}${tooltipCell(item.breadthYoyDelta, signedMaybe(item.breadthYoyDelta))}</tr><tr><th>严格净额</th>${tooltipCell(item.netCapitalFlowQfq, formatCurrencyYi(item.netCapitalFlowQfq))}${tooltipCell(item.netAmountQoqDelta, formatCurrencyYi(item.netAmountQoqDelta))}${tooltipCell(item.netAmountYoyDelta, formatCurrencyYi(item.netAmountYoyDelta))}</tr><tr><th>持有产品</th><td>${formatNumber(item.holderProductCount)}</td>${tooltipCell(item.holderQoqDelta, signedMaybe(item.holderQoqDelta))}${tooltipCell(item.holderYoyDelta, signedMaybe(item.holderYoyDelta))}</tr><tr><th>披露占比</th><td>${formatPercent(item.top10DisclosedSharesPctCirculatingShares)}</td>${tooltipCell(item.ownershipQoqDelta, signedPercent(item.ownershipQoqDelta))}${tooltipCell(item.ownershipYoyDelta, signedPercent(item.ownershipYoyDelta))}</tr>${industryReturns}<tr><th>${escapeHtml(priceLabel)} ${provenance}</th><td>${formatPrice(item.reportPeriodPrice)}</td>${tooltipCell(item.priceQoqDelta, signedPrice(item.priceQoqDelta))}${tooltipCell(item.priceYoyDelta, signedPrice(item.priceYoyDelta))}</tr></tbody></table>${priceEvidence ? `<div class="tooltip-source">${priceEvidence}</div>` : ''}`
}

const quadrantGroups = [
  { name: '广度+ / 净额+', color: chartPalette.positive, symbol: 'circle', matches: (row: QuadrantRow) => row.netBreadthProduct !== null && row.netBreadthProduct >= 0 && Number(row.netCapitalFlowQfq) >= 0 },
  { name: '广度- / 净额-', color: chartPalette.negative, symbol: 'rect', matches: (row: QuadrantRow) => row.netBreadthProduct !== null && row.netBreadthProduct < 0 && Number(row.netCapitalFlowQfq) < 0 },
  { name: '广度+ / 净额-', color: chartPalette.blue, symbol: 'diamond', matches: (row: QuadrantRow) => row.netBreadthProduct !== null && row.netBreadthProduct >= 0 && Number(row.netCapitalFlowQfq) < 0 },
  { name: '广度- / 净额+', color: chartPalette.amber, symbol: 'triangle', matches: (row: QuadrantRow) => row.netBreadthProduct !== null && row.netBreadthProduct < 0 && Number(row.netCapitalFlowQfq) >= 0 },
] as const

interface TooltipPoint {
  axisValueLabel?: string
  data?: { row?: QuadrantRow; metric?: TransitionMetric } | unknown
  marker?: string
  seriesName?: string
  value?: unknown
}

interface FocusTrajectory {
  row: QuadrantRow
  timeline: TransitionMetric[]
}

const pointRow = (point: TooltipPoint | undefined): QuadrantRow | undefined => {
  const data = point?.data
  if (!data || typeof data !== 'object' || !('row' in data)) return undefined
  return (data as { row?: QuadrantRow }).row
}

const pointMetric = (point: TooltipPoint | undefined): TransitionMetric | undefined => {
  const data = point?.data
  if (!data || typeof data !== 'object' || !('metric' in data)) return undefined
  return (data as { metric?: TransitionMetric }).metric
}

const quadrantOption = (rows: QuadrantRow[], focus?: FocusTrajectory): EChartsOption => {
  const chartRows = rows.filter((row) => row.netCapitalFlowQfq !== null)
  const trail = focus ? withDerivedContinuity(focus.timeline).filter((item) => item.netCapitalFlowQfq !== null).slice(-4) : []
  return {
    animationDuration: 240,
    animationDurationUpdate: 180,
    aria: { enabled: true, description: '当前报告期持仓动作四象限。横轴为增持产品数减去减持产品数，纵轴为连续前十大持股变化按公告日前复权价估算的严格可观测净额，气泡面积代表前十大披露持股占流通股本比例。焦点标的显示最近四期轨迹。' },
    legend: {
      data: quadrantGroups.map((group) => group.name),
      type: 'scroll',
      top: 4,
      left: 12,
      right: 12,
      itemWidth: 11,
      itemHeight: 9,
      itemGap: 16,
      textStyle: { color: chartPalette.muted, fontSize: 11 },
      pageTextStyle: { color: chartPalette.muted },
      pageIconColor: chartPalette.teal,
      pageIconInactiveColor: '#b9c7c2',
    },
    toolbox: {
      show: true,
      right: 18,
      top: 28,
      itemSize: 15,
      feature: {
        restore: { title: '还原缩放' },
      },
      iconStyle: { borderColor: chartPalette.muted, borderWidth: 1.2 },
      emphasis: { iconStyle: { borderColor: chartPalette.teal, borderWidth: 1.6 } },
    },
    dataZoom: [
      {
        id: 'quadrant-x-zoom',
        type: 'inside',
        xAxisIndex: [0],
        start: 0,
        end: 100,
        minSpan: 1,
        filterMode: 'none',
        zoomOnMouseWheel: true,
        moveOnMouseMove: true,
        moveOnMouseWheel: false,
        preventDefaultMouseMove: true,
        throttle: 30,
      },
      {
        id: 'quadrant-y-zoom',
        type: 'inside',
        yAxisIndex: [0],
        start: 0,
        end: 100,
        minSpan: 1,
        filterMode: 'none',
        zoomOnMouseWheel: true,
        moveOnMouseMove: true,
        moveOnMouseWheel: false,
        preventDefaultMouseMove: true,
        throttle: 30,
      },
    ],
    grid: { left: 64, right: 24, top: 56, bottom: 62, containLabel: false },
    tooltip: {
      trigger: 'item',
      confine: true,
      borderWidth: 1,
      borderColor: chartPalette.grid,
      backgroundColor: 'rgba(255, 255, 255, 0.98)',
      padding: 10,
      textStyle: { color: chartPalette.ink, fontSize: 12 },
      axisPointer: { type: 'cross' },
      formatter: (params) => {
        const point = (Array.isArray(params) ? params[0] : params) as unknown as TooltipPoint
        const row = pointRow(point)
        if (!row) return ''
        const metric = pointMetric(point)
        const code = row.name && row.id ? `<span>${escapeHtml(row.id)}</span>` : ''
        const industry = row.industry ? `<div>二级行业：${escapeHtml(row.industry)}</div>` : ''
        const snapshot = metric ?? row
        const period = metric?.period || row.period
        const coverage = snapshot.observableFlowCoverage === null ? '-' : formatPercent(snapshot.observableFlowCoverage, 0)
        return `<div class="chart-tooltip chart-tooltip-wide"><div class="chart-tooltip-title"><strong>${escapeHtml(row.name || row.id)}</strong>${code}${period ? `<span>${escapeHtml(formatPeriod(period))}</span>` : ''}</div>${industry}<div class="tooltip-summary">连续前十金额覆盖：${coverage}（${formatNumber(row.observableFlowProductCount)} / ${formatNumber(row.continuousTop10ProductCount)}）</div>${continuityTooltip(snapshot)}</div>`
      },
    },
    xAxis: {
      type: 'value',
      name: '产品广度（增持产品 - 减持产品）',
      nameLocation: 'middle',
      nameGap: 38,
      nameTextStyle: { color: chartPalette.muted, fontSize: 11 },
      axisLine: { lineStyle: { color: '#9aaca6' } },
      axisLabel: { color: chartPalette.muted, hideOverlap: true, formatter: (value: number) => signedNumber(value) },
      splitLine: { lineStyle: { color: chartPalette.grid } },
    },
    yAxis: {
      type: 'value',
      name: '可观测净增持金额（亿元）',
      nameLocation: 'middle',
      nameGap: 48,
      nameTextStyle: { color: chartPalette.muted, fontSize: 11 },
      axisLine: { lineStyle: { color: '#9aaca6' } },
      axisLabel: { color: chartPalette.muted, hideOverlap: true, formatter: (value: number) => signedNumber(value, 1) },
      splitLine: { lineStyle: { color: chartPalette.grid } },
    },
    series: [
      ...quadrantGroups.map((group, index) => ({
      name: group.name,
      type: 'scatter' as const,
      symbol: group.symbol,
      symbolSize: (value: unknown) => {
        const ownershipRatio = Array.isArray(value) ? Number(value[2]) : 0
        return Math.min(42, Math.max(7, 8 + Math.sqrt(Math.max(0, ownershipRatio)) * 80))
      },
      data: chartRows.filter(group.matches).sort((left, right) => (right.top10DisclosedSharesPctCirculatingShares ?? 0) - (left.top10DisclosedSharesPctCirculatingShares ?? 0)).map((row) => ({ value: [row.netBreadthProduct, Number(row.netCapitalFlowQfq) / 100_000_000, row.top10DisclosedSharesPctCirculatingShares ?? 0], row })),
      itemStyle: { color: group.color, opacity: 0.58, borderColor: '#ffffff', borderWidth: 0.7 },
      emphasis: { focus: 'self' as const, scale: 1.45, itemStyle: { opacity: 1, borderColor: chartPalette.ink, borderWidth: 1 } },
      progressive: 1200,
      progressiveThreshold: 1800,
      markLine: index === 0 ? {
        silent: true,
        symbol: 'none',
        label: { show: false },
        lineStyle: { color: '#8fa29b', type: 'dashed' as const, width: 1 },
        data: [{ xAxis: 0 }, { yAxis: 0 }],
      } : undefined,
      })),
      ...(trail.length > 1 && focus ? [{
        name: `${focus.row.name || focus.row.id}近四期`,
        type: 'line' as const,
        z: 8,
        symbol: 'circle',
        symbolSize: 7,
        data: trail.map((metric) => ({ value: [metric.netBreadthProduct, Number(metric.netCapitalFlowQfq) / 100_000_000], row: focus.row, metric })),
        lineStyle: { color: chartPalette.ink, width: 1.5, type: 'dashed' as const, opacity: 0.72 },
        itemStyle: { color: '#ffffff', borderColor: chartPalette.ink, borderWidth: 1.5 },
        label: { show: true, position: 'top' as const, color: chartPalette.ink, fontSize: 9, formatter: (params: unknown) => formatPeriod(pointMetric(params as TooltipPoint)?.period ?? '') },
        labelLayout: { hideOverlap: true },
        emphasis: { scale: 1.35 },
      }] : []),
    ],
  }
}

const industryBarOption = (rows: QuadrantRow[], countUnit: DashboardRoute['countUnit']): EChartsOption => {
  const ranked = [...rows].sort((left, right) => Math.abs(right.x ?? 0) - Math.abs(left.x ?? 0)).slice(0, 12).reverse()
  const unit = countUnitLabel(countUnit)
  return {
    animationDuration: 220,
    aria: { enabled: true, description: `二级行业净增减持发散图，正值为增持占优，负值为减持占优，口径为${unit}。` },
    legend: { top: 3, right: 16, itemWidth: 12, itemHeight: 8, itemGap: 14, textStyle: { color: chartPalette.muted, fontSize: 11 } },
    grid: { left: 116, right: 28, top: 42, bottom: 48 },
    tooltip: {
      trigger: 'axis',
      confine: true,
      axisPointer: { type: 'shadow' },
      borderWidth: 1,
      borderColor: chartPalette.grid,
      backgroundColor: 'rgba(255, 255, 255, 0.98)',
      textStyle: { color: chartPalette.ink, fontSize: 12 },
      formatter: (params) => {
        const points = (Array.isArray(params) ? params : [params]) as unknown as TooltipPoint[]
        const row = pointRow(points.find((point) => pointRow(point)))
        if (!row) return ''
        return `<div class="chart-tooltip chart-tooltip-wide"><div class="chart-tooltip-title"><strong>${escapeHtml(row.name || row.id)}</strong></div><div class="tooltip-summary">净增持${unit}：${signedMaybe(row.x)}；增持 / 减持：${formatNumber(row.addCount)} / ${formatNumber(row.reduceCount)}</div>${continuityTooltip(row)}</div>`
      },
    },
    xAxis: {
      type: 'value',
      name: `净增持${unit}`,
      nameLocation: 'middle',
      nameGap: 32,
      nameTextStyle: { color: chartPalette.muted, fontSize: 11 },
      splitLine: { lineStyle: { color: chartPalette.grid } },
      axisLabel: { color: chartPalette.muted, formatter: (value: number) => signedNumber(value) },
    },
    yAxis: { type: 'category', data: ranked.map((row) => row.name || row.id), axisLabel: { color: chartPalette.ink, width: 98, overflow: 'truncate' }, axisTick: { show: false }, axisLine: { show: false } },
    series: [
      {
        name: '净增持',
        type: 'bar',
        stack: '净动作',
        barMaxWidth: 18,
        data: ranked.map((row) => (row.x !== null && row.x >= 0 ? { value: row.x, row } : null)),
        itemStyle: { color: chartPalette.positive },
        emphasis: { focus: 'series' },
        markLine: { silent: true, symbol: 'none', label: { show: false }, lineStyle: { color: '#8fa29b', width: 1 }, data: [{ xAxis: 0 }] },
      },
      {
        name: '净减持',
        type: 'bar',
        stack: '净动作',
        barMaxWidth: 18,
        data: ranked.map((row) => (row.x !== null && row.x < 0 ? { value: row.x, row } : null)),
        itemStyle: { color: chartPalette.negative },
        emphasis: { focus: 'series' },
      },
    ],
  }
}

const actionBarOption = (timeline: TransitionMetric[], countUnit: DashboardRoute['countUnit'], exitPolicy: ExitInterpretationPolicy): EChartsOption => {
  const unit = countUnitLabel(countUnit)
  const ordered = withDerivedContinuity(timeline)
  const exitData = ordered.map((item) => (isGuardedExitPeriod(item.period, exitPolicy) || item.exitedCount === null ? null : -item.exitedCount))
  return {
    animationDuration: 240,
    aria: { enabled: true, description: `按报告期展示持仓动作。正号新进和增持位于零线上方；负号减持和可解释的退出位于零线下方。计数口径为${unit}。${exitPolicy.guarded ? '2026Q2退出数据暂不展示。' : ''}` },
    grid: { left: 58, right: 22, top: 48, bottom: 52 },
    tooltip: {
      trigger: 'axis',
      confine: true,
      axisPointer: { type: 'shadow' },
      borderWidth: 1,
      borderColor: chartPalette.grid,
      backgroundColor: 'rgba(255, 255, 255, 0.98)',
      textStyle: { color: chartPalette.ink, fontSize: 12 },
      formatter: (params) => {
        const points = ((Array.isArray(params) ? params : [params]) as unknown as TooltipPoint[]).filter((point) => point.value !== null && point.value !== undefined)
        const period = escapeHtml(points[0]?.axisValueLabel ?? '-')
        const lines = points.map((point) => {
          const value = Number(point.value ?? 0)
          return `${point.marker ?? ''}${escapeHtml(point.seriesName ?? '')}：${signedNumber(value)}`
        }).join('<br/>')
        return `<div class="chart-tooltip"><div class="chart-tooltip-title"><strong>${period}</strong></div>${lines}</div>`
      },
    },
    legend: { type: 'scroll', top: 3, left: 12, right: 12, textStyle: { color: chartPalette.muted, fontSize: 11 }, itemWidth: 12, itemHeight: 8, itemGap: 14 },
    xAxis: { type: 'category', data: ordered.map((item) => formatPeriod(item.period)), axisLabel: { color: chartPalette.muted, rotate: ordered.length > 6 ? 30 : 0, hideOverlap: true }, axisLine: { lineStyle: { color: '#9aaca6' } } },
    yAxis: { type: 'value', name: unit, nameLocation: 'middle', nameGap: 42, nameTextStyle: { color: chartPalette.muted, fontSize: 10 }, axisLabel: { color: chartPalette.muted, formatter: (value: number) => signedNumber(value) }, splitLine: { lineStyle: { color: chartPalette.grid } } },
    series: [
      { name: '+ 新进前十', type: 'bar', stack: '动作', barMaxWidth: 24, itemStyle: { color: chartPalette.positiveDark }, data: ordered.map((item) => item.enteredCount) },
      { name: '+ 增持', type: 'bar', stack: '动作', barMaxWidth: 24, itemStyle: { color: chartPalette.positiveSoft }, data: ordered.map((item) => item.addCount) },
      { name: '- 减持', type: 'bar', stack: '动作', barMaxWidth: 24, itemStyle: { color: chartPalette.negativeSoft }, data: ordered.map((item) => (item.reduceCount === null ? null : -item.reduceCount)) },
      { name: '- 退出前十', type: 'bar', stack: '动作', barMaxWidth: 24, itemStyle: { color: chartPalette.negativeDark }, data: exitData },
    ],
  }
}

const flowStrengthOption = (timeline: TransitionMetric[], exitPolicy: ExitInterpretationPolicy): EChartsOption => {
  const ordered = withDerivedContinuity(timeline)
  const labels = ordered.map((item) => formatPeriod(item.period))
  const strengthPoint = (value: number | null, metric: TransitionMetric) => ({
    value,
    metric,
    itemStyle: { color: value === null || value === 0 ? chartPalette.muted : value > 0 ? chartPalette.positive : chartPalette.negative },
  })
  return {
    animationDuration: 240,
    aria: { enabled: true, description: '上方为仅连续前十大产品计入的严格可观测净额；下方为固定负一到正一范围的广度强度与金额强度。正值为红色，负值为绿色。' },
    legend: { top: 3, left: 12, right: 12, itemWidth: 12, itemHeight: 8, textStyle: { color: chartPalette.muted, fontSize: 11 } },
    grid: [
      { left: 62, right: 22, top: 46, height: '38%' },
      { left: 62, right: 22, top: '62%', height: '23%' },
    ],
    tooltip: {
      trigger: 'axis',
      confine: true,
      axisPointer: { type: 'cross' },
      borderColor: chartPalette.grid,
      backgroundColor: 'rgba(255,255,255,0.98)',
      textStyle: { color: chartPalette.ink, fontSize: 12 },
      formatter: (params) => {
        const points = (Array.isArray(params) ? params : [params]) as unknown as TooltipPoint[]
        const metric = pointMetric(points.find((point) => pointMetric(point)))
        if (!metric) return ''
        const grossDelta = metric.grossAmountQoqDelta === null && metric.grossAmountYoyDelta === null ? '' : `<div class="tooltip-secondary">总动作金额变化：环比 ${formatCurrencyYi(metric.grossAmountQoqDelta)} · 同比 ${formatCurrencyYi(metric.grossAmountYoyDelta)}</div>`
        const migration = metric.migrationStrength === null || isGuardedExitPeriod(metric.period, exitPolicy) ? '' : `<div>迁移强度：${signedMaybe(metric.migrationStrength, 2)}</div>`
        return `<div class="chart-tooltip"><div class="chart-tooltip-title"><strong>${escapeHtml(formatPeriod(metric.period))}</strong></div><div>严格净额：${formatCurrencyYi(metric.netCapitalFlowQfq)}</div><div>广度强度：${signedMaybe(metric.breadthStrength, 2)}</div><div>金额强度：${signedMaybe(metric.amountStrength, 2)}</div>${migration}${grossDelta}</div>`
      },
    },
    xAxis: [
      { type: 'category', gridIndex: 0, data: labels, axisLabel: { show: false }, axisTick: { show: false }, axisLine: { lineStyle: { color: '#9aaca6' } } },
      { type: 'category', gridIndex: 1, data: labels, axisLabel: { color: chartPalette.muted, rotate: ordered.length > 6 ? 30 : 0, hideOverlap: true }, axisLine: { lineStyle: { color: '#9aaca6' } } },
    ],
    yAxis: [
      { type: 'value', gridIndex: 0, name: '亿元', nameLocation: 'middle', nameGap: 44, nameTextStyle: { color: chartPalette.muted, fontSize: 10 }, axisLabel: { color: chartPalette.muted, formatter: (value: number) => signedNumber(value, 1) }, splitLine: { lineStyle: { color: chartPalette.grid } } },
      { type: 'value', gridIndex: 1, name: '强度', nameLocation: 'middle', nameGap: 42, nameTextStyle: { color: chartPalette.muted, fontSize: 10 }, min: -1, max: 1, interval: 1, axisLabel: { color: chartPalette.muted, formatter: (value: number) => signedNumber(value, 0) }, splitLine: { lineStyle: { color: chartPalette.grid } } },
    ],
    series: [
      {
        name: '严格可观测净额',
        type: 'bar',
        xAxisIndex: 0,
        yAxisIndex: 0,
        barMaxWidth: 24,
        data: ordered.map((metric) => ({ value: metric.netCapitalFlowQfq === null ? null : metric.netCapitalFlowQfq / 100_000_000, metric, itemStyle: { color: metric.netCapitalFlowQfq === null || metric.netCapitalFlowQfq === 0 ? chartPalette.muted : metric.netCapitalFlowQfq > 0 ? chartPalette.positive : chartPalette.negative } })),
      },
      { name: '广度强度', type: 'line', xAxisIndex: 1, yAxisIndex: 1, symbol: 'circle', symbolSize: 7, connectNulls: false, lineStyle: { color: chartPalette.amber, width: 2 }, data: ordered.map((metric) => strengthPoint(metric.breadthStrength, metric)) },
      { name: '金额强度', type: 'line', xAxisIndex: 1, yAxisIndex: 1, symbol: 'diamond', symbolSize: 7, connectNulls: false, lineStyle: { color: chartPalette.blue, width: 2 }, data: ordered.map((metric) => strengthPoint(metric.amountStrength, metric)) },
    ],
  }
}

const priceReturnOption = (timeline: TransitionMetric[], industryMode = false): EChartsOption => {
  const ordered = withDerivedContinuity(timeline)
  const labels = ordered.map((item) => formatPeriod(item.period))
  const baseline = ordered.find((item) => item.reportPeriodPrice !== null && item.reportPeriodPrice > 0)?.reportPeriodPrice ?? null
  const hasPriceIndex = baseline !== null
  const isReportPeriodPrice = (item: TransitionMetric) => /report_period|quarter_end/i.test(item.priceObservationType)
  const isAnnouncementPrice = (item: TransitionMetric) => /announcement|disclosure_implied/i.test(item.priceObservationType)
  const observedPriceReturns = ordered.map((item, index) => {
    const previous = ordered[index - 1]?.reportPeriodPrice ?? null
    return item.reportPeriodPrice !== null && previous !== null && previous !== 0 ? item.reportPeriodPrice / previous - 1 : null
  })
  const genericReportPeriodReturns = ordered.map((item, index) => item.reportPeriodReturnPct ?? (
    isReportPeriodPrice(item) && ordered[index - 1] && isReportPeriodPrice(ordered[index - 1]) ? observedPriceReturns[index] : null
  ))
  const reportPeriodReturns = ordered.map((item, index) => industryMode
    ? item.constituentMedianReportPeriodReturnPct ?? genericReportPeriodReturns[index]
    : genericReportPeriodReturns[index])
  const weightedReportPeriodReturns = ordered.map((item) => item.disclosedValueWeightedReportPeriodReturnPct)
  const announcementReturns = ordered.map((item, index) => item.announcementIntervalReturnPct ?? (
    isAnnouncementPrice(item) && ordered[index - 1] && isAnnouncementPrice(ordered[index - 1]) ? observedPriceReturns[index] : null
  ))
  const signedReturnPoint = (value: number | null, metric: TransitionMetric, tone: 'normal' | 'soft' | 'dark') => {
    const positive = tone === 'soft' ? chartPalette.positiveSoft : tone === 'dark' ? chartPalette.positiveDark : chartPalette.positive
    const negative = tone === 'soft' ? chartPalette.negativeSoft : tone === 'dark' ? chartPalette.negativeDark : chartPalette.negative
    return { value, metric, itemStyle: { color: value === null || value === 0 ? chartPalette.muted : value > 0 ? positive : negative } }
  }
  return {
    animationDuration: 240,
    aria: { enabled: true, description: `${hasPriceIndex ? '上方为首个可用观测期等于一百的价格指数' : industryMode ? '上方为行业成分股报告期收益中位数' : '上方为可用收益变动'}；下方单独展示${industryMode ? '收益中位数和前期披露市值加权收益' : '报告期收益、同比收益和当前公告快照相对上一报告公告快照的区间收益'}。正收益为红色，负收益为绿色。` },
    legend: { top: 3, left: 12, right: 12, type: 'scroll', itemWidth: 12, itemHeight: 8, textStyle: { color: chartPalette.muted, fontSize: 11 } },
    grid: [
      { left: 62, right: 22, top: 48, height: '34%' },
      { left: 62, right: 22, top: '57%', height: '28%' },
    ],
    tooltip: {
      trigger: 'axis',
      confine: true,
      axisPointer: { type: 'cross' },
      borderColor: chartPalette.grid,
      backgroundColor: 'rgba(255,255,255,0.98)',
      textStyle: { color: chartPalette.ink, fontSize: 12 },
      formatter: (params) => {
        const points = (Array.isArray(params) ? params : [params]) as unknown as TooltipPoint[]
        const metric = pointMetric(points.find((point) => pointMetric(point)))
        if (!metric) return ''
        const source = [metric.reportPeriodPriceDate, metric.reportPeriodPriceSource, metric.priceObservationType].filter(Boolean).map(escapeHtml).join(' · ')
        const provenance = metric.priceIsDerived ? '<span class="provenance-tag">基准推导</span>' : ''
        const index = ordered.findIndex((item) => item.period === metric.period)
        const reportLines = industryMode
          ? `<div>成分股报告期收益中位数：${signedPercent(reportPeriodReturns[index] ?? null)}</div><div>前期披露市值加权收益（次）：${signedPercent(weightedReportPeriodReturns[index] ?? null)}</div>`
          : `<div>报告期收益：${signedPercent(reportPeriodReturns[index] ?? null)}</div>`
        return `<div class="chart-tooltip"><div class="chart-tooltip-title"><strong>${escapeHtml(formatPeriod(metric.period))}</strong>${provenance}</div><div>${escapeHtml(priceObservationLabel(metric.priceObservationType))}：${formatPrice(metric.reportPeriodPrice)}</div>${reportLines}<div>报告期同比收益：${signedPercent(metric.reportPeriodYoyReturnPct)}</div><div>公告快照区间收益：${signedPercent(announcementReturns[index] ?? null)}</div>${source ? `<div class="tooltip-source">${source}</div>` : ''}</div>`
      },
    },
    xAxis: [
      { type: 'category', gridIndex: 0, data: labels, axisLabel: { show: false }, axisTick: { show: false }, axisLine: { lineStyle: { color: '#9aaca6' } } },
      { type: 'category', gridIndex: 1, data: labels, axisLabel: { color: chartPalette.muted, rotate: ordered.length > 6 ? 30 : 0, hideOverlap: true }, axisLine: { lineStyle: { color: '#9aaca6' } } },
    ],
    yAxis: [
      { type: 'value', gridIndex: 0, name: hasPriceIndex ? '指数' : '收益%', nameLocation: 'middle', nameGap: 42, nameTextStyle: { color: chartPalette.muted, fontSize: 10 }, scale: true, axisLabel: { color: chartPalette.muted, formatter: (value: number) => hasPriceIndex ? formatNumber(value, 0) : signedPercent(value, 0) }, splitLine: { lineStyle: { color: chartPalette.grid } } },
      { type: 'value', gridIndex: 1, name: '收益%', nameLocation: 'middle', nameGap: 42, nameTextStyle: { color: chartPalette.muted, fontSize: 10 }, axisLabel: { color: chartPalette.muted, formatter: (value: number) => signedPercent(value, 0) }, splitLine: { lineStyle: { color: chartPalette.grid } } },
    ],
    series: [
      {
        name: hasPriceIndex ? '观测价格指数' : industryMode ? '成分股收益中位数' : '收益变动',
        type: 'line',
        xAxisIndex: 0,
        yAxisIndex: 0,
        symbol: 'circle',
        symbolSize: 7,
        connectNulls: false,
        lineStyle: { color: chartPalette.blue, width: 2 },
        itemStyle: { color: chartPalette.blue },
        data: ordered.map((metric, index) => ({ value: hasPriceIndex && metric.reportPeriodPrice !== null && baseline !== null ? metric.reportPeriodPrice / baseline * 100 : reportPeriodReturns[index] ?? announcementReturns[index], metric })),
      },
      { name: industryMode ? '成分股收益中位数' : '报告期收益', type: 'bar', xAxisIndex: 1, yAxisIndex: 1, barMaxWidth: 18, data: ordered.map((metric, index) => signedReturnPoint(reportPeriodReturns[index], metric, 'normal')) },
      ...(industryMode ? [{ name: '前期披露市值加权收益', type: 'bar' as const, xAxisIndex: 1, yAxisIndex: 1, barMaxWidth: 18, data: ordered.map((metric, index) => signedReturnPoint(weightedReportPeriodReturns[index], metric, 'soft')) }] : []),
      { name: '报告期同比收益', type: 'bar', xAxisIndex: 1, yAxisIndex: 1, barMaxWidth: 18, data: ordered.map((metric) => signedReturnPoint(metric.reportPeriodYoyReturnPct, metric, 'soft')) },
      { name: '公告快照区间收益', type: 'bar', xAxisIndex: 1, yAxisIndex: 1, barMaxWidth: 18, data: ordered.map((metric, index) => signedReturnPoint(announcementReturns[index], metric, 'dark')) },
    ],
  }
}

const heatmapOption = (timeline: TransitionMetric[], exitPolicy: ExitInterpretationPolicy): EChartsOption => {
  const actionNames = ['新进前十', '增持', '减持', '退出前十']
  const values = timeline.flatMap((item, index) => [
    [index, 0, item.enteredCount],
    [index, 1, item.addCount],
    [index, 2, item.reduceCount],
    ...(isGuardedExitPeriod(item.period, exitPolicy) ? [] : [[index, 3, item.exitedCount]]),
  ])
  const max = Math.max(1, ...values.map((item) => Number(item[2])))
  return {
    animationDuration: 220,
    aria: { enabled: true, description: `按报告期展示新进前十、增持、减持和可解释退出前十动作数的热力图。${exitPolicy.guarded ? '2026Q2退出数据暂不展示。' : ''}` },
    grid: { left: 92, right: 24, top: 18, bottom: 52 },
    tooltip: { position: 'top', confine: true, borderColor: chartPalette.grid, backgroundColor: 'rgba(255, 255, 255, 0.98)', textStyle: { color: chartPalette.ink, fontSize: 12 }, formatter: (params) => {
      const value = (params as unknown as { value?: unknown[] }).value ?? []
      return `<div class="chart-tooltip"><div class="chart-tooltip-title"><strong>${escapeHtml(formatPeriod(timeline[Number(value[0])]?.period ?? ''))}</strong></div>${escapeHtml(actionNames[Number(value[1])] ?? '-')}：${formatNumber(Number(value[2]))}</div>`
    } },
    xAxis: { type: 'category', data: timeline.map((item) => formatPeriod(item.period)), splitArea: { show: true }, axisLabel: { color: chartPalette.muted, rotate: timeline.length > 6 ? 30 : 0 } },
    yAxis: { type: 'category', data: actionNames, splitArea: { show: true }, axisLabel: { color: chartPalette.ink } },
    visualMap: { min: 0, max, orient: 'horizontal', left: 'center', bottom: 0, calculable: false, inRange: { color: ['#eaf2ef', '#8fb9ad', chartPalette.teal] }, textStyle: { color: chartPalette.muted } },
    series: [{ type: 'heatmap', data: values, label: { show: true, color: chartPalette.ink, formatter: (params) => formatNumber(Number((params as unknown as { value?: unknown[] }).value?.[2] ?? 0)) }, itemStyle: { borderColor: '#ffffff', borderWidth: 2 } }],
  }
}

const chartDefinition = (items: Array<{ label: string; value: string }>) => <div className="chart-definition" aria-label="图表口径">
  {items.map((item) => <span key={item.label}><b>{item.label}</b>{item.value}</span>)}
</div>

const chartEmpty = (message: string) => <div className="chart-state" role="status"><Database size={19} /><span>{message}</span></div>

const ExitGuardNotice = ({ policy }: { policy: ExitInterpretationPolicy }) => policy.guarded ? <div className="exit-guard" role="note" tabIndex={0} title={policy.tooltip} aria-label={policy.tooltip}>
  <LockKeyhole size={14} aria-hidden="true" /><strong>{quarterLabel(policy.period)} 退出暂不解读</strong><Info size={13} aria-hidden="true" />
</div> : null

const isExitAction = (action: string): boolean => ['exit', 'exited_top10'].includes(action.toLowerCase())

const visibleFundRows = (detail: EntityDetail | null | undefined, policy: ExitInterpretationPolicy) => (
  (detail?.funds ?? []).filter((item) => !(isGuardedExitPeriod(item.reportPeriod, policy) && isExitAction(item.action)))
)

const verificationLabel = (status: string): string => {
  const labels: Record<string, string> = {
    verified: '已核验',
    passed: '已核验',
    complete: '已核验',
    pending: '待核验',
    partial: '部分核验',
    failed: '核验未通过',
    unavailable: '不可核验',
    not_available: '不可核验',
  }
  return labels[status.toLowerCase()] ?? (status || '-')
}

const gradeText = (grade: string): string => grade || '-'

const DetailQualityStrip = ({ detail }: { detail: EntityDetail | null | undefined }) => <div className="quality-strip" aria-label="质量与核验状态">
  <span><b>持仓质量</b>{gradeText(detail?.holdingQualityGrade ?? detail?.quality ?? '')}</span>
  <span><b>估值质量</b>{gradeText(detail?.valuationQualityGrade ?? '')}</span>
  <span><b>分析就绪</b>{gradeText(detail?.analysisReadyGrade ?? '')}</span>
  <span><b>F10 核验</b>{verificationLabel(detail?.verificationStatus ?? '')}</span>
</div>

const ContinuityTable = ({ timeline }: { timeline: TransitionMetric[] }) => {
  const current = withDerivedContinuity(timeline).at(-1)
  if (!current) return chartEmpty('暂无连续性数据')
  const trendCellNode = (value: number | null, content: string) => <td className={trendClass(value)}>{content}</td>
  const priceEvidence = [current.reportPeriodPriceDate, current.reportPeriodPriceSource, current.priceObservationType].filter(Boolean).join(' · ')
  const priceLabel = priceObservationLabel(current.priceObservationType)
  return <div className="table-scroll continuity-scroll"><table className="continuity-table" aria-label="当前环比同比连续性指标">
    <thead><tr><th>指标</th><th>当前</th><th>环比</th><th>同比</th></tr></thead>
    <tbody>
      <tr><th>产品广度</th>{trendCellNode(current.netBreadthProduct, signedMaybe(current.netBreadthProduct))}{trendCellNode(current.breadthQoqDelta, signedMaybe(current.breadthQoqDelta))}{trendCellNode(current.breadthYoyDelta, signedMaybe(current.breadthYoyDelta))}</tr>
      <tr><th>严格可观测净额</th>{trendCellNode(current.netCapitalFlowQfq, formatCurrencyYi(current.netCapitalFlowQfq))}{trendCellNode(current.netAmountQoqDelta, formatCurrencyYi(current.netAmountQoqDelta))}{trendCellNode(current.netAmountYoyDelta, formatCurrencyYi(current.netAmountYoyDelta))}</tr>
      <tr><th>持有产品数</th><td>{formatNumber(current.holderProductCount)}</td>{trendCellNode(current.holderQoqDelta, signedMaybe(current.holderQoqDelta))}{trendCellNode(current.holderYoyDelta, signedMaybe(current.holderYoyDelta))}</tr>
      <tr><th>披露持股占流通股本</th><td>{formatPercent(current.top10DisclosedSharesPctCirculatingShares)}</td>{trendCellNode(current.ownershipQoqDelta, signedPercent(current.ownershipQoqDelta))}{trendCellNode(current.ownershipYoyDelta, signedPercent(current.ownershipYoyDelta))}</tr>
      {current.constituentMedianReportPeriodReturnPct !== null && <tr><th>行业报告期收益中位数</th>{trendCellNode(current.constituentMedianReportPeriodReturnPct, signedPercent(current.constituentMedianReportPeriodReturnPct))}<td>-</td><td>-</td></tr>}
      {current.disclosedValueWeightedReportPeriodReturnPct !== null && <tr><th>前期披露市值加权收益（次）</th>{trendCellNode(current.disclosedValueWeightedReportPeriodReturnPct, signedPercent(current.disclosedValueWeightedReportPeriodReturnPct))}<td>-</td><td>-</td></tr>}
      <tr><th>{priceLabel}</th><td><span className="cell-with-tag">{formatPrice(current.reportPeriodPrice)}{current.priceIsDerived && <span className="provenance-tag">基准推导</span>}</span>{priceEvidence && <small title={priceEvidence}>{priceEvidence}</small>}</td>{trendCellNode(current.priceQoqDelta, signedPrice(current.priceQoqDelta))}{trendCellNode(current.priceYoyDelta, signedPrice(current.priceYoyDelta))}</tr>
    </tbody>
  </table></div>
}

interface TimeViewsProps {
  detail: EntityDetail | null
  route: DashboardRoute
  actionTitle: string
  exitPolicy: ExitInterpretationPolicy
  hideActionBar?: boolean
}

const CoordinatedTimeViews = ({ detail, route, actionTitle, exitPolicy, hideActionBar = false }: TimeViewsProps) => {
  const timeline = detail?.timeline ?? []
  const industryMode = route.view === 'industry'
  const hasPriceEvidence = timeline.some((item) => item.reportPeriodPrice !== null || item.reportPeriodReturnPct !== null || item.reportPeriodYoyReturnPct !== null || item.announcementIntervalReturnPct !== null || item.constituentMedianReportPeriodReturnPct !== null || item.disclosedValueWeightedReportPeriodReturnPct !== null)
  return <>
    {!hideActionBar && <section className="panel">
      {panelHeading(actionTitle, timeline.length ? `${formatNumber(timeline.length)} 个报告期` : undefined)}
      <DetailQualityStrip detail={detail} />
      <ExitGuardNotice policy={exitPolicy} />
      {chartDefinition([{ label: '方向', value: exitPolicy.guarded ? '红色 + 新进/增持在上；绿色 - 减持在下；Q2退出隐藏' : '红色 + 新进/增持在上；绿色 - 减持/退出在下' }, { label: '口径', value: countUnitLabel(route.countUnit) }])}
      {timeline.length ? <Chart className="timeline-chart" ariaLabel={`${detail?.name || ''}季度持仓动作图`} option={actionBarOption(timeline, route.countUnit, exitPolicy)} /> : chartEmpty('暂无季度动作数据')}
    </section>}
    <section className="panel continuity-panel">
      {panelHeading('连续性对比', timeline.length ? formatPeriod(withDerivedContinuity(timeline).at(-1)?.period ?? '') : undefined)}
      <ContinuityTable timeline={timeline} />
    </section>
    <section className="panel">
      {panelHeading('严格净额与强度', '强度范围 -1 至 +1')}
      {timeline.length ? <Chart className="flow-strength-chart" ariaLabel={`${detail?.name || ''}严格净额与强度时间图`} option={flowStrengthOption(timeline, exitPolicy)} /> : chartEmpty('暂无净额与强度数据')}
    </section>
    <section className="panel">
      {panelHeading('价格与收益', industryMode ? '中位数为主 · 前期披露市值加权为辅' : '价格、报告期、公告快照分面')}
      {timeline.length && hasPriceEvidence ? <Chart className="price-return-chart" ariaLabel={`${detail?.name || ''}价格与收益时间图`} option={priceReturnOption(timeline, industryMode)} /> : chartEmpty('暂无价格与收益证据')}
    </section>
  </>
}

const watchReasonLabels: Record<string, string> = {
  quality_grade_ok: '质量为 A/B',
  quality_grade_not_A_or_B: '质量非 A/B',
  x_product_ok: '净增持为正',
  x_product_not_positive: '净增持未转正',
  y_product_ok: '净新进为正',
  y_product_not_positive: '净新进未转正',
  net_observed_capital_flow_qfq_ok: '可观测净增持金额为正',
  net_observed_capital_flow_qfq_not_positive: '可观测净增持金额未转正',
  holder_product_count_ok: '持有产品数不少于 5',
  holder_product_count_below_5: '持有产品数少于 5',
  recent_4_positive_period_count_ok: '近四期至少三期正向',
  recent_4_positive_period_count_below_3: '近四期正向不足三期',
}

const reasonList = (reason: string) => {
  if (!reason) return '-'
  const tokens = reason.split(/[;；]+/).map((token) => token.trim()).filter(Boolean)
  return <div className="reason-list" title={reason}>{tokens.map((token, index) => <span key={`${token}-${index}`} title={token}>{watchReasonLabels[token] ?? token}</span>)}</div>
}

interface OverviewProps {
  stockResource: Resource<QuadrantRow[]>
  industryResource: Resource<QuadrantRow[]>
  route: DashboardRoute
  onOpenStock: (row: QuadrantRow) => void
  onOpenIndustry: (row: QuadrantRow) => void
  onRetry: () => void
}

const OverviewView = ({ stockResource, industryResource, route, onOpenStock, onOpenIndustry, onRetry }: OverviewProps) => {
  const stocks = useMemo(() => visibleRows(stockResource.data ?? [], route), [stockResource.data, route])
  const industries = useMemo(() => visibleRows(industryResource.data ?? [], route, false), [industryResource.data, route])
  const [hoveredStock, setHoveredStock] = useState('')
  const selectedRow = stocks.find((row) => `${row.id} ${row.name}`.toLowerCase().includes(route.stock.trim().toLowerCase()) && Boolean(route.stock.trim()))
  const focusId = hoveredStock || selectedRow?.id || ''
  const focusDetail = useResource(Boolean(focusId), `overview-trail:${focusId}:${route.period}`, () => api.getStock(focusId, { ...apiFilters(route), countUnit: 'product' }))
  const focusRow = stocks.find((row) => row.id === focusId)
  const focusTrajectory = useMemo(
    () => (focusRow && focusDetail.data ? { row: focusRow, timeline: focusDetail.data.timeline } : undefined),
    [focusRow, focusDetail.data],
  )
  const observableStocks = useMemo(() => stocks.filter((row) => row.netCapitalFlowQfq !== null), [stocks])
  const quadrantChartOption = useMemo(() => quadrantOption(observableStocks, focusTrajectory), [observableStocks, focusTrajectory])
  const industryChartOption = useMemo(() => industryBarOption(industries, route.countUnit), [industries, route.countUnit])
  const positiveStocks = observableStocks.filter((row) => row.netBreadthProduct !== null && row.netBreadthProduct > 0 && Number(row.netCapitalFlowQfq) > 0).length
  const netCapitalFlow = observableStocks.reduce((total, row) => total + Number(row.netCapitalFlowQfq), 0)
  const ownershipCovered = stocks.filter((row) => row.top10DisclosedSharesPctCirculatingShares !== null).length
  const unit = countUnitLabel(route.countUnit)
  const quadrantInteractionKey = JSON.stringify({
    period: route.period,
    countUnit: route.countUnit,
    stock: route.stock,
    industry: route.industry,
    concept: route.concept,
    quality: route.quality,
    minFundCount: route.minFundCount,
    watchPoolOnly: route.watchPoolOnly,
    minPositiveStreak: route.minPositiveStreak,
    qoqDirection: route.qoqDirection,
    yoyDirection: route.yoyDirection,
    amountCoverage: route.amountCoverage,
  })
  const onChartClick = (event: ChartClick) => {
    const row = (event.data as { row?: QuadrantRow } | undefined)?.row
    if (row) onOpenStock(row)
  }
  const onIndustryClick = (event: ChartClick) => {
    const row = (event.data as { row?: QuadrantRow } | undefined)?.row
    if (row) onOpenIndustry(row)
  }
  return <>
    {stockResource.status === 'success' && <section className="metric-grid" aria-label="全景指标">
      <div className="metric metric-coverage"><span>覆盖个股</span><strong>{formatNumber(stocks.length)}</strong></div>
      <div className="metric metric-positive"><span>家数与金额双正</span><strong>{formatNumber(positiveStocks)}</strong></div>
      <div className="metric metric-entry"><span>可观测净增持金额</span><strong>{formatCurrencyYi(netCapitalFlow)}</strong></div>
      <div className="metric metric-reduce"><span>持股比例覆盖</span><strong>{formatNumber(ownershipCovered)} / {formatNumber(stocks.length)}</strong></div>
    </section>}
    <StatePanel resource={stockResource} title="持仓动作象限" onRetry={onRetry}>
      <section className="panel">
        {panelHeading('持仓动作象限', `${formatNumber(observableStocks.length)} / ${formatNumber(stocks.length)} 个股金额可观测${focusRow ? ` · ${focusRow.name || focusRow.id}近四期` : ''}`)}
        {chartDefinition([
          { label: '横轴', value: '增持产品数 - 减持产品数' },
          { label: '纵轴', value: '连续前十大股数变化 × 各基金公告日前复权价；上为净流入，下为净流出' },
          { label: '气泡', value: '当前前十大披露持股数 ÷ 最新公告日流通股本' },
          { label: '边界', value: '新进/退出前十仅保留家数，不估算金额' },
        ])}
        {observableStocks.length ? <Chart className="quadrant-chart" ariaLabel="当前报告期产品广度与严格可观测净额四象限散点图，支持鼠标滚轮缩放" interactionKey={quadrantInteractionKey} resetZoomOnDoubleClick option={quadrantChartOption} onClick={onChartClick} onHover={(event) => {
          const row = (event.data as { row?: QuadrantRow } | undefined)?.row
          if (row?.id && row.id !== hoveredStock) setHoveredStock(row.id)
        }} onLeave={() => setHoveredStock('')} /> : chartEmpty('当前筛选无金额可观测个股')}
      </section>
    </StatePanel>
    <StatePanel resource={industryResource} title="行业分歧" onRetry={onRetry}>
      <section className="panel">
        {panelHeading('行业分歧', `${formatNumber(industries.length)} 个二级行业`)}
        {chartDefinition([{ label: '横轴', value: `净增持${unit}；正值为增持占优，负值为减持占优` }])}
        {industries.length ? <Chart className="industry-chart" ariaLabel="二级行业净增减持发散图" option={industryChartOption} onClick={onIndustryClick} /> : chartEmpty('当前筛选无可视化行业')}
      </section>
    </StatePanel>
  </>
}

interface IndustryProps {
  rowsResource: Resource<QuadrantRow[]>
  detailResource: Resource<EntityDetail>
  constituentsResource: Resource<QuadrantRow[]>
  route: DashboardRoute
  exitPolicy: ExitInterpretationPolicy
  onOpenIndustry: (row: QuadrantRow) => void
  onOpenStock: (row: QuadrantRow) => void
  onRetry: () => void
}

const IndustryView = ({ rowsResource, detailResource, constituentsResource, route, exitPolicy, onOpenIndustry, onOpenStock, onRetry }: IndustryProps) => {
  const rows = visibleRows(rowsResource.data ?? [], route, false)
  const constituents = visibleRows(constituentsResource.data ?? [], route, false)
  const detail = detailResource.data
  const unit = countUnitLabel(route.countUnit)
  return <>
    <StatePanel resource={rowsResource} title="二级行业" onRetry={onRetry}>
      <section className="panel">
        {panelHeading('二级行业分歧', `${formatNumber(rows.length)} 个行业`)}
        {chartDefinition([{ label: '横轴', value: `净增持${unit}；正值为增持占优，负值为减持占优` }])}
        {rows.length ? <Chart className="industry-chart" ariaLabel="二级行业净增减持发散图" option={industryBarOption(rows, route.countUnit)} onClick={(event) => {
          const row = (event.data as { row?: QuadrantRow } | undefined)?.row
          if (row) onOpenIndustry(row)
        }} /> : chartEmpty('当前筛选无可视化行业')}
      </section>
    </StatePanel>
    {!route.industry && <section className="panel state-panel"><Building2 size={20} /><div className="state-copy"><strong>行业季度热图</strong><span>未选择二级行业</span></div></section>}
    {route.industry && <StatePanel resource={detailResource} title="行业季度热图" onRetry={onRetry}>
      <section className="panel">
        {panelHeading(`${detail?.name || route.industry} 季度热图`, detail?.holdingQualityGrade ? `持仓质量 ${detail.holdingQualityGrade}` : undefined)}
        <ExitGuardNotice policy={exitPolicy} />
        {detail?.timeline.length ? <Chart className="heatmap-chart" ariaLabel={`${detail.name || route.industry}季度动作热力图`} option={heatmapOption(detail.timeline, exitPolicy)} /> : chartEmpty('暂无季度动作数据')}
      </section>
      <CoordinatedTimeViews detail={detail} route={route} actionTitle={`${detail?.name || route.industry} 持仓动作`} exitPolicy={exitPolicy} />
    </StatePanel>}
    {route.industry && <StatePanel resource={constituentsResource} title="行业成分股" onRetry={onRetry}>
      <section className="panel">
        {panelHeading(`${detail?.name || route.industry} 成分股`, `${formatNumber(constituents.length)} 只 · 按基金进出占比排序`)}
        {chartDefinition([
          { label: '进出占比', value: '(新进前十 - 退出前十) / (新进 + 退出)，仅计产品家数；新进/退出不估算金额' },
          { label: '严格可观测净额', value: '仅连续两期均在前十大的产品口径；金额覆盖列为可观测产品比例' },
        ])}
        <IndustryConstituentsTable rows={constituents} onOpenStock={onOpenStock} />
      </section>
    </StatePanel>}
  </>
}

const providerDate = (value: string): string => {
  const compact = value.replace(/-/g, '')
  return /^\d{8}$/.test(compact) ? `${compact.slice(0, 4)}-${compact.slice(4, 6)}-${compact.slice(6, 8)}` : value || '-'
}

const providerPercent = (value: number | null): string => value === null ? '-' : `${formatNumber(value, 2)}%`

const holderTradeDirection = (value: string): string => {
  const normalized = value.trim().toUpperCase()
  if (['IN', '增持'].includes(normalized)) return '增持'
  if (['DE', '减持'].includes(normalized)) return '减持'
  return value || '-'
}

const TrackingUnavailable = ({ section, label, trade = false }: { section: TrackingSection<unknown>; label: string; trade?: boolean }) => {
  const message = section.status === 'table_not_published'
    ? `当前数据库未发布 ${label} 关系。`
    : section.status === 'schema_mismatch'
      ? `${label} 关系缺少股票代码字段，暂不可用。`
      : trade
        ? `${label} 关系未返回该股票与报告期记录，结果不确定，不能据此推断没有重要股东交易。`
        : `${label} 关系未返回该股票与报告期记录，当前状态不确定。`
  return <div className="tracking-unavailable" role="status"><CircleSlash2 size={16} aria-hidden="true" /><span>{message}</span></div>
}

const CompanyHolderTable = ({ title, relationLabel, section }: { title: string; relationLabel: string; section: TrackingSection<CompanyHolderEvidence> }) => <section className="tracking-block">
  <header className="tracking-heading"><h3>{title}</h3><span>{section.status === 'available' ? `${formatNumber(section.rowCount)} 条` : '不可用/待确认'}</span></header>
  {section.status === 'available' ? <div className="table-scroll tracking-table-scroll"><table className="tracking-table" aria-label={title}>
    <thead><tr><th>股东</th><th>类型</th><th>持股数</th><th>持股比例</th><th>流通比例</th><th>变动</th><th>公告日</th></tr></thead>
    <tbody>{section.items.map((item, index) => <tr key={`${item.holderName}-${item.announcementDate}-${index}`}><td>{item.holderName || '-'}</td><td>{item.holderType || '-'}</td><td className="number-range">{formatNumber(item.holdAmount)}</td><td>{providerPercent(item.holdRatio)}</td><td>{providerPercent(item.floatRatio)}</td><td className={trendClass(item.holdChange)}>{signedMaybe(item.holdChange)}</td><td className="period-cell">{providerDate(item.announcementDate)}</td></tr>)}</tbody>
  </table></div> : <TrackingUnavailable section={section} label={relationLabel} />}
</section>

const HolderNumberBand = ({ tracking }: { tracking: PostReportTracking['holderNumber'] }) => <section className="tracking-block holder-number-block">
  <header className="tracking-heading"><h3>股东户数环比</h3><span>{tracking.status === 'available' ? providerDate(tracking.current?.periodEnd ?? '') : '不可用/待确认'}</span></header>
  {tracking.status === 'available' && tracking.current ? <>
    <div className="holder-number-band" aria-label="股东户数环比">
      <span><small>本期户数</small><strong>{formatNumber(tracking.current.holderNumber)}</strong></span>
      <span><small>上期户数</small><strong>{formatNumber(tracking.previous?.holderNumber)}</strong></span>
      <span><small>环比变动</small><strong className={trendClass(tracking.qoqChange)}>{tracking.qoqChange === null ? '-' : signedNumber(tracking.qoqChange)}</strong></span>
      <span><small>环比幅度</small><strong className={trendClass(tracking.qoqRatio)}>{signedPercent(tracking.qoqRatio)}</strong></span>
    </div>
    {tracking.qoqStatus !== 'available' && <div className="tracking-footnote">当前仅有一个有效股东户数截面，无法计算环比。</div>}
  </> : <TrackingUnavailable section={tracking} label="reference.company_holdernumber" />}
</section>

const HolderTradeTable = ({ section }: { section: TrackingSection<HolderTradeEvidence> }) => <section className="tracking-block trade-block">
  <header className="tracking-heading"><h3>重要股东交易披露</h3><span>{section.status === 'available' ? `${formatNumber(section.rowCount)} 条` : '结果不确定'}</span></header>
  {section.status === 'available' ? <div className="table-scroll tracking-table-scroll"><table className="tracking-table trade-table" aria-label="重要股东交易披露">
    <thead><tr><th>股东</th><th>方向</th><th>变动股数</th><th>变动比例</th><th>变动后持股</th><th>均价</th><th>区间</th><th>公告日</th></tr></thead>
    <tbody>{section.items.map((item, index) => <tr key={`${item.holderName}-${item.announcementDate}-${index}`}><td>{item.holderName || '-'}</td><td>{holderTradeDirection(item.direction)}</td><td className="number-range">{formatNumber(item.changeVolume)}</td><td>{providerPercent(item.changeRatio)}</td><td className="number-range">{formatNumber(item.afterShares)}</td><td>{formatPrice(item.averagePrice)}</td><td className="period-cell">{providerDate(item.beginDate)} → {providerDate(item.closeDate)}</td><td className="period-cell">{providerDate(item.announcementDate)}</td></tr>)}</tbody>
  </table></div> : <TrackingUnavailable section={section} label="reference.company_holdertrade" trade />}
</section>

const CompanyTrackingPanel = ({ tracking }: { tracking: PostReportTracking | null | undefined }) => <section className="panel tracking-panel">
  {panelHeading('报告期后跟踪', tracking?.reportPeriodEnd ? `${formatPeriod(tracking.reportPeriodEnd)} · 公司侧参考证据` : '公司侧参考证据')}
  <div className="tracking-evidence"><Info size={14} aria-hidden="true" /><span>仅作公司侧核验，不覆盖基金持仓、动作或资金流主源。</span>{tracking?.asOf && <small>数据截至 {tracking.asOf.replace('T', ' ').slice(0, 16)}</small>}</div>
  {!tracking || tracking.status === 'not_published' ? <div className="tracking-unavailable tracking-overall" role="status"><CircleSlash2 size={18} aria-hidden="true" /><span>{tracking ? '当前数据库尚未发布四张 reference.company_* 结构化关系。' : '当前 API 未返回公司侧结构化关系状态。'}未展示任何推测数据。</span></div> : <>
    <div className="tracking-split">
      <CompanyHolderTable title="前十大股东" relationLabel="reference.company_top10_holders" section={tracking.top10Holders} />
      <CompanyHolderTable title="前十大流通股东" relationLabel="reference.company_top10_floatholders" section={tracking.top10FloatHolders} />
    </div>
    <HolderNumberBand tracking={tracking.holderNumber} />
    <HolderTradeTable section={tracking.holderTrades} />
  </>}
</section>

interface StockProps {
  detailResource: Resource<EntityDetail>
  route: DashboardRoute
  exitPolicy: ExitInterpretationPolicy
  onOpenFund: (productId: string) => void
  onRetry: () => void
}

const F10Q2StockPanel = ({ stockCode }: { stockCode: string }) => {
  const resource = useResource(Boolean(stockCode), `f10q2:${stockCode}`, () => api.getF10Q2Stock(stockCode))
  const data = resource.data
  if (resource.status !== 'success' || !data) return null
  const headline = data.orgSummary.find((row) => row.orgTypeName === '基金') ?? data.orgSummary[0]
  return <section className="panel f10-q2-panel" aria-label="2026Q2 机构持仓(东财核验)">
    {panelHeading('2026Q2 机构持仓', `东财 datacenter 核验源 · 非权威主源 · 报告期 ${formatPeriod(data.reportDate)}`)}
    {headline ? <div className="quality-strip f10-q2-summary">
      <span><small>基金家数</small><strong>{formatNumber(headline.houldNum)}</strong></span>
      <span><small>持股市值</small><strong>{formatCurrencyYi(headline.holdValue)}</strong></span>
      <span><small>占流通股本</small><strong>{headline.freesharesRatio === null ? '-' : formatPercent(headline.freesharesRatio / 100)}</strong></span>
      <span><small>较上期变动</small><strong>{headline.holdcha || '-'}{headline.holdchaNum !== null ? ` ${formatNumber(headline.holdchaNum)}股` : ''}</strong></span>
    </div> : <div className="state-copy">东财核验源暂未覆盖该股票 2026Q2 机构持仓。</div>}
    {data.hasFundDetail ? <div className="table-scroll"><table aria-label="2026Q2 基金持有人(东财核验)">
      <thead><tr><th>基金</th><th>管理人</th><th>持股数</th><th>持股市值</th><th>占净值</th></tr></thead>
      <tbody>{data.fundHolders.slice(0, 10).map((holder) => <tr key={holder.holderCode}><td>{holder.holderName || '-'}</td><td>{holder.parentOrgName || '-'}</td><td className="number-range">{formatNumber(holder.totalShares)}</td><td className="number-range">{formatCurrencyYi(holder.holdValue)}</td><td className="number-range">{holder.netvalueRatio === null ? '-' : formatPercent(holder.netvalueRatio / 100)}</td></tr>)}</tbody>
    </table>{data.fundHoldersTotal > 10 ? <div className="state-copy table-footnote">显示前 10 家 / 共 {formatNumber(data.fundHoldersTotal)} 家</div> : null}</div> : null}
  </section>
}

const StockView = ({ detailResource, route, exitPolicy, onOpenFund, onRetry }: StockProps) => {
  const detail = detailResource.data
  const [selectedQuarter, setSelectedQuarter] = useState<string | null>(null)
  const allFunds = visibleFundRows(detail, exitPolicy)
  const funds = selectedQuarter ? allFunds.filter((item) => item.reportPeriod === selectedQuarter) : allFunds
  if (!route.stock) return <section className="panel state-panel"><TrendingUp size={20} /><div className="state-copy"><strong>个股详情</strong><span>未选择股票</span></div></section>
  return <StatePanel resource={detailResource} title="个股详情" onRetry={onRetry}>
    {detail && <ActionTimelineChart
      timeline={detail.timeline}
      countUnit={route.countUnit}
      stockName={detail.name || route.stock}
      onQuarterClick={(period) => setSelectedQuarter((current) => (current === period ? null : period))}
    />}
    <CoordinatedTimeViews detail={detail} route={route} actionTitle={`${detail?.name || route.stock} 季度动作`} exitPolicy={exitPolicy} hideActionBar />
    <CompanyTrackingPanel tracking={detail?.postReportTracking} />
    <F10Q2StockPanel stockCode={route.stock} />
    <section className="panel table-panel">
      {panelHeading('相关基金明细', `${formatNumber(funds.length)} 条${selectedQuarter ? ` · ${formatPeriod(selectedQuarter)}` : ''}`)}
      {selectedQuarter && <button className="retry-button quarter-clear" type="button" onClick={() => setSelectedQuarter(null)}>显示全部季度</button>}
      <ExitGuardNotice policy={exitPolicy} />
      <div className="table-scroll"><table aria-label="相关基金明细">
        <thead><tr><th>基金产品</th><th>动作</th><th>持股（前→后）</th><th>可观测净额</th><th>市值（前→后）</th><th>报告期</th><th>质量</th></tr></thead>
        <tbody>{funds.length ? funds.map((item, index) => <tr key={`${item.productId}-${item.stockCode}-${item.reportPeriod}-${index}`}>
          <td><button className="table-link" type="button" onClick={() => onOpenFund(item.productId)}>{item.productName || item.productId || '-'}</button></td>
          <td><span className={`action-chip action-${item.action}`}>{actionLabel(item.action)}</span></td>
          <td className="number-range">{rangeValue(item.previousShares, item.currentShares)}</td><td className="number-range">{formatCurrencyYi(item.observedCapitalFlowQfq)}</td><td className="number-range">{rangeValue(item.previousMarketValue, item.currentMarketValue)}</td><td className="period-cell">{formatPeriod(item.reportPeriod)}</td><td>{qualityLabel(item.quality)}</td>
        </tr>) : tableEmpty(7)}</tbody>
      </table></div>
    </section>
  </StatePanel>
}

interface FundProps {
  detailResource: Resource<EntityDetail>
  route: DashboardRoute
  exitPolicy: ExitInterpretationPolicy
  onChangeFund: (fund: string) => void
  onRetry: () => void
}

const FundView = ({ detailResource, route, exitPolicy, onChangeFund, onRetry }: FundProps) => {
  const detail = detailResource.data
  const funds = visibleFundRows(detail, exitPolicy)
  return <>
    <section className="inline-search" aria-label="基金产品反查">
      <label><span>基金产品 ID</span><input value={route.fund} placeholder="输入产品 ID" onChange={(event) => onChangeFund(event.target.value)} /></label>
    </section>
    {!route.fund && <section className="panel state-panel"><FileSearch size={20} /><div className="state-copy"><strong>基金反查</strong><span>未输入基金产品 ID</span></div></section>}
    {route.fund && <StatePanel resource={detailResource} title="基金反查" onRetry={onRetry}>
      <section className="panel">
        {panelHeading(`${detail?.name || route.fund} 动作轨迹`, detail?.quality ? qualityLabel(detail.quality) : undefined)}
        <ExitGuardNotice policy={exitPolicy} />
        {detail?.timeline.length ? <Chart className="timeline-chart" ariaLabel={`${detail.name || route.fund}持仓动作轨迹`} option={actionBarOption(detail.timeline, route.countUnit, exitPolicy)} /> : chartEmpty('暂无季度动作数据')}
      </section>
      <section className="panel table-panel">
        {panelHeading('持仓反查', `${formatNumber(funds.length)} 条`)}
        <ExitGuardNotice policy={exitPolicy} />
        <div className="table-scroll"><table aria-label="基金持仓反查">
          <thead><tr><th>股票</th><th>二级行业</th><th>动作</th><th>持股（前→后）</th><th>可观测净额</th><th>市值（前→后）</th><th>报告期</th></tr></thead>
          <tbody>{funds.length ? funds.map((item, index) => <tr key={`${item.stockCode}-${item.reportPeriod}-${index}`}><td>{item.stockName || item.stockCode || '-'}</td><td>{item.industry || '-'}</td><td><span className={`action-chip action-${item.action}`}>{actionLabel(item.action)}</span></td><td className="number-range">{rangeValue(item.previousShares, item.currentShares)}</td><td className="number-range">{formatCurrencyYi(item.observedCapitalFlowQfq)}</td><td className="number-range">{rangeValue(item.previousMarketValue, item.currentMarketValue)}</td><td className="period-cell">{formatPeriod(item.reportPeriod)}</td></tr>) : tableEmpty(7)}</tbody>
        </table></div>
      </section>
    </StatePanel>}
  </>
}

interface QualityProps {
  resource: Resource<QualityResponse>
  route: DashboardRoute
  onOpenStock: (stock: string) => void
  onRetry: () => void
}

const QualityBucketBand = ({ title, buckets }: { title: string; buckets: QualityBucket[] }) => <section className="quality-band" aria-label={title}>
  <header className="quality-band-heading"><h2>{title}</h2><span>{buckets.length ? `${formatNumber(buckets.reduce((total, bucket) => total + bucket.count, 0))} 项` : '未返回'}</span></header>
  {buckets.length ? <div className="quality-grid">
    {buckets.map((bucket) => <div className={`metric quality-metric quality-grade-${bucket.grade.toLowerCase()}`} key={`${title}-${bucket.grade}`}><span>等级 {bucket.grade}</span><strong>{formatNumber(bucket.count)}</strong><small>{bucket.eligibleCount === null ? '候选数 -' : `候选 ${formatNumber(bucket.eligibleCount)}`}</small></div>)}
  </div> : <div className="quality-empty">本次响应未返回该维度</div>}
</section>

const VerificationBand = ({ buckets }: { buckets: VerificationBucket[] }) => <section className="quality-band" aria-label="F10 核验状态">
  <header className="quality-band-heading"><h2>F10 核验状态</h2><span>{buckets.length ? `${formatNumber(buckets.reduce((total, bucket) => total + bucket.count, 0))} 项` : '未返回'}</span></header>
  {buckets.length ? <div className="quality-grid verification-grid">
    {buckets.map((bucket) => <div className="metric verification-metric" key={bucket.status}><span>{verificationLabel(bucket.status)}</span><strong>{formatNumber(bucket.count)}</strong><small>{bucket.status}</small></div>)}
  </div> : <div className="quality-empty">本次响应未返回 F10 核验汇总</div>}
</section>

const QualityView = ({ resource, route, onOpenStock, onRetry }: QualityProps) => {
  const quality = resource.data
  const watchPool = (quality?.watchPool ?? []).filter((item) => !route.watchPoolOnly || Boolean(item.reason))
  return <StatePanel resource={resource} title="数据质量" onRetry={onRetry}>
    <QualityBucketBand title="持仓数据质量" buckets={quality?.holdingSummary ?? []} />
    <QualityBucketBand title="估值数据质量" buckets={quality?.valuationSummary ?? []} />
    <QualityBucketBand title="分析就绪等级" buckets={quality?.analysisReadySummary ?? []} />
    <VerificationBand buckets={quality?.verificationSummary ?? []} />
    <section className="panel table-panel">
      {panelHeading('观察池原因', `${formatNumber(watchPool.length)} 项`)}
      <div className="table-scroll"><table className="quality-table" aria-label="观察池原因">
        <thead><tr><th>标的</th><th>二级行业</th><th>报告期</th><th>持仓质量</th><th>估值质量</th><th>分析就绪</th><th>F10 核验</th><th>原因</th></tr></thead>
        <tbody>{watchPool.length ? watchPool.map((item, index) => <tr key={`${item.id}-${item.period}-${index}`}><td><button className="table-link" type="button" onClick={() => onOpenStock(item.id)}>{item.name || item.id || '-'}</button></td><td>{item.industry || '-'}</td><td className="period-cell">{formatPeriod(item.period)}</td><td>{gradeText(item.holdingQualityGrade || item.quality)}</td><td>{gradeText(item.valuationQualityGrade)}</td><td>{gradeText(item.analysisReadyGrade)}</td><td>{verificationLabel(item.verificationStatus)}</td><td className="reason-cell">{reasonList(item.reason)}</td></tr>) : tableEmpty(8)}</tbody>
      </table></div>
    </section>
  </StatePanel>
}

const ProvisionalBanner = ({ meta, release }: { meta: MetaResponse; release: Q2ReleaseView }) => {
  if (!release.visible) return null
  return <section className="release-banner" role="status" aria-label={release.title}>
    <CircleAlert size={17} aria-hidden="true" />
    <strong>{release.title}</strong>
    <span>已确认 {formatNumber(meta.confirmedCount)} / {formatNumber(meta.shareUniverseCount)}（{formatPercent(meta.confirmedRatio, 1)}）</span>
    <span>含A股 {formatNumber(meta.disclosedWithAShareCount)}</span>
    <span>空返回/未确认 {formatNumber(meta.emptyUnconfirmedCount ?? meta.notAvailableCount)}</span>
    {meta.unrequestedCount !== undefined && <span>未请求 {formatNumber(meta.unrequestedCount)}</span>}
    <span>失败 {formatNumber(meta.failedCount)}</span>
    <span>已识别产品 {formatNumber(meta.identifiedProductUniverseCount ?? meta.productUniverseCount)} · 份额 {formatNumber(meta.shareUniverseCount)}</span>
    {meta.productUnconfirmedCount !== undefined && <span>已映射待核验 {formatNumber(meta.productUnconfirmedCount)} 产品 / {formatNumber(meta.mappedUnconfirmedCount ?? 0)} 份额</span>}
    <span>空返回不代表零持仓或清仓</span>
    {Boolean(meta.productIdentityPendingShareCount) && <span>身份待核实 {formatNumber(meta.productIdentityPendingShareCount ?? 0)} 份额（单独列示）</span>}
    <span className="release-as-of">取数时间（北京时间）{release.coverageAsOf}</span>
    {release.exitPolicy.guarded && <span className="release-exit-guard" tabIndex={0} title={release.exitPolicy.tooltip} aria-label={release.exitPolicy.tooltip}><LockKeyhole size={13} aria-hidden="true" />退出解读关闭<Info size={12} aria-hidden="true" /></span>}
  </section>
}

export default function App() {
  const [route, setRoute] = useState<DashboardRoute>(() => routeFromSearch(window.location.search))
  const [institutionPeriod, setInstitutionPeriod] = useState('')
  const [institutionMetadata, setInstitutionMetadata] = useState<InstitutionMetadataSnapshot>({
    meta: null,
    status: 'idle',
    error: null,
  })
  const [refreshTick, setRefreshTick] = useState(0)
  const [isExporting, setIsExporting] = useState(false)
  const [exportError, setExportError] = useState('')
  const filters = useMemo(() => apiFilters(route), [route])
  const filterKey = useMemo(() => JSON.stringify(filters), [filters])
  const overviewStockFilters = useMemo(() => ({ ...filters, countUnit: 'product' as const }), [filters])
  const overviewStockFilterKey = useMemo(() => JSON.stringify(overviewStockFilters), [overviewStockFilters])
  const isInstitutionView = route.view === 'institutions'

  const metaResource = useResource(true, `meta:${refreshTick}`, api.getMeta)
  const isReady = Boolean(route.period)
  const facetResource = useResource(isReady && !isInstitutionView, `facets:${route.period}:${route.industry}:${route.concept}:${refreshTick}`, () => api.getFacets(route.period, route.industry, route.concept))
  const stockResource = useResource(isReady && !isInstitutionView, `stocks:${overviewStockFilterKey}:${refreshTick}`, () => api.getQuadrant('stock', overviewStockFilters))
  const industryResource = useResource(isReady && !isInstitutionView, `industries:${filterKey}:${refreshTick}`, () => api.getQuadrant('industry', filters))
  const stockDetailResource = useResource(Boolean(route.stock && isReady && !isInstitutionView), `stock-detail:${route.stock}:${filterKey}:${refreshTick}`, () => api.getStock(route.stock, filters))
  const industryDetailResource = useResource(Boolean(route.industry && isReady && !isInstitutionView), `industry-detail:${route.industry}:${filterKey}:${refreshTick}`, () => api.getIndustry(route.industry, filters))
  const fundDetailResource = useResource(Boolean(route.fund && isReady && !isInstitutionView), `fund-detail:${route.fund}:${filterKey}:${refreshTick}`, () => api.getFund(route.fund, filters))
  const qualityResource = useResource(isReady && !isInstitutionView, `quality:${filterKey}:${refreshTick}`, () => api.getQuality(filters))

  const updateRoute = (patch: Partial<DashboardRoute>) => setRoute((current) => ({ ...current, ...patch }))
  const refresh = () => setRefreshTick((value) => value + 1)
  const updateInstitutionFilters = useCallback((institutionFilters: InstitutionFilters) => {
    setInstitutionPeriod((current) => current === institutionFilters.period ? current : institutionFilters.period)
  }, [])
  const updateInstitutionMetadata = useCallback((snapshot: InstitutionMetadataSnapshot) => {
    setInstitutionMetadata(snapshot)
  }, [])

  useEffect(() => {
    const onPopState = () => setRoute(routeFromSearch(window.location.search))
    window.addEventListener('popstate', onPopState)
    return () => window.removeEventListener('popstate', onPopState)
  }, [])

  useEffect(() => {
    if (route.period || !metaResource.data?.periods.length) return
    const latestPeriod = metaResource.data.periods[metaResource.data.periods.length - 1]
    setRoute((current) => current.period ? current : { ...current, period: latestPeriod })
  }, [metaResource.data, route.period])

  useEffect(() => {
    if (facetResource.status !== 'success' || !facetResource.data) return
    const facets = facetResource.data
    setRoute((current) => {
      const invalidIndustry = Boolean(current.industry && !facets.industries.includes(current.industry))
      const invalidConcept = Boolean(current.concept && !facets.concepts.includes(current.concept))
      if (!invalidIndustry && !invalidConcept) return current
      return {
        ...current,
        industry: invalidIndustry ? '' : current.industry,
        concept: invalidConcept ? '' : current.concept,
      }
    })
  }, [facetResource.data, facetResource.status])

  useEffect(() => {
    const query = routeToSearch(route)
    const nextUrl = `${window.location.pathname}${query ? `?${query}` : ''}`
    window.history.replaceState(null, '', nextUrl)
  }, [route])

  const handleExport = async () => {
    setExportError('')
    setIsExporting(true)
    try {
      await api.exportCsv(filters)
    } catch (error) {
      setExportError(error instanceof Error ? error.message : '导出失败')
    } finally {
      setIsExporting(false)
    }
  }

  const openStock = (stock: string) => updateRoute({ view: 'stock', stock })
  const openIndustry = (industry: string) => updateRoute({ view: 'industry', industry })
  const reset = () => setRoute((current) => ({ ...defaultRoute, view: current.view, period: metaResource.data?.periods.at(-1) ?? '' }))
  const currentStock = stockDetailResource.status === 'idle' ? emptyResource<EntityDetail>() : stockDetailResource
  const currentIndustry = industryDetailResource.status === 'idle' ? emptyResource<EntityDetail>() : industryDetailResource
  const currentFund = fundDetailResource.status === 'idle' ? emptyResource<EntityDetail>() : fundDetailResource
  const periods = metaResource.data?.periods ?? []
  const fundPeriodRange = periods.length ? `${formatPeriod(periods[0])} - ${formatPeriod(periods[periods.length - 1])}` : metaResource.status === 'error' ? '报告期不可用' : '报告期加载中'
  const releaseView = q2ReleaseView(metaResource.data, route.period)
  const fundRunStatus = metaResource.data?.isProvisional
    ? metaResource.data.acquisitionComplete && metaResource.data.coverageComplete === false
      ? '取数完成 · 披露待核验'
      : metaResource.data.releaseStatus
    : metaResource.data?.status || (metaResource.status === 'error' ? '元数据异常' : '加载中')
  const fundStatusClass = metaResource.data?.isProvisional ? 'is-partial' : metaResource.data?.status === 'PASSED' ? 'is-passed' : metaResource.status === 'error' ? 'is-error' : ''
  const institutionDisplay = institutionMetadataDisplay(institutionMetadata.meta, institutionMetadata.status)
  const periodRange = isInstitutionView ? institutionDisplay.periodRange : fundPeriodRange
  const runStatus = isInstitutionView ? institutionDisplay.statusLabel : fundRunStatus
  const statusClass = isInstitutionView ? institutionDisplay.statusClass : fundStatusClass
  const runId = isInstitutionView ? institutionDisplay.runId : metaResource.data?.runId || ''
  const runTitle = isInstitutionView ? institutionDisplay.diagnosticTitle : metaResource.data?.runId || undefined

  const content = (() => {
    if (isInstitutionView) return <InstitutionWorkspace api={institutionApi} onExportCsv={downloadInstitutionCsv} initialFilters={{ period: institutionPeriod }} initialStockCode={route.stock} refreshToken={refreshTick} onFiltersChange={updateInstitutionFilters} onMetadataChange={updateInstitutionMetadata} />
    if (!isReady) return <StatePanel resource={metaResource} title="报告期元数据" onRetry={refresh}>
      <section className="panel state-panel"><Database size={20} /><div className="state-copy"><strong>报告期元数据</strong><span>{periods.length ? '正在应用最新报告期' : '未返回可用报告期'}</span></div></section>
    </StatePanel>
    if (route.view === 'industry') return <IndustryView rowsResource={industryResource} detailResource={currentIndustry} constituentsResource={stockResource} route={route} exitPolicy={releaseView.exitPolicy} onOpenIndustry={(row) => openIndustry(row.name || row.id)} onOpenStock={(row) => openStock(row.id)} onRetry={refresh} />
    if (route.view === 'stock') return <StockView detailResource={currentStock} route={route} exitPolicy={releaseView.exitPolicy} onOpenFund={(fund) => updateRoute({ view: 'fund', fund })} onRetry={refresh} />
    if (route.view === 'fund') return <FundView detailResource={currentFund} route={route} exitPolicy={releaseView.exitPolicy} onChangeFund={(fund) => updateRoute({ fund })} onRetry={refresh} />
    if (route.view === 'quality') return <QualityView resource={qualityResource} route={route} onOpenStock={openStock} onRetry={refresh} />
    return <OverviewView stockResource={stockResource} industryResource={industryResource} route={route} onOpenStock={(row) => openStock(row.id)} onOpenIndustry={(row) => openIndustry(row.name || row.id)} onRetry={refresh} />
  })()

  return <div className="app-shell">
    <header className="topbar">
      <div className="brand"><span className="brand-mark"><BarChart3 size={19} /></span><div><h1>{isInstitutionView ? '机构持仓研究' : '基金持仓研究'}</h1><p>{periodRange}</p></div></div>
      <div className="run-meta" aria-live="polite" aria-label={`运行状态 ${runStatus}`} title={runTitle}><span className={`status-dot ${statusClass}`} aria-hidden="true" /><span>{runStatus}</span>{runId && <small>{runId}</small>}</div>
      <button className="icon-button" type="button" title="刷新全部数据" aria-label="刷新全部数据" onClick={refresh}><RefreshCw size={17} /></button>
    </header>
    <nav className="tab-list" aria-label="研究视图" role="tablist">
      {tabs.map((tab) => { const Icon = tab.icon; return <button key={tab.id} className={route.view === tab.id ? 'tab is-active' : 'tab'} type="button" role="tab" aria-label={tab.label} title={tab.label} aria-selected={route.view === tab.id} onClick={() => updateRoute({ view: tab.id })}><Icon size={16} /><span>{tab.label}</span></button> })}
    </nav>
    <main>
      {!isInstitutionView && metaResource.data && <ProvisionalBanner meta={metaResource.data} release={releaseView} />}
      {!isInstitutionView && <Filters route={route} meta={metaResource.data} metaStatus={metaResource.status} metaError={metaResource.error} facets={facetResource.data} facetStatus={facetResource.status} facetError={facetResource.error} isExporting={isExporting} onChange={updateRoute} onReset={reset} onExport={handleExport} onRetry={refresh} />}
      {!isInstitutionView && exportError && <div className="inline-error" role="alert"><span>{exportError}</span><button className="icon-button" type="button" title="关闭" aria-label="关闭" onClick={() => setExportError('')}><X size={15} /></button></div>}
      <div className="view-stack">{content}</div>
    </main>
  </div>
}
