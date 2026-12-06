import { expect, test } from '@playwright/test'
import { readFileSync } from 'node:fs'
import { fileURLToPath } from 'node:url'
import { normalizeQuadrantPayload, normalizeQualityPayload } from '../src/api'

const cases = JSON.parse(readFileSync(
  fileURLToPath(new URL('../../tests/fixtures/v21/contract_cases.json', import.meta.url)),
  'utf-8',
)) as {
  frontend_payload: {
    quadrant: Record<string, unknown>
    industry_quadrant: Record<string, unknown>
    legacy_quadrant: Record<string, unknown>
  }
}

test('v2.1 normalization exposes quality fields and preserves legacy fallback', () => {
  const row = normalizeQuadrantPayload(cases.frontend_payload.quadrant, 'stock', 'product')[0] as unknown as Record<string, unknown>
  expect(row).toMatchObject({
    quality: 'C',
    holdingQualityGrade: 'B',
    valuationQualityGrade: 'C',
    analysisReadyGrade: 'C',
    verificationStatus: 'summary_only_no_detail',
    breadthStrength: 0.6,
    amountStrength: 0.4,
    migrationStrength: -0.2,
    breadthQoqDelta: 1,
    breadthYoyDelta: 2,
    netAmountQoqDelta: 30,
    netAmountYoyDelta: 80,
  })

  const legacy = normalizeQuadrantPayload(cases.frontend_payload.legacy_quadrant, 'stock', 'product')[0]
  expect(legacy).toMatchObject({ quality: 'A', holdingQualityGrade: 'A', analysisReadyGrade: 'A' })
})

test('v2.1 quality payloads retain optional fields as null-safe values', () => {
  const quality = normalizeQualityPayload({
    summary: [{ grade: 'B', count: 1, eligible_count: null, holding_quality_grade: 'B' }],
    valuation_summary: [{ grade: 'C', count: 1, eligible_count: null }],
    analysis_ready_summary: [{ grade: 'C', count: 1, eligible_count: null }],
    verification_summary: [{ status: 'summary_only_no_detail', count: 1 }],
    watch_pool: [{
      stock_code: '600001.SH',
      quality_grade: 'C',
      holding_quality_grade: 'B',
      valuation_quality_grade: 'C',
      analysis_ready_grade: 'C',
      verification_status: 'summary_only_no_detail',
    }],
  }) as unknown as Record<string, unknown>
  expect(quality).toMatchObject({
    summary: [{ grade: 'B', eligibleCount: null }],
    holdingSummary: [{ grade: 'B', eligibleCount: null }],
    valuationSummary: [{ grade: 'C', eligibleCount: null }],
    analysisReadySummary: [{ grade: 'C', eligibleCount: null }],
    verificationSummary: [{ status: 'summary_only_no_detail', count: 1 }],
    watchPool: [{ quality: 'C', holdingQualityGrade: 'B', valuationQualityGrade: 'C', analysisReadyGrade: 'C', verificationStatus: 'summary_only_no_detail' }],
  })
})

test('v2.1 industry return fields preserve weighted values and null denominators', () => {
  const rows = normalizeQuadrantPayload(cases.frontend_payload.industry_quadrant, 'industry', 'product')
  expect(rows[0]).toMatchObject({
    constituentMedianReportPeriodReturnPct: 0.2,
    disclosedValueWeightedReportPeriodReturnPct: 0.25,
  })
  expect(rows[1]).toMatchObject({
    constituentMedianReportPeriodReturnPct: 0.25,
    disclosedValueWeightedReportPeriodReturnPct: null,
  })
})
