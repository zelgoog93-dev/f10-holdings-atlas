import { expect, test, type Locator, type Page } from '@playwright/test'

const sourceBaseUrl = process.env.FUND_HOLDINGS_E2E_BASE_URL

const gotoDashboard = async (page: Page, path: string): Promise<void> => {
  if (!sourceBaseUrl) {
    await page.goto(path)
    return
  }
  await page.route('**/api/**', async (route) => {
    const requestUrl = new URL(route.request().url())
    const response = await route.fetch({
      url: `http://127.0.0.1:8765${requestUrl.pathname}${requestUrl.search}`,
    })
    await route.fulfill({ response })
  })
  await page.goto(new URL(path, `${sourceBaseUrl}/`).toString())
}

test.afterEach(async ({ page }) => {
  if (sourceBaseUrl) await page.unrouteAll({ behavior: 'ignoreErrors' })
})

const hoverScatterPoint = async (page: Page, chart: Locator): Promise<Locator> => {
  const canvas = chart.locator('canvas').first()
  await expect(canvas).toBeVisible()
  const box = await canvas.boundingBox()
  if (!box) throw new Error('overview chart canvas has no layout box')
  const candidates = await canvas.evaluate((node) => {
    const surface = node as HTMLCanvasElement
    const context = surface.getContext('2d', { willReadFrequently: true })
    if (!context) return [] as Array<{ x: number; y: number }>
    const pixels = context.getImageData(0, 0, surface.width, surface.height).data
    const palette = [
      [198, 63, 54], [23, 130, 82], [63, 112, 170], [189, 132, 19],
      [222, 144, 138], [120, 182, 154], [144, 172, 206], [217, 184, 118],
    ]
    const points: Array<{ x: number; y: number }> = []
    const scaleX = surface.getBoundingClientRect().width / surface.width
    const scaleY = surface.getBoundingClientRect().height / surface.height
    for (let y = Math.floor(surface.height * 0.12); y < surface.height * 0.88; y += 2) {
      for (let x = Math.floor(surface.width * 0.06); x < surface.width * 0.98; x += 2) {
        const offset = (y * surface.width + x) * 4
        if (pixels[offset + 3] < 100) continue
        const matchesSeries = palette.some(([red, green, blue]) => (
          Math.abs(pixels[offset] - red) <= 24
          && Math.abs(pixels[offset + 1] - green) <= 24
          && Math.abs(pixels[offset + 2] - blue) <= 24
        ))
        if (!matchesSeries) continue
        const point = { x: x * scaleX, y: y * scaleY }
        if (points.every((existing) => Math.hypot(existing.x - point.x, existing.y - point.y) >= 9)) {
          points.push(point)
          if (points.length >= 160) return points
        }
      }
    }
    return points
  })
  const tooltip = page.locator('.chart-tooltip')
  for (const point of candidates) {
    await page.mouse.move(box.x + point.x, box.y + point.y)
    await page.waitForTimeout(20)
    if (await tooltip.count() && await tooltip.last().isVisible()) return tooltip.last()
  }
  for (const point of candidates) {
    const clientX = box.x + point.x
    const clientY = box.y + point.y
    await canvas.dispatchEvent('pointermove', { clientX, clientY, pointerType: 'mouse', isPrimary: true })
    await canvas.dispatchEvent('mousemove', { clientX, clientY })
    await page.waitForTimeout(20)
    if (await tooltip.count() && await tooltip.last().isVisible()) return tooltip.last()
  }
  throw new Error(`overview scatter did not expose a tooltip from ${candidates.length} rendered probes`)
}

