from __future__ import annotations

import ast
import inspect
import os
import textwrap
from datetime import date
from pathlib import Path
from typing import Any, Callable

import duckdb
import pytest

from fund_holdings import builder


def _literal_create_table_sql(function: Callable[..., Any], table: str) -> str:
    tree = ast.parse(textwrap.dedent(inspect.getsource(function)))
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call) or len(node.args) < 3:
            continue
        name = node.func.id if isinstance(node.func, ast.Name) else None
        if name != "_create_table":
            continue
        if not isinstance(node.args[1], ast.Constant) or node.args[1].value != table:
            continue
        if isinstance(node.args[2], ast.Constant) and isinstance(node.args[2].value, str):
            return node.args[2].value
        raise AssertionError(f"{table} SQL is no longer a literal and needs an explicit test adapter")
    raise AssertionError(f"builder does not create {table}")


def test_builder_top10_sql_uses_exact_quarter_pairs_and_nulls_entry_exit_flow() -> None:
    with duckdb.connect() as conn:
        builder._create_schemas(conn)
        conn.execute(
            """
            CREATE TABLE core.fact_product_stock_disclosure (
                product_id VARCHAR, report_period_end DATE, market_value DOUBLE,
                stock_code VARCHAR, product_name VARCHAR,
                representative_share_code VARCHAR, representative_share_name VARCHAR,
                stock_name VARCHAR, industry_l2_name VARCHAR, concept_tags VARCHAR,
                shares DOUBLE, aggregate_announcement_date DATE, price_trade_date DATE,
                raw_close DOUBLE, qfq_close DOUBLE, qfq_anchor_date DATE,
                circulating_share_denominator DOUBLE, circulating_market_value DOUBLE,
                price_source VARCHAR, price_null_reason VARCHAR
            )
            """
        )
        conn.execute(
            """
            INSERT INTO core.fact_product_stock_disclosure VALUES
                ('p1', DATE '2025-03-31', 300, 'KEEP', 'Product', '000001.OF', 'Product A',
                 'Keep', 'Software', NULL, 100, DATE '2025-04-20', DATE '2025-04-18',
                 10, 10, DATE '2026-03-31', 1000, 10000, 'test', NULL),
                ('p1', DATE '2025-03-31', 200, 'EXIT', 'Product', '000001.OF', 'Product A',
                 'Exit', 'Software', NULL, 50, DATE '2025-04-20', DATE '2025-04-18',
                 10, 10, DATE '2026-03-31', 1000, 10000, 'test', NULL),
                ('p1', DATE '2025-06-30', 330, 'KEEP', 'Product', '000001.OF', 'Product A',
                 'Keep', 'Software', NULL, 110, DATE '2025-07-20', DATE '2025-07-18',
                 11, 11, DATE '2026-03-31', 1000, 10000, 'test', NULL),
                ('p1', DATE '2025-06-30', 220, 'ENTER', 'Product', '000001.OF', 'Product A',
                 'Enter', 'Software', NULL, 60, DATE '2025-07-20', DATE '2025-07-18',
                 11, 11, DATE '2026-03-31', 1000, 10000, 'test', NULL)
            """
        )
        conn.execute(
            """
            CREATE TABLE core.fact_share_stock_disclosure (
                fund_share_code VARCHAR, stock_code VARCHAR, report_period_end DATE,
                share_rank BIGINT, product_id VARCHAR, shares DOUBLE, market_value DOUBLE,
                stock_name VARCHAR, industry_l2_name VARCHAR
            )
            """
        )

        builder._create_top10_transitions(conn, run_id="test", tolerance=1e-9)

        pairs = conn.execute(
            """
            SELECT report_period_end, previous_report_period_end
            FROM staging.top10_period_pairs
            WHERE report_period_end IN (DATE '2025-03-31', DATE '2025-06-30')
            ORDER BY report_period_end
            """
        ).fetchall()
        assert pairs == [
            (date(2025, 3, 31), date(2024, 12, 31)),
            (date(2025, 6, 30), date(2025, 3, 31)),
        ]
        assert conn.execute("SELECT max(report_period_end) FROM staging.top10_period_pairs").fetchone()[0] == date(2026, 3, 31)
        assert conn.execute("SELECT count(*) FROM staging.top10_period_pairs WHERE report_period_end > DATE '2026-03-31'").fetchone()[0] == 0

        transitions = {
            row[0]: row[1:]
            for row in conn.execute(
                """
                SELECT stock_code, action, observed_shares_delta, observed_capital_flow_qfq
                FROM mart.fact_top10_transition
                WHERE report_period_end = DATE '2025-06-30'
                """
            ).fetchall()
        }
        assert transitions["ENTER"] == ("entered_top10", None, None)
        assert transitions["EXIT"] == ("exited_top10", None, None)
        assert transitions["KEEP"] == ("add", 10.0, 110.0)


