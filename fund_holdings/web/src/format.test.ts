import { describe, expect, it } from 'vitest'
import { formatCurrencyYi, formatPercent, formatPeriod } from './format'

describe('formatPeriod', () => {
  it('renders standard quarter ends as quarter labels', () => {
    expect(formatPeriod('2026-03-31')).toBe('2026Q1')
    expect(formatPeriod('2025-12-31')).toBe('2025Q4')
  })

  it('keeps non-standard values inspectable', () => {
    expect(formatPeriod('2026-04-01')).toBe('2026-04-01')
  })
})

describe('financial chart formatting', () => {
  it('formats capital flow in 亿元 and ownership as a percentage', () => {
    expect(formatCurrencyYi(250_000_000)).toBe('+2.50亿')
    expect(formatCurrencyYi(-120_000_000)).toBe('-1.20亿')
    expect(formatPercent(0.035)).toBe('3.50%')
  })

  it('keeps missing evidence distinct from zero', () => {
    expect(formatCurrencyYi(null)).toBe('-')
    expect(formatPercent(null)).toBe('-')
  })
})
