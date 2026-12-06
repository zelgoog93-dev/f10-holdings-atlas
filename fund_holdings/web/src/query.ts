import type { AmountCoverageFilter, ApiFilters, DashboardRoute, DirectionFilter, ViewId } from './domain'

const validViews = new Set<ViewId>(['overview', 'industry', 'stock', 'fund', 'institutions', 'quality'])

export const defaultRoute: DashboardRoute = {
  view: 'overview',
  period: '',
  countUnit: 'product',
  stock: '',
  industry: '',
  concept: '',
  quality: '',
  minFundCount: 0,
  watchPoolOnly: false,
  fund: '',
  minPositiveStreak: 0,
  qoqDirection: '',
  yoyDirection: '',
  amountCoverage: '',
}

const positiveInteger = (value: string | null): number => {
  const parsed = Number(value)
  return Number.isInteger(parsed) && parsed > 0 ? parsed : 0
}

const directionFilter = (value: string | null): DirectionFilter => value === 'positive' || value === 'negative' ? value : ''

const amountCoverageFilter = (value: string | null): AmountCoverageFilter => value === 'covered' || value === 'high' ? value : ''

export const routeFromSearch = (search: string): DashboardRoute => {
  const params = new URLSearchParams(search)
  const view = params.get('view')
  return {
    ...defaultRoute,
    view: view && validViews.has(view as ViewId) ? (view as ViewId) : defaultRoute.view,
    period: params.get('period') ?? '',
    countUnit: params.get('count_unit') === 'share' ? 'share' : 'product',
    stock: params.get('stock') ?? '',
    industry: params.get('industry') ?? '',
    concept: params.get('concept') ?? '',
    quality: ['A', 'B', 'C', 'D', 'E'].includes(params.get('quality') ?? '') ? (params.get('quality') as DashboardRoute['quality']) : '',
    minFundCount: positiveInteger(params.get('min_fund_count')),
    watchPoolOnly: params.get('watch_pool') === 'true',
    fund: params.get('fund') ?? '',
    minPositiveStreak: positiveInteger(params.get('positive_streak')),
    qoqDirection: directionFilter(params.get('qoq_direction')),
    yoyDirection: directionFilter(params.get('yoy_direction')),
    amountCoverage: amountCoverageFilter(params.get('amount_coverage')),
  }
}

export const routeToSearch = (route: DashboardRoute): string => {
  const params = new URLSearchParams()
  params.set('view', route.view)
  if (route.period) params.set('period', route.period)
  if (route.countUnit !== 'product') params.set('count_unit', route.countUnit)
  if (route.stock) params.set('stock', route.stock)
  if (route.industry) params.set('industry', route.industry)
  if (route.concept) params.set('concept', route.concept)
  if (route.quality) params.set('quality', route.quality)
  if (route.minFundCount > 0) params.set('min_fund_count', String(route.minFundCount))
  if (route.watchPoolOnly) params.set('watch_pool', 'true')
  if (route.fund) params.set('fund', route.fund)
  if (route.minPositiveStreak > 0) params.set('positive_streak', String(route.minPositiveStreak))
  if (route.qoqDirection) params.set('qoq_direction', route.qoqDirection)
  if (route.yoyDirection) params.set('yoy_direction', route.yoyDirection)
  if (route.amountCoverage) params.set('amount_coverage', route.amountCoverage)
  return params.toString()
}

export const apiFilters = (route: DashboardRoute): ApiFilters => ({
  period: route.period,
  countUnit: route.countUnit,
  industry: route.industry,
  concept: route.concept,
  quality: route.quality,
  minFundCount: route.minFundCount,
  watchPool: route.watchPoolOnly,
})