test('quality filter exposes C and D while the watch pool remains A/B-only', async ({ page }) => {
  await gotoDashboard(page, '/?period=2026-03-31')

  const qualityFilter = page.locator('.quality-filter select')
  await expect(qualityFilter).toBeEnabled()
  const qualityOptions = await qualityFilter.locator('option').evaluateAll((options) => options.map((option) => ({
    label: option.textContent?.trim() ?? '',
    value: (option as HTMLOptionElement).value,
  })))
  expect(qualityOptions).toEqual([
    { label: '全部', value: '' },
    { label: 'A', value: 'A' },
    { label: 'B', value: 'B' },
    { label: 'C', value: 'C' },
    { label: 'D', value: 'D' },
    { label: 'E 不可用/排除', value: 'E' },
  ])

  await page.getByRole('tab', { name: '数据质量' }).click()
  const watchTable = page.getByRole('table', { name: '观察池原因' })
  await expect(watchTable).toBeVisible()
  const watchGrades = await watchTable.locator('tbody tr').evaluateAll((rows) => rows
    .map((row) => row.querySelectorAll('td')[3]?.textContent?.trim() ?? '')
    .filter(Boolean))
  expect(watchGrades.length).toBeGreaterThan(0)
  expect(watchGrades.every((grade) => grade === 'A' || grade === 'B')).toBe(true)
  await expect(watchTable.getByText('质量为 A/B').first()).toBeVisible()
})

test('v2.1 overview and stock continuity views expose current, QoQ, and YoY without layout overflow', async ({ page }) => {
  await gotoDashboard(page, '/?period=2026-03-31')
  await expect(page.getByRole('heading', { name: '基金持仓研究' })).toBeVisible()
  await expect(page.getByText('持仓动作象限', { exact: true })).toBeVisible()

  const overviewDefinition = page.locator('.chart-definition').first()
  await expect(overviewDefinition).toContainText(/当前|本期/)

  const overviewChart = page.getByRole('img', { name: /当前报告期持仓动作四象限/ }).first()
  await expect(overviewChart).toBeVisible()
  const overviewTooltip = await hoverScatterPoint(page, overviewChart)
  await expect(overviewTooltip).toContainText('当前')
  await expect(overviewTooltip).toContainText('环比')
  await expect(overviewTooltip).toContainText('同比')

  await page.getByLabel('股票').fill('688120')
  await page.getByRole('tab', { name: '个股' }).click()
  await expect(page.getByText('华海清科 季度动作', { exact: true })).toBeVisible()
  await expect(page.getByRole('img', { name: /季度动作|连续/ })).toBeVisible()
  const continuityTable = page.getByRole('table', { name: '当前环比同比连续性指标' })
  await expect(continuityTable).toBeVisible()
  await expect(continuityTable).toContainText('当前')
  await expect(continuityTable).toContainText('环比')
  await expect(continuityTable).toContainText('同比')

  await page.getByRole('tab', { name: '数据质量' }).click()
  await expect(page.getByText('观察池原因', { exact: true })).toBeVisible()
  await expect(page.getByRole('heading', { name: '持仓数据质量' })).toBeVisible()
  await expect(page.getByRole('heading', { name: '估值数据质量' })).toBeVisible()
  await expect(page.getByRole('heading', { name: '分析就绪等级' })).toBeVisible()
  await expect(page.getByRole('heading', { name: 'F10 核验状态' })).toBeVisible()

  const layout = await page.evaluate(() => {
    const viewportWidth = document.documentElement.clientWidth
    const visible = [...document.querySelectorAll<HTMLElement>('body *')].filter((element) => {
      const style = getComputedStyle(element)
      return style.display !== 'none' && style.visibility !== 'hidden' && element.getBoundingClientRect().width > 0
    })
    const overflow = visible
      .filter((element) => !element.closest('.table-scroll, .tab-list'))
      .map((element) => ({ tag: element.tagName, className: element.className, rect: element.getBoundingClientRect().toJSON() }))
      .filter(({ rect }) => rect.left < -1 || rect.right > viewportWidth + 1)
    return { bodyWidth: document.body.scrollWidth, viewportWidth, overflow }
  })
  expect(layout.bodyWidth).toBeLessThanOrEqual(layout.viewportWidth + 1)
  expect(layout.overflow).toEqual([])
})
