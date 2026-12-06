import { expect, test, type Locator, type Page } from '@playwright/test'

const expectCanvasPainted = async (canvas: Locator): Promise<void> => {
  await expect(canvas).toBeVisible()
  const paintedPixels = await canvas.evaluate((node) => {
    const surface = node as HTMLCanvasElement
    const context = surface.getContext('2d', { willReadFrequently: true })
    if (!context) return 0
    const pixels = context.getImageData(0, 0, surface.width, surface.height).data
    let painted = 0
    for (let offset = 3; offset < pixels.length; offset += 4) {
      if (pixels[offset] > 0) painted += 1
    }
    return painted
  })
  expect(paintedPixels).toBeGreaterThan(100)
}

const expectNoHorizontalPageOverflow = async (page: Page): Promise<void> => {
  const layout = await page.evaluate(() => ({
    bodyWidth: document.body.scrollWidth,
    viewportWidth: document.documentElement.clientWidth,
  }))
  expect(layout.bodyWidth).toBeLessThanOrEqual(layout.viewportWidth + 1)
}

test('published institution workspace loads real Q1 data on desktop and mobile', async ({ page }, testInfo) => {
  const runtimeErrors: string[] = []
  const institutionRequests: string[] = []
  page.on('pageerror', (error) => runtimeErrors.push(error.message))
  page.on('console', (message) => {
    if (message.type() === 'error') runtimeErrors.push(message.text())
  })
  page.on('request', (request) => {
    if (request.url().includes('/api/v1/institution')) institutionRequests.push(request.url())
  })
  page.on('response', (response) => {
    if (response.url().includes('/api/') && response.status() >= 400) {
      runtimeErrors.push(`${response.status()} ${response.url()}`)
    }
  })

  const fundMetaResponse = await page.request.get('/api/v1/meta')
  expect(fundMetaResponse.ok()).toBe(true)
  const fundMeta = (await fundMetaResponse.json()) as { periods?: string[]; published_periods?: string[] }
  const fundPeriods = fundMeta.published_periods ?? fundMeta.periods ?? []
  expect(fundPeriods.at(-1)).toBe('2026-06-30')

  const typesResponse = await page.request.get('/api/v1/institution-types')
  expect(typesResponse.ok()).toBe(true)
  const typesPayload = (await typesResponse.json()) as {
    period?: string
    periods?: string[]
    run_id?: string
    release_status?: string
    meta?: { periods?: string[]; run_id?: string; status?: string }
  }
  const institutionPeriods = typesPayload.meta?.periods ?? typesPayload.periods ?? []
  const institutionRunId = typesPayload.meta?.run_id ?? typesPayload.run_id ?? ''
  const institutionStatus = typesPayload.meta?.status ?? typesPayload.release_status ?? ''
  expect(institutionPeriods.at(-1)).toBe('2026-03-31')
  expect(institutionStatus).toBe('WITH_COMPANY_EVIDENCE')

  await page.goto('/?view=institutions', { waitUntil: 'networkidle' })
  await expect(page.getByRole('heading', { name: '机构持仓 V2.2' })).toBeVisible()
  await expect(page.getByText('元数据异常', { exact: true })).toHaveCount(0)
  await expect(page.getByRole('combobox', { name: '报告期' })).toHaveValue('2026-03-31')
  await expect(page.locator('.brand p')).toContainText('2026Q1')
  await expect(page.locator('.institution-workspace-title p')).toContainText('2026Q1')
  await expect(page.locator('.run-meta')).toContainText('已发布（含公司侧证据）')
  await expect(page.locator('.institution-run-meta')).toContainText('已发布（含公司侧证据）')
  if (institutionRunId) {
    await expect(page.locator('.run-meta')).toContainText(institutionRunId)
    await expect(page.locator('.institution-run-meta')).toContainText(institutionRunId)
  }
  await expect(page.locator('.run-meta .status-dot')).toHaveClass(/is-passed/)
  await expect(page.locator('.institution-run-meta .institution-status-dot')).toHaveClass(/is-passed/)
  const classFilter = page.getByRole('combobox', { name: '一级分类' })
  const scopeFilter = page.getByRole('combobox', { name: '披露范围' })
  await expect(classFilter).toBeEnabled()
  await expect(scopeFilter).toBeEnabled()
  await expect(classFilter.locator('option[value="SOCIAL_PENSION"]')).toHaveText('社保养老')
  await expect(scopeFilter.locator('option[value="PUBLIC_FUND"]')).toHaveText('公募基金披露')
  await classFilter.selectOption('SOCIAL_PENSION')
  await expect(page.getByRole('combobox', { name: '二级分类' }).locator('option[value="NATIONAL_SOCIAL_SECURITY_PORTFOLIO"]')).toHaveText('全国社保组合')
  await classFilter.selectOption('')
  await expect(page.getByRole('combobox', { name: '披露范围' })).toHaveValue('')
  await expect(page.getByText('已观察下限', { exact: true }).first()).toBeVisible()
  await expect(page.getByRole('heading', { name: '外部机构持仓象限' })).toBeVisible()
  await expect(page.getByText(/个股可视/)).toBeVisible()
  await expectCanvasPainted(page.locator('.institution-quadrant-chart canvas').first())
  await expectNoHorizontalPageOverflow(page)

  await page.getByRole('tab', { name: '个股结构' }).click()
  await page.getByPlaceholder('股票代码').fill('600519')
  await page.getByRole('button', { name: '查询' }).click()
  await expect(page.locator('.institution-stock-summary h2')).toBeVisible()
  await expect(page.locator('.institution-stock-summary')).toContainText('600519.SH')
  await expect(page.getByRole('table', { name: '个股机构持仓明细' })).toBeVisible()
  await expectCanvasPainted(page.locator('.institution-composition-chart canvas').first())
  await expectCanvasPainted(page.locator('.institution-timeline-chart canvas').first())
  await expectNoHorizontalPageOverflow(page)

  expect(institutionRequests.some((url) => new URL(url).searchParams.get('period') === '2026-06-30')).toBe(false)

  await page.getByRole('tab', { name: '全景', exact: true }).click()
  await expect(page.getByRole('heading', { name: '基金持仓研究' })).toBeVisible()
  await expect(page.getByRole('combobox', { name: '报告期' })).toHaveValue('2026-06-30')
  await expect(page.locator('.brand p')).toContainText('2026Q2')

  await page.screenshot({
    path: testInfo.outputPath(`institution-live-${testInfo.project.name}.png`),
    fullPage: true,
  })
  expect(runtimeErrors).toEqual([])
})
