import { useMemo, useState } from 'react'
import type { EChartsOption } from 'echarts'
import type { CountUnit, TransitionMetric } from '../../domain'
import { formatCurrencyYi, formatNumber, formatPercent, formatPeriod } from '../../format'
import { Chart } from '../../components/Chart'
import {
  RIGHT_AXIS_OPTIONS,
  buildActionTimelineModel,
  computeSymmetricDomains,
  evaluateEvidenceRules,
  rightAxisValue,
  type RightAxisKey,
} from './model'

interface ActionTimelineChartProps {
  timeline: TransitionMetric[]
  countUnit: CountUnit
  stockName: string
  onQuarterClick?: (period: string) => void
}

const PALETTE = {
  entered: '#2f9e63',
  add: '#7cc79b',
  reduce: '#d97a6c',
  exited: '#b03a2e',
  line: '#33548a',
  grid: '#e4ebe8',
  muted: '#5b6f68',
  zero: '#9aaca6',
}

const toFinite = (value: number | null): number | null => (value === null ? null : value)
const toYiShares = (value: number | null): number | null => (value === null ? null : value / 100_000_000)

const pointTooltip = (point: ReturnType<typeof buildActionTimelineModel>[number]): string => {
  const lines = [
    `<strong>${formatPeriod(point.period)}</strong>`,
    `连续增持：${formatNumber(point.addedShares)} 股　连续减持：${formatNumber(point.reducedShares)} 股`,
    `新进前十当期持股：${formatNumber(point.enteredBoundaryShares)} 股　退出前十上期持股：${formatNumber(point.exitedBoundaryShares)} 股`,
    `严格可观测净股数：${formatNumber(point.netObservedSharesDelta)} 股　前十大披露持股：${formatNumber(point.top10DisclosedShares)} 股`,
    `动作产品数：新进 ${formatNumber(point.enteredProductCount)} / 增持 ${formatNumber(point.addProductCount)} / 减持 ${formatNumber(point.reduceProductCount)} / 退出 ${formatNumber(point.exitedProductCount)}`,
    `占流通股本：${point.ownershipPct === null ? '-' : `${formatNumber(point.ownershipPct, 2)}%`}（环比 ${point.ownershipDeltaPctPoints === null ? '-' : `${formatNumber(point.ownershipDeltaPctPoints, 2)}pp`}）`,
    `严格可观测净额：${point.observableNetYi === null ? '-' : formatCurrencyYi(point.observableNetYi * 100_000_000)}（覆盖率 ${point.observableFlowCoverage === null ? '-' : formatPercent(point.observableFlowCoverage)}）`,
    `报告期前复权收益：${point.reportPeriodReturnPct === null ? '-' : `${formatNumber(point.reportPeriodReturnPct, 2)}%`}`,
    `价格来源：${point.priceSource || '-'}${point.priceIsDerived ? '（推导值）' : ''} · 交易日 ${point.priceTradeDate || '-'}`,
    `流通股本分母：${point.circulatingShareDenominator === null ? '-' : formatNumber(point.circulatingShareDenominator)}`,
  ]
  if (point.priceNullReason) lines.push(`缺失原因：${point.priceNullReason}`)
  lines.push('口径：直接披露股数；新进/退出仅表示前十边界规模，不等于真实买卖量')
  return lines.join('<br/>')
}

