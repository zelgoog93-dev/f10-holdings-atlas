import { renderToStaticMarkup } from 'react-dom/server'
import { afterEach, describe, expect, it, vi } from 'vitest'
import App from './App'

describe('App institution period boundary', () => {
  afterEach(() => vi.unstubAllGlobals())

  it('does not bootstrap institution filters from the fund route period', () => {
    vi.stubGlobal('window', {
      location: {
        pathname: '/',
        search: '?view=institutions&period=2026-06-30',
      },
      history: { replaceState: vi.fn() },
      addEventListener: vi.fn(),
      removeEventListener: vi.fn(),
    })

    const html = renderToStaticMarkup(<App />)
    const institutionPeriodSelect = html.match(/institution-filter-period[\s\S]*?<\/select>/)?.[0] ?? ''

    expect(html).toContain('机构持仓研究')
    expect(institutionPeriodSelect).toContain('载入中')
    expect(institutionPeriodSelect).not.toContain('2026Q2')
    expect(institutionPeriodSelect).not.toContain('2026-06-30')
  })
})
