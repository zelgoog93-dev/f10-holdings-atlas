import { describe, expect, it } from 'vitest'
import { routeFromSearch, routeToSearch } from './query'


describe('institution top-level route', () => {
  it('accepts and round-trips the additive institution view', () => {
    const route = routeFromSearch('?view=institutions&period=2026-03-31&stock=600001')

    expect(route.view).toBe('institutions')
    expect(route.period).toBe('2026-03-31')
    expect(route.stock).toBe('600001')
    expect(routeFromSearch(`?${routeToSearch(route)}`)).toEqual(route)
  })
})
