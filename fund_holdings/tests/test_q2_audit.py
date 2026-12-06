from __future__ import annotations

import duckdb

from fund_holdings.audit import provisional_checks, release_policy
from fund_holdings.normalization import FULL_DISCLOSURE_PERIODS, STANDARD_PERIODS


Q2_CONFIG = {
    "release": {
        "comparison_baseline": "2022-12-31",
        "published_period_ends": ["2026-03-31", "2026-06-30"],
        "max_period_end": "2026-06-30",
        "full_disclosure_periods": ["2022-12-31", "2025-12-31", "2026-06-30"],
        "release_status": "FETCHED_PARTIAL",
    }
}


def _provisional_connection() -> duckdb.DuckDBPyConnection:
    conn = duckdb.connect(":memory:")
    conn.execute("CREATE SCHEMA audit")
    conn.execute("CREATE SCHEMA mart")
    conn.execute("CREATE SCHEMA presentation")
    conn.execute(
        """
        CREATE TABLE audit.fund_disclosure_coverage (
            product_id VARCHAR,
            report_period_end DATE,
            disclosure_status VARCHAR,
            fetch_row_count BIGINT
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE audit.supplemental_source_reconciliation (
            report_period_end DATE,
            source_row_count BIGINT,
            fact_row_count BIGINT
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE mart.fact_top10_transition (
            product_id VARCHAR,
            report_period_end DATE,
            action VARCHAR
        )
        """
    )
    conn.execute("CREATE TABLE mart.fact_full_transition (report_period_end DATE)")
    conn.execute("CREATE TABLE mart.stock_period_metrics (report_period_end DATE)")
    conn.execute("CREATE TABLE mart.industry_period_metrics (report_period_end DATE)")
    conn.execute("CREATE TABLE presentation.stock_quadrant (report_period_end DATE)")
    conn.execute(
        """
        INSERT INTO audit.fund_disclosure_coverage VALUES
            ('confirmed', DATE '2026-06-30', 'DISCLOSED_WITH_A_SHARE_ROWS', 2),
            ('unconfirmed', DATE '2026-06-30', 'NOT_AVAILABLE', 0)
        """
    )
    conn.execute(
        """
        INSERT INTO mart.fact_top10_transition VALUES
            ('confirmed', DATE '2026-06-30', 'exited_top10')
        """
    )
    conn.execute(
        """
        INSERT INTO audit.supplemental_source_reconciliation VALUES
            (DATE '2026-06-30', 2, 2)
        """
    )
    for relation in (
        "mart.stock_period_metrics",
        "mart.industry_period_metrics",
        "presentation.stock_quadrant",
    ):
        conn.execute(f"INSERT INTO {relation} VALUES (DATE '2026-03-31')")
    return conn


def _checks(conn: duckdb.DuckDBPyConnection) -> dict[str, dict]:
    policy = release_policy(Q2_CONFIG)
    return {check["name"]: check for check in provisional_checks(conn, Q2_CONFIG, policy)}


def test_release_policy_uses_q2_config_and_q1_mapping_fallback() -> None:
    provisional = release_policy(Q2_CONFIG)
    assert provisional.expected_periods == ("2022-12-31", "2026-03-31", "2026-06-30")
    assert provisional.max_period == "2026-06-30"
    assert provisional.full_disclosure_periods == ("2022-12-31", "2025-12-31")
    assert provisional.is_provisional

    q1_default = release_policy({"output_db": "holdings_q1_v2.duckdb"})
    assert q1_default.expected_periods == STANDARD_PERIODS
    assert q1_default.full_disclosure_periods == FULL_DISCLOSURE_PERIODS
    assert q1_default.is_q1_contract


def test_provisional_q2_gates_accept_confirmed_disclosure_without_fixed_row_counts() -> None:
    conn = _provisional_connection()
    try:
        checks = _checks(conn)
    finally:
        conn.close()

    assert all(check["passed"] for check in checks.values())
    assert checks["q2_supplemental_source_rows_reconcile"]["observed"]["reconciliation_rows"] == 1


def test_interim_complete_allows_current_period_full_transition() -> None:
    config = {"release": {**Q2_CONFIG["release"], "release_status": "INTERIM_COMPLETE"}}
    policy = release_policy(config)
    assert policy.full_disclosure_periods[-1] == "2026-06-30"

    conn = _provisional_connection()
    try:
        conn.execute("INSERT INTO mart.fact_full_transition VALUES (DATE '2026-06-30')")
        checks = {check["name"]: check for check in provisional_checks(conn, config, policy)}
    finally:
        conn.close()

    assert checks["q2_full_transition_waits_for_interim_complete"]["passed"]


def test_provisional_q2_gates_reject_false_exits_and_history_regressions() -> None:
    conn = _provisional_connection()
    try:
        conn.execute(
            "INSERT INTO mart.fact_top10_transition VALUES ('unconfirmed', DATE '2026-06-30', 'exited_top10')"
        )
        conn.execute(
            "INSERT INTO audit.fund_disclosure_coverage VALUES ('empty', DATE '2026-06-30', 'DISCLOSED', 0)"
        )
        conn.execute(
            "INSERT INTO mart.fact_top10_transition VALUES ('empty', DATE '2026-06-30', 'exited_top10')"
        )
        conn.execute("INSERT INTO mart.fact_full_transition VALUES (DATE '2026-06-30')")
        conn.execute(
            "UPDATE audit.supplemental_source_reconciliation SET fact_row_count = 1 WHERE report_period_end = DATE '2026-06-30'"
        )
        conn.execute("DELETE FROM mart.stock_period_metrics WHERE report_period_end = DATE '2026-03-31'")
        checks = _checks(conn)
    finally:
        conn.close()

    assert not checks["q2_no_false_exits_without_confirmed_disclosure"]["passed"]
    assert not checks["q2_empty_fetch_results_not_exits"]["passed"]
    assert not checks["q2_full_transition_waits_for_interim_complete"]["passed"]
    assert not checks["q2_supplemental_source_rows_reconcile"]["passed"]
    assert not checks["q1_historical_metrics_remain_present"]["passed"]