def test_builder_continuity_sql_uses_exact_qoq_and_same_quarter_yoy_self_joins() -> None:
    sql = _literal_create_table_sql(builder._create_stock_marts, "mart.stock_period_continuity")
    with duckdb.connect() as conn:
        builder._create_schemas(conn)
        conn.execute(
            """
            CREATE TABLE staging.top10_period_pairs AS
            SELECT * FROM (VALUES
                (DATE '2024-06-30', DATE '2024-03-31'),
                (DATE '2024-09-30', DATE '2024-06-30'),
                (DATE '2025-03-31', DATE '2024-12-31'),
                (DATE '2025-06-30', DATE '2025-03-31'),
                (DATE '2025-09-30', DATE '2025-06-30'),
                (DATE '2026-03-31', DATE '2025-12-31')
            ) AS t(report_period_end, previous_report_period_end)
            """
        )
        conn.execute(
            """
            CREATE TABLE staging.stock_period_base_metrics AS
            SELECT * FROM (VALUES
                (DATE '2024-06-30', 'S1', 2, 1, 1, 91, 50.0, 100.0, 1, 0, 2, 2),
                (DATE '2024-09-30', 'S1', 9, 9, 0, 92, 900.0, 900.0, 1, 1, 2, 2),
                (DATE '2025-03-31', 'S1', 4, 3, 1, 93, 100.0, 200.0, 1, 1, 4, 4),
                (DATE '2025-06-30', 'S1', 7, 5, 2, 94, 160.0, 320.0, 3, 1, 7, 7),
                (DATE '2025-09-30', 'S1', 3, 2, 1, 95, 120.0, 240.0, 1, 0, 3, 3),
                (DATE '2026-03-31', 'S1', 9, 8, 1, 96, 300.0, 500.0, 1, 0, 9, 9),
                (DATE '2025-06-30', 'ZERO', 0, 0, 0, 42, 0.0, 0.0, 0, 0, 0, 0)
            ) AS t(
                report_period_end, stock_code, holder_product_count,
                add_product_count, reduce_product_count,
                flat_product_count,
                net_observed_capital_flow_qfq, gross_observed_capital_flow_qfq,
                entered_top10_product_count, exited_top10_product_count,
                continuous_top10_product_count, observable_flow_product_count
            )
            """
        )
        builder._create_table(conn, "mart.stock_period_continuity", sql)

        q2 = conn.execute(
            """
            SELECT net_breadth_product_qoq_delta, gross_action_product_qoq_delta,
                   net_observed_capital_flow_qfq_qoq_delta, amount_strength_qoq_delta,
                   migration_strength_qoq_delta, net_breadth_product_yoy_delta,
                   gross_action_product_yoy_delta, net_observed_capital_flow_qfq_yoy_delta,
                   amount_strength_yoy_delta, migration_strength_yoy_delta
            FROM mart.stock_period_continuity
            WHERE stock_code = 'S1' AND report_period_end = DATE '2025-06-30'
            """
        ).fetchone()
        assert q2 == pytest.approx((1, 3, 60, 0, 0.5, 3, 5, 110, 0, -0.5))

        strengths = conn.execute(
            """
            SELECT net_breadth_product, gross_action_product, breadth_strength,
                   amount_strength, migration_strength
            FROM mart.stock_period_continuity
            WHERE stock_code = 'S1' AND report_period_end = DATE '2025-06-30'
            """
        ).fetchone()
        assert strengths == pytest.approx((3, 7, 3 / 7, 0.5, 0.5))

        zero_denominators = conn.execute(
            """
            SELECT net_breadth_product, gross_action_product, breadth_strength,
                   amount_strength, migration_strength
            FROM mart.stock_period_continuity
            WHERE stock_code = 'ZERO' AND report_period_end = DATE '2025-06-30'
            """
        ).fetchone()
        assert zero_denominators == (0, 0, None, None, None)
        assert conn.execute(
            """
            SELECT count(*)
            FROM mart.stock_period_continuity
            WHERE (breadth_strength IS NOT NULL AND NOT breadth_strength BETWEEN -1 AND 1)
               OR (amount_strength IS NOT NULL AND NOT amount_strength BETWEEN -1 AND 1)
               OR (migration_strength IS NOT NULL AND NOT migration_strength BETWEEN -1 AND 1)
            """
        ).fetchone()[0] == 0

        q1_2026 = conn.execute(
            """
            SELECT net_breadth_product_qoq_delta, gross_action_product_qoq_delta,
                   net_observed_capital_flow_qfq_qoq_delta, amount_strength_qoq_delta,
                   migration_strength_qoq_delta, net_breadth_product_yoy_delta,
                   gross_action_product_yoy_delta, net_observed_capital_flow_qfq_yoy_delta,
                   amount_strength_yoy_delta, migration_strength_yoy_delta
            FROM mart.stock_period_continuity
            WHERE stock_code = 'S1' AND report_period_end = DATE '2026-03-31'
            """
        ).fetchone()
        assert q1_2026[:5] == (None, None, None, None, None)
        assert q1_2026[5:] == pytest.approx((5, 5, 200, 0.1, 1.0))


