"""Read-only release audits for the Fund Holdings v2 warehouse."""

from __future__ import annotations

import hashlib
import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any

import duckdb

from .normalization import (
    EXPECTED_DUPLICATE_LOSERS,
    EXPECTED_DUPLICATE_PERIOD_COUNTS,
    FULL_DISCLOSURE_PERIODS,
    PUBLISHED_END_PERIOD,
    SCHEMA_VERSION,
    STANDARD_PERIODS,
    config_value,
    output_db_path,
    sql_literal,
)


REQUIRED_TABLES = (
    "meta.schema_version",
    "meta.run_manifest",
    "audit.snapshot_duplicate_conflict",
    "audit.share_class_position_conflict",
    "audit.quality_check",
    "core.dim_fund_product",
    "core.dim_trade_calendar",
    "core.fact_stock_announcement_price",
    "core.fact_stock_period_price",
    "core.fact_product_stock_disclosure",
    "core.fact_share_stock_disclosure",
    "mart.fact_top10_transition",
    "mart.fact_full_transition",
    "mart.fact_product_industry_transition",
    "mart.stock_period_continuity",
    "mart.stock_period_metrics",
    "mart.industry_period_metrics",
    "mart.fund_stock_reverse_lookup",
    "presentation.stock_quadrant",
    "presentation.industry_quadrant",
    "presentation.stock_timeline",
    "presentation.quality_summary",
)

EXPECTED_PUBLISHED_PERIODS = tuple(STANDARD_PERIODS[1:])
DATA_LAYER_SCHEMA_VERSION = "2.1.0"
SCHEMA_VERSION = DATA_LAYER_SCHEMA_VERSION
EXPECTED_F10_SOURCE_COUNTS = {
    "f10_deep_reconciled": 125,
    "local_kept_f10_available": 762,
    "local_kept_f10_summary_only": 5,
    "local_only": 4407,
}
EXPECTED_Q1_SHARE_CODES = 8086
EXPECTED_Q1_PRODUCTS = 5445

_CONFIRMED_DISCLOSURE_STATUSES = (
    "CONFIRMED",
    "DISCLOSED",
    "DISCLOSED_NO_A_SHARE_ROWS",
    "DISCLOSED_WITH_A_SHARE_ROWS",
    "INTERIM_COMPLETE",
    "QUARTERLY_COMPLETE",
)
_EMPTY_FETCH_STATUSES = ("EMPTY", "EMPTY_RESULT", "FETCHED_EMPTY", "NO_ROW", "NO_ROWS")
_COVERAGE_RELATIONS = (
    "audit.fund_disclosure_coverage",
    "audit.q2_fund_disclosure_coverage",
    "staging.fund_disclosure_coverage",
    "staging.q2_fund_disclosure_coverage",
)
_SUPPLEMENTAL_RECONCILIATION_RELATIONS = (
    "audit.supplemental_source_reconciliation",
    "audit.q2_supplemental_source_reconciliation",
    "staging.supplemental_source_reconciliation",
    "staging.q2_supplemental_source_reconciliation",
)


@dataclass(frozen=True, slots=True)
class _ReleasePolicy:
    baseline_period: str
    expected_periods: tuple[str, ...]
    published_periods: tuple[str, ...]
    max_period: str
    full_disclosure_periods: tuple[str, ...]
    release_status: str
    is_q1_contract: bool
    is_provisional: bool

PUBLISHED_TABLES = tuple(
    table
    for table in REQUIRED_TABLES
    if not table.startswith("meta.") and not table.startswith("audit.")
)


def _check(name: str, passed: bool, expected: Any, observed: Any, detail: str = "") -> dict:
    return {
        "name": name,
        "passed": bool(passed),
        "expected": expected,
        "observed": observed,
        "detail": detail,
    }


from .fileutil import sha256_file as _hash_file  # 8a: centralized in fileutil


from .dbutil import relation_columns_catalog as _relation_columns, relation_exists as _table_exists_impl  # 8f: centralized in dbutil


def _scalar(conn: duckdb.DuckDBPyConnection, sql: str) -> Any:
    return conn.execute(sql).fetchone()[0]


def _periods(conn: duckdb.DuckDBPyConnection, relation: str) -> tuple[str, ...]:
    return tuple(
        row[0]
        for row in conn.execute(
            f"SELECT DISTINCT cast(report_period_end AS VARCHAR) FROM {relation} ORDER BY 1"
        ).fetchall()
    )


def _release_config_value(config: Any, *names: str, default: Any = None) -> Any:
    """Read release settings from typed configs and legacy mapping-style tests."""

    value = config_value(config, *names, default=None)
    if value is not None:
        return value
    release = config_value(config, "release", default=None)
    return config_value(release, *names, default=default)


def _expected_value(config: Any, name: str, *, default: Any) -> Any:
    """Resolve a release expectation: [expected] table, then flat expected_* key, then code default.

    The TOML [expected] table is authoritative for the release it describes; the
    module constants remain fallback defaults so provisional/dynamic configs that
    declare nothing behave exactly as before (F-03).
    """

    table = config_value(config, "expected", default=None)
    if isinstance(table, Mapping) and table.get(name) is not None:
        return table[name]
    return config_value(config, f"expected_{name}", default=default)


def _period_text(value: Any) -> str:
    if isinstance(value, date):
        return value.isoformat()
    try:
        return date.fromisoformat(str(value)).isoformat()
    except ValueError as exc:
        raise ValueError(f"Release period must be an ISO date: {value!r}") from exc


def _configured_periods(value: Any) -> tuple[str, ...]:
    if value is None:
        return ()
    values = (value,) if isinstance(value, (str, date)) else tuple(value)
    return tuple(_period_text(period) for period in values)


def _as_bool(value: Any) -> bool:
    if isinstance(value, str):
        return value.strip().lower() in {"1", "true", "yes"}
    return bool(value)


def _release_policy(config: Any) -> _ReleasePolicy:
    """Resolve period expectations without widening the frozen Q1 default."""

    baseline = _period_text(
        _release_config_value(config, "comparison_baseline", "baseline_period", default=STANDARD_PERIODS[0])
    )
    published = _configured_periods(
        _release_config_value(
            config,
            "published_period_ends",
            "expected_published_periods",
            "published_periods",
            default=None,
        )
    )
    if not published:
        published = tuple(STANDARD_PERIODS[1:])
    expected = published if baseline in published else (baseline, *published)
    max_period = _period_text(
        _release_config_value(config, "max_period_end", "max_period", default=published[-1])
    )
    release_status = _release_config_value(config, "release_status", "status", default=None)
    if release_status is None:
        interim_complete = _as_bool(
            _release_config_value(
                config,
                "interim_complete",
                "is_interim_complete",
                "full_disclosure_complete",
                default=False,
            )
        )
        release_status = "INTERIM_COMPLETE" if interim_complete or max_period <= PUBLISHED_END_PERIOD else "FETCHED_PARTIAL"
    release_status = str(release_status).upper()

    configured_full_periods = _configured_periods(
        _release_config_value(
            config,
            "full_disclosure_period_ends",
            "full_disclosure_periods",
            "full_period_ends",
            default=None,
        )
    )
    if configured_full_periods:
        full_disclosure_periods = configured_full_periods
    else:
        full_disclosure_periods = tuple(
            period
            for period in expected
            if period in FULL_DISCLOSURE_PERIODS
            or period == baseline
            or date.fromisoformat(period).month in {6, 12}
        )
    full_disclosure_periods = tuple(period for period in full_disclosure_periods if period <= max_period)
    is_q1_contract = max_period == PUBLISHED_END_PERIOD
    is_provisional = _as_bool(
        _release_config_value(config, "is_provisional", "provisional", default=False)
    ) or max_period > PUBLISHED_END_PERIOD
    if is_provisional and release_status != "INTERIM_COMPLETE":
        full_disclosure_periods = tuple(period for period in full_disclosure_periods if period != max_period)

    return _ReleasePolicy(
        baseline_period=baseline,
        expected_periods=expected,
        published_periods=published,
        max_period=max_period,
        full_disclosure_periods=full_disclosure_periods,
        release_status=release_status,
        is_q1_contract=is_q1_contract,
        is_provisional=is_provisional,
    )


def _sql_dates(periods: tuple[str, ...]) -> str:
    return ", ".join(f"DATE '{period}'" for period in periods)


def _table_exists(conn: duckdb.DuckDBPyConnection, qualified_table: str) -> bool:
    return _table_exists_impl(conn, qualified_table)


def _first_relation(conn: duckdb.DuckDBPyConnection, relations: tuple[str, ...]) -> str | None:
    return next((relation for relation in relations if _table_exists(conn, relation)), None)


def _first_column(columns: set[str], *names: str) -> str | None:
    return next((name for name in names if name in columns), None)


from .dbutil import quote_identifier as _quoted_identifier  # 8e: centralized in dbutil


def _config_relation(config: Any, *names: str) -> str | None:
    relation = _release_config_value(config, *names, default=None)
    if isinstance(relation, str) and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*\.[A-Za-z_][A-Za-z0-9_]*", relation):
        return relation
    return None


