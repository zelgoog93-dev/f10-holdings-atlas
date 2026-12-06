import { expect, test, type Page } from '@playwright/test'

const previewBaseUrl = process.env.FUND_HOLDINGS_Q2_PREVIEW_URL ?? 'http://127.0.0.1:8766'

const meta = {
  periods: ['2026-03-31', '2026-06-30'],
  industries: ['软件开发'],
  concepts: ['人工智能'],
  run_id: 'q2-preview',
  schema_version: '2.1.0',
  status: 'PASSED',
  release_status: 'FETCHED_PARTIAL',
  max_period_end: '2026-06-30',
  is_provisional: true,
  coverage_as_of: '2026-07-16T06:15:00Z',
  exit_interpretation_enabled: false,
  share_universe_count: 4,
  product_universe_count: 3,
  confirmed_count: 2,
  confirmed_ratio: 0.5,
  disclosed_with_a_share_count: 1,
  disclosed_with_a_share_ratio: 0.25,
  not_available_count: 1,
  not_available_ratio: 0.25,
  failed_count: 1,
  failed_ratio: 0.25,
}

const stockRow = {
  report_period_end: '2026-06-30',
  stock_code: '600001.SH',
  stock_name: '示例证券',
  industry_l2_name: '软件开发',
  concept_tags: '人工智能',
  holder_product_count: 2,
  add_product_count: 1,
  reduce_product_count: 0,
  entered_top10_product_count: 1,
  exited_top10_product_count: 1,
  continuous_top10_product_count: 1,
  observable_flow_product_count: 1,
  net_observed_capital_flow_qfq: 100000000,
  gross_observed_capital_flow_qfq: 120000000,
  top10_disclosed_shares_pct_circulating_shares: 0.03,
  report_period_qfq_close: 20,
  report_period_return_pct: 0.05,
  quality_grade: 'A',
  watch_pool_eligible: true,
}

const timeline = [
  { ...stockRow, report_period_end: '2026-03-31', exited_top10_product_count: 1, net_observed_capital_flow_qfq: 80000000, report_period_qfq_close: 19 },
  stockRow,
]

const fundRows = [
  {
    product_id: 'product-add', product_name: '增持基金', stock_code: '600001.SH', stock_name: '示例证券',
    report_period_end: '2026-06-30', top10_action: 'add', previous_shares: 100, current_shares: 120,
    previous_market_value: 1900, current_market_value: 2400, observed_capital_flow_qfq: 400, quality_grade: 'A',
  },
  {
    product_id: 'product-exit', product_name: '暂不解读基金', stock_code: '600001.SH', stock_name: '示例证券',
    report_period_end: '2026-06-30', top10_action: 'exited_top10', previous_shares: 100, current_shares: 0,
    previous_market_value: 1900, current_market_value: 0, observed_capital_flow_qfq: null, quality_grade: 'A',
  },
]

const stockDetail = {
  stock: { stock_code: '600001.SH', stock_name: '示例证券', quality_grade: 'A' },
  timeline,
  funds: fundRows,
  post_report_tracking: {
    status: 'partial',
    stock_code: '600001.SH',
    report_period_end: '2026-06-30',
    as_of: '2026-07-16T06:25:00Z',
    evidence_only: true,
    top10_holders: {
      status: 'available', source_relation: 'reference.company_top10_holders', row_count: 1, evidence_only: true,
      items: [{ holder_name: '股东甲', holder_type: '机构', ann_date: '20260715', end_date: '20260630', hold_amount: 1000, hold_ratio: 5.5, hold_float_ratio: 6.1, hold_change: 100 }],
    },
    top10_floatholders: {
      status: 'available', source_relation: 'reference.company_top10_floatholders', row_count: 1, evidence_only: true,
      items: [{ holder_name: '股东甲', holder_type: '机构', ann_date: '20260715', end_date: '20260630', hold_amount: 1000, hold_ratio: 5.5, hold_float_ratio: 6.1, hold_change: 100 }],
    },
    holder_number: {
      status: 'available', source_relation: 'reference.company_holdernumber', row_count: 2, evidence_only: true,
      items: [{ end_date: '20260630', holder_num: 900 }, { end_date: '20260331', holder_num: 1000 }],
      qoq_change: -100, qoq_ratio: -0.1, qoq_status: 'available',
    },
    holder_trades: {
      status: 'indeterminate', reason: 'company_holdertrade_no_rows_indeterminate_not_evidence_of_no_trade',
      source_relation: 'reference.company_holdertrade', row_count: 0, evidence_only: true, items: [],
    },
  },
}

