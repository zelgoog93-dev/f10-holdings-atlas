import { expect, test, type Locator, type Page, type Route } from '@playwright/test'

const sourceBaseUrl = process.env.FUND_HOLDINGS_INSTITUTION_E2E_BASE_URL

test.skip(!sourceBaseUrl, 'Institution sidecar E2E requires the Vite source server until the main integrator mounts it in App.tsx')

const disclosure = {
  disclosureScope: 'COMPANY_TOP10_FLOAT',
  disclosureScopeFamily: 'COMPANY_HOLDER',
  scopeComparable: true,
  lowerBound: true,
  classificationConfidence: 'EXACT_ALIAS',
  observationStatus: 'OBSERVED',
  sourceAuthority: 'company_holder',
}

const aggregate = (managerCount: number, vehicleCount: number, stockCount: number, positionCount: number, observedMarketValue: number | null, lowerBound = true) => ({
  managerCount,
  vehicleCount,
  stockCount,
  positionCount,
  observedShares: observedMarketValue === null ? null : observedMarketValue / 12,
  observedMarketValue,
  ownershipFloatRatio: observedMarketValue === null ? null : 0.042,
  lowerBound,
})

const rollup = (classCode: string, classLabel: string, managerCount: number, vehicleCount: number, observedMarketValue: number | null, flags: { external?: boolean; internal?: boolean; eligible?: boolean } = {}) => ({
  classCode,
  classLabel,
  managerCount,
  vehicleCount,
  stockCount: observedMarketValue === null ? 0 : 18,
  positionCount: observedMarketValue === null ? 4 : 26,
  observedShares: observedMarketValue === null ? null : observedMarketValue / 12,
  observedMarketValue,
  ownershipFloatRatio: observedMarketValue === null ? null : 0.02,
  isExternal: flags.external ?? false,
  isLongTermCapital: classCode === 'SOCIAL_PENSION',
  isActiveSecondaryMarket: classCode === 'PUBLIC_FUND' || classCode === 'PRIVATE_FUND',
  isEmployeeInternal: flags.internal ?? false,
  countEligible: flags.eligible ?? true,
  lowerBound: classCode !== 'PUBLIC_FUND',
  scopeComparable: true,
  disclosureScopeFamilies: classCode === 'PUBLIC_FUND' ? ['FUND_REPORT'] : ['COMPANY_HOLDER'],
  classificationConfidence: classCode === 'UNCLASSIFIED' ? 'UNCLASSIFIED' : 'EXACT_ALIAS',
})

const typesPayload = {
  meta: {
    periods: ['2025-12-31', '2026-03-31'],
    classes: [
      { code: 'PUBLIC_FUND', label: '公募基金', subtypes: [{ code: 'ACTIVE_PUBLIC_FUND', label: '主动公募' }] },
      { code: 'SOCIAL_PENSION', label: '社保养老', subtypes: [{ code: 'NSSF_PORTFOLIO', label: '全国社保组合' }] },
      { code: 'BANK_INSURANCE', label: '银行保险', subtypes: [] },
      { code: 'PRIVATE_FUND', label: '私募基金', subtypes: [] },
      { code: 'EMPLOYEE_INTERNAL', label: '员工持股与内部资金', subtypes: [] },
      { code: 'OTHER_PROFESSIONAL', label: '其他专业机构', subtypes: [] },
      { code: 'NOMINEE_CHANNEL', label: '名义持有人与通道', subtypes: [] },
      { code: 'UNCLASSIFIED', label: '未识别主体', subtypes: [] },
    ],
    scopeFamilies: [
      { code: 'FUND_REPORT', label: '公募基金报告' },
      { code: 'COMPANY_HOLDER', label: '公司股东披露', alwaysLowerBound: true },
    ],
    industries: ['银行', '电子'],
    concepts: ['沪深300'],
    runId: 'institution-v22-e2e',
    status: 'PASSED',
    baseSchemaVersion: '2.1.0',
    institutionSchemaVersion: '2.2.0',
    maxFormalPeriod: '2026-03-31',
  },
  externalTotals: aggregate(12, 34, 28, 96, 12_800_000_000),
  employeeInternalTotals: aggregate(3, 5, 4, 5, 620_000_000),
  excludedTotals: aggregate(0, 0, 0, 7, null),
  rollups: [
    rollup('PUBLIC_FUND', '公募基金', 8, 24, 8_200_000_000, { external: true }),
    rollup('SOCIAL_PENSION', '社保养老', 3, 6, 2_600_000_000, { external: true }),
    rollup('PRIVATE_FUND', '私募基金', 2, 4, 2_000_000_000, { external: true }),
    rollup('EMPLOYEE_INTERNAL', '员工持股与内部资金', 3, 5, 620_000_000, { internal: true }),
    rollup('NOMINEE_CHANNEL', '名义持有人与通道', 0, 0, null, { eligible: false }),
    rollup('UNCLASSIFIED', '未识别主体', 0, 0, null, { eligible: false }),
  ],
}