def test_builder_industry_returns_use_median_and_prior_disclosed_value_weights() -> None:
    sql = _literal_create_table_sql(
        builder._create_industry_marts,
        "staging.industry_stock_return_metrics",
    )
    with duckdb.connect() as conn:
        builder._create_schemas(conn)
        conn.execute(
            """
            CREATE TABLE mart.fact_top10_transition AS
            SELECT * FROM (VALUES
                (DATE '2025-06-30', 'S1', 'Software', NULL::VARCHAR, 100.0, 1),
                (DATE '2025-06-30', 'S2', 'Software', NULL::VARCHAR, 300.0, 2),
                (DATE '2025-06-30', 'S3', 'Software', NULL::VARCHAR, 500.0, 3),
                (DATE '2025-06-30', 'Z1', 'Zero Weight', NULL::VARCHAR, 0.0, 1),
                (DATE '2025-06-30', 'N1', 'Null Weight', NULL::VARCHAR, NULL, 1),
                (DATE '2025-06-30', 'IGNORED', 'Software', NULL::VARCHAR, 999.0, NULL)
            ) AS t(
                report_period_end, stock_code, current_industry_l2_name,
                previous_industry_l2_name, previous_market_value, current_top10_rank
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE core.fact_stock_period_price AS
            SELECT * FROM (VALUES
                (DATE '2025-06-30', 'S1', 0.10::DOUBLE),
                (DATE '2025-06-30', 'S2', 0.30::DOUBLE),
                (DATE '2025-06-30', 'S3', NULL::DOUBLE),
                (DATE '2025-06-30', 'Z1', 0.25::DOUBLE),
                (DATE '2025-06-30', 'N1', 0.40::DOUBLE),
                (DATE '2025-06-30', 'IGNORED', 9.99::DOUBLE)
            ) AS t(report_period_end, stock_code, qoq_return)
            """
        )

        builder._create_table(conn, "staging.industry_stock_return_metrics", sql)

        rows = {
            row[0]: row[1:]
            for row in conn.execute(
                """
                SELECT industry_l2_name,
                       constituent_median_report_period_return_pct,
                       disclosed_value_weighted_report_period_return_pct
                FROM staging.industry_stock_return_metrics
                ORDER BY industry_l2_name
                """
            ).fetchall()
        }
        assert rows["Software"] == pytest.approx((0.20, 0.25))
        assert rows["Zero Weight"] == (0.25, None)
        assert rows["Null Weight"] == (0.40, None)

        range_failures = conn.execute(
            """
            WITH constituent_ranges AS (
                SELECT
                    coalesce(t.current_industry_l2_name, t.previous_industry_l2_name, 'Unclassified')
                        AS industry_l2_name,
                    min(p.qoq_return) AS minimum_return,
                    max(p.qoq_return) AS maximum_return
                FROM mart.fact_top10_transition t
                JOIN core.fact_stock_period_price p USING (report_period_end, stock_code)
                WHERE t.current_top10_rank IS NOT NULL AND p.qoq_return IS NOT NULL
                GROUP BY 1
            )
            SELECT count(*)
            FROM staging.industry_stock_return_metrics metrics
            JOIN constituent_ranges ranges USING (industry_l2_name)
            WHERE metrics.constituent_median_report_period_return_pct
                    NOT BETWEEN ranges.minimum_return AND ranges.maximum_return
               OR (
                    metrics.disclosed_value_weighted_report_period_return_pct IS NOT NULL
                    AND metrics.disclosed_value_weighted_report_period_return_pct
                        NOT BETWEEN ranges.minimum_return AND ranges.maximum_return
               )
            """
        ).fetchone()[0]
        assert range_failures == 0


