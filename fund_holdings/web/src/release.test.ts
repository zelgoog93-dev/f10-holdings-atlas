import { describe, expect, it } from 'vitest'
import { normalizeDetailPayload, normalizeMetaPayload } from './api'
import { isGuardedExitPeriod, q2ReleaseView } from './release'

describe('2026Q2 release presentation', () => {
  it('labels the Q3 partial release and guards its exits independently of Q2', () => {
    const meta = normalizeMetaPayload({
      periods: ['2026-03-31', '2026-06-30', '2026-09-30'],
      max_period_end: '2026-09-30', release_status: 'FETCHED_PARTIAL',
      is_provisional: true, exit_interpretation_enabled: false,
    })
    const release = q2ReleaseView(meta, '2026-09-30')
    expect(release.title).toBe('2026Q3 暂定/部分披露')
    expect(release.visible).toBe(true)
    expect(isGuardedExitPeriod('2026-09-30', release.exitPolicy)).toBe(true)
    expect(isGuardedExitPeriod('2026-06-30', release.exitPolicy)).toBe(false)
    expect(q2ReleaseView(meta, '2026-06-30').visible).toBe(false)
  })
  it('separates completed acquisition from incomplete disclosure evidence', () => {
    const meta = normalizeMetaPayload({
      max_period_end: '2026-06-30', release_status: 'QUARTERLY_COMPLETE',
      acquisition_complete: true, coverage_complete: false,
      unrequested_count: 0, empty_unconfirmed_count: 420,
      mapped_unconfirmed_count: 420, product_unconfirmed_count: 277,
    })
    expect(q2ReleaseView(meta, '2026-06-30').title).toBe('2026Q2 取数完成 / 披露待核验')
    expect(meta.emptyUnconfirmedCount).toBe(420)
    expect(meta.unrequestedCount).toBe(0)
    expect(meta.productUnconfirmedCount).toBe(277)
  })
  it('shows the partial-release banner and guards Q2 exits', () => {
    const meta = normalizeMetaPayload({
      periods: ['2026-03-31', '2026-06-30'],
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
    })

    const release = q2ReleaseView(meta, '2026-06-30')

    expect(meta).toEqual(expect.objectContaining({
      releaseStatus: 'FETCHED_PARTIAL',
      isProvisional: true,
      confirmedCount: 2,
      confirmedRatio: 0.5,
      failedCount: 1,
    }))
    expect(release.title).toBe('2026Q2 暂定/部分披露')
    expect(release.visible).toBe(true)
    expect(release.coverageAsOf).toBe('2026-07-16 14:15')
    expect(release.exitPolicy.guarded).toBe(true)
    expect(release.exitPolicy.tooltip).toContain('不得解释为退出或清仓')
    expect(isGuardedExitPeriod('2026-06-30', release.exitPolicy)).toBe(true)
    expect(isGuardedExitPeriod('2026-03-31', release.exitPolicy)).toBe(false)
  })

  it('keeps a legacy Q1 response complete and unguarded', () => {
    const meta = normalizeMetaPayload({
      published_periods: ['2026-03-31'],
      manifest_status: 'PASSED',
    })

    const release = q2ReleaseView(meta, '2026-03-31')

    expect(meta.releaseStatus).toBe('INTERIM_COMPLETE')
    expect(meta.maxPeriodEnd).toBe('2026-03-31')
    expect(meta.isProvisional).toBe(false)
    expect(meta.exitInterpretationEnabled).toBe(true)
    expect(release.visible).toBe(false)
    expect(release.exitPolicy.guarded).toBe(false)
  })

  it('normalizes evidence-only company tracking and preserves indeterminate trades', () => {
    const detail = normalizeDetailPayload({
      stock: { stock_code: '600001.SH', stock_name: '示例证券' },
      timeline: [],
      funds: [],
      post_report_tracking: {
        status: 'partial',
        reason: 'company_tracking_partially_available',
        stock_code: '600001.SH',
        report_period_end: '2026-06-30',
        evidence_only: true,
        top10_holders: {
          status: 'available',
          source_relation: 'reference.company_top10_holders',
          row_count: 1,
          evidence_only: true,
          items: [{ holder_name: '股东甲', hold_amount: 1000, hold_ratio: 5.5 }],
        },
        top10_floatholders: { status: 'table_not_published', items: [] },
        holder_number: {
          status: 'available',
          evidence_only: true,
          items: [
            { end_date: '20260630', holder_num: 900 },
            { end_date: '20260331', holder_num: 1000 },
          ],
          qoq_change: -100,
          qoq_ratio: -0.1,
          qoq_status: 'available',
        },
        holder_trades: {
          status: 'indeterminate',
          reason: 'company_holdertrade_no_rows_indeterminate_not_evidence_of_no_trade',
          source_relation: 'reference.company_holdertrade',
          evidence_only: true,
          items: [],
        },
      },
    }, 'stock', 'product')

    expect(detail.postReportTracking).not.toBeNull()
    expect(detail.postReportTracking?.evidenceOnly).toBe(true)
    expect(detail.postReportTracking?.top10Holders.items[0]).toEqual(expect.objectContaining({
      holderName: '股东甲',
      holdAmount: 1000,
      holdRatio: 5.5,
    }))
    expect(detail.postReportTracking?.holderNumber.qoqRatio).toBe(-0.1)
    expect(detail.postReportTracking?.holderTrades.status).toBe('indeterminate')
    expect(detail.postReportTracking?.holderTrades.reason).toContain('not_evidence_of_no_trade')
  })
})

