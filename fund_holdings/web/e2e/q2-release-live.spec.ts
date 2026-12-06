import { expect, test } from '@playwright/test'

test('Q2 release distinguishes finished requests from confirmed disclosure', async ({ page }) => {
  const response = await page.request.get('/api/v1/meta')
  expect(response.ok()).toBe(true)
  const meta = await response.json()
  expect(meta.max_period_end).toBe('2026-06-30')
  expect(meta.status).toBe('PASSED')
  expect(meta.acquisition_complete).toBe(true)
  expect(meta.coverage_complete).toBe(false)
  expect(meta.unrequested_count).toBe(0)
  const expectedRun = process.env.Q2_REFRESH_EXPECTED_RUN_ID
  if (expectedRun) expect(meta.run_id).toBe(expectedRun)

  await page.goto('/?view=overview&period=2026-06-30')
  const banner = page.locator('.release-banner')
  await expect(banner).toBeVisible()
  await expect(banner).toContainText('取数完成 / 披露待核验')
  await expect(banner).toContainText('未请求 0')
  await expect(banner).toContainText('空返回不代表零持仓或清仓')
  await expect(banner).not.toContainText('待披露')
  const institution = await page.request.get('/api/v1/institution-types?period=2026-03-31')
  expect(institution.ok()).toBe(true)
  expect((await institution.json()).period).toBe('2026-03-31')
  await page.screenshot({ path: test.info().outputPath('q2-release.png'), fullPage: true })
})
