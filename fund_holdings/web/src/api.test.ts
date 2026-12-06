import { describe, expect, it } from 'vitest'
import { buildFilterQuery, filenameFromDisposition, normalizeDetailPayload, normalizeF10Q2StockPayload, normalizeFacetPayload, normalizeMetaPayload, normalizeQuadrantPayload, normalizeQualityPayload } from './api'

describe('API payload adapters', () => {
  it('derives contract quadrant axes when the service returns transition counts', () => {
    const rows = normalizeQuadrantPayload({ data: { rows: [{ stock_code: '600001.SH', stock_name: '示例证券', add_product_count: 9, reduce_product_count: 4, entered_top10_product_count: 3, exited_top10_product_count: 1, holder_product_count: 12, x_product: 5, y_product: 2, continuous_top10_product_count: 13, observable_flow_product_count: 12, net_observed_capital_flow_qfq: 250_000_000, top10_disclosed_shares_pct_circulating_shares: 0.035 }] } }, 'stock', 'product')
    expect(rows).toEqual([expect.objectContaining({ id: '600001.SH', x: 5, y: 2, netBreadthProduct: 5, grossActionProduct: 13, netCapitalFlowQfq: 250_000_000, top10DisclosedSharesPctCirculatingShares: 0.035 })])
  })

  it('accepts the API friendly aliases for the selected count unit', () => {
    const rows = normalizeQuadrantPayload({ items: [{ stock_code: '600001.SH', stock_name: '示例证券', holder_count: 12, add_count: 9, reduce_count: 4, entered_top10_count: 3, exited_top10_count: 1, x: 5, y: 2, net_observed_capital_flow_qfq: null }] }, 'stock', 'product')
    expect(rows).toEqual([expect.objectContaining({ holderCount: 12, addCount: 9, x: 5, y: 2 })])
    expect(rows[0].netCapitalFlowQfq).toBeNull()
  })

  it('preserves the watch-pool filter for API and CSV requests', () => {
    expect(buildFilterQuery({ period: '2026-03-31', countUnit: 'share', industry: '', concept: '', quality: 'A', minFundCount: 5, watchPool: true })).toContain('watch_pool=true')
  })

  it('normalizes metadata without requiring a runtime fixture', () => {
    const meta = normalizeMetaPayload({ data: { published_periods: ['2026-03-31', '2025-12-31'], industries: ['软件开发'], manifest_status: 'PASSED' } })
    expect(meta.periods).toEqual(['2025-12-31', '2026-03-31'])
    expect(meta.status).toBe('PASSED')
  })

  it('normalizes linked industry and concept facets', () => {
    const facets = normalizeFacetPayload({ period: '2026-03-31', industries: ['软件开发', '半导体', '软件开发'], concepts: ['算力', '人工智能'], selected_industry: '软件开发' })
    expect(facets).toEqual({
      period: '2026-03-31',
      industries: ['半导体', '软件开发'],
      concepts: ['人工智能', '算力'],
      selectedIndustry: '软件开发',
      selectedConcept: '',
    })
  })

  it('normalizes optional v2.1 continuity, price provenance, and quality dimensions', () => {
    const [row] = normalizeQuadrantPayload({ rows: [{
      stock_code: '600001.SH',
      stock_name: '示例证券',
      holder_product_count: 12,
      add_product_count: 9,
      reduce_product_count: 4,
      entered_top10_product_count: 5,
      exited_top10_product_count: 1,
      net_breadth_product: 5,
      gross_action_product: 13,
      breadth_strength: 5 / 13,
      net_observed_capital_flow_qfq: 250_000_000,
      gross_observed_capital_flow_qfq: 500_000_000,
      amount_strength: 0.5,
      net_observed_capital_flow_qfq_qoq_delta: 50_000_000,
      positive_streak_quarters: 3,
      positive_periods_latest4: 4,
      observable_flow_coverage: 0.8,
      report_period_return_pct: 0.062,
      announcement_interval_return_pct: -0.011,
      report_period_price: 32.5,
      report_period_price_trade_date: '2026-03-30',
      report_period_price_source: 'RQData',
      price_observation_type: 'benchmark_derived',
      price_is_derived: true,
      holding_quality_grade: 'A',
      valuation_quality_grade: 'B',
      analysis_ready_grade: 'B',
      verification_status: 'scope_not_comparable',
    }] }, 'stock', 'product')

    expect(row).toEqual(expect.objectContaining({
      netBreadthProduct: 5,
      amountStrength: 0.5,
      migrationStrength: 4 / 6,
      netAmountQoqDelta: 50_000_000,
      positiveStreakQuarters: 3,
      reportPeriodPrice: 32.5,
      reportPeriodPriceDate: '2026-03-30',
      priceIsDerived: true,
      holdingQualityGrade: 'A',
      valuationQualityGrade: 'B',
      analysisReadyGrade: 'B',
      verificationStatus: 'scope_not_comparable',
    }))
  })

  it('marks disclosure-implied median prices as derived provenance', () => {
    const [row] = normalizeQuadrantPayload({ rows: [{
      stock_code: '600002.SH',
      add_product_count: 1,
      reduce_product_count: 0,
      disclosure_implied_median_close: 18.6,
      report_period_price_trade_date: '2026-03-30',
    }] }, 'stock', 'product')
    expect(row).toEqual(expect.objectContaining({
      reportPeriodPrice: 18.6,
      reportPeriodPriceDate: '2026-03-30',
      priceObservationType: 'disclosure_implied_median_close',
      priceIsDerived: true,
    }))
  })

  it('normalizes industry median and prior-disclosed-value weighted returns separately', () => {
    const [row] = normalizeQuadrantPayload({ rows: [{
      industry_l2_name: '软件开发',
      add_product_count: 8,
      reduce_product_count: 3,
      constituent_median_report_period_return_pct: 0.046,
      disclosed_value_weighted_report_period_return_pct: 0.032,
    }] }, 'industry', 'product')
    expect(row).toEqual(expect.objectContaining({
      constituentMedianReportPeriodReturnPct: 0.046,
      disclosedValueWeightedReportPeriodReturnPct: 0.032,
    }))
  })

  it('keeps legacy quality as holding quality without inferring valuation or F10 status', () => {
    const quality = normalizeQualityPayload({ summary: [{ grade: 'A', count: 2 }], watch_pool: [{ stock_code: '600001.SH', quality_grade: 'A' }] })
    expect(quality.holdingSummary).toEqual([expect.objectContaining({ grade: 'A', count: 2 })])
    expect(quality.valuationSummary).toEqual([])
    expect(quality.verificationSummary).toEqual([])
    expect(quality.watchPool[0]).toEqual(expect.objectContaining({ holdingQualityGrade: 'A', valuationQualityGrade: '', verificationStatus: '' }))
  })

  it('prefers RFC 5987 Chinese export filenames', () => {
    const disposition = "attachment; filename=fund_holdings_export.csv; filename*=UTF-8''%E5%9F%BA%E9%87%91%E6%8C%81%E4%BB%93%E7%AD%9B%E9%80%89.csv"
    expect(filenameFromDisposition(disposition, 'fallback.csv')).toBe('基金持仓筛选.csv')
  })
})