const quadrantRows = [
    { ...disclosure, stockCode: '600000.SH', stockName: '浦发银行', period: '2026-03-31', industry: '银行', concepts: ['沪深300'], classCode: 'SOCIAL_PENSION', classLabel: '社保养老', subtype: 'NSSF_PORTFOLIO', managerCount: 3, vehicleCount: 4, increaseCount: 5, reduceCount: 1, netBreadth: 4, observedNetCapitalChange: 380_000_000, ownershipFloatRatio: 0.018, isExternal: true, isEmployeeInternal: false, countEligible: true, quality: 'HIGH' },
    { ...disclosure, disclosureScope: 'FUND_FULL_HOLDINGS', disclosureScopeFamily: 'FUND_REPORT', lowerBound: false, stockCode: '688981.SH', stockName: '中芯国际', period: '2026-03-31', industry: '电子', concepts: [], classCode: 'PUBLIC_FUND', classLabel: '公募基金', subtype: 'ACTIVE_PUBLIC_FUND', managerCount: 7, vehicleCount: 19, increaseCount: 9, reduceCount: 4, netBreadth: 5, observedNetCapitalChange: -210_000_000, ownershipFloatRatio: 0.031, isExternal: true, isEmployeeInternal: false, countEligible: true, quality: 'HIGH' },
    { ...disclosure, stockCode: '600519.SH', stockName: '贵州茅台', period: '2026-03-31', industry: '食品饮料', concepts: [], classCode: 'EMPLOYEE_INTERNAL', classLabel: '员工持股与内部资金', subtype: 'EMPLOYEE_PLAN', managerCount: 1, vehicleCount: 1, increaseCount: 1, reduceCount: 0, netBreadth: 1, observedNetCapitalChange: 80_000_000, ownershipFloatRatio: 0.004, isExternal: false, isEmployeeInternal: true, countEligible: true, quality: 'HIGH' },
]

const holding = {
  ...disclosure,
  positionId: 'position-1',
  period: '2026-03-31',
  stockCode: '600000.SH',
  stockName: '浦发银行',
  industry: '银行',
  vehicleId: 'vehicle-114',
  vehicleName: '全国社保基金一一四组合',
  managerNames: ['全国社会保障基金理事会'],
  classCode: 'SOCIAL_PENSION',
  classLabel: '社保养老',
  subtype: 'NSSF_PORTFOLIO',
  observedShares: 45_000_000,
  observedMarketValue: 540_000_000,
  ownershipFloatRatio: 0.006,
  positionAction: 'ADD',
  scopeEvent: 'CONTINUED_TOP10',
}

const searchPayload = {
  total: 1,
  page: 1,
  pageSize: 100,
  rows: [{ ...disclosure, institutionId: 'manager-nssf', institutionName: '全国社会保障基金理事会', entityKind: 'MANAGER', classCode: 'SOCIAL_PENSION', classLabel: '社保养老', subtype: 'NSSF_MANAGER', roles: ['MANAGER', 'SPONSOR'], managerCount: 1, vehicleCount: 18, stockCount: 42, positionCount: 77, observedMarketValue: 6_400_000_000 }],
}

const detailPayload = {
  ...disclosure,
  institutionId: 'manager-nssf',
  institutionName: '全国社会保障基金理事会',
  entityKind: 'MANAGER',
  classCode: 'SOCIAL_PENSION',
  classLabel: '社保养老',
  subtype: 'NSSF_MANAGER',
  roles: ['MANAGER', 'SPONSOR'],
  aliases: ['社保基金理事会'],
  managerCount: 1,
  vehicleCount: 18,
  stockCount: 42,
  positionCount: 77,
  observedMarketValue: 6_400_000_000,
  holdings: [holding],
  timeline: [],
}

