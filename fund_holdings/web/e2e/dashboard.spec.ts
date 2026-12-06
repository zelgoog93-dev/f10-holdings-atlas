import { expect, test } from '@playwright/test'

test('dashboard renders, filters, drills down, and exports', async ({ page }, testInfo) => {
  const consoleErrors: string[] = []
  page.on('console', (message) => {
    if (message.type() === 'error') consoleErrors.push(message.text())
  })

  await page.goto('/')
  await expect(page.getByRole('heading', { name: '基金持仓研究' })).toBeVisible()
  await expect(page.locator('.run-meta')).toContainText('PASSED')
  await expect(page.getByLabel('报告期')).toHaveValue('2026-03-31')
  await expect(page.getByText('持仓动作象限', { exact: true })).toBeVisible()
  await expect(page.locator('.chart-definition').first()).toContainText('横轴')
  await expect(page.locator('.chart-definition').first()).toContainText('纵轴')
  await expect(page.locator('.chart-definition').first()).toContainText('公告日前复权价')
  await expect(page.locator('.chart-definition').first()).toContainText('流通股本')
  await expect(page.locator('.chart-definition').first()).toContainText('新进/退出前十仅保留家数')
  await expect(page.getByRole('tab', { name: '全景' })).toContainText('全景')
  await expect(page.locator('canvas').first()).toBeVisible()
  const overviewCanvas = await page.locator('canvas').first().evaluate((canvas) => ({
    width: canvas.width,
    height: canvas.height,
    dataLength: canvas.toDataURL('image/png').length,
  }))
  expect(overviewCanvas.width).toBeGreaterThan(0)
  expect(overviewCanvas.height).toBeGreaterThan(0)
  expect(overviewCanvas.dataLength).toBeGreaterThan(1_000)

  const viewport = page.viewportSize()
  await page.screenshot({
    path: testInfo.outputPath(`dashboard-overview-${testInfo.project.name}-${viewport?.width ?? 0}x${viewport?.height ?? 0}.png`),
    fullPage: true,
  })

  const meta = await page.request.get('/api/v1/meta')
  expect(meta.ok()).toBeTruthy()
  expect((await meta.json()).published_periods.at(-1)).toBe('2026-03-31')

  await page.getByRole('tab', { name: '二级行业' }).click()
  const industryFilter = page.getByRole('combobox', { name: '二级行业', exact: true })
  const conceptFilter = page.getByRole('combobox', { name: '概念', exact: true })
  await industryFilter.selectOption('半导体')
  await expect(conceptFilter).toBeEnabled()
  await expect(conceptFilter.locator('option[value="存储芯片"]')).toHaveCount(1)
  await expect(conceptFilter.locator('option[value="白酒概念"]')).toHaveCount(0)
  await conceptFilter.selectOption('存储芯片')
  await expect(industryFilter).toBeEnabled()
  await expect(industryFilter.locator('option[value="半导体"]')).toHaveCount(1)
  await expect(industryFilter.locator('option[value="白酒"]')).toHaveCount(0)
  await expect(page.getByText('半导体 季度热图', { exact: true })).toBeVisible()

  await page.getByLabel('股票').fill('688120')
  await page.getByRole('tab', { name: '个股' }).click()
  await expect(page.getByText('华海清科 季度动作', { exact: true })).toBeVisible()
  await expect(page.getByText('相关基金明细', { exact: true })).toBeVisible()

  const firstFund = page.getByRole('table', { name: '相关基金明细' }).getByRole('button').first()
  await expect(firstFund).toBeVisible()
  await firstFund.click()
  await expect(page.getByText('持仓反查', { exact: true })).toBeVisible()

  await page.getByRole('tab', { name: '数据质量' }).click()
  await expect(page.getByText('观察池原因', { exact: true })).toBeVisible()
  await expect(page.locator('.reason-list span').first()).toBeVisible()

  const downloadPromise = page.waitForEvent('download')
  const exportButton = page.getByRole('button', { name: /导出 CSV/ })
  const exportTextFits = await exportButton.evaluate((button) => button.scrollWidth <= button.clientWidth + 1)
  expect(exportTextFits).toBeTruthy()
  await exportButton.click()
  const download = await downloadPromise
  expect(download.suggestedFilename()).toContain('基金持仓')

  const layout = await page.evaluate(() => ({
    bodyWidth: document.body.scrollWidth,
    viewportWidth: document.documentElement.clientWidth,
    qualityTableWidth: document.querySelector('.quality-table')?.scrollWidth ?? 0,
    qualityViewportWidth: document.querySelector('.quality-table')?.parentElement?.clientWidth ?? 0,
  }))
  expect(layout.bodyWidth).toBeLessThanOrEqual(layout.viewportWidth + 1)
  if ((viewport?.width ?? 0) <= 700) expect(layout.qualityTableWidth).toBeGreaterThan(layout.qualityViewportWidth)
  expect(consoleErrors).toEqual([])

  await page.screenshot({
    path: testInfo.outputPath(`dashboard-quality-${testInfo.project.name}-${viewport?.width ?? 0}x${viewport?.height ?? 0}.png`),
    fullPage: true,
  })
})

test('quadrant wheel zoom persists across hover and double-click resets it', async ({ page }, testInfo) => {
  test.skip(testInfo.project.name !== 'desktop', 'mouse-wheel interaction is desktop-specific')
  await page.goto('/?period=2026-03-31')
  const chart = page.locator('.quadrant-chart')
  await expect(chart).toBeVisible()
  await expect(chart).toHaveAttribute('data-zoomed', 'false')

  const bounds = await chart.boundingBox()
  expect(bounds).not.toBeNull()
  const point = {
    x: (bounds?.x ?? 0) + (bounds?.width ?? 0) * 0.72,
    y: (bounds?.y ?? 0) + (bounds?.height ?? 0) * 0.42,
  }
  await page.mouse.move(point.x, point.y)
  const scrollBefore = await page.evaluate(() => window.scrollY)
  await page.mouse.wheel(0, -520)
  await expect(chart).toHaveAttribute('data-zoomed', 'true')
  expect(await page.evaluate(() => window.scrollY)).toBe(scrollBefore)

  await page.mouse.move(point.x + 16, point.y + 10)
  await page.waitForTimeout(500)
  await expect(chart).toHaveAttribute('data-zoomed', 'true')

  await page.mouse.dblclick(point.x, point.y)
  await expect(chart).toHaveAttribute('data-zoomed', 'false')
})
