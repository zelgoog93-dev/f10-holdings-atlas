import type { EChartsOption } from 'echarts'
import { formatPeriod, formatPercent, signedNumber } from '../../format'
import {
  INSTITUTION_CLASS_COLORS,
  escapeInstitutionHtml,
  formatCompactNumber,
  formatObservedYi,
  institutionClassLabel,
  institutionDisclosureScopeLabel,
  isExcludedInstitutionClass,
} from './model'
import type {
  InstitutionCountUnit,
  InstitutionQuadrantRow,
  InstitutionTimelinePoint,
  StockInstitutionComposition,
} from './types'

const palette = {
  positive: '#c63f36',
  negative: '#178252',
  divergentPositive: '#3f70aa',
  divergentNegative: '#bd8413',
  ink: '#172824',
  muted: '#667973',
  grid: '#d9e3df',
  axis: '#9aaca6',
}

const countUnitLabel = (countUnit: InstitutionCountUnit): string => countUnit === 'manager' ? '管理机构' : '产品/组合'

const quadrantGroups = [
  { name: '广度+ / 净额+', color: palette.positive, symbol: 'circle', matches: (row: InstitutionQuadrantRow) => row.netBreadth >= 0 && Number(row.observedNetCapitalChange) >= 0 },
  { name: '广度- / 净额-', color: palette.negative, symbol: 'rect', matches: (row: InstitutionQuadrantRow) => row.netBreadth < 0 && Number(row.observedNetCapitalChange) < 0 },
  { name: '广度+ / 净额-', color: palette.divergentPositive, symbol: 'diamond', matches: (row: InstitutionQuadrantRow) => row.netBreadth >= 0 && Number(row.observedNetCapitalChange) < 0 },
  { name: '广度- / 净额+', color: palette.divergentNegative, symbol: 'triangle', matches: (row: InstitutionQuadrantRow) => row.netBreadth < 0 && Number(row.observedNetCapitalChange) >= 0 },
] as const

interface QuadrantTooltipPoint {
  data?: { row?: InstitutionQuadrantRow }
}