const stockPayload = {
  stockCode: '600000.SH',
  stockName: '浦发银行',
  industry: '银行',
  period: '2026-03-31',
  externalTotals: aggregate(6, 13, 1, 13, 2_480_000_000),
  employeeInternalTotals: aggregate(1, 1, 1, 1, 120_000_000),
  excludedTotals: aggregate(0, 0, 0, 2, null),
  composition: [
    { classCode: 'PUBLIC_FUND', classLabel: '公募基金', managerCount: 4, vehicleCount: 9, positionCount: 9, observedMarketValue: 1_700_000_000, ownershipFloatRatio: 0.018, isExternal: true, isEmployeeInternal: false, countEligible: true, lowerBound: false },
    { classCode: 'SOCIAL_PENSION', classLabel: '社保养老', managerCount: 2, vehicleCount: 4, positionCount: 4, observedMarketValue: 780_000_000, ownershipFloatRatio: 0.008, isExternal: true, isEmployeeInternal: false, countEligible: true, lowerBound: true },
    { classCode: 'EMPLOYEE_INTERNAL', classLabel: '员工持股与内部资金', managerCount: 1, vehicleCount: 1, positionCount: 1, observedMarketValue: 120_000_000, ownershipFloatRatio: 0.0012, isExternal: false, isEmployeeInternal: true, countEligible: true, lowerBound: true },
    { classCode: 'NOMINEE_CHANNEL', classLabel: '名义持有人与通道', managerCount: 0, vehicleCount: 0, positionCount: 2, observedMarketValue: null, ownershipFloatRatio: null, isExternal: false, isEmployeeInternal: false, countEligible: false, lowerBound: true },
  ],
  timeline: [
    { period: '2025-12-31', classCode: 'PUBLIC_FUND', classLabel: '公募基金', managerCount: 4, vehicleCount: 8, observedMarketValue: 1_480_000_000, observedNetCapitalChange: 120_000_000, ownershipFloatRatio: 0.016, lowerBound: false, scopeComparable: true },
    { period: '2026-03-31', classCode: 'PUBLIC_FUND', classLabel: '公募基金', managerCount: 4, vehicleCount: 9, observedMarketValue: 1_700_000_000, observedNetCapitalChange: 220_000_000, ownershipFloatRatio: 0.018, lowerBound: false, scopeComparable: true },
    { period: '2025-12-31', classCode: 'SOCIAL_PENSION', classLabel: '社保养老', managerCount: 2, vehicleCount: 3, observedMarketValue: 620_000_000, observedNetCapitalChange: 80_000_000, ownershipFloatRatio: 0.006, lowerBound: true, scopeComparable: true },
    { period: '2026-03-31', classCode: 'SOCIAL_PENSION', classLabel: '社保养老', managerCount: 2, vehicleCount: 4, observedMarketValue: 780_000_000, observedNetCapitalChange: 160_000_000, ownershipFloatRatio: 0.008, lowerBound: true, scopeComparable: true },
  ],
  positions: [holding, { ...holding, positionId: 'position-internal', vehicleId: 'employee-plan-1', vehicleName: '浦发银行员工持股计划', managerNames: ['某证券公司'], classCode: 'EMPLOYEE_INTERNAL', classLabel: '员工持股与内部资金', subtype: 'EMPLOYEE_PLAN', observedShares: 10_000_000, observedMarketValue: 120_000_000, ownershipFloatRatio: 0.0012 }],
}

const qualityPayload = {
  totalClassified: 1280,
  publishableCount: 1198,
  reviewRequiredCount: 37,
  unclassifiedCount: 22,
  quarantinedCount: 15,
  conflictCount: 8,
  confidenceSummary: [{ code: 'EXACT_REGISTRY', label: '注册标识', count: 720 }, { code: 'EXACT_ALIAS', label: '核准别名', count: 478 }, { code: 'UNCLASSIFIED', label: '未分类', count: 22 }],
  queue: [{ queueId: 'queue-1', rawHolderName: '某银行-未知计划', normalizedHolderName: '某银行 未知计划', suggestedClass: '', suggestedSubtype: '', confidence: 'UNCLASSIFIED', reason: '缺少可发布的产品标识', evidenceSource: 'top10_floatholders', reviewStatus: 'PENDING', period: '2026-03-31' }],
}

const json = (route: Route, body: unknown): Promise<void> => route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(body) })

const installRoutes = async (page: Page, onExport: () => void, rows = quadrantRows): Promise<void> => {
  await page.route('**/api/v1/**', async (route) => {
    const url = new URL(route.request().url())
    if (url.pathname === '/api/v1/institution-types') return json(route, typesPayload)
    if (url.pathname === '/api/v1/institution-quadrant') return json(route, { total: rows.length, rows })
    if (url.pathname === '/api/v1/institutions/manager-nssf') return json(route, detailPayload)
    if (url.pathname === '/api/v1/institutions') return json(route, searchPayload)
    if (url.pathname === '/api/v1/stocks/600000.SH/institutions') return json(route, stockPayload)
    if (url.pathname === '/api/v1/institution-quality') return json(route, qualityPayload)
    if (url.pathname === '/api/v1/export') {
      onExport()
      return route.fulfill({ status: 200, contentType: 'text/csv', body: 'institution_id,institution_name\nmanager-nssf,全国社会保障基金理事会\n' })
    }
    return json(route, { periods: ['2026-03-31'], rows: [], items: [] })
  })
}