def _provisional_checks(
    conn: duckdb.DuckDBPyConnection,
    config: Any,
    policy: _ReleasePolicy,
) -> list[dict]:
    """Collect fail-closed Q2 provisional checks without assuming a row count."""

    checks: list[dict] = []
    target_period = policy.max_period
    target_date = f"DATE '{target_period}'"

    coverage_relation = _config_relation(config, "disclosure_coverage_relation", "coverage_relation")
    if coverage_relation is None or not _table_exists(conn, coverage_relation):
        coverage_relation = _first_relation(conn, _COVERAGE_RELATIONS)
    coverage_columns = _relation_columns(conn, coverage_relation) if coverage_relation else set()
    product_column = _first_column(coverage_columns, "product_id")
    period_column = _first_column(coverage_columns, "report_period_end", "period_end", "end_date")
    confirmed_column = _first_column(
        coverage_columns,
        "confirmed_current_disclosure",
        "has_confirmed_current_disclosure",
        "is_confirmed",
        "is_disclosed",
    )
    status_column = _first_column(coverage_columns, "disclosure_status", "coverage_status", "fetch_status", "status")
    empty_column = _first_column(coverage_columns, "is_empty_result", "empty_result")
    row_count_column = _first_column(
        coverage_columns,
        "fetch_row_count",
        "response_row_count",
        "returned_row_count",
        "raw_row_count",
        "row_count",
    )

    if not coverage_relation or not product_column or not period_column or not (confirmed_column or status_column):
        observed = {
            "relation": coverage_relation,
            "product_column": product_column,
            "period_column": period_column,
            "confirmation_column": confirmed_column or status_column,
        }
        checks.append(
            _check(
                "q2_no_false_exits_without_confirmed_disclosure",
                False,
                "period-scoped disclosure coverage with confirmation evidence",
                observed,
            )
        )
        checks.append(
            _check(
                "q2_empty_fetch_results_not_exits",
                False,
                "period-scoped coverage records empty fetch results",
                observed,
            )
        )
    else:
        quoted_product = _quoted_identifier(product_column)
        quoted_period = _quoted_identifier(period_column)
        if confirmed_column:
            confirmation = f"coalesce(c.{_quoted_identifier(confirmed_column)}, FALSE)"
        else:
            statuses = ", ".join(repr(status) for status in _CONFIRMED_DISCLOSURE_STATUSES)
            confirmation = f"upper(coalesce(cast(c.{_quoted_identifier(status_column)} AS VARCHAR), '')) IN ({statuses})"
        false_exits = _scalar(
            conn,
            f"""
            SELECT count(*)
            FROM mart.fact_top10_transition t
            LEFT JOIN {coverage_relation} c
              ON c.{quoted_product} = t.product_id
             AND c.{quoted_period} = {target_date}
            WHERE t.report_period_end = {target_date}
              AND t.action = 'exited_top10'
              AND NOT ({confirmation})
            """,
        )
        checks.append(
            _check(
                "q2_no_false_exits_without_confirmed_disclosure",
                false_exits == 0,
                0,
                false_exits,
                "a current-period exit needs a confirmed disclosure record",
            )
        )

        empty_predicates: list[str] = []
        if empty_column:
            empty_predicates.append(f"coalesce(c.{_quoted_identifier(empty_column)}, FALSE)")
        if row_count_column:
            empty_predicates.append(f"c.{_quoted_identifier(row_count_column)} = 0")
        if status_column:
            empty_statuses = ", ".join(repr(status) for status in _EMPTY_FETCH_STATUSES)
            empty_predicates.append(
                f"upper(coalesce(cast(c.{_quoted_identifier(status_column)} AS VARCHAR), '')) IN ({empty_statuses})"
            )
        if not empty_predicates:
            checks.append(
                _check(
                    "q2_empty_fetch_results_not_exits",
                    False,
                    "coverage fetch status or row count",
                    sorted(coverage_columns),
                )
            )
        else:
            empty_exits = _scalar(
                conn,
                f"""
                SELECT count(*)
                FROM mart.fact_top10_transition t
                JOIN {coverage_relation} c
                  ON c.{quoted_product} = t.product_id
                 AND c.{quoted_period} = {target_date}
                WHERE t.report_period_end = {target_date}
                  AND t.action = 'exited_top10'
                  AND ({' OR '.join(empty_predicates)})
                """,
            )
            checks.append(
                _check(
                    "q2_empty_fetch_results_not_exits",
                    empty_exits == 0,
                    0,
                    empty_exits,
                    "an empty provider response is not evidence of a fund exit",
                )
            )

    q2_full_transition_rows = _scalar(
        conn,
        f"SELECT count(*) FROM mart.fact_full_transition WHERE report_period_end = {target_date}",
    )
    full_transition_allowed = policy.release_status == "INTERIM_COMPLETE"
    checks.append(
        _check(
            "q2_full_transition_waits_for_interim_complete",
            full_transition_allowed or q2_full_transition_rows == 0,
            "INTERIM_COMPLETE or 0 current-period full-transition rows",
            {
                "release_status": policy.release_status,
                "current_period_full_transition_rows": q2_full_transition_rows,
            },
        )
    )

    reconciliation_relation = _config_relation(
        config,
        "supplemental_reconciliation_relation",
        "supplemental_source_reconciliation_relation",
    )
    if reconciliation_relation is None or not _table_exists(conn, reconciliation_relation):
        reconciliation_relation = _first_relation(conn, _SUPPLEMENTAL_RECONCILIATION_RELATIONS)
    reconciliation_columns = _relation_columns(conn, reconciliation_relation) if reconciliation_relation else set()
    reconciliation_period = _first_column(reconciliation_columns, "report_period_end", "period_end", "end_date")
    reconciled_column = _first_column(reconciliation_columns, "is_reconciled", "reconciled")
    source_count_column = _first_column(
        reconciliation_columns,
        "source_row_count",
        "supplemental_row_count",
        "source_rows",
        "expected_row_count",
        "expected_rows",
    )
    fact_count_column = _first_column(
        reconciliation_columns,
        "fact_row_count",
        "normalized_row_count",
        "observed_row_count",
        "actual_row_count",
        "actual_rows",
    )
    if not reconciliation_relation or not (reconciled_column or (source_count_column and fact_count_column)):
        checks.append(
            _check(
                "q2_supplemental_source_rows_reconcile",
                False,
                "supplemental reconciliation relation with pass flag or source/fact counts",
                {"relation": reconciliation_relation, "columns": sorted(reconciliation_columns)},
            )
        )
    else:
        period_filter = f"WHERE {_quoted_identifier(reconciliation_period)} = {target_date}" if reconciliation_period else ""
        mismatch = (
            f"NOT coalesce({_quoted_identifier(reconciled_column)}, FALSE)"
            if reconciled_column
            else f"{_quoted_identifier(source_count_column)} IS DISTINCT FROM {_quoted_identifier(fact_count_column)}"
        )
        reconciliation_rows, reconciliation_failures = conn.execute(
            f"""
            SELECT count(*), count(*) FILTER (WHERE {mismatch})
            FROM {reconciliation_relation}
            {period_filter}
            """
        ).fetchone()
        checks.append(
            _check(
                "q2_supplemental_source_rows_reconcile",
                reconciliation_rows > 0 and reconciliation_failures == 0,
                {"reconciliation_rows": ">= 1", "mismatches": 0},
                {"reconciliation_rows": reconciliation_rows, "mismatches": reconciliation_failures},
            )
        )

    q1_metric_counts = conn.execute(
        f"""
        SELECT
            (SELECT count(*) FROM mart.stock_period_metrics WHERE report_period_end = DATE '{PUBLISHED_END_PERIOD}'),
            (SELECT count(*) FROM mart.industry_period_metrics WHERE report_period_end = DATE '{PUBLISHED_END_PERIOD}'),
            (SELECT count(*) FROM presentation.stock_quadrant WHERE report_period_end = DATE '{PUBLISHED_END_PERIOD}')
        """
    ).fetchone()
    q1_metrics = {
        "stock_period_metrics": q1_metric_counts[0],
        "industry_period_metrics": q1_metric_counts[1],
        "stock_quadrant": q1_metric_counts[2],
    }
    checks.append(
        _check(
            "q1_historical_metrics_remain_present",
            all(count > 0 for count in q1_metrics.values()),
            {name: "> 0" for name in q1_metrics},
            q1_metrics,
        )
    )
    return checks


