export const formatNumber = (value: number | null | undefined, digits = 0): string => {
  if (value === null || value === undefined || Number.isNaN(value)) return '-'
  return new Intl.NumberFormat('zh-CN', {
    maximumFractionDigits: digits,
    minimumFractionDigits: digits,
  }).format(value)
}

export const signedNumber = (value: number, digits = 0): string => `${value > 0 ? '+' : ''}${formatNumber(value, digits)}`

export const formatCurrencyYi = (value: number | null | undefined, digits = 2): string => {
  if (value === null || value === undefined || Number.isNaN(value)) return '-'
  return `${value > 0 ? '+' : ''}${formatNumber(value / 100_000_000, digits)}亿`
}

export const formatPercent = (value: number | null | undefined, digits = 2): string => {
  if (value === null || value === undefined || Number.isNaN(value)) return '-'
  return `${formatNumber(value * 100, digits)}%`
}

export const signedPercent = (value: number | null | undefined, digits = 2): string => {
  if (value === null || value === undefined || Number.isNaN(value)) return '-'
  return `${value > 0 ? '+' : ''}${formatNumber(value * 100, digits)}%`
}

export const formatPercentPoints = (value: number | null | undefined, digits = 2): string => {
  if (value === null || value === undefined || Number.isNaN(value)) return '-'
  return `${value > 0 ? '+' : ''}${formatNumber(value, digits)}%`
}

export const formatPrice = (value: number | null | undefined, digits = 2): string => {
  if (value === null || value === undefined || Number.isNaN(value)) return '-'
  return `${formatNumber(value, digits)}元`
}

export const formatPeriod = (value: string): string => {
  const match = /^(\d{4})-(03-31|06-30|09-30|12-31)$/.exec(value)
  if (!match) return value || '-'
  const quarter = { '03-31': 1, '06-30': 2, '09-30': 3, '12-31': 4 }[match[2]]
  return `${match[1]}Q${quarter}`
}

export const qualityLabel = (quality: string): string => (quality ? `质量 ${quality}` : '质量待定')

export const actionLabel = (action: string): string => {
  const labels: Record<string, string> = {
    add: '增持',
    reduce: '减持',
    new: '新进',
    exit: '退出',
    entered_top10: '新进前十',
    exited_top10: '退出前十',
    flat: '持平',
  }
  return labels[action] ?? (action || '-')
}