describe('F10 Q2 stock-side evidence normalizer', () => {
  it('maps org summary and fund holders with nullable numerics', () => {
    const result = normalizeF10Q2StockPayload({
      authority_tier: 'verification_only',
      source: 'eastmoney_datacenter_stock_side_f10',
      report_date: '2026-06-30',
      stock_code: '300308.SZ',
      org_summary: [{ org_type_name: '基金', hould_num: 2714, hold_value: 260616900660, totalshares_ratio: 18.4, freeshares_ratio: 18.49, holdcha: '减仓', holdcha_num: -24497681, holdcha_ratio: -10.66, holdcha_value: 129818960055, qchange_rate: 123.3, free_market_cap: 260616900660 }],
      has_fund_detail: true,
      fund_holders_total: 2,
      fund_holders: [
        { holder_code: 'H001', holder_name: '示例成长混合A', parent_org_name: '华夏基金', org_type: '01', total_shares: 18300000, hold_value: 960000000, netvalue_ratio: 3.2, freeshares_ratio: 1.3, totalshares_ratio: 1.29 },
        { holder_code: 'H002', holder_name: '示例智造股票A', parent_org_name: '易方达', org_type: '01', total_shares: null, hold_value: null, netvalue_ratio: null, freeshares_ratio: null, totalshares_ratio: null },
      ],
    })
    expect(result.authorityTier).toBe('verification_only')
    expect(result.orgSummary[0].houldNum).toBe(2714)
    expect(result.fundHolders[0].totalShares).toBe(18300000)
    expect(result.fundHolders[1].totalShares).toBeNull()
    expect(result.fundHolders[1].holdValue).toBeNull()
    expect(result.hasFundDetail).toBe(true)
    expect(result.fundHoldersTotal).toBe(2)
  })

  it('tolerates an empty coverage payload', () => {
    const result = normalizeF10Q2StockPayload({ org_summary: [], has_fund_detail: false, fund_holders_total: 0, fund_holders: [] })
    expect(result.orgSummary).toEqual([])
    expect(result.hasFundDetail).toBe(false)
    expect(result.fundHolders).toEqual([])
  })
})