const mountSidecar = async (page: Page): Promise<void> => {
  await page.goto(`${sourceBaseUrl}/?institution-e2e=1`)
  await page.addScriptTag({
    type: 'module',
    content: "import { mountInstitutionWorkspaceHarness } from '/src/features/institutions/__e2e__/mount.tsx'; mountInstitutionWorkspaceHarness();",
  })
  await expect(page.getByRole('heading', { name: '机构持仓 V2.2' })).toBeVisible()
}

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

const expectWorkspaceFits = async (page: Page): Promise<void> => {
  const layout = await page.evaluate(() => {
    const viewportWidth = document.documentElement.clientWidth
    const overflow = [...document.querySelectorAll<HTMLElement>('.institution-workspace *')]
      .filter((element) => {
        const style = getComputedStyle(element)
        return style.display !== 'none' && style.visibility !== 'hidden' && element.getBoundingClientRect().width > 0 && !element.closest('.institution-table-scroll')
      })
      .map((element) => ({ className: element.className, left: element.getBoundingClientRect().left, right: element.getBoundingClientRect().right }))
      .filter((item) => item.left < -1 || item.right > viewportWidth + 1)
    return { bodyWidth: document.body.scrollWidth, viewportWidth, overflow }
  })
  expect(layout.bodyWidth).toBeLessThanOrEqual(layout.viewportWidth + 1)
  expect(layout.overflow).toEqual([])
}

test('InstitutionWorkspace supports overview, reverse lookup, stock timeline, quality and CSV without overflow', async ({ page }) => {
  let exportCalls = 0
  await installRoutes(page, () => { exportCalls += 1 })
  await mountSidecar(page)

  await expect(page.getByText('外部管理机构')).toBeVisible()
  await expect(page.getByText('12', { exact: true })).toBeVisible()
  await expect(page.locator('.institution-rollup-group.is-internal').getByText('员工持股与内部资金', { exact: true })).toBeVisible()
  await expect(page.getByText('不参与机构家数和资金归总')).toBeVisible()
  await expect(page.getByRole('img', { name: /外部机构持仓象限/ })).toBeVisible()
  await expectCanvasPainted(page.locator('.institution-quadrant-chart canvas').first())
  await expectWorkspaceFits(page)

  await page.getByLabel('管理机构').check()
  await expect(page.getByText('净增持管理机构数')).toBeVisible()

  await page.getByRole('tab', { name: '机构反查' }).click()
  await page.getByPlaceholder('名称或规范标识').fill('社保')
  await expect(page.getByRole('table', { name: '机构反查结果' })).toContainText('全国社会保障基金理事会')
  await expect(page.getByRole('table', { name: '机构持仓反查明细' })).toContainText('全国社保基金一一四组合')
  await expectWorkspaceFits(page)

  await page.getByRole('tab', { name: '个股结构' }).click()
  await expect(page.getByRole('heading', { name: '浦发银行' })).toBeVisible()
  await expect(page.getByRole('img', { name: /个股机构持仓结构/ })).toBeVisible()
  await expect(page.getByRole('img', { name: /个股机构持仓时间线/ })).toBeVisible()
  await expect(page.getByRole('table', { name: '个股机构持仓明细' })).toContainText('员工持股与内部资金')
  await expectCanvasPainted(page.locator('.institution-composition-chart canvas').first())
  await expectCanvasPainted(page.locator('.institution-timeline-chart canvas').first())
  await expectWorkspaceFits(page)

  await page.getByRole('tab', { name: '分类质量' }).click()
  await expect(page.getByRole('table', { name: '机构分类复核队列' })).toContainText('缺少可发布的产品标识')
  await page.getByRole('button', { name: '导出 CSV' }).click()
  await expect.poll(() => exportCalls).toBe(1)
  await expectWorkspaceFits(page)
})

test('InstitutionWorkspace labels disclosure scope from the plotted rows', async ({ page }) => {
  await installRoutes(page, () => {}, [
    { ...quadrantRows[1], stockCode: '688981.SH' },
  ])
  await mountSidecar(page)
  await expect(page.getByRole('region', { name: '披露口径' })).toContainText('单一可比范围')
  await expect(page.getByRole('region', { name: '披露口径' })).not.toContainText('已观察下限')

  await page.reload()
  await installRoutes(page, () => {}, [
    { ...quadrantRows[0], stockCode: '600000.SH' },
  ])
  await mountSidecar(page)
  await expect(page.getByRole('region', { name: '披露口径' })).toContainText('已观察下限')

  await page.reload()
  await installRoutes(page, () => {}, [
    { ...quadrantRows[1], stockCode: '688981.SH' },
    { ...quadrantRows[0], stockCode: '600000.SH' },
  ])
  await mountSidecar(page)
  await expect(page.getByRole('region', { name: '披露口径' })).toContainText('已观察下限')
})
