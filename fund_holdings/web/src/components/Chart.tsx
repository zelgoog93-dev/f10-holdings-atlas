import { useEffect, useRef } from 'react'
import type { EChartsOption } from 'echarts'
import { BarChart, HeatmapChart, LineChart, ScatterChart } from 'echarts/charts'
import {
  AriaComponent,
  DataZoomComponent,
  GridComponent,
  LegendComponent,
  MarkLineComponent,
  ToolboxComponent,
  TooltipComponent,
  VisualMapComponent,
} from 'echarts/components'
import { init, use, type EChartsType } from 'echarts/core'
import { CanvasRenderer } from 'echarts/renderers'

use([
  BarChart,
  HeatmapChart,
  LineChart,
  ScatterChart,
  AriaComponent,
  DataZoomComponent,
  GridComponent,
  LegendComponent,
  MarkLineComponent,
  ToolboxComponent,
  TooltipComponent,
  VisualMapComponent,
  CanvasRenderer,
])

export interface ChartClick {
  componentType?: string
  seriesType?: string
  data?: unknown
  name?: string
  value?: unknown
}

interface ChartProps {
  option: EChartsOption
  className?: string
  ariaLabel?: string
  interactionKey?: string
  resetZoomOnDoubleClick?: boolean
  onClick?: (event: ChartClick) => void
  onHover?: (event: ChartClick) => void
  onLeave?: () => void
}

type DataZoomRange = { start?: number; end?: number }

const dataZoomArray = (value: EChartsOption['dataZoom']): DataZoomRange[] => {
  if (!value) return []
  return (Array.isArray(value) ? value : [value]) as DataZoomRange[]
}

export const preserveDataZoomRanges = (next: EChartsOption, current?: EChartsOption): EChartsOption => {
  if (!current) return next
  const nextZooms = dataZoomArray(next.dataZoom)
  const currentZooms = dataZoomArray(current.dataZoom)
  if (!nextZooms.length || !currentZooms.length) return next
  return {
    ...next,
    dataZoom: nextZooms.map((zoom, index) => {
      const previous = currentZooms[index]
      if (!previous) return zoom
      return {
        ...zoom,
        ...(typeof previous.start === 'number' ? { start: previous.start } : {}),
        ...(typeof previous.end === 'number' ? { end: previous.end } : {}),
      }
    }),
  }
}

const updateZoomAttribute = (chart: EChartsType, element: HTMLDivElement | null) => {
  if (!element) return
  const current = chart.getOption() as EChartsOption | undefined
  const zooms = dataZoomArray(current?.dataZoom)
  const zoomed = zooms.some((zoom) =>
    (typeof zoom.start === 'number' && zoom.start > 0.01)
    || (typeof zoom.end === 'number' && zoom.end < 99.99))
  element.dataset.zoomed = String(zoomed)
}

export const Chart = ({ option, className = '', ariaLabel = '数据图表', interactionKey = '', resetZoomOnDoubleClick = false, onClick, onHover, onLeave }: ChartProps) => {
  const elementRef = useRef<HTMLDivElement | null>(null)
  const chartRef = useRef<EChartsType | null>(null)
  const interactionKeyRef = useRef(interactionKey)
  const lastOptionRef = useRef<EChartsOption | null>(null)

  useEffect(() => {
    const element = elementRef.current
    if (!element) return undefined
    const chart = init(element, undefined, { renderer: 'canvas' })
    chartRef.current = chart
    const syncZoomState = () => updateZoomAttribute(chart, element)
    chart.on('datazoom', syncZoomState)
    chart.on('restore', syncZoomState)
    const observer = new ResizeObserver(() => chart.resize())
    observer.observe(element)
    return () => {
      observer.disconnect()
      chart.off('datazoom', syncZoomState)
      chart.off('restore', syncZoomState)
      chart.dispose()
      chartRef.current = null
      lastOptionRef.current = null
    }
  }, [])

  useEffect(() => {
    const chart = chartRef.current
    if (!chart) return
    const sameInteraction = interactionKeyRef.current === interactionKey
    // Identity guard: a re-render that produces the same option object must not
    // rebuild the chart (a full notMerge reset is what made hover jitter).
    if (sameInteraction && option === lastOptionRef.current) return
    const nextOption = sameInteraction
      ? preserveDataZoomRanges(option, chart.getOption() as EChartsOption | undefined)
      : option
    chart.setOption(nextOption, { notMerge: true, lazyUpdate: true })
    lastOptionRef.current = option
    interactionKeyRef.current = interactionKey
    updateZoomAttribute(chart, elementRef.current)
  }, [interactionKey, option])

  useEffect(() => {
    const chart = chartRef.current
    if (!chart || !resetZoomOnDoubleClick) return undefined
    const resetZoom = () => {
      const current = chart.getOption() as EChartsOption | undefined
      dataZoomArray(current?.dataZoom).forEach((_, dataZoomIndex) => {
        chart.dispatchAction({ type: 'dataZoom', dataZoomIndex, start: 0, end: 100 })
      })
      updateZoomAttribute(chart, elementRef.current)
    }
    const renderer = chart.getZr()
    renderer.on('dblclick', resetZoom)
    return () => renderer.off('dblclick', resetZoom)
  }, [resetZoomOnDoubleClick])

  useEffect(() => {
    const chart = chartRef.current
    if (!chart) return undefined
    const listener = (event: unknown) => onClick?.(event as ChartClick)
    chart.off('click')
    if (onClick) chart.on('click', listener)
    return () => { chart.off('click', listener) }
  }, [onClick])

  useEffect(() => {
    const chart = chartRef.current
    if (!chart) return undefined
    const hoverListener = (event: unknown) => onHover?.(event as ChartClick)
    const leaveListener = () => onLeave?.()
    chart.off('mouseover')
    chart.off('globalout')
    if (onHover) chart.on('mouseover', hoverListener)
    if (onLeave) chart.on('globalout', leaveListener)
    return () => {
      chart.off('mouseover', hoverListener)
      chart.off('globalout', leaveListener)
    }
  }, [onHover, onLeave])

  return <div ref={elementRef} className={`chart ${className}`} role="img" aria-label={ariaLabel} data-zoomed="false" />
}