export const buildInstitutionQuadrantOption = (
  rows: InstitutionQuadrantRow[],
  countUnit: InstitutionCountUnit,
): EChartsOption => {
  const chartRows = rows.filter((row) => row.observedNetCapitalChange !== null)
  return {
    animationDuration: 220,
    animationDurationUpdate: 160,
    aria: {
      enabled: true,
      description: '外部机构持仓象限。横轴为净增持广度，纵轴为已观察净资本变动，气泡面积为机构持股占流通股本比例。空心点为已观察下限。',
    },
    legend: {
      data: quadrantGroups.map((group) => group.name),
      type: 'scroll',
      top: 5,
      left: 12,
      right: 12,
      itemWidth: 11,
      itemHeight: 9,
      itemGap: 15,
      textStyle: { color: palette.muted, fontSize: 11 },
      pageTextStyle: { color: palette.muted },
      pageIconColor: '#087c72',
      pageIconInactiveColor: '#b9c7c2',
    },
    toolbox: {
      show: true,
      right: 16,
      top: 28,
      itemSize: 15,
      feature: { restore: { title: '还原缩放' } },
      iconStyle: { borderColor: palette.muted, borderWidth: 1.2 },
      emphasis: { iconStyle: { borderColor: '#087c72', borderWidth: 1.6 } },
    },
    dataZoom: [
      { id: 'institution-x-zoom', type: 'inside', xAxisIndex: [0], start: 0, end: 100, minSpan: 1, filterMode: 'none', zoomOnMouseWheel: true, moveOnMouseMove: true, moveOnMouseWheel: false, preventDefaultMouseMove: true, throttle: 30 },
      { id: 'institution-y-zoom', type: 'inside', yAxisIndex: [0], start: 0, end: 100, minSpan: 1, filterMode: 'none', zoomOnMouseWheel: true, moveOnMouseMove: true, moveOnMouseWheel: false, preventDefaultMouseMove: true, throttle: 30 },
    ],
    grid: { left: 70, right: 26, top: 58, bottom: 66, containLabel: false },
    tooltip: {
      trigger: 'item',
      confine: true,
      borderWidth: 1,
      borderColor: palette.grid,
      backgroundColor: 'rgba(255,255,255,0.98)',
      padding: 10,
      textStyle: { color: palette.ink, fontSize: 12 },
      formatter: (params) => {
        const point = (Array.isArray(params) ? params[0] : params) as unknown as QuadrantTooltipPoint
        const row = point.data?.row
        if (!row) return ''
        const rawScope = row.disclosureScope || row.disclosureScopeFamily
        const scope = rawScope ? institutionDisclosureScopeLabel(rawScope) : '-'
        const lowerBound = row.lowerBound ? '<span class="institution-chart-bound">已观察下限</span>' : '单一可比口径'
        return `<div class="institution-chart-tooltip"><div class="institution-chart-tooltip-title"><strong>${escapeInstitutionHtml(row.stockName || row.stockCode)}</strong><span>${escapeInstitutionHtml(row.stockCode)}</span></div><div>${escapeInstitutionHtml(institutionClassLabel(row.classCode, row.classLabel))} · ${escapeInstitutionHtml(formatPeriod(row.period))}</div><dl><dt>净增持广度</dt><dd>${signedNumber(row.netBreadth)}</dd><dt>已观察净资本变动</dt><dd>${formatObservedYi(row.observedNetCapitalChange, true)}</dd><dt>持股 / 流通股本</dt><dd>${formatPercent(row.ownershipFloatRatio)}</dd><dt>管理机构 / 产品组合</dt><dd>${formatCompactNumber(row.managerCount)} / ${formatCompactNumber(row.vehicleCount)}</dd></dl><div class="institution-chart-tooltip-foot">${escapeInstitutionHtml(scope)} · ${lowerBound}</div></div>`
      },
    },
    xAxis: {
      type: 'value',
      name: `${countUnitLabel(countUnit)}净增持广度（增持 - 减持）`,
      nameLocation: 'middle',
      nameGap: 40,
      nameTextStyle: { color: palette.muted, fontSize: 11 },
      axisLine: { lineStyle: { color: palette.axis } },
      axisLabel: { color: palette.muted, hideOverlap: true, formatter: (value: number) => signedNumber(value) },
      splitLine: { lineStyle: { color: palette.grid } },
    },
    yAxis: {
      type: 'value',
      name: '已观察净资本变动（亿元）',
      nameLocation: 'middle',
      nameGap: 52,
      nameTextStyle: { color: palette.muted, fontSize: 11 },
      axisLine: { lineStyle: { color: palette.axis } },
      axisLabel: { color: palette.muted, hideOverlap: true, formatter: (value: number) => signedNumber(value, 1) },
      splitLine: { lineStyle: { color: palette.grid } },
    },
    series: quadrantGroups.map((group, index) => ({
      name: group.name,
      type: 'scatter' as const,
      symbol: group.symbol,
      symbolSize: (value: unknown) => {
        const ratio = Array.isArray(value) ? Number(value[2]) : 0
        return Math.min(44, Math.max(8, 9 + Math.sqrt(Math.max(0, ratio)) * 82))
      },
      data: chartRows.filter(group.matches).sort((left, right) => (right.ownershipFloatRatio ?? 0) - (left.ownershipFloatRatio ?? 0)).map((row) => ({
        value: [row.netBreadth, Number(row.observedNetCapitalChange) / 100_000_000, row.ownershipFloatRatio ?? 0],
        row,
        symbol: row.lowerBound ? `empty${group.symbol[0].toUpperCase()}${group.symbol.slice(1)}` : group.symbol,
        itemStyle: { color: group.color, opacity: row.lowerBound ? 0.8 : 0.62, borderColor: row.lowerBound ? group.color : '#ffffff', borderWidth: row.lowerBound ? 1.5 : 0.7 },
      })),
      itemStyle: { color: group.color },
      emphasis: { focus: 'self' as const, scale: 1.4, itemStyle: { opacity: 1, borderColor: palette.ink, borderWidth: 1 } },
      progressive: 1200,
      progressiveThreshold: 1800,
      markLine: index === 0 ? {
        silent: true,
        symbol: 'none',
        label: { show: false },
        lineStyle: { color: '#8fa49d', width: 1 },
        data: [{ xAxis: 0 }, { yAxis: 0 }],
      } : undefined,
    })),
  }
}

interface CompositionTooltipPoint {
  data?: { row?: StockInstitutionComposition }
}