@pytest.fixture()
def period_price_connection() -> duckdb.DuckDBPyConnection:
    conn = duckdb.connect()
    builder._create_schemas(conn)
    conn.execute(
        """
        CREATE TABLE core.dim_trade_calendar AS
        SELECT * FROM (VALUES
            (DATE '2022-12-30', TRUE),
            (DATE '2023-01-03', TRUE),
            (DATE '2024-03-29', TRUE),
            (DATE '2024-04-01', TRUE),
            (DATE '2025-06-27', TRUE),
            (DATE '2025-06-30', TRUE),
            (DATE '2025-07-01', TRUE),
            (DATE '2025-07-02', TRUE)
        ) AS t(calendar_date, is_open)
        """
    )
    conn.execute(
        """
        CREATE TABLE staging.deduplicated_share_snapshot AS
        SELECT * FROM (VALUES
            ('DIRECT'), ('DERIVED'), ('IMPLIED'), ('LAST_OPEN'), ('STALE'), ('FUTURE'), ('BASE')
        ) AS t(stock_code)
        """
    )
    conn.execute(
        """
        CREATE TABLE market_reference (
            stock_code VARCHAR, price_trade_date DATE, announcement_close_raw DOUBLE,
            announcement_pre_close DOUBLE, announcement_close_qfq DOUBLE,
            announcement_adj_factor DOUBLE, latest_adj_factor DOUBLE,
            source_latest_adj_date DATE, market_backfill_source VARCHAR,
            source_market_file VARCHAR, share_denominator_source VARCHAR
        )
        """
    )
    conn.execute(
        """
        INSERT INTO market_reference VALUES
            ('DIRECT', DATE '2025-06-30', 20, 19, 20, 1, 1, DATE '2026-03-31', 'cache', 'direct.csv', 'cache'),
            ('DERIVED', DATE '2025-07-01', 31, 30, 31, 1, 1, DATE '2026-03-31', 'cache', 'next.csv', 'cache'),
            ('IMPLIED', DATE '2025-06-27', 12, NULL, 12, 1, 1, DATE '2026-03-31', 'cache', 'implied-prev.csv', 'cache'),
            ('IMPLIED', DATE '2025-07-01', 13, NULL, 13, 1, 1, DATE '2026-03-31', 'cache', 'implied-next.csv', 'cache'),
            ('LAST_OPEN', DATE '2024-03-29', 18, 17, 18, 1, 1, DATE '2026-03-31', 'cache', 'last-open.csv', 'cache'),
            ('STALE', DATE '2025-06-27', 15, 14, 15, 1, 1, DATE '2026-03-31', 'cache', 'stale.csv', 'cache'),
            ('FUTURE', DATE '2025-07-02', 40, 39, 40, 1, 1, DATE '2026-03-31', 'cache', 'future.csv', 'cache'),
            ('BASE', DATE '2023-01-03', 11, 10, 11, 1, 1, DATE '2026-03-31', 'cache', 'base.csv', 'cache')
        """
    )
    conn.execute(
        """
        CREATE TABLE core.fact_product_stock_disclosure (
            stock_code VARCHAR, report_period_end DATE, aggregate_announcement_date DATE,
            shares DOUBLE, market_value DOUBLE
        )
        """
    )
    conn.execute(
        """
        INSERT INTO core.fact_product_stock_disclosure VALUES
            ('IMPLIED', DATE '2025-06-30', DATE '2025-07-20', 10, 120),
            ('IMPLIED', DATE '2025-06-30', DATE '2025-07-20', 20, 240),
            ('IMPLIED', DATE '2025-06-30', DATE '2025-07-20', 30, 360)
        """
    )
    conn.execute(
        """
        CREATE TABLE core.fact_stock_announcement_price (
            stock_code VARCHAR, announcement_date DATE, price_trade_date DATE, qfq_close DOUBLE
        )
        """
    )
    builder._create_stock_period_prices(conn, market_reference="market_reference", run_id="test")
    try:
        yield conn
    finally:
        conn.close()