def collect_database_checks(
    conn: duckdb.DuckDBPyConnection,
    config: Any,
    *,
    hard: bool = False,
    require_manifest_passed: bool = True,
) -> list[dict]:
    """Collect release checks without mutating the database."""

    policy = _release_policy(config)
    checks: list[dict] = []
    missing = [table for table in REQUIRED_TABLES if not _table_exists(conn, table)]
    checks.append(_check("required_tables", not missing, "all contract tables", missing))
    if missing:
        return checks

    manifest_rows = conn.execute(
        """
        SELECT run_id, schema_version, status, completed_at
        FROM meta.run_manifest
        ORDER BY completed_at DESC NULLS LAST, started_at DESC NULLS LAST
        """
    ).fetchall()
    checks.append(_check("manifest_row_count", len(manifest_rows) == 1, 1, len(manifest_rows)))
    if not manifest_rows:
        return checks
    manifest_run_id, manifest_schema_version, manifest_status, _ = manifest_rows[0]

    metadata_failures: list[str] = []
    metadata_value_failures: dict[str, int] = {}
    for qualified_table in PUBLISHED_TABLES:
        schema, table = qualified_table.split(".", 1)
        columns = {
            row[0]
            for row in conn.execute(
                """
                SELECT column_name
                FROM information_schema.columns
                WHERE table_schema = ? AND table_name = ?
                """,
                [schema, table],
            ).fetchall()
        }
        if {"run_id", "schema_version"} - columns:
            metadata_failures.append(qualified_table)
            continue
        invalid_metadata_rows = _scalar(
            conn,
            f"""
            SELECT count(*)
            FROM {qualified_table}
            WHERE run_id IS NULL
               OR schema_version IS NULL
               OR run_id <> {manifest_run_id!r}
               OR schema_version <> {SCHEMA_VERSION!r}
            """,
        )
        if invalid_metadata_rows:
            metadata_value_failures[qualified_table] = invalid_metadata_rows
    checks.append(
        _check(
            "published_metadata_columns",
            not metadata_failures,
            "run_id and schema_version on every published table",
            metadata_failures,
        )
    )
    checks.append(
        _check(
            "published_metadata_values",
            not metadata_value_failures,
            f"run_id={manifest_run_id}; schema_version={SCHEMA_VERSION}",
            metadata_value_failures,
        )
    )

    expected_status = "PASSED" if require_manifest_passed else "BUILDING or PASSED"
    manifest_ok = manifest_status == "PASSED" if require_manifest_passed else manifest_status in {"BUILDING", "PASSED"}
    checks.append(_check("manifest_status", manifest_ok, expected_status, manifest_status))
    checks.append(
        _check(
            "manifest_schema_version",
            manifest_schema_version == SCHEMA_VERSION,
            SCHEMA_VERSION,
            manifest_schema_version,
        )
    )

    schema_version_rows = conn.execute(
        "SELECT run_id, schema_version FROM meta.schema_version"
    ).fetchall()
    schema_version_ok = schema_version_rows == [(manifest_run_id, SCHEMA_VERSION)]
    checks.append(
        _check(
            "schema_version",
            schema_version_ok,
            [(manifest_run_id, SCHEMA_VERSION)],
            schema_version_rows,
        )
    )

    nonstandard = _scalar(
        conn,
        f"""
        SELECT count(*)
        FROM core.fact_product_stock_disclosure
        WHERE report_period_end NOT IN ({_sql_dates(policy.expected_periods)})
        """,
    )
    checks.append(_check("standard_period_allowlist", nonstandard == 0, 0, nonstandard))

    fact_periods = _periods(conn, "core.fact_product_stock_disclosure")
    checks.append(
        _check(
            "standard_period_completeness",
            fact_periods == policy.expected_periods,
            policy.expected_periods,
            fact_periods,
        )
    )
    presentation_periods = _periods(conn, "presentation.stock_quadrant")
    checks.append(
        _check(
            "published_period_completeness",
            presentation_periods == policy.published_periods,
            policy.published_periods,
            presentation_periods,
        )
    )

    adjacent_period_pairs = tuple(
        (str(previous), str(current))
        for previous, current in conn.execute(
            """
            SELECT previous_report_period_end, report_period_end
            FROM staging.top10_period_pairs
            WHERE previous_report_period_end IS NOT NULL
            ORDER BY report_period_end
            """
        ).fetchall()
    )
    expected_adjacent_period_pairs = tuple(zip(policy.expected_periods[:-1], policy.expected_periods[1:]))
    checks.append(
        _check(
            "adjacent_quarter_period_pairs_exact",
            adjacent_period_pairs == expected_adjacent_period_pairs,
            expected_adjacent_period_pairs,
            adjacent_period_pairs,
            "quarter pairs are explicit standard-period keys, not calendar interval arithmetic",
        )
    )

    max_published_period = _scalar(
        conn,
        f"SELECT max(report_period_end) FROM core.fact_product_stock_disclosure WHERE report_period_end >= DATE '{policy.published_periods[0]}'",
    )
    max_published_period_text = str(max_published_period) if max_published_period is not None else None
    max_period_ok = (
        max_published_period_text == policy.max_period
        if policy.is_q1_contract
        else max_published_period_text is not None and max_published_period_text <= policy.max_period
    )
    checks.append(
        _check(
            "published_period_upper_bound",
            max_period_ok,
            policy.max_period if policy.is_q1_contract else f"<= {policy.max_period}",
            max_published_period_text,
        )
    )

    if policy.is_q1_contract:
        q2_2026_rows = _scalar(
            conn,
            """
            SELECT count(*)
            FROM core.fact_product_stock_disclosure
            WHERE report_period_end >= DATE '2026-04-01'
            """,
        )
        checks.append(_check("no_2026q2_holding_data", q2_2026_rows == 0, 0, q2_2026_rows))

    duplicate_product_keys = _scalar(
        conn,
        """
        SELECT count(*)
        FROM (
            SELECT product_id, stock_code, report_period_end
            FROM core.fact_product_stock_disclosure
            GROUP BY 1, 2, 3
            HAVING count(*) <> 1
        )
        """,
    )
    checks.append(_check("product_stock_period_uniqueness", duplicate_product_keys == 0, 0, duplicate_product_keys))
    if not policy.is_q1_contract:
        unresolved_identity_merges = _scalar(conn, """
            SELECT count(*) FROM (
                SELECT product_id, report_period_end
                FROM core.fact_share_stock_disclosure
                WHERE report_period_end > DATE '2026-03-31'
                  AND (nullif(trim(share_name), '') IS NULL
                       OR nullif(trim(fund_company_namespace), '') IS NULL)
                GROUP BY product_id, report_period_end
                HAVING count(DISTINCT fund_share_code) > 1
            )
        """)
        checks.append(_check("unresolved_product_identities_not_coaggregated",
                             unresolved_identity_merges == 0, 0, unresolved_identity_merges))

    summed_share_class_rows = _scalar(
        conn,
        """
        SELECT count(*)
        FROM core.fact_product_stock_disclosure
        WHERE representative_share_code IS NULL
           OR market_value IS DISTINCT FROM representative_market_value
           OR shares IS DISTINCT FROM representative_shares
        """,
    )
    checks.append(_check("product_amounts_not_share_sums", summed_share_class_rows == 0, 0, summed_share_class_rows))

    representative_source_mismatches = _scalar(
        conn,
        """
        SELECT count(*)
        FROM core.fact_product_stock_disclosure p
        LEFT JOIN core.fact_share_stock_disclosure s
          ON s.product_id = p.product_id
         AND s.fund_share_code = p.representative_share_code
         AND s.stock_code = p.stock_code
         AND s.report_period_end = p.report_period_end
        WHERE s.fund_share_code IS NULL
           OR p.shares IS DISTINCT FROM s.shares
           OR p.market_value IS DISTINCT FROM s.market_value
        """,
    )
    checks.append(
        _check(
            "product_amounts_match_one_representative_share",
            representative_source_mismatches == 0,
            0,
            representative_source_mismatches,
        )
    )

    transition_failures = _scalar(
        conn,
        """
        SELECT count(*)
        FROM (
            SELECT product_id, stock_code, report_period_end
            FROM mart.fact_top10_transition
            GROUP BY 1, 2, 3
            HAVING count(*) <> 1
        )
        """,
    ) + _scalar(
        conn,
        """
        SELECT count(*)
        FROM mart.fact_top10_transition
        WHERE action NOT IN ('entered_top10', 'exited_top10', 'add', 'reduce', 'flat')
           OR action IS NULL
        """,
    )
    checks.append(_check("top10_transition_actions", transition_failures == 0, 0, transition_failures))

    transition_semantic_failures = _scalar(
        conn,
        """
        SELECT count(*)
        FROM mart.fact_top10_transition
        WHERE (action = 'entered_top10' AND NOT (current_top10_rank IS NOT NULL AND previous_top10_rank IS NULL))
           OR (action = 'exited_top10' AND NOT (current_top10_rank IS NULL AND previous_top10_rank IS NOT NULL))
           OR (action IN ('add', 'reduce', 'flat') AND NOT (current_top10_rank IS NOT NULL AND previous_top10_rank IS NOT NULL))
           OR coalesce(current_top10_rank, 10) > 10
           OR coalesce(previous_top10_rank, 10) > 10
        """,
    )
    checks.append(
        _check("top10_transition_semantics", transition_semantic_failures == 0, 0, transition_semantic_failures)
    )

    capital_flow_semantic_failures = _scalar(
        conn,
        """
        SELECT count(*)
        FROM mart.fact_top10_transition
        WHERE (action IN ('entered_top10', 'exited_top10')
               AND (observed_shares_delta IS NOT NULL OR observed_capital_flow_qfq IS NOT NULL))
           OR (action IN ('add', 'reduce', 'flat')
               AND observed_shares_delta IS DISTINCT FROM current_shares - previous_shares)
           OR (action IN ('add', 'reduce', 'flat') AND qfq_close IS NULL
               AND observed_capital_flow_qfq IS NOT NULL)
           OR (action IN ('add', 'reduce', 'flat') AND qfq_close IS NOT NULL
               AND (observed_capital_flow_qfq IS NULL
                    OR abs(observed_capital_flow_qfq - (current_shares - previous_shares) * qfq_close) > 0.01))
        """,
    )
    checks.append(
        _check(
            "observable_capital_flow_semantics",
            capital_flow_semantic_failures == 0,
            0,
            capital_flow_semantic_failures,
            "entered/exited top-10 rows must never be assigned a fabricated capital flow",
        )
    )

    full_transition_failures = _scalar(
        conn,
        """
        SELECT count(*)
        FROM (
            SELECT product_id, stock_code, report_period_end
            FROM mart.fact_full_transition
            GROUP BY 1, 2, 3
            HAVING count(*) <> 1
        )
        """,
    ) + _scalar(
        conn,
        """
        SELECT count(*)
        FROM mart.fact_full_transition
        WHERE action NOT IN ('new', 'add', 'reduce', 'exit', 'flat') OR action IS NULL
        """,
    )
    checks.append(_check("full_transition_actions", full_transition_failures == 0, 0, full_transition_failures))

    full_periods = tuple(
        (str(previous), str(current))
        for previous, current in conn.execute(
            """
            SELECT DISTINCT previous_report_period_end, report_period_end
            FROM mart.fact_full_transition
            ORDER BY report_period_end
            """
        ).fetchall()
    )
    expected_full_periods = tuple(
        zip(policy.full_disclosure_periods[:-1], policy.full_disclosure_periods[1:])
    )
    checks.append(
        _check(
            "full_transition_period_pairs",
            full_periods == expected_full_periods,
            expected_full_periods,
            full_periods,
        )
    )

    if policy.is_provisional:
        checks.extend(_provisional_checks(conn, config, policy))

    industry_transition_failures = _scalar(
        conn,
        """
        SELECT count(*)
        FROM (
            SELECT product_id, industry_l2_name, report_period_end
            FROM mart.fact_product_industry_transition
            GROUP BY 1, 2, 3
            HAVING count(*) <> 1
        )
        """,
    ) + _scalar(
        conn,
        """
        SELECT count(*)
        FROM mart.fact_product_industry_transition
        WHERE action NOT IN ('entered_top10', 'exited_top10', 'add', 'reduce', 'flat')
           OR action IS NULL
        """,
    )
    checks.append(
        _check("product_industry_period_grain", industry_transition_failures == 0, 0, industry_transition_failures)
    )

    industry_constituent_duplicates = _scalar(
        conn,
        """
        SELECT count(*)
        FROM (
            SELECT product_id, industry_l2_name, report_period_end
            FROM staging.product_top10_industry
            GROUP BY 1, 2, 3
            HAVING count(*) <> 1
        )
        """,
    )
    checks.append(
        _check(
            "industry_constituent_product_dedup",
            industry_constituent_duplicates == 0,
            0,
            industry_constituent_duplicates,
            "a product contributes once per industry and period before industry metrics are rolled up",
        )
    )

    legacy_presentation_references = _scalar(
        conn,
        """
        SELECT count(*)
        FROM information_schema.views
        WHERE table_schema = 'presentation'
          AND (
              lower(view_definition) LIKE '%position_change_event%'
              OR lower(view_definition) LIKE '%stock_report_period_trend%'
          )
        """,
    )
    checks.append(
        _check(
            "presentation_has_no_legacy_event_or_trend_reference",
            legacy_presentation_references == 0,
            0,
            legacy_presentation_references,
        )
    )

    presentation_columns = {
        "report_period_end",
        "stock_code",
        "stock_name",
        "industry_l2_name",
        "concept_tags",
        "quality_grade",
        "holding_quality_grade",
        "valuation_quality_grade",
        "analysis_ready_grade",
        "verification_status",
        "holder_product_count",
        "add_product_count",
        "reduce_product_count",
        "entered_top10_product_count",
        "exited_top10_product_count",
        "x_product",
        "y_product",
        "continuous_top10_product_count",
        "observable_flow_product_count",
        "net_observed_capital_flow_qfq",
        "gross_observed_capital_flow_qfq",
        "net_breadth_product",
        "gross_action_product",
        "breadth_strength",
        "amount_strength",
        "migration_strength",
        "observable_flow_coverage",
        "net_breadth_product_qoq_delta",
        "net_breadth_product_yoy_delta",
        "holder_product_count_qoq_delta",
        "holder_product_count_yoy_delta",
        "gross_action_product_qoq_delta",
        "gross_action_product_yoy_delta",
        "net_observed_capital_flow_qfq_qoq_delta",
        "net_observed_capital_flow_qfq_yoy_delta",
        "gross_observed_capital_flow_qfq_qoq_delta",
        "gross_observed_capital_flow_qfq_yoy_delta",
        "amount_strength_qoq_delta",
        "amount_strength_yoy_delta",
        "breadth_strength_qoq_delta",
        "breadth_strength_yoy_delta",
        "migration_strength_qoq_delta",
        "migration_strength_yoy_delta",
        "observable_flow_coverage_qoq_delta",
        "observable_flow_coverage_yoy_delta",
        "positive_streak_quarters",
        "positive_periods_latest4",
        "holder_share_count",
        "add_share_count",
        "reduce_share_count",
        "entered_top10_share_count",
        "exited_top10_share_count",
        "x_share",
        "y_share",
        "latest_announcement_date",
        "price_trade_date",
        "raw_close",
        "qfq_close",
        "qfq_anchor_date",
        "circulating_market_value",
        "top10_disclosed_shares",
        "top10_disclosed_market_value",
        "top10_disclosed_shares_pct_circulating_shares",
        "top10_disclosed_mv_pct_circ_mv",
        "price_source",
        "price_null_reason",
        "period_actual_trade_date",
        "report_period_price_trade_date",
        "period_end_trade_date",
        "period_raw_close",
        "report_period_raw_close",
        "period_qfq_close",
        "report_period_qfq_close",
        "period_adj_factor",
        "period_qfq_anchor",
        "report_period_qfq_anchor_date",
        "period_price_source",
        "report_period_price_source",
        "period_price_null_reason",
        "report_period_price_null_reason",
        "period_pre_close_source_trade_date",
        "period_adjustment_factor_source",
        "period_qfq_null_reason",
        "period_implied_price_observation_count",
        "period_implied_price_relative_mad",
        "period_implied_price_p95_relative_deviation",
        "price_observation_type",
        "price_is_derived",
        "period_price_derivation_reason",
        "qoq_return",
        "report_period_return_pct",
        "qoq_return_null_reason",
        "yoy_return",
        "report_period_yoy_return_pct",
        "yoy_return_null_reason",
        "announcement_to_announcement_return",
        "announcement_interval_return_pct",
        "announcement_to_announcement_return_null_reason",
        "recent_4_positive_period_count",
        "watch_pool_eligible",
        "watch_reason",
    }
    stock_columns = {
        row[0]
        for row in conn.execute(
            """
            SELECT column_name
            FROM information_schema.columns
            WHERE table_schema = 'presentation' AND table_name = 'stock_quadrant'
            """
        ).fetchall()
    }
    missing_presentation_columns = sorted(presentation_columns - stock_columns)
    checks.append(
        _check(
            "stock_quadrant_minimum_columns",
            not missing_presentation_columns,
            "contract minimum column set",
            missing_presentation_columns,
        )
    )
    stock_timeline_columns = {
        row[0]
        for row in conn.execute(
            """
            SELECT column_name
            FROM information_schema.columns
            WHERE table_schema = 'presentation' AND table_name = 'stock_timeline'
            """
        ).fetchall()
    }
    missing_timeline_columns = sorted(presentation_columns - stock_timeline_columns)
    checks.append(
        _check(
            "stock_timeline_minimum_columns",
            not missing_timeline_columns,
            "contract minimum column set",
            missing_timeline_columns,
        )
    )

    industry_columns = {
        "report_period_end",
        "industry_l2_name",
        "quality_grade",
        "holding_quality_grade",
        "valuation_quality_grade",
        "analysis_ready_grade",
        "verification_status",
        "net_breadth_product",
        "gross_action_product",
        "breadth_strength",
        "gross_observed_capital_flow_qfq",
        "net_observed_capital_flow_qfq_qoq_delta",
        "net_observed_capital_flow_qfq_yoy_delta",
        "gross_observed_capital_flow_qfq_qoq_delta",
        "gross_observed_capital_flow_qfq_yoy_delta",
        "holder_product_count_qoq_delta",
        "holder_product_count_yoy_delta",
        "breadth_strength_qoq_delta",
        "breadth_strength_yoy_delta",
        "observable_flow_coverage_qoq_delta",
        "observable_flow_coverage_yoy_delta",
        "amount_strength",
        "migration_strength",
        "observable_flow_coverage",
        "positive_streak_quarters",
        "positive_periods_latest4",
        "constituent_median_report_period_return",
        "constituent_median_report_period_return_pct",
        "prior_disclosed_market_value_weighted_return",
        "disclosed_value_weighted_report_period_return_pct",
    }
    industry_presentation_columns = {
        row[0]
        for row in conn.execute(
            """
            SELECT column_name
            FROM information_schema.columns
            WHERE table_schema = 'presentation' AND table_name = 'industry_quadrant'
            """
        ).fetchall()
    }
    missing_industry_columns = sorted(industry_columns - industry_presentation_columns)
    checks.append(
        _check(
            "industry_quadrant_v21_columns",
            not missing_industry_columns,
            "v2.1 industry continuity and return columns",
            missing_industry_columns,
        )
    )

    industry_return_reconciliation_failures = _scalar(
        conn,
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
                IS DISTINCT FROM (expected_median_return IS NULL)
           OR (metrics.constituent_median_report_period_return_pct IS NOT NULL
               AND abs(metrics.constituent_median_report_period_return_pct - expected_median_return) > 1e-12)
           OR (metrics.disclosed_value_weighted_report_period_return_pct IS NULL)
                IS DISTINCT FROM (expected_weighted_return IS NULL)
           OR (metrics.disclosed_value_weighted_report_period_return_pct IS NOT NULL
               AND abs(metrics.disclosed_value_weighted_report_period_return_pct - expected_weighted_return) > 1e-12)
           OR (metrics.constituent_median_report_period_return_pct IS NOT NULL
               AND (metrics.constituent_median_report_period_return_pct < minimum_return - 1e-12
                    OR metrics.constituent_median_report_period_return_pct > maximum_return + 1e-12))
           OR (metrics.disclosed_value_weighted_report_period_return_pct IS NOT NULL
               AND (metrics.disclosed_value_weighted_report_period_return_pct < minimum_return - 1e-12
                    OR metrics.disclosed_value_weighted_report_period_return_pct > maximum_return + 1e-12))
        """,
    )
    checks.append(
        _check(
            "industry_report_period_returns_reconcile",
            industry_return_reconciliation_failures == 0,
            0,
            industry_return_reconciliation_failures,
            "median and prior-disclosed-value weighted returns are recomputed with 1e-12 floating tolerance",
        )
    )

    quality_completeness_failures = _scalar(
        conn,
        """
        SELECT count(*)
        FROM mart.stock_period_metrics
        WHERE holding_quality_grade IS NULL
           OR valuation_quality_grade IS NULL
           OR analysis_ready_grade IS NULL
           OR quality_grade IS DISTINCT FROM analysis_ready_grade
           OR holding_quality_grade NOT IN ('A', 'B', 'C', 'D', 'E')
           OR valuation_quality_grade NOT IN ('A', 'B', 'C', 'D', 'E')
           OR analysis_ready_grade NOT IN ('A', 'B', 'C', 'D', 'E')
           OR verification_status NOT IN ('not_run', 'scope_not_comparable')
        """,
    ) + _scalar(
        conn,
        """
        SELECT count(*)
        FROM mart.industry_period_metrics
        WHERE holding_quality_grade IS NULL
           OR valuation_quality_grade IS NULL
           OR analysis_ready_grade IS NULL
           OR quality_grade IS DISTINCT FROM analysis_ready_grade
           OR holding_quality_grade NOT IN ('A', 'B', 'C', 'D', 'E')
           OR valuation_quality_grade NOT IN ('A', 'B', 'C', 'D', 'E')
           OR analysis_ready_grade NOT IN ('A', 'B', 'C', 'D', 'E')
           OR verification_status NOT IN ('contains_not_run', 'scope_not_comparable', 'mixed_verification_scope')
        """,
    )
    checks.append(
        _check("quality_grade_completeness_and_alias", quality_completeness_failures == 0, 0, quality_completeness_failures)
    )

    f10_independence_failures = _scalar(
        conn,
        """
        SELECT count(*)
        FROM mart.stock_period_metrics m
        JOIN staging.stock_period_base_metrics b USING (report_period_end, stock_code)
        LEFT JOIN staging.f10_quality_metadata f USING (report_period_end, stock_code)
        WHERE m.holding_quality_grade IS DISTINCT FROM b.holding_quality_grade
           OR m.valuation_quality_grade IS DISTINCT FROM b.valuation_quality_grade
           OR m.analysis_ready_grade IS DISTINCT FROM b.analysis_ready_grade
           OR m.quality_grade IS DISTINCT FROM b.analysis_ready_grade
           OR m.verification_status IS DISTINCT FROM (
                CASE WHEN f.stock_code IS NULL THEN 'not_run' ELSE 'scope_not_comparable' END
           )
        """,
    )
    checks.append(
        _check(
            "f10_verification_independent_of_intrinsic_quality",
            f10_independence_failures == 0,
            0,
            f10_independence_failures,
            "F10 metadata only determines verification_status; it cannot change holding, valuation, or analysis grade",
        )
    )

    watch_rule_failures = _scalar(
        conn,
        """
        SELECT count(*)
        FROM presentation.stock_quadrant
        WHERE watch_pool_eligible IS DISTINCT FROM (
            quality_grade IN ('A', 'B')
            AND x_product > 0
            AND coalesce(net_observed_capital_flow_qfq, 0) > 0
            AND holder_product_count >= 5
            AND recent_4_positive_period_count >= 3
        )
        """,
    )
    checks.append(_check("watch_pool_rule_exact", watch_rule_failures == 0, 0, watch_rule_failures))

    share_rollup_columns = {
        "added_observed_shares",
        "reduced_observed_shares",
        "entered_top10_current_shares",
        "exited_top10_previous_shares",
        "net_observed_shares_delta",
        "gross_observed_shares_delta",
    }
    metric_columns = _relation_columns(conn, "mart.stock_period_metrics")
    present_share_rollups = share_rollup_columns.intersection(metric_columns)
    checks.append(_check(
        "share_rollup_schema_consistent",
        not present_share_rollups or present_share_rollups == share_rollup_columns,
        "all share rollup columns or legacy schema without them",
        sorted(present_share_rollups),
    ))
    share_rollup_mismatch_clause = ""
    if share_rollup_columns.issubset(metric_columns):
        share_rollup_mismatch_clause = """
           OR e.added_observed_shares IS DISTINCT FROM m.added_observed_shares
           OR e.reduced_observed_shares IS DISTINCT FROM m.reduced_observed_shares
           OR e.entered_top10_current_shares IS DISTINCT FROM m.entered_top10_current_shares
           OR e.exited_top10_previous_shares IS DISTINCT FROM m.exited_top10_previous_shares
           OR e.net_observed_shares_delta IS DISTINCT FROM m.net_observed_shares_delta
           OR e.gross_observed_shares_delta IS DISTINCT FROM m.gross_observed_shares_delta
        """

    stock_flow_rollup_failures = _scalar(
        conn,
        f"""
        WITH expected AS (
            SELECT
                report_period_end,
                stock_code,
                count(DISTINCT CASE WHEN action IN ('add', 'reduce', 'flat') THEN product_id END)
                    AS continuous_top10_product_count,
                count(DISTINCT CASE WHEN observed_capital_flow_qfq IS NOT NULL THEN product_id END)
                    AS observable_flow_product_count,
                sum(CASE WHEN action = 'add' THEN observed_shares_delta END) AS added_observed_shares,
                sum(CASE WHEN action = 'reduce' THEN -observed_shares_delta END) AS reduced_observed_shares,
                sum(CASE WHEN action = 'entered_top10' THEN current_shares END)
                    AS entered_top10_current_shares,
                sum(CASE WHEN action = 'exited_top10' THEN previous_shares END)
                    AS exited_top10_previous_shares,
                sum(observed_shares_delta) AS net_observed_shares_delta,
                sum(abs(observed_shares_delta)) AS gross_observed_shares_delta,
                sum(observed_capital_flow_qfq) AS net_observed_capital_flow_qfq,
                sum(abs(observed_capital_flow_qfq)) AS gross_observed_capital_flow_qfq,
                sum(current_shares) AS top10_disclosed_shares,
                arg_max(circulating_share_denominator, coalesce(current_announcement_date, previous_announcement_date))
                    AS circulating_share_denominator
            FROM mart.fact_top10_transition
            GROUP BY 1, 2
        )
        SELECT count(*)
        FROM expected e
        FULL JOIN mart.stock_period_metrics m USING (report_period_end, stock_code)
        WHERE e.continuous_top10_product_count IS DISTINCT FROM m.continuous_top10_product_count
           OR e.observable_flow_product_count IS DISTINCT FROM m.observable_flow_product_count
           {share_rollup_mismatch_clause}
           OR (e.net_observed_capital_flow_qfq IS NULL)
                IS DISTINCT FROM (m.net_observed_capital_flow_qfq IS NULL)
           OR (e.net_observed_capital_flow_qfq IS NOT NULL
               AND abs(e.net_observed_capital_flow_qfq - m.net_observed_capital_flow_qfq)
                   > greatest(0.01, abs(e.net_observed_capital_flow_qfq) * 1e-12))
           OR (e.gross_observed_capital_flow_qfq IS NULL)
                IS DISTINCT FROM (m.gross_observed_capital_flow_qfq IS NULL)
           OR (e.gross_observed_capital_flow_qfq IS NOT NULL
               AND abs(e.gross_observed_capital_flow_qfq - m.gross_observed_capital_flow_qfq)
                   > greatest(0.01, abs(e.gross_observed_capital_flow_qfq) * 1e-12))
           OR (e.top10_disclosed_shares IS NULL) IS DISTINCT FROM (m.top10_disclosed_shares IS NULL)
           OR (e.top10_disclosed_shares IS NOT NULL
               AND abs(e.top10_disclosed_shares - m.top10_disclosed_shares)
                   > greatest(1e-6, abs(e.top10_disclosed_shares) * 1e-12))
           OR (e.circulating_share_denominator IS NULL)
                IS DISTINCT FROM (m.circulating_share_denominator IS NULL)
           OR (e.circulating_share_denominator IS NOT NULL
               AND abs(e.circulating_share_denominator - m.circulating_share_denominator)
                   > greatest(1e-6, abs(e.circulating_share_denominator) * 1e-12))
           OR (e.top10_disclosed_shares / NULLIF(e.circulating_share_denominator, 0) IS NULL)
                IS DISTINCT FROM (m.top10_disclosed_shares_pct_circulating_shares IS NULL)
           OR (e.top10_disclosed_shares / NULLIF(e.circulating_share_denominator, 0) IS NOT NULL
               AND abs(
                   e.top10_disclosed_shares / NULLIF(e.circulating_share_denominator, 0)
                   - m.top10_disclosed_shares_pct_circulating_shares
               ) > 1e-12)
        """,
    )
    checks.append(
        _check("stock_flow_and_ownership_rollup", stock_flow_rollup_failures == 0, 0, stock_flow_rollup_failures)
    )

    strength_range_failures = _scalar(
        conn,
        """
        SELECT count(*)
        FROM (
            SELECT breadth_strength AS value FROM mart.stock_period_continuity
            UNION ALL SELECT amount_strength FROM mart.stock_period_continuity
            UNION ALL SELECT migration_strength FROM mart.stock_period_continuity
            UNION ALL SELECT breadth_strength FROM mart.industry_period_metrics
            UNION ALL SELECT amount_strength FROM mart.industry_period_metrics
            UNION ALL SELECT migration_strength FROM mart.industry_period_metrics
        ) strengths
        WHERE value IS NOT NULL AND (value < -1.000000000001 OR value > 1.000000000001)
        """,
    )
    checks.append(_check("continuity_strengths_in_unit_interval", strength_range_failures == 0, 0, strength_range_failures))

    price_date_failures = _scalar(
        conn,
        """
        SELECT count(*)
        FROM presentation.stock_quadrant
        WHERE price_trade_date > latest_announcement_date
        """,
    )
    checks.append(_check("price_not_after_announcement", price_date_failures == 0, 0, price_date_failures))

    complete_cache_mode = _scalar(
        conn,
        """
        SELECT count(*)
        FROM meta.run_manifest
        WHERE market_cache_mode = 'complete_csv_directory_with_trade_calendar'
        """,
    )
    checks.append(
        _check(
            "complete_market_cache_mode",
            complete_cache_mode == 1,
            1,
            complete_cache_mode,
            "production prices must come from the configured complete CSV cache",
        )
    )

    stock_period_price_duplicates = _scalar(
        conn,
        """
        SELECT count(*)
        FROM (
            SELECT stock_code, report_period_end
            FROM core.fact_stock_period_price
            GROUP BY 1, 2
            HAVING count(*) <> 1
        )
        """,
    )
    checks.append(_check("stock_period_price_grain", stock_period_price_duplicates == 0, 0, stock_period_price_duplicates))

    period_price_date_failures = _scalar(
        conn,
        """
        SELECT count(*)
        FROM core.fact_stock_period_price
        WHERE actual_trade_date IS NOT NULL
          AND actual_trade_date > report_period_end
        """,
    )
    checks.append(
        _check(
            "period_price_actual_trade_not_after_period_end",
            period_price_date_failures == 0,
            0,
            period_price_date_failures,
        )
    )

    period_price_provenance_failures = _scalar(
        conn,
        """
        SELECT count(*)
        FROM core.fact_stock_period_price
        WHERE price_observation_type NOT IN (
                'direct_trade_close', 'derived_from_next_trade_pre_close',
                'disclosure_implied_median_close', 'missing'
            )
           OR price_is_derived IS DISTINCT FROM (
                price_observation_type IN (
                    'derived_from_next_trade_pre_close', 'disclosure_implied_median_close'
                )
            )
            OR (price_observation_type = 'missing' AND (
                raw_close IS NOT NULL OR qfq_close IS NOT NULL OR adj_factor IS NOT NULL OR source IS NOT NULL
            ))
           OR (price_observation_type = 'direct_trade_close' AND actual_trade_date IS NULL)
        """,
    )
    checks.append(
        _check(
            "period_price_observation_provenance",
            period_price_provenance_failures == 0,
            0,
            period_price_provenance_failures,
        )
    )

    exact_period_end_price_failures = _scalar(
        conn,
        """
        WITH expected AS (
            SELECT
                p.*,
                coalesce(
                    calendar_trade.actual_trade_date,
                    CASE WHEN p.report_period_end = DATE '2022-12-31' THEN DATE '2022-12-30' END
                ) AS expected_actual_trade_date,
                next_open.next_open_trade_date
            FROM core.fact_stock_period_price p
            LEFT JOIN LATERAL (
                SELECT calendar_date AS actual_trade_date
                FROM core.dim_trade_calendar
                WHERE is_open
                  AND calendar_date <= p.report_period_end
                ORDER BY calendar_date DESC
                LIMIT 1
            ) calendar_trade ON TRUE
            LEFT JOIN LATERAL (
                SELECT min(calendar_date) AS next_open_trade_date
                FROM core.dim_trade_calendar
                WHERE is_open
                  AND calendar_date > coalesce(
                      calendar_trade.actual_trade_date,
                      CASE WHEN p.report_period_end = DATE '2022-12-31' THEN DATE '2022-12-30' END
                  )
            ) next_open ON TRUE
        )
        SELECT count(*)
        FROM expected
        WHERE period_end_trade_date IS DISTINCT FROM expected_actual_trade_date
           OR actual_trade_date IS DISTINCT FROM expected_actual_trade_date
           OR (price_observation_type = 'direct_trade_close' AND (
                source_market_file <> 'market_' || strftime(actual_trade_date, '%Y%m%d') || '.csv'
                OR source IS NULL
           ))
           OR (price_observation_type = 'derived_from_next_trade_pre_close' AND (
                pre_close_source_trade_date IS DISTINCT FROM next_open_trade_date
                OR source_market_file <> 'market_' || strftime(next_open_trade_date, '%Y%m%d') || '.csv'
                OR derivation_reason IS NULL
           ))
           OR (price_observation_type = 'disclosure_implied_median_close' AND (
                source <> 'fund_disclosure_implied_median_close'
                OR raw_close IS NULL
                OR implied_price_observation_count IS NULL
                OR implied_price_observation_count < 1
                OR derivation_reason IS NULL
           ))
           OR (price_observation_type = 'missing' AND null_reason <> 'missing_exact_period_end_price')
           OR (qfq_close IS NOT NULL AND qfq_null_reason IS NOT NULL)
           OR (qfq_close IS NULL AND raw_close IS NOT NULL
               AND qfq_null_reason NOT IN ('ambiguous_adjustment_factor', 'missing_qfq_anchor'))
           OR (adjustment_factor_source = 'ambiguous_adjustment_factor' AND qfq_close IS NOT NULL)
        """,
    )
    checks.append(
        _check(
            "period_price_exact_calendar_or_next_open_pre_close",
            exact_period_end_price_failures == 0,
            0,
            exact_period_end_price_failures,
            "no arbitrary earlier cached date may stand in for a quarter-end trade price",
        )
    )

    direct_implied_reconciliation = conn.execute(
        """
        WITH valid_values AS (
            SELECT
                stock_code,
                report_period_end,
                market_value / NULLIF(shares, 0) AS implied_raw_close
            FROM core.fact_product_stock_disclosure
            WHERE shares IS NOT NULL
              AND shares <> 0
              AND market_value IS NOT NULL
              AND market_value / NULLIF(shares, 0) > 0
        ), medians AS (
            SELECT
                stock_code,
                report_period_end,
                count(*) AS observation_count,
                median(implied_raw_close) AS implied_raw_close
            FROM valid_values
            GROUP BY 1, 2
        ), compared AS (
            SELECT
                p.stock_code,
                p.report_period_end,
                m.observation_count,
                abs(p.raw_close - m.implied_raw_close) / NULLIF(abs(p.raw_close), 0) AS relative_difference
            FROM core.fact_stock_period_price p
            LEFT JOIN medians m USING (stock_code, report_period_end)
            WHERE p.price_observation_type = 'direct_trade_close'
              AND p.raw_close IS NOT NULL
        )
        SELECT
            count(*) AS direct_cache_rows,
            count(*) FILTER (WHERE relative_difference IS NOT NULL) AS comparable_rows,
            count(*) FILTER (
                WHERE observation_count >= 3
                  AND relative_difference > 0.05
            ) AS robust_mismatch_rows,
            count(*) FILTER (
                WHERE observation_count >= 3
                  AND relative_difference IS NOT NULL
            ) AS robust_comparable_rows
        FROM compared
        """
    ).fetchone()
    direct_cache_rows, comparable_rows, robust_mismatch_rows, robust_comparable_rows = direct_implied_reconciliation
    direct_implied_actual = {
        "direct_cache_rows": direct_cache_rows,
        "comparable_rows": comparable_rows,
        "coverage": round(comparable_rows / direct_cache_rows, 6) if direct_cache_rows else None,
        "robust_comparable_rows": robust_comparable_rows,
        "robust_mismatch_rows": robust_mismatch_rows,
        "robust_mismatch_rate": round(robust_mismatch_rows / robust_comparable_rows, 6)
        if robust_comparable_rows
        else None,
    }
    broad_direct_implied_mismatch = (
        robust_comparable_rows >= 100
        and robust_mismatch_rows / robust_comparable_rows > 0.05
    )
    checks.append(
        _check(
            "direct_cache_vs_disclosure_implied_price_reconciliation",
            not broad_direct_implied_mismatch,
            {"minimum_robust_comparable_rows": 100, "maximum_broad_mismatch_rate": 0.05},
            direct_implied_actual,
            "isolated suspended or special-valuation rows are reported but do not fail the gate",
        )
    )

    disclosure_implied_price_failures = _scalar(
        conn,
        """
        WITH valid_values AS (
            SELECT
                stock_code,
                report_period_end,
                market_value / NULLIF(shares, 0) AS implied_raw_close
            FROM core.fact_product_stock_disclosure
            WHERE shares IS NOT NULL
              AND shares <> 0
              AND market_value IS NOT NULL
              AND market_value / NULLIF(shares, 0) > 0
        ), expected AS (
            SELECT
                stock_code,
                report_period_end,
                count(*) AS observation_count,
                median(implied_raw_close) AS implied_raw_close
            FROM valid_values
            GROUP BY 1, 2
        )
        SELECT count(*)
        FROM core.fact_stock_period_price p
        LEFT JOIN expected e USING (stock_code, report_period_end)
        WHERE p.price_observation_type = 'disclosure_implied_median_close'
          AND (
              p.implied_price_observation_count IS DISTINCT FROM e.observation_count
              OR p.raw_close IS NULL
              OR abs(p.raw_close - e.implied_raw_close) > greatest(1e-10, abs(e.implied_raw_close) * 1e-12)
          )
        """,
    )
    checks.append(
        _check(
            "disclosure_implied_prices_are_median_of_deduplicated_products",
            disclosure_implied_price_failures == 0,
            0,
            disclosure_implied_price_failures,
        )
    )

    derived_factor_failures = _scalar(
        conn,
        """
        SELECT count(*)
        FROM core.fact_stock_period_price
        WHERE (price_observation_type = 'derived_from_next_trade_pre_close'
               AND report_period_end = DATE '2022-12-31'
               AND qfq_close IS NOT NULL
               AND (
                   adjustment_factor_source <> 'provisional_next_open_baseline'
                   OR adj_factor IS DISTINCT FROM next_adj_factor
               ))
            OR (price_observation_type = 'derived_from_next_trade_pre_close'
                AND report_period_end <> DATE '2022-12-31'
                AND qfq_close IS NOT NULL
                AND NOT (
                    adjustment_factor_source = 'exact_next_open_pre_close'
                ))
            OR (price_observation_type = 'disclosure_implied_median_close'
                AND report_period_end <> DATE '2022-12-31'
                AND qfq_close IS NOT NULL
                AND NOT (
                    adjustment_factor_source = 'bracketing_cached_factors_agree'
                    AND previous_adj_factor IS NOT NULL
                    AND next_adj_factor IS NOT NULL
                    AND abs(previous_adj_factor - next_adj_factor) <= 1e-8 * greatest(
                        1.0, abs(previous_adj_factor), abs(next_adj_factor)
                    )
                    AND adj_factor IS NOT DISTINCT FROM next_adj_factor
                ))
            OR (price_observation_type = 'disclosure_implied_median_close'
                AND qfq_close IS NULL
                AND adjustment_factor_source = 'bracketing_cached_factors_agree')
        """,
    )
    checks.append(
        _check(
            "derived_price_adjustment_factor_is_exact_or_unambiguous",
            derived_factor_failures == 0,
            0,
            derived_factor_failures,
        )
    )

    derived_baseline_rows, direct_baseline_rows = conn.execute(
        """
        SELECT
            count(*) FILTER (
                WHERE report_period_end = DATE '2022-12-31'
                  AND price_observation_type = 'derived_from_next_trade_pre_close'
                  AND actual_trade_date = DATE '2022-12-30'
                  AND source = 'tushare_pre_close_derived_20221230_baseline'
            ),
            count(*) FILTER (
                WHERE report_period_end = DATE '2022-12-31'
                  AND actual_trade_date = DATE '2022-12-30'
                  AND price_observation_type = 'direct_trade_close'
            )
        FROM core.fact_stock_period_price
        """
    ).fetchone()
    checks.append(
        _check(
            "derived_2022q4_baseline_is_explicit",
            direct_baseline_rows == 0,
            {"direct_observation_rows": 0},
            {"derived_rows": derived_baseline_rows, "direct_observation_rows": direct_baseline_rows},
            "derived 2022-12-30 prices remain visible provenance, never direct trade-close evidence",
        )
    )

    price_return_join_failures = _scalar(
        conn,
        """
        WITH expected AS (
            SELECT
                current.*,
                pairs.previous_report_period_end,
                previous.qfq_close AS previous_qfq_close,
                previous.announcement_qfq_close AS previous_announcement_qfq_close,
                year_ago.qfq_close AS year_ago_qfq_close
            FROM core.fact_stock_period_price current
            JOIN staging.top10_period_pairs pairs USING (report_period_end)
            LEFT JOIN core.fact_stock_period_price previous
              ON previous.stock_code = current.stock_code
             AND previous.report_period_end = pairs.previous_report_period_end
            LEFT JOIN core.fact_stock_period_price year_ago
              ON year_ago.stock_code = current.stock_code
             AND year_ago.report_period_end = current.report_period_end - INTERVAL 1 YEAR
        )
        SELECT count(*)
        FROM expected
        WHERE (previous_report_period_end IS NULL AND qoq_return IS NOT NULL)
           OR (previous_report_period_end IS NOT NULL
               AND (qfq_close IS NULL OR previous_qfq_close IS NULL OR previous_qfq_close = 0)
               AND qoq_return IS NOT NULL)
           OR (previous_report_period_end IS NOT NULL
               AND qfq_close IS NOT NULL AND previous_qfq_close IS NOT NULL AND previous_qfq_close <> 0
               AND abs(qoq_return - (qfq_close / previous_qfq_close - 1.0)) > 1e-12)
           OR ((qfq_close IS NULL OR year_ago_qfq_close IS NULL OR year_ago_qfq_close = 0)
               AND yoy_return IS NOT NULL)
           OR (qfq_close IS NOT NULL AND year_ago_qfq_close IS NOT NULL AND year_ago_qfq_close <> 0
               AND abs(yoy_return - (qfq_close / year_ago_qfq_close - 1.0)) > 1e-12)
           OR (previous_report_period_end IS NULL AND announcement_to_announcement_return IS NOT NULL)
           OR (previous_report_period_end IS NOT NULL
               AND (
                   announcement_qfq_close IS NULL
                   OR previous_announcement_qfq_close IS NULL
                   OR previous_announcement_qfq_close = 0
               )
               AND announcement_to_announcement_return IS NOT NULL)
           OR (previous_report_period_end IS NOT NULL
               AND announcement_qfq_close IS NOT NULL
               AND previous_announcement_qfq_close IS NOT NULL
               AND previous_announcement_qfq_close <> 0
               AND abs(
                   announcement_to_announcement_return
                   - (announcement_qfq_close / previous_announcement_qfq_close - 1.0)
               ) > 1e-12)
        """,
    )
    checks.append(
        _check(
            "period_price_adjacent_and_exact_yoy_joins",
            price_return_join_failures == 0,
            0,
            price_return_join_failures,
            "QoQ uses the explicit standard-period predecessor; missing exact comparators remain null",
        )
    )

    price_mapping_duplicates = _scalar(
        conn,
        """
        SELECT count(*)
        FROM (
            SELECT stock_code, announcement_date
            FROM core.fact_stock_announcement_price
            GROUP BY stock_code, announcement_date
            HAVING count(*) > 1
        )
        """,
    )
    checks.append(
        _check("stock_announcement_price_unique", price_mapping_duplicates == 0, 0, price_mapping_duplicates)
    )

    price_mapping_source_failures = _scalar(
        conn,
        """
        SELECT count(*)
        FROM core.fact_stock_announcement_price
        WHERE price_trade_date IS NOT NULL
          AND (
              source_market_file IS NULL
              OR source_market_file <> 'market_' || strftime(price_trade_date, '%Y%m%d') || '.csv'
              OR price_source <> 'tushare_complete_csv_cache'
          )
        """,
    )
    checks.append(
        _check(
            "stock_price_trace_matches_trade_file",
            price_mapping_source_failures == 0,
            0,
            price_mapping_source_failures,
        )
    )

    market_calendar_mapping_failures = _scalar(
        conn,
        """
        SELECT count(*)
        FROM core.fact_stock_announcement_price
        WHERE announcement_date IS NOT NULL
          AND (
              market_calendar_trade_date IS NULL
              OR price_trade_date > market_calendar_trade_date
          )
        """,
    )
    checks.append(
        _check(
            "price_on_or_before_market_calendar_trade",
            market_calendar_mapping_failures == 0,
            0,
            market_calendar_mapping_failures,
        )
    )

    product_price_mapping_failures = _scalar(
        conn,
        """
        SELECT count(*)
        FROM core.fact_product_stock_disclosure p
        LEFT JOIN core.fact_stock_announcement_price m
          ON m.stock_code = p.stock_code
         AND m.announcement_date IS NOT DISTINCT FROM p.aggregate_announcement_date
        WHERE m.stock_code IS NULL
           OR p.price_trade_date IS DISTINCT FROM m.price_trade_date
           OR p.raw_close IS DISTINCT FROM m.raw_close
           OR p.qfq_close IS DISTINCT FROM m.qfq_close
           OR p.circulating_market_value IS DISTINCT FROM m.circulating_market_value
        """,
    )
    checks.append(
        _check(
            "product_prices_match_stock_announcement_mapping",
            product_price_mapping_failures == 0,
            0,
            product_price_mapping_failures,
        )
    )

    if policy.is_q1_contract:
        q1_price_coverage = conn.execute(
            """
            SELECT
                count(*) FILTER (WHERE holder_product_count > 0),
                count(*) FILTER (
                    WHERE holder_product_count > 0
                      AND raw_close IS NOT NULL
                      AND qfq_close IS NOT NULL
                      AND circulating_market_value IS NOT NULL
                )
            FROM presentation.stock_quadrant
            WHERE report_period_end = DATE '2026-03-31'
            """
        ).fetchone()
        covered, total = q1_price_coverage[1], q1_price_coverage[0]
        coverage_ratio = covered / total if total else 0.0
        checks.append(
            _check(
                "q1_current_holder_price_coverage",
                total > 0 and coverage_ratio >= 0.99,
                ">= 0.99",
                {"covered": covered, "total": total, "ratio": round(coverage_ratio, 6)},
            )
        )

    if hard and policy.is_q1_contract:
        expected_duplicates = int(_expected_value(config, "duplicate_loser_count", default=EXPECTED_DUPLICATE_LOSERS))
        duplicate_losers = _scalar(
            conn,
            """
            SELECT count(*)
            FROM audit.snapshot_duplicate_conflict
            WHERE audit_reason = 'duplicate_loser'
            """,
        )
        checks.append(
            _check("duplicate_loser_count", duplicate_losers == expected_duplicates, expected_duplicates, duplicate_losers)
        )

        duplicate_fingerprint = conn.execute(
            """
            SELECT
                count(*) FILTER (WHERE announcement_date IS DISTINCT FROM winner_announcement_date),
                count(*) FILTER (WHERE shares IS DISTINCT FROM winner_shares),
                count(*) FILTER (WHERE market_value IS DISTINCT FROM winner_market_value),
                max(date_diff('day', announcement_date, winner_announcement_date))
            FROM audit.snapshot_duplicate_conflict
            WHERE audit_reason = 'duplicate_loser'
            """
        ).fetchone()
        expected_announcement_fingerprint = tuple(
            _expected_value(config, "duplicate_announcement_fingerprint", default=[442, 19, 77, 71])
        )
        checks.append(
            _check(
                "duplicate_latest_announcement_fingerprint",
                duplicate_fingerprint == expected_announcement_fingerprint,
                {
                    "announcement_date_changes": expected_announcement_fingerprint[0],
                    "share_changes": expected_announcement_fingerprint[1],
                    "market_value_changes": expected_announcement_fingerprint[2],
                    "max_lag_days": expected_announcement_fingerprint[3],
                },
                {
                    "announcement_date_changes": duplicate_fingerprint[0],
                    "share_changes": duplicate_fingerprint[1],
                    "market_value_changes": duplicate_fingerprint[2],
                    "max_lag_days": duplicate_fingerprint[3],
                },
            )
        )

        actual_period_counts = dict(
            conn.execute(
                """
                SELECT cast(report_period_end AS VARCHAR), count(*)
                FROM audit.snapshot_duplicate_conflict
                WHERE audit_reason = 'duplicate_loser'
                GROUP BY 1
                ORDER BY 1
                """
            ).fetchall()
        )
        expected_period_counts = dict(
            _expected_value(config, "duplicate_period_counts", default=EXPECTED_DUPLICATE_PERIOD_COUNTS)
        )
        checks.append(
            _check(
                "duplicate_period_fingerprint",
                actual_period_counts == expected_period_counts,
                expected_period_counts,
                actual_period_counts,
            )
        )

        post_cutoff_excluded = _scalar(
            conn,
            """
            SELECT count(*)
            FROM audit.snapshot_duplicate_conflict
            WHERE audit_reason = 'excluded_after_2026q1'
            """,
        )
        expected_post_q1_exclusions = int(_expected_value(config, "post_2026q1_exclusions", default=333))
        checks.append(
            _check("post_2026q1_exclusions_recorded", post_cutoff_excluded == expected_post_q1_exclusions, expected_post_q1_exclusions, post_cutoff_excluded)
        )

        q1_counts = conn.execute(
            """
            SELECT
                count(DISTINCT fund_share_code),
                count(DISTINCT product_id)
            FROM core.fact_share_stock_disclosure
            WHERE report_period_end = DATE '2026-03-31'
            """
        ).fetchone()
        expected_q1_share_codes = int(_expected_value(config, "q1_share_codes", default=EXPECTED_Q1_SHARE_CODES))
        expected_q1_products = int(_expected_value(config, "q1_products", default=EXPECTED_Q1_PRODUCTS))
        checks.append(
            _check(
                "q1_share_code_count",
                q1_counts[0] == expected_q1_share_codes,
                expected_q1_share_codes,
                q1_counts[0],
            )
        )
        checks.append(
            _check(
                "q1_product_count",
                q1_counts[1] == expected_q1_products,
                expected_q1_products,
                q1_counts[1],
            )
        )

        ac_share_name_pair = list(
            _expected_value(
                config,
                "ac_share_name_pair",
                default=["万家上证科创板100指数增强A", "万家上证科创板100指数增强C"],
            )
        )
        ac_share_names_sql = ", ".join(sql_literal(name) for name in ac_share_name_pair)
        known_share_class_mapping = conn.execute(
            f"""
            SELECT count(DISTINCT product_id), count(DISTINCT fund_share_code)
            FROM core.fact_share_stock_disclosure
            WHERE share_name IN ({ac_share_names_sql})
            """
        ).fetchone()
        checks.append(
            _check(
                "known_ac_share_classes_map_to_one_product",
                known_share_class_mapping == (1, 2),
                {"products": 1, "share_codes": 2},
                {"products": known_share_class_mapping[0], "share_codes": known_share_class_mapping[1]},
            )
        )

        protected_suffix_violations = _scalar(
            conn,
            """
            SELECT count(*)
            FROM core.dim_fund_product
            WHERE regexp_matches(upper(trim(representative_product_name)), '(ETF|LOF|QDII)$')
              AND product_name <> representative_product_name
            """,
        )
        checks.append(
            _check(
                "etf_lof_qdii_suffixes_preserved",
                protected_suffix_violations == 0,
                0,
                protected_suffix_violations,
            )
        )

        top10_rank_failures = _scalar(
            conn,
            """
            WITH expected AS (
                SELECT product_id, report_period_end, least(10, count(*)) AS expected_count
                FROM core.fact_product_stock_disclosure
                GROUP BY 1, 2
            ), actual AS (
                SELECT product_id, report_period_end, count(*) AS actual_count, max(top10_rank) AS max_rank
                FROM staging.product_top10
                GROUP BY 1, 2
            )
            SELECT count(*)
            FROM expected e
            FULL JOIN actual a USING (product_id, report_period_end)
            WHERE e.expected_count IS DISTINCT FROM a.actual_count
               OR a.max_rank > 10
            """,
        )
        checks.append(
            _check("complete_disclosure_ranked_before_top10_compare", top10_rank_failures == 0, 0, top10_rank_failures)
        )

        false_q1_exits = _scalar(
            conn,
            """
            WITH complete_ranked AS (
                SELECT product_id, stock_code, report_period_end,
                       row_number() OVER (
                           PARTITION BY product_id, report_period_end
                           ORDER BY market_value DESC NULLS LAST, stock_code
                       ) AS full_rank
                FROM core.fact_product_stock_disclosure
                WHERE month(report_period_end) IN (6, 12)
            )
            SELECT count(*)
            FROM mart.fact_top10_transition t
            JOIN complete_ranked r
              ON r.product_id = t.product_id
             AND r.stock_code = t.stock_code
             AND r.report_period_end = t.previous_report_period_end
            WHERE month(t.report_period_end) = 3
              AND t.action = 'exited_top10'
              AND r.full_rank > 10
            """,
        )
        checks.append(
            _check(
                "q4_below_top10_never_becomes_q1_exit",
                false_q1_exits == 0,
                0,
                false_q1_exits,
            )
        )

        f10_counts = dict(
            conn.execute(
                """
                SELECT coalesce(calibration_source, 'unknown'), count(*)
                FROM staging.f10_quality_metadata
                GROUP BY 1
                ORDER BY 1
                """
            ).fetchall()
        )
        expected_f10_source_counts = dict(
            _expected_value(config, "f10_source_counts", default=EXPECTED_F10_SOURCE_COUNTS)
        )
        checks.append(
            _check(
                "f10_completed_source_fingerprint",
                f10_counts == expected_f10_source_counts,
                expected_f10_source_counts,
                f10_counts,
                "F10 is verification metadata only; calibration run exclusions are declared by release config [f10]",
            )
        )

        missing_analysis_ready_grade = _scalar(
            conn,
            "SELECT count(*) FROM mart.stock_period_metrics WHERE analysis_ready_grade IS NULL",
        )
        checks.append(
            _check("stock_analysis_ready_grade_present", missing_analysis_ready_grade == 0, 0, missing_analysis_ready_grade)
        )

        invalid_analysis_ready_grades = _scalar(
            conn,
            "SELECT count(*) FROM mart.stock_period_metrics WHERE analysis_ready_grade NOT IN ('A', 'B', 'C', 'D', 'E')",
        )
        checks.append(
            _check(
                "stock_analysis_ready_grade_domain",
                invalid_analysis_ready_grades == 0,
                0,
                invalid_analysis_ready_grades,
            )
        )

        forbidden_names = ("fact_fund_position_change", "position_change_event", "stock_report_period_trend")
        package_root = Path(__file__).resolve().parents[2]
        presentation_consumers = (
            package_root / "src" / "fund_holdings" / "queries.py",
            package_root / "src" / "fund_holdings" / "api.py",
            package_root / "src" / "fund_holdings" / "report.py",
            package_root / "web" / "src" / "api.ts",
            package_root / "web" / "src" / "App.tsx",
        )
        forbidden_references: list[str] = []
        for path in presentation_consumers:
            text = path.read_text(encoding="utf-8").lower()
            forbidden_references.extend(
                f"{path.name}:{name}" for name in forbidden_names if name in text
            )
        checks.append(
            _check(
                "consumer_code_has_no_legacy_v1_reference",
                not forbidden_references,
                [],
                forbidden_references,
            )
        )

    return checks


# Public API aliases (F-05): tests and downstream callers should use these names;
# the underscore names remain as one-cycle backward-compatible aliases.
release_policy = _release_policy
provisional_checks = _provisional_checks


def run_audit(config: Any, hard: bool = False) -> dict:
    """Run a non-mutating normal or hard audit and return structured checks."""

    db_path = output_db_path(config)
    result = {
        "status": "FAILED",
        "hard": bool(hard),
        "db_path": str(db_path),
        "file_sha256": None,
        "checks": [],
    }
    if not db_path.exists():
        result["checks"] = [_check("warehouse_file_exists", False, "existing DuckDB file", str(db_path))]
        return result

    result["file_sha256"] = _hash_file(db_path)
    try:
        with duckdb.connect(str(db_path), read_only=True) as conn:
            result["checks"] = collect_database_checks(conn, config, hard=hard)
    except Exception as exc:
        result["checks"] = [_check("audit_connection", False, "read-only DuckDB connection", type(exc).__name__, str(exc))]
        return result

    result["status"] = "PASSED" if all(check["passed"] for check in result["checks"]) else "FAILED"
    return result