export const buildInstitutionCompositionOption = (
  rows: StockInstitutionComposition[],
  countUnit: InstitutionCountUnit,
): EChartsOption => {
  const chartRows = rows
    .filter((row) => !isExcludedInstitutionClass(row.classCode) && row.observedMarketValue !== null)
    .sort((left, right) => Number(left.observedMarketValue) - Number(right.observedMarketValue))
  return {
    animationDuration: 220,
    aria: { enabled: true, description: '个股机构持仓结构。名义持有人、托管通道和未知主体不进入资金图，员工和内部资金使用独立颜色。' },
    grid: { left: 112, right: 32, top: 24, bottom: 42, containLabel: false },
    tooltip: {
      trigger: 'item',
      confine: true,
      formatter: (params) => {
        const row = ((Array.isArray(params) ? params[0] : params) as unknown as CompositionTooltipPoint).data?.row
        if (!row) return ''
        return `<div class="institution-chart-tooltip"><div class="institution-chart-tooltip-title"><strong>${escapeInstitutionHtml(institutionClassLabel(row.classCode, row.classLabel))}</strong>${row.isEmployeeInternal ? '<span>非外部资金</span>' : ''}</div><dl><dt>已观察市值</dt><dd>${formatObservedYi(row.observedMarketValue)}</dd><dt>持股 / 流通股本</dt><dd>${formatPercent(row.ownershipFloatRatio)}</dd><dt>管理机构 / 产品组合</dt><dd>${formatCompactNumber(row.managerCount)} / ${formatCompactNumber(row.vehicleCount)}</dd><dt>当前计数口径</dt><dd>${escapeInstitutionHtml(countUnitLabel(countUnit))}</dd></dl></div>`
      },
    },
    xAxis: {
      type: 'value',
      name: '已观察持仓市值（亿元）',
      nameLocation: 'middle',
      nameGap: 29,
      nameTextStyle: { color: palette.muted, fontSize: 11 },
      axisLabel: { color: palette.muted, formatter: (value: number) => formatCompactNumber(value) },
      splitLine: { lineStyle: { color: palette.grid } },
    },
    yAxis: {
      type: 'category',
      data: chartRows.map((row) => institutionClassLabel(row.classCode, row.classLabel)),
      axisLabel: { color: palette.muted, width: 96, overflow: 'truncate' },
      axisLine: { lineStyle: { color: palette.axis } },
      axisTick: { show: false },
    },
    series: [{
      type: 'bar',
      barMaxWidth: 24,
      data: chartRows.map((row) => ({
        value: Number(row.observedMarketValue) / 100_000_000,
        row,
        itemStyle: { color: INSTITUTION_CLASS_COLORS[row.classCode], opacity: row.lowerBound ? 0.68 : 0.9, borderColor: row.isEmployeeInternal ? '#7f3434' : 'transparent', borderWidth: row.isEmployeeInternal ? 1 : 0 },
      })),
      emphasis: { focus: 'self' },
    }],
  }
}

interface TimelineTooltipPoint {
  marker?: string
  seriesName?: string
  axisValue?: string
  value?: number | null
  data?: { point?: InstitutionTimelinePoint; value?: number | null }
}

export const buildInstitutionTimelineOption = (rows: InstitutionTimelinePoint[]): EChartsOption => {
  const chartRows = rows.filter((row) => !isExcludedInstitutionClass(row.classCode))
  const periods = [...new Set(chartRows.map((row) => row.period))].sort()
  const classes = [...new Map(chartRows.map((row) => [row.classCode, institutionClassLabel(row.classCode, row.classLabel)] as const)).entries()]
  return {
    animationDuration: 220,
    aria: { enabled: true, description: '个股机构持仓时间线。纵轴为各机构类别已观察持仓市值，断点表示未披露或不可比较。' },
    legend: { type: 'scroll', top: 4, left: 12, right: 12, itemWidth: 14, itemHeight: 8, textStyle: { color: palette.muted, fontSize: 11 } },
    grid: { left: 70, right: 28, top: 48, bottom: 52, containLabel: false },
    tooltip: {
      trigger: 'axis',
      confine: true,
      formatter: (params) => {
        const points = (Array.isArray(params) ? params : [params]) as unknown as TimelineTooltipPoint[]
        const period = points[0]?.axisValue || ''
        const body = points.filter((point) => point.data?.point && point.value !== null && point.value !== undefined).map((point) => {
          const item = point.data?.point
          if (!item) return ''
          return `<div class="institution-chart-tooltip-row">${point.marker || ''}<span>${escapeInstitutionHtml(point.seriesName || '')}</span><strong>${formatObservedYi(item.observedMarketValue)}</strong>${item.lowerBound ? '<small>下限</small>' : ''}</div>`
        }).join('')
        return `<div class="institution-chart-tooltip"><div class="institution-chart-tooltip-title"><strong>${escapeInstitutionHtml(formatPeriod(period))}</strong></div>${body}</div>`
      },
    },
    xAxis: {
      type: 'category',
      data: periods,
      boundaryGap: false,
      axisLabel: { color: palette.muted, formatter: (value: string) => formatPeriod(value), hideOverlap: true },
      axisLine: { lineStyle: { color: palette.axis } },
    },
    yAxis: {
      type: 'value',
      name: '已观察持仓市值（亿元）',
      nameLocation: 'middle',
      nameGap: 50,
      nameTextStyle: { color: palette.muted, fontSize: 11 },
      axisLabel: { color: palette.muted },
      splitLine: { lineStyle: { color: palette.grid } },
    },
    series: classes.map(([classCode, classLabel]) => ({
      name: classLabel,
      type: 'line' as const,
      showSymbol: true,
      symbolSize: 6,
      connectNulls: false,
      data: periods.map((period) => {
        const point = chartRows.find((row) => row.period === period && row.classCode === classCode)
        return { value: point?.observedMarketValue === null || point?.observedMarketValue === undefined ? null : point.observedMarketValue / 100_000_000, point }
      }),
      lineStyle: { width: classCode === 'EMPLOYEE_INTERNAL' ? 1.6 : 2, type: classCode === 'EMPLOYEE_INTERNAL' ? 'dashed' : 'solid', color: INSTITUTION_CLASS_COLORS[classCode] },
      itemStyle: { color: INSTITUTION_CLASS_COLORS[classCode] },
      emphasis: { focus: 'series' as const },
    })),
  }
}