const installApiFixture = async (page: Page): Promise<void> => {
  await page.route('**/api/v1/**', async (route) => {
    const url = new URL(route.request().url())
    let json: unknown
    if (url.pathname.endsWith('/meta')) json = meta
    else if (url.pathname.endsWith('/facets')) json = {
      period: url.searchParams.get('period') || '2026-06-30',
      industries: meta.industries,
      concepts: meta.concepts,
      selected_industry: url.searchParams.get('industry') || '',
      selected_concept: url.searchParams.get('concept') || '',
    }
    else if (url.pathname.endsWith('/quadrant')) json = { items: url.searchParams.get('entity') === 'industry' ? [{ ...stockRow, industry_l2_name: '软件开发' }] : [stockRow], total: 1 }
    else if (url.pathname.includes('/stocks/')) json = stockDetail
    else if (url.pathname.includes('/industries/')) json = { industry: { industry_l2_name: '软件开发' }, timeline, funds: fundRows }
    else if (url.pathname.includes('/funds/')) json = { fund: { product_id: 'product-add', product_name: '增持基金' }, timeline, funds: fundRows }
    else if (url.pathname.endsWith('/quality')) json = { summary: [{ grade: 'A', count: 1 }], watch_pool: [] }
    else json = { detail: 'fixture endpoint unavailable' }
    await route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(json) })
  })
}

test('Q2 partial release remains explicit across responsive stock workflows', async ({ page }, testInfo) => {
  await installApiFixture(page)
  await page.goto(`${previewBaseUrl}/?period=2026-06-30&stock=600001.SH`)

  for (const tab of ['全景', '二级行业', '个股', '基金反查', '数据质量']) {
    await expect(page.getByRole('tab', { name: tab })).toBeVisible()
  }
  const banner = page.getByRole('status', { name: '2026Q2 暂定/部分披露' })
  await expect(banner).toBeVisible()
  await expect(banner).toContainText('已确认 2 / 4（50.0%）')
  await expect(banner).toContainText('数据截至 2026-07-16 06:15')
  const exitGuard = banner.getByText('退出解读关闭')
  await expect(exitGuard).toHaveAttribute('title', /不得解释为退出或清仓/)

  const scatter = page.getByRole('img', { name: /当前报告期持仓动作四象限/ })
  await expect(scatter).toBeVisible()
  await page.getByRole('tab', { name: '个股' }).click()
  await expect(page.getByText('报告期后跟踪', { exact: true })).toBeVisible()
  await expect(page.getByRole('table', { name: '前十大股东' })).toContainText('股东甲')
  await expect(page.getByLabel('股东户数环比')).toContainText('-10.00%')
  await expect(page.getByText(/不能据此推断没有重要股东交易/)).toBeVisible()

  const funds = page.getByRole('table', { name: '相关基金明细' })
  await expect(funds.locator('tbody tr')).toHaveCount(1)
  await expect(funds).toContainText('增持基金')
  await expect(funds).not.toContainText('暂不解读基金')
  await page.screenshot({ path: testInfo.outputPath('q2-provisional.png'), fullPage: true })

  const overflow = await page.evaluate(() => {
    const viewportWidth = document.documentElement.clientWidth
    const elements = [...document.querySelectorAll<HTMLElement>('body *')]
      .filter((element) => !element.closest('.table-scroll, .tab-list') && getComputedStyle(element).display !== 'none')
      .map((element) => ({ tag: element.tagName, className: element.className, rect: element.getBoundingClientRect().toJSON() }))
      .filter(({ rect }) => rect.width > 0 && (rect.left < -1 || rect.right > viewportWidth + 1))
    return { bodyWidth: document.body.scrollWidth, viewportWidth, overflow: elements }
  })
  expect(overflow.bodyWidth).toBeLessThanOrEqual(overflow.viewportWidth + 1)
  expect(overflow.overflow).toEqual([])
})
