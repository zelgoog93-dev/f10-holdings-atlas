import { describe, expect, it } from 'vitest'
import type { EChartsOption } from 'echarts'
import { preserveDataZoomRanges } from './Chart'

describe('preserveDataZoomRanges', () => {
  it('accepts the empty option state during initial chart mount', () => {
    const next: EChartsOption = { dataZoom: [{ type: 'inside', start: 0, end: 100 }] }
    expect(preserveDataZoomRanges(next, undefined)).toBe(next)
  })

  it('keeps both axis windows across a focus-only option refresh', () => {
    const next: EChartsOption = {
      dataZoom: [
        { type: 'inside', xAxisIndex: [0], start: 0, end: 100 },
        { type: 'inside', yAxisIndex: [0], start: 0, end: 100 },
      ],
    }
    const current: EChartsOption = {
      dataZoom: [
        { type: 'inside', xAxisIndex: [0], start: 18, end: 62 },
        { type: 'inside', yAxisIndex: [0], start: 24, end: 71 },
      ],
    }

    const result = preserveDataZoomRanges(next, current)
    expect(result.dataZoom).toMatchObject([
      { start: 18, end: 62 },
      { start: 24, end: 71 },
    ])
    expect(next.dataZoom).toMatchObject([
      { start: 0, end: 100 },
      { start: 0, end: 100 },
    ])
  })
})
