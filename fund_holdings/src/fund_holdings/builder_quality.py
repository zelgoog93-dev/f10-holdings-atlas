"""F10 verification metadata staging (step 8i)."""

from __future__ import annotations

import duckdb
from .f10 import verification_status_case_sql
from .normalization import (
    STANDARD_PERIODS,
    sql_dates,
    sql_literal,
)
from .builder_common import _create_table

def _create_quality_metadata(
    conn: duckdb.DuckDBPyConnection,
    *,
    standard_periods: tuple[str, ...] = STANDARD_PERIODS,
    excluded_calibration_run_ids: tuple[str, ...] = (),
) -> None:
    periods = sql_dates(standard_periods)
    verification_case = verification_status_case_sql()
    exclusion_predicate = ""
    if excluded_calibration_run_ids:
        run_ids = ", ".join(sql_literal(run_id) for run_id in excluded_calibration_run_ids)
        exclusion_predicate = f"AND lower(coalesce(calibration_run_id, '')) NOT IN ({run_ids})"
    _create_table(
        conn,
        "staging.f10_quality_metadata",
        f"""
        WITH ranked AS (
            SELECT
                stock_code, stock_name, industry_l2_name, report_period_end,
                calibration_source, f10_fetch_status, f10_reconcile_status,
                f10_abs_summary_market_value_pct_circ_mv_diff,
                correction_recommended, attribution_main_reason, attribution_secondary_reason,
                calibration_run_id, calibration_created_at_utc,
                {verification_case} AS f10_verification_status,
                row_number() OVER (
                    PARTITION BY stock_code, report_period_end
                    ORDER BY calibration_created_at_utc DESC NULLS LAST, calibration_run_id DESC NULLS LAST
                ) AS quality_rank
            FROM legacy.research.stock_report_period_trend_calibrated
            WHERE report_period_end IN ({periods})
              {exclusion_predicate}
        )
        SELECT * EXCLUDE (quality_rank)
        FROM ranked
        WHERE quality_rank = 1
        """,
    )