describe('F-04: missing count fields propagate as null, never fabricated zeros', () => {  it('quadrant: absent count fields become null', () => {
    const [row] = normalizeQuadrantPayload({ rows: [{ stock_code: '600001.SH', stock_name: '示例证券' }] }, 'stock', 'product')
    expect(row.addCount).toBeNull()
    expect(row.reduceCount).toBeNull()
    expect(row.enteredCount).toBeNull()
    expect(row.exitedCount).toBeNull()
    expect(row.holderCount).toBeNull()
    expect(row.holderProductCount).toBeNull()
    expect(row.addProductCount).toBeNull()
    expect(row.continuousTop10ProductCount).toBeNull()
    expect(row.observableFlowProductCount).toBeNull()
    expect(row.x).toBeNull()
    expect(row.y).toBeNull()
    expect(row.netBreadthProduct).toBeNull()
    expect(row.grossActionProduct).toBeNull()
    expect(row.breadthStrength).toBeNull()
    expect(row.observableFlowCoverage).toBeNull()
  })

  it('quadrant: explicit zero counts survive and derive real zeros', () => {
    const [row] = normalizeQuadrantPayload({ rows: [{
      stock_code: '600001.SH',
      add_product_count: 0,
      reduce_product_count: 0,
      entered_top10_product_count: 0,
      exited_top10_product_count: 0,
      holder_product_count: 0,
    }] }, 'stock', 'product')
    expect(row.addProductCount).toBe(0)
    expect(row.holderProductCount).toBe(0)
    expect(row.netBreadthProduct).toBe(0)
    expect(row.grossActionProduct).toBe(0)
    expect(row.x).toBe(0)
    expect(row.y).toBe(0)
  })

  it('quadrant: partial counts never fabricate derived axes or strengths', () => {
    const [row] = normalizeQuadrantPayload({ rows: [{ stock_code: '600001.SH', add_product_count: 9 }] }, 'stock', 'product')
    expect(row.addProductCount).toBe(9)
    expect(row.reduceProductCount).toBeNull()
    expect(row.netBreadthProduct).toBeNull()
    expect(row.grossActionProduct).toBeNull()
    expect(row.x).toBeNull()
    expect(row.breadthStrength).toBeNull()
  })

  it('transition timeline: absent count fields become null; explicit zeros survive', () => {
    const detail = normalizeDetailPayload({ timeline: [
      { report_period_end: '2026-03-31' },
      { report_period_end: '2025-12-31', add_product_count: 0, reduce_product_count: 0, holder_product_count: 3 },
    ] }, 'stock', 'product')
    const [missing, zeros] = detail.timeline
    expect(missing.addCount).toBeNull()
    expect(missing.holderCount).toBeNull()
    expect(missing.addProductCount).toBeNull()
    expect(missing.netBreadthProduct).toBeNull()
    expect(missing.grossActionProduct).toBeNull()
    expect(missing.addedObservedShares).toBeNull()
    expect(zeros.addProductCount).toBe(0)
    expect(zeros.holderProductCount).toBe(3)
    expect(zeros.netBreadthProduct).toBe(0)
    expect(zeros.grossActionProduct).toBe(0)
  })

  it('transition timeline keeps directly disclosed share quantities', () => {
    const detail = normalizeDetailPayload({ timeline: [{
      report_period_end: '2026-03-31',
      added_observed_shares: 2_867_276,
      reduced_observed_shares: 15_730_220,
      entered_top10_current_shares: 12_947_019,
      exited_top10_previous_shares: 22_708_055,
      net_observed_shares_delta: -12_862_944,
      gross_observed_shares_delta: 18_597_496,
      top10_disclosed_shares: 53_959_390,
    }] }, 'stock', 'product')
    expect(detail.timeline[0]).toEqual(expect.objectContaining({
      addedObservedShares: 2_867_276,
      reducedObservedShares: 15_730_220,
      enteredTop10CurrentShares: 12_947_019,
      exitedTop10PreviousShares: 22_708_055,
      netObservedSharesDelta: -12_862_944,
      grossObservedSharesDelta: 18_597_496,
      top10DisclosedShares: 53_959_390,
    }))
  })
})