export const ActionTimelineChart = ({ timeline, countUnit, stockName, onQuarterClick }: ActionTimelineChartProps) => {
  const [rightAxis, setRightAxis] = useState<RightAxisKey>('top10Shares')
  const points = useMemo(() => buildActionTimelineModel(timeline, countUnit), [timeline, countUnit])
  const domains = useMemo(() => computeSymmetricDomains(points, rightAxis), [points, rightAxis])
  const rules = useMemo(() => evaluateEvidenceRules(points), [points])
  const firedRules = rules.filter((rule) => rule.fired)
  const unitLabel = '变动股数(亿股)'
  const axisOption = RIGHT_AXIS_OPTIONS.find((option) => option.key === rightAxis) ?? RIGHT_AXIS_OPTIONS[0]

  const option = useMemo((): EChartsOption => ({
    animationDuration: 240,
    aria: { enabled: true, description: `${stockName} 前十大迁移主图：左轴为${unitLabel}有符号堆叠柱，右轴为${axisOption.label}。` },
    legend: { top: 4, right: 12, itemWidth: 12, itemHeight: 8, textStyle: { color: PALETTE.muted, fontSize: 11 } },
    grid: { left: 64, right: 64, top: 46, bottom: 64 },
    tooltip: {
      trigger: 'axis',
      confine: true,
      axisPointer: { type: 'shadow' },
      formatter: (params) => {
        const items = (Array.isArray(params) ? params : [params]) as Array<{ dataIndex: number }>
        const point = points[items[0]?.dataIndex ?? 0]
        return point ? pointTooltip(point) : ''
      },
    },
    xAxis: {
      type: 'category',
      data: points.map((point) => formatPeriod(point.period)),
      axisLabel: { color: PALETTE.muted, rotate: points.length > 6 ? 30 : 0, hideOverlap: true },
      axisLine: { lineStyle: { color: PALETTE.zero } },
    },
    yAxis: [
      {
        type: 'value',
        name: unitLabel,
        min: -domains.leftMax,
        max: domains.leftMax,
        nameTextStyle: { color: PALETTE.muted, fontSize: 10 },
        axisLabel: { color: PALETTE.muted },
        splitLine: { lineStyle: { color: PALETTE.grid } },
      },
      {
        type: 'value',
        name: `${axisOption.label}(${axisOption.unit})`,
        min: -domains.rightMax,
        max: domains.rightMax,
        nameTextStyle: { color: PALETTE.line, fontSize: 10 },
        axisLabel: { color: PALETTE.line },
        splitLine: { show: false },
      },
    ],
    series: [
      { name: '+ 新进前十边界持股', type: 'bar', stack: 'actions', barMaxWidth: 26, itemStyle: { color: PALETTE.entered, opacity: 0.55 }, data: points.map((point) => toYiShares(point.enteredBoundaryShares)) },
      { name: '+ 连续增持股数', type: 'bar', stack: 'actions', barMaxWidth: 26, itemStyle: { color: PALETTE.add }, data: points.map((point) => toYiShares(point.addedShares)) },
      { name: '- 连续减持股数', type: 'bar', stack: 'actions', barMaxWidth: 26, itemStyle: { color: PALETTE.reduce }, data: points.map((point) => (point.reducedShares === null ? null : -point.reducedShares / 100_000_000)) },
      { name: '- 退出前十边界持股', type: 'bar', stack: 'actions', barMaxWidth: 26, itemStyle: { color: PALETTE.exited, opacity: 0.55 }, data: points.map((point) => (point.exitedBoundaryShares === null ? null : -point.exitedBoundaryShares / 100_000_000)) },
      {
        name: axisOption.label,
        type: 'line',
        yAxisIndex: 1,
        connectNulls: false,
        symbolSize: 7,
        itemStyle: { color: PALETTE.line },
        lineStyle: { width: 2, color: PALETTE.line },
        data: points.map((point) => toFinite(rightAxisValue(point, rightAxis))),
        markLine: { silent: true, symbol: 'none', label: { show: false }, lineStyle: { color: PALETTE.zero, width: 1, type: 'dashed' }, data: [{ yAxis: 0 }] },
      },
    ],
  }), [points, domains, rightAxis, axisOption, stockName, unitLabel])

  return <section className="panel action-timeline-panel" aria-label="个股连续性主图">
    <header className="panel-heading action-timeline-heading">
      <div>
        <h2>前十大持股迁移（{stockName}）</h2>
        <div className="action-timeline-segments" role="radiogroup" aria-label="右轴指标">
          {RIGHT_AXIS_OPTIONS.map((optionItem) => (
            <label key={optionItem.key} className={optionItem.key === rightAxis ? 'is-selected' : ''}>
              <input type="radio" name="action-timeline-right-axis" checked={optionItem.key === rightAxis} onChange={() => setRightAxis(optionItem.key)} />
              <span>{optionItem.label}</span>
            </label>
          ))}
        </div>
      </div>
      <span className="panel-heading-note">股数为直接披露值 · 边界持股不等于买卖量 · 空值不补零</span>
    </header>
    {points.length ? (
      <Chart
        className="action-timeline-chart"
        ariaLabel={`${stockName}前十大迁移与${axisOption.label}`}
        option={option}
        onClick={(event) => {
          const index = points.findIndex((point) => formatPeriod(point.period) === event.name)
          if (index >= 0 && onQuarterClick) onQuarterClick(points[index].period)
        }}
      />
    ) : (
      <div className="chart-empty">暂无季度动作数据</div>
    )}
    {firedRules.length > 0 && (
      <ul className="evidence-rule-band" aria-label="证据规则">
        {firedRules.map((rule) => <li key={rule.id}>{rule.text}</li>)}
      </ul>
    )}
  </section>
}