def test_builder_period_price_distinguishes_direct_and_next_open_preclose(
    period_price_connection: duckdb.DuckDBPyConnection,
) -> None:
    conn = period_price_connection
    direct = conn.execute(
        """
        SELECT actual_trade_date, raw_close, qfq_close, qfq_anchor,
               pre_close_source_trade_date, price_observation_type, price_is_derived
        FROM core.fact_stock_period_price
        WHERE stock_code = 'DIRECT' AND report_period_end = DATE '2025-06-30'
        """
    ).fetchone()
    assert direct == (date(2025, 6, 30), 20.0, 20.0, date(2026, 3, 31), None, "direct_trade_close", False)

    derived = conn.execute(
        """
        SELECT actual_trade_date, raw_close, qfq_close, qfq_anchor, source,
               pre_close_source_trade_date, price_observation_type, price_is_derived
        FROM core.fact_stock_period_price
        WHERE stock_code = 'DERIVED' AND report_period_end = DATE '2025-06-30'
        """
    ).fetchone()
    assert derived == (
        date(2025, 6, 30), 30.0, 30.0, date(2026, 3, 31),
        "tushare_pre_close_derived_next_open", date(2025, 7, 1),
        "derived_from_next_trade_pre_close", True,
    )

    last_open = conn.execute(
        """
        SELECT actual_trade_date, raw_close, price_observation_type
        FROM core.fact_stock_period_price
        WHERE stock_code = 'LAST_OPEN' AND report_period_end = DATE '2024-03-31'
        """
    ).fetchone()
    assert last_open == (date(2024, 3, 29), 18.0, "direct_trade_close")
    assert conn.execute(
        "SELECT count(*) FROM core.fact_stock_period_price WHERE actual_trade_date > report_period_end"
    ).fetchone()[0] == 0


def test_builder_period_price_supports_disclosure_implied_median_provenance(
    period_price_connection: duckdb.DuckDBPyConnection,
) -> None:
    implied = period_price_connection.execute(
        """
        SELECT actual_trade_date, raw_close, qfq_close, qfq_anchor, source,
               price_observation_type, price_is_derived, derivation_reason,
               implied_price_observation_count, implied_price_relative_mad,
               implied_price_p95_relative_deviation, adjustment_factor_source,
               pre_close_source_trade_date
        FROM core.fact_stock_period_price
        WHERE stock_code = 'IMPLIED' AND report_period_end = DATE '2025-06-30'
        """
    ).fetchone()
    assert implied == (
        date(2025, 6, 30), 12.0, 12.0, date(2026, 3, 31),
        "fund_disclosure_implied_median_close", "disclosure_implied_median_close", True,
        "derived_from_disclosure_market_value_divided_by_shares_median",
        3, 0.0, 0.0, "bracketing_cached_factors_agree", None,
    )


def test_builder_period_price_rejects_stale_and_non_next_future_rows(
    period_price_connection: duckdb.DuckDBPyConnection,
) -> None:
    rows = period_price_connection.execute(
        """
        SELECT stock_code, actual_trade_date, raw_close, qfq_close,
               price_observation_type, price_is_derived, null_reason
        FROM core.fact_stock_period_price
        WHERE report_period_end = DATE '2025-06-30' AND stock_code IN ('STALE', 'FUTURE')
        ORDER BY stock_code
        """
    ).fetchall()
    assert rows == [
        ("FUTURE", date(2025, 6, 30), None, None, "missing", False, "missing_exact_period_end_price"),
        ("STALE", date(2025, 6, 30), None, None, "missing", False, "missing_exact_period_end_price"),
    ]


def test_builder_quality_alias_is_conservative_analysis_ready_grade() -> None:
    source = " ".join(inspect.getsource(builder._create_stock_marts).split())
    assert "WHEN holding_quality_grade >= valuation_quality_grade THEN holding_quality_grade ELSE valuation_quality_grade END AS analysis_ready_grade" in source
    assert "b.analysis_ready_grade AS quality_grade" in source
    assert "f10_verification_status AS holding_quality_grade" not in source


def _find_v21_database() -> Path:
    package_root = Path(__file__).resolve().parents[1]
    explicit = os.environ.get("FUND_HOLDINGS_V21_DB")
    candidates: list[Path] = []
    if explicit:
        explicit_path = Path(explicit).expanduser().resolve()
        assert explicit_path.is_file(), f"FUND_HOLDINGS_V21_DB does not exist: {explicit_path}"
        candidates.append(explicit_path)
    candidates.extend(sorted((package_root / "data").glob("*.duckdb")))
    candidates.extend(sorted(package_root.glob("*.duckdb")))

    inspected: list[str] = []
    for path in dict.fromkeys(candidate.resolve() for candidate in candidates if candidate.is_file()):
        try:
            with duckdb.connect(str(path), read_only=True) as conn:
                versions = {str(row[0]) for row in conn.execute("SELECT DISTINCT schema_version FROM meta.schema_version").fetchall()}
        except Exception as exc:
            if explicit and path == Path(explicit).expanduser().resolve():
                raise AssertionError(f"explicit v2.1 database is unreadable: {path}") from exc
            inspected.append(f"{path}=unreadable")
            continue
        inspected.append(f"{path}={','.join(sorted(versions))}")
        if versions == {"2.1.0"}:
            return path
    pytest.skip("v2.1 database unavailable; inspected " + ("; ".join(inspected) or "no candidate files"))


def test_read_only_v21_database_contract() -> None:
    path = _find_v21_database()
    with duckdb.connect(str(path), read_only=True) as conn:
        periods = [
            row[0].isoformat()
            for row in conn.execute(
                "SELECT DISTINCT report_period_end FROM presentation.stock_quadrant ORDER BY 1"
            ).fetchall()
        ]
        assert periods == list(builder.STANDARD_PERIODS[1:])
        assert "2026-06-30" not in periods

        quality_failures = conn.execute(
            """
            SELECT count(*)
            FROM mart.stock_period_metrics
            WHERE quality_grade IS DISTINCT FROM analysis_ready_grade
               OR analysis_ready_grade IS DISTINCT FROM greatest(holding_quality_grade, valuation_quality_grade)
            """
        ).fetchone()[0]
        assert quality_failures == 0

        delta_failures = conn.execute(
            """
            SELECT count(*)
            FROM mart.stock_period_metrics current
            JOIN staging.top10_period_pairs pairs USING (report_period_end)
            LEFT JOIN mart.stock_period_metrics previous
              ON previous.stock_code = current.stock_code
             AND previous.report_period_end = pairs.previous_report_period_end
            LEFT JOIN mart.stock_period_metrics year_ago
              ON year_ago.stock_code = current.stock_code
             AND year_ago.report_period_end = current.report_period_end - INTERVAL 1 YEAR
            WHERE current.net_breadth_product_qoq_delta IS DISTINCT FROM
                    CASE WHEN previous.stock_code IS NULL THEN NULL ELSE current.net_breadth_product - previous.net_breadth_product END
               OR current.net_observed_capital_flow_qfq_qoq_delta IS DISTINCT FROM
                    CASE WHEN previous.stock_code IS NULL THEN NULL ELSE current.net_observed_capital_flow_qfq - previous.net_observed_capital_flow_qfq END
               OR current.net_breadth_product_yoy_delta IS DISTINCT FROM
                    CASE WHEN year_ago.stock_code IS NULL THEN NULL ELSE current.net_breadth_product - year_ago.net_breadth_product END
               OR current.net_observed_capital_flow_qfq_yoy_delta IS DISTINCT FROM
                    CASE WHEN year_ago.stock_code IS NULL THEN NULL ELSE current.net_observed_capital_flow_qfq - year_ago.net_observed_capital_flow_qfq END
            """
        ).fetchone()[0]
        assert delta_failures == 0

        strength_failures = conn.execute(
            """
            SELECT count(*)
            FROM mart.stock_period_metrics
            WHERE gross_action_product IS DISTINCT FROM add_product_count + reduce_product_count
               OR CASE
                    WHEN add_product_count + reduce_product_count = 0 THEN breadth_strength IS NOT NULL
                    ELSE abs(
                        breadth_strength
                        - 1.0 * (add_product_count - reduce_product_count)
                          / (add_product_count + reduce_product_count)
                    ) > 1e-12
                  END
               OR CASE
                    WHEN gross_observed_capital_flow_qfq IS NULL
                      OR gross_observed_capital_flow_qfq = 0 THEN amount_strength IS NOT NULL
                    ELSE abs(
                        amount_strength
                        - net_observed_capital_flow_qfq / gross_observed_capital_flow_qfq
                    ) > 1e-12
                  END
               OR CASE
                    WHEN entered_top10_product_count + exited_top10_product_count = 0
                      THEN migration_strength IS NOT NULL
                    ELSE abs(
                        migration_strength
                        - 1.0 * (entered_top10_product_count - exited_top10_product_count)
                          / (entered_top10_product_count + exited_top10_product_count)
                    ) > 1e-12
                  END
               OR (breadth_strength IS NOT NULL AND NOT breadth_strength BETWEEN -1 AND 1)
               OR (amount_strength IS NOT NULL AND NOT amount_strength BETWEEN -1 AND 1)
               OR (migration_strength IS NOT NULL AND NOT migration_strength BETWEEN -1 AND 1)
            """
        ).fetchone()[0]
        assert strength_failures == 0

        industry_return_failures = conn.execute(
            """
            WITH constituent_weights AS (
                SELECT
                    report_period_end,
                    coalesce(current_industry_l2_name, previous_industry_l2_name, 'Unclassified')
                        AS industry_l2_name,
                    stock_code,
                    sum(previous_market_value) AS prior_disclosed_market_value
                FROM mart.fact_top10_transition
                WHERE current_top10_rank IS NOT NULL
                GROUP BY 1, 2, 3
            ), expected AS (
                SELECT
                    w.report_period_end,
                    w.industry_l2_name,
                    median(p.qoq_return) FILTER (WHERE p.qoq_return IS NOT NULL)
                        AS expected_median_return,
                    sum(CASE
                        WHEN p.qoq_return IS NOT NULL
                          AND w.prior_disclosed_market_value IS NOT NULL
                            THEN p.qoq_return * w.prior_disclosed_market_value
                    END) / NULLIF(sum(CASE
                        WHEN p.qoq_return IS NOT NULL
                          AND w.prior_disclosed_market_value IS NOT NULL
                            THEN w.prior_disclosed_market_value
                    END), 0) AS expected_weighted_return,
                    min(p.qoq_return) FILTER (WHERE p.qoq_return IS NOT NULL) AS minimum_return,
                    max(p.qoq_return) FILTER (WHERE p.qoq_return IS NOT NULL) AS maximum_return
                FROM constituent_weights w
                LEFT JOIN core.fact_stock_period_price p USING (report_period_end, stock_code)
                GROUP BY 1, 2
            )
            SELECT count(*)
            FROM mart.industry_period_metrics metrics
            LEFT JOIN expected USING (report_period_end, industry_l2_name)
            WHERE (metrics.constituent_median_report_period_return_pct IS NULL)
                    IS DISTINCT FROM (expected.expected_median_return IS NULL)
               OR (
                    metrics.constituent_median_report_period_return_pct IS NOT NULL
                    AND abs(
                        metrics.constituent_median_report_period_return_pct
                        - expected.expected_median_return
                    ) > 1e-12
               )
               OR (metrics.disclosed_value_weighted_report_period_return_pct IS NULL)
                    IS DISTINCT FROM (expected.expected_weighted_return IS NULL)
               OR (
                    metrics.disclosed_value_weighted_report_period_return_pct IS NOT NULL
                    AND abs(
                        metrics.disclosed_value_weighted_report_period_return_pct
                        - expected.expected_weighted_return
                    ) > 1e-12
               )
               OR (
                    metrics.constituent_median_report_period_return_pct IS NOT NULL
                    AND (
                        metrics.constituent_median_report_period_return_pct
                            < expected.minimum_return - 1e-12
                        OR metrics.constituent_median_report_period_return_pct
                            > expected.maximum_return + 1e-12
                    )
               )
               OR (
                    metrics.disclosed_value_weighted_report_period_return_pct IS NOT NULL
                    AND (
                        metrics.disclosed_value_weighted_report_period_return_pct
                            < expected.minimum_return - 1e-12
                        OR metrics.disclosed_value_weighted_report_period_return_pct
                            > expected.maximum_return + 1e-12
                    )
               )
            """
        ).fetchone()[0]
        assert industry_return_failures == 0

        price_failures = conn.execute(
            """
            WITH targets AS (
                SELECT
                    p.*,
                    coalesce(
                        expected.actual_trade_date,
                        CASE
                            WHEN p.report_period_end = DATE '2022-12-31' THEN DATE '2022-12-30'
                        END
                    ) AS expected_trade_date,
                    next_open.next_open_trade_date
                FROM core.fact_stock_period_price p
                LEFT JOIN LATERAL (
                    SELECT max(calendar_date) AS actual_trade_date
                    FROM core.dim_trade_calendar
                    WHERE is_open AND calendar_date <= p.report_period_end
                ) expected ON TRUE
                LEFT JOIN LATERAL (
                    SELECT min(calendar_date) AS next_open_trade_date
                    FROM core.dim_trade_calendar
                    WHERE is_open AND calendar_date > coalesce(
                        expected.actual_trade_date,
                        CASE
                            WHEN p.report_period_end = DATE '2022-12-31' THEN DATE '2022-12-30'
                        END
                    )
                ) next_open ON TRUE
            )
            SELECT count(*)
            FROM targets
            WHERE actual_trade_date IS DISTINCT FROM expected_trade_date
               OR actual_trade_date > report_period_end
               OR (price_observation_type = 'direct_trade_close'
                   AND (price_is_derived OR pre_close_source_trade_date IS NOT NULL))
               OR (price_observation_type = 'derived_from_next_trade_pre_close'
                   AND (NOT price_is_derived
                        OR pre_close_source_trade_date IS DISTINCT FROM next_open_trade_date))
               OR (price_observation_type = 'disclosure_implied_median_close'
                   AND (NOT price_is_derived
                        OR source <> 'fund_disclosure_implied_median_close'
                        OR derivation_reason <> 'derived_from_disclosure_market_value_divided_by_shares_median'))
               OR (price_observation_type = 'missing'
                   AND (raw_close IS NOT NULL OR qfq_close IS NOT NULL))
            """
        ).fetchone()[0]
        assert price_failures == 0

        presentation_price_failures = conn.execute(
            """
            SELECT count(*)
            FROM presentation.stock_quadrant q
            LEFT JOIN LATERAL (
                SELECT max(calendar_date) AS expected_trade_date
                FROM core.dim_trade_calendar
                WHERE is_open AND calendar_date <= q.report_period_end
            ) expected ON TRUE
            WHERE q.report_period_price_trade_date IS DISTINCT FROM expected.expected_trade_date
               OR q.report_period_price_trade_date > q.report_period_end
            """
        ).fetchone()[0]
        assert presentation_price_failures == 0

        flow_failures = conn.execute(
            """
            SELECT count(*) FROM mart.fact_top10_transition
            WHERE action IN ('entered_top10', 'exited_top10')
              AND (observed_shares_delta IS NOT NULL OR observed_capital_flow_qfq IS NOT NULL)
            """
        ).fetchone()[0]
        assert flow_failures == 0
