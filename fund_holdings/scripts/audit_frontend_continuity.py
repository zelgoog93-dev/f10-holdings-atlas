"""Audit frontend holding timelines without turning disclosure gaps into zero holdings.

The dashboard has two independent timelines:

* the V2.1 public-fund top-10 timeline; and
* the V2.2 institution timeline, including company top-10 evidence.

Missing presentation rows are repairable only when the immediate upstream
materialization already contains the same key.  Empty quarters between the
first and last observation are reported separately because they normally mean
"not observed in this disclosure scope", not a zero economic position.
"""

from __future__ import annotations

import argparse
import csv
from datetime import date
import json
from pathlib import Path
import sys
import tomllib
from typing import Any, Iterable

import duckdb


PACKAGE_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = PACKAGE_ROOT.parent
DEFAULT_BASE_CONFIG = REPO_ROOT / "config" / "q2-provisional.example.toml"
DEFAULT_INSTITUTION_CONFIG = REPO_ROOT / "config" / "institution-v22-q1.example.toml"
DEFAULT_BASE_DB = PACKAGE_ROOT / "data" / "holdings_q2_provisional.duckdb"
DEFAULT_INSTITUTION_DB = PACKAGE_ROOT / "data" / "holdings_institution_v22_q1.duckdb"
DEFAULT_OUTPUT_DIR = PACKAGE_ROOT / "data" / "continuity-audit"


def _periods_from_config(path: Path) -> list[date]:
    with path.open("rb") as handle:
        raw = tomllib.load(handle)
    values = raw.get("release", {}).get("published_period_ends", [])
    if not values:
        raise ValueError(f"release.published_period_ends is empty: {path}")
    return [date.fromisoformat(str(value)) for value in values]


def _period_values(periods: Iterable[date]) -> str:
    values = ",".join(f"(DATE '{period.isoformat()}')" for period in periods)
    if not values:
        raise ValueError("period grid is empty")
    return values


def _stock_filter(alias: str, stock_code: str | None) -> tuple[str, list[str]]:
    if stock_code is None:
        return "", []
    return f" AND {alias}.stock_code = ?", [stock_code.upper()]


def _fetch_dicts(
    connection: duckdb.DuckDBPyConnection,
    sql: str,
    params: list[Any],
) -> list[dict[str, Any]]:
    cursor = connection.execute(sql, params)
    columns = [item[0] for item in cursor.description]
    return [dict(zip(columns, row, strict=True)) for row in cursor.fetchall()]


def _normalize_rows(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    normalized: list[dict[str, Any]] = []
    for row in rows:
        item: dict[str, Any] = {}
        for key, value in row.items():
            if isinstance(value, date):
                item[key] = value.isoformat()
            elif isinstance(value, list):
                item[key] = [
                    entry.isoformat() if isinstance(entry, date) else entry for entry in value
                ]
            else:
                item[key] = value
        normalized.append(item)
    return normalized


def audit_base(
    connection: duckdb.DuckDBPyConnection,
    periods: list[date],
    *,
    stock_code: str | None = None,
) -> dict[str, Any]:
    source_filter, source_params = _stock_filter("source", stock_code)
    repairable = _fetch_dicts(
        connection,
        """
        SELECT source.stock_code, source.stock_name, source.report_period_end,
               'UPSTREAM_PRESENTATION_LOSS' AS classification
        FROM staging.stock_selection source
        LEFT JOIN presentation.stock_timeline target
          ON target.stock_code = source.stock_code
         AND target.report_period_end = source.report_period_end
        WHERE target.stock_code IS NULL
        """
        + source_filter
        + " ORDER BY source.stock_code, source.report_period_end",
        source_params,
    )

    timeline_filter, timeline_params = _stock_filter("timeline", stock_code)
    values = _period_values(periods)
    sparse = _fetch_dicts(
        connection,
        f"""
        WITH period_grid(period) AS (VALUES {values}),
        bounds AS (
            SELECT timeline.stock_code, max(timeline.stock_name) AS stock_name,
                   min(timeline.report_period_end) AS first_period,
                   max(timeline.report_period_end) AS last_period
            FROM presentation.stock_timeline timeline
            WHERE TRUE {timeline_filter}
            GROUP BY timeline.stock_code
        ), missing AS (
            SELECT bounds.stock_code, bounds.stock_name, bounds.first_period, bounds.last_period,
                   period_grid.period
            FROM bounds
            JOIN period_grid
              ON period_grid.period BETWEEN bounds.first_period AND bounds.last_period
            LEFT JOIN presentation.stock_timeline timeline
              ON timeline.stock_code = bounds.stock_code
             AND timeline.report_period_end = period_grid.period
            WHERE timeline.stock_code IS NULL
        )
        SELECT stock_code, stock_name, first_period, last_period,
               list(period ORDER BY period) AS missing_periods,
               count(*) AS missing_period_count,
               'DISCLOSURE_SCOPE_GAP' AS classification
        FROM missing
        GROUP BY stock_code, stock_name, first_period, last_period
        ORDER BY missing_period_count DESC, stock_code
        """,
        timeline_params,
    )
    return {
        "formal_periods": [period.isoformat() for period in periods],
        "repairable_rows": _normalize_rows(repairable),
        "sparse_rows": _normalize_rows(sparse),
        "repairable_gap_points": len(repairable),
        "repairable_gap_stocks": len({row["stock_code"] for row in repairable}),
        "sparse_gap_points": sum(int(row["missing_period_count"]) for row in sparse),
        "sparse_gap_stocks": len(sparse),
    }


def audit_institution(
    connection: duckdb.DuckDBPyConnection,
    periods: list[date],
    *,
    stock_code: str | None = None,
) -> dict[str, Any]:
    fact_filter, fact_params = _stock_filter("fact", stock_code)
    repairable = _fetch_dicts(
        connection,
        """
        WITH source AS (
            SELECT fact.report_period_end, fact.stock_code,
                   max(fact.stock_name) AS stock_name,
                   fact.institution_class, fact.disclosure_scope_family
            FROM fact.observed_institution_position fact
            WHERE TRUE
        """
        + fact_filter
        + """
            GROUP BY fact.report_period_end, fact.stock_code,
                     fact.institution_class, fact.disclosure_scope_family
        )
        SELECT source.stock_code, source.stock_name, source.report_period_end,
               source.institution_class, source.disclosure_scope_family,
               'UPSTREAM_PRESENTATION_LOSS' AS classification
        FROM source
        LEFT JOIN presentation.stock_institution_timeline target
          ON target.stock_code = source.stock_code
         AND target.report_period_end = source.report_period_end
         AND target.institution_class = source.institution_class
         AND target.disclosure_scope_family = source.disclosure_scope_family
        WHERE target.stock_code IS NULL
        ORDER BY source.stock_code, source.report_period_end,
                 source.institution_class, source.disclosure_scope_family
        """,
        fact_params,
    )

    timeline_filter, timeline_params = _stock_filter("timeline", stock_code)
    values = _period_values(periods)
    overall_sparse = _fetch_dicts(
        connection,
        f"""
        WITH period_grid(period) AS (VALUES {values}),
        distinct_timeline AS (
            SELECT DISTINCT stock_code, report_period_end
            FROM presentation.stock_institution_timeline
        ), names AS (
            SELECT stock_code, max(stock_name) AS stock_name
            FROM fact.observed_institution_position
            WHERE stock_name IS NOT NULL
            GROUP BY stock_code
        ), bounds AS (
            SELECT timeline.stock_code,
                   coalesce(max(timeline.stock_name), max(names.stock_name)) AS stock_name,
                   min(timeline.report_period_end) AS first_period,
                   max(timeline.report_period_end) AS last_period
            FROM presentation.stock_institution_timeline timeline
            LEFT JOIN names ON names.stock_code = timeline.stock_code
            WHERE TRUE {timeline_filter}
            GROUP BY timeline.stock_code
        ), missing AS (
            SELECT bounds.stock_code, bounds.stock_name, bounds.first_period, bounds.last_period,
                   period_grid.period
            FROM bounds
            JOIN period_grid
              ON period_grid.period BETWEEN bounds.first_period AND bounds.last_period
            LEFT JOIN distinct_timeline timeline
              ON timeline.stock_code = bounds.stock_code
             AND timeline.report_period_end = period_grid.period
            WHERE timeline.stock_code IS NULL
        )
        SELECT stock_code, stock_name, first_period, last_period,
               list(period ORDER BY period) AS missing_periods,
               count(*) AS missing_period_count,
               'DISCLOSURE_SCOPE_GAP' AS classification
        FROM missing
        GROUP BY stock_code, stock_name, first_period, last_period
        ORDER BY missing_period_count DESC, stock_code
        """,
        timeline_params,
    )

    class_sparse = _fetch_dicts(
        connection,
        f"""
        WITH period_grid(period) AS (VALUES {values}),
        names AS (
            SELECT stock_code, max(stock_name) AS stock_name
            FROM fact.observed_institution_position
            WHERE stock_name IS NOT NULL
            GROUP BY stock_code
        ),
        bounds AS (
            SELECT timeline.stock_code,
                   coalesce(max(timeline.stock_name), max(names.stock_name)) AS stock_name,
                   timeline.institution_class, timeline.disclosure_scope_family,
                   min(timeline.report_period_end) AS first_period,
                   max(timeline.report_period_end) AS last_period
            FROM presentation.stock_institution_timeline timeline
            LEFT JOIN names ON names.stock_code = timeline.stock_code
            WHERE TRUE {timeline_filter}
            GROUP BY timeline.stock_code, timeline.institution_class,
                     timeline.disclosure_scope_family
        ), missing AS (
            SELECT bounds.*, period_grid.period
            FROM bounds
            JOIN period_grid
              ON period_grid.period BETWEEN bounds.first_period AND bounds.last_period
            LEFT JOIN presentation.stock_institution_timeline timeline
              ON timeline.stock_code = bounds.stock_code
             AND timeline.institution_class = bounds.institution_class
             AND timeline.disclosure_scope_family = bounds.disclosure_scope_family
             AND timeline.report_period_end = period_grid.period
            WHERE timeline.stock_code IS NULL
        )
        SELECT stock_code, stock_name, institution_class, disclosure_scope_family,
               first_period, last_period, list(period ORDER BY period) AS missing_periods,
               count(*) AS missing_period_count,
               'DISCLOSURE_CLASS_GAP' AS classification
        FROM missing
        GROUP BY stock_code, stock_name, institution_class, disclosure_scope_family,
                 first_period, last_period
        ORDER BY missing_period_count DESC, stock_code,
                 institution_class, disclosure_scope_family
        """,
        timeline_params,
    )
    return {
        "formal_periods": [period.isoformat() for period in periods],
        "repairable_rows": _normalize_rows(repairable),
        "sparse_rows": _normalize_rows(overall_sparse),
        "class_sparse_rows": _normalize_rows(class_sparse),
        "repairable_gap_points": len(repairable),
        "repairable_gap_stocks": len({row["stock_code"] for row in repairable}),
        "sparse_gap_points": sum(int(row["missing_period_count"]) for row in overall_sparse),
        "sparse_gap_stocks": len(overall_sparse),
        "class_sparse_gap_points": sum(int(row["missing_period_count"]) for row in class_sparse),
        "class_sparse_gap_stocks": len({row["stock_code"] for row in class_sparse}),
    }


def build_report(
    base_db: Path,
    institution_db: Path,
    base_periods: list[date],
    institution_periods: list[date],
    *,
    stock_code: str | None = None,
) -> dict[str, Any]:
    with duckdb.connect(str(base_db), read_only=True) as base_connection:
        base = audit_base(base_connection, base_periods, stock_code=stock_code)
    with duckdb.connect(str(institution_db), read_only=True) as institution_connection:
        institution = audit_institution(
            institution_connection,
            institution_periods,
            stock_code=stock_code,
        )
    base_max = max(base_periods)
    institution_max = max(institution_periods)
    lag = [period.isoformat() for period in base_periods if period > institution_max]
    return {
        "status": "REPAIR_REQUIRED"
        if base["repairable_gap_points"] or institution["repairable_gap_points"]
        else "PASSED_WITH_DISCLOSURE_GAPS",
        "stock_filter": stock_code.upper() if stock_code else None,
        "base_db": str(base_db.resolve()),
        "institution_db": str(institution_db.resolve()),
        "base": base,
        "institution": institution,
        "release_lag": {
            "base_max_period": base_max.isoformat(),
            "institution_max_period": institution_max.isoformat(),
            "institution_missing_periods": lag,
            "classification": "RELEASE_LAG" if lag else "ALIGNED",
        },
        "semantics": {
            "UPSTREAM_PRESENTATION_LOSS": (
                "repairable: rebuild presentation from canonical upstream tables"
            ),
            "DISCLOSURE_SCOPE_GAP": (
                "not repairable as zero: no observation in the published disclosure scope"
            ),
            "DISCLOSURE_CLASS_GAP": (
                "not repairable as zero: class absent from that period's disclosure scope"
            ),
            "RELEASE_LAG": (
                "release-level freshness gap; rebuild only when the later institution "
                "period is formal"
            ),
        },
    }


def _csv_value(value: Any) -> Any:
    if isinstance(value, list):
        return ";".join(str(item) for item in value)
    return value


def _write_csv(path: Path, rows: list[dict[str, Any]]) -> None:
    if not rows:
        path.write_text("", encoding="utf-8-sig")
        return
    with path.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows({key: _csv_value(value) for key, value in row.items()} for row in rows)


def write_report(report: dict[str, Any], output_dir: Path) -> None:
    output_dir.mkdir(parents=True, exist_ok=True)
    (output_dir / "frontend_continuity_audit.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    _write_csv(output_dir / "base_repairable_gaps.csv", report["base"]["repairable_rows"])
    _write_csv(output_dir / "base_disclosure_gaps.csv", report["base"]["sparse_rows"])
    _write_csv(
        output_dir / "institution_repairable_gaps.csv",
        report["institution"]["repairable_rows"],
    )
    _write_csv(
        output_dir / "institution_disclosure_gaps.csv",
        report["institution"]["sparse_rows"],
    )
    _write_csv(
        output_dir / "institution_class_gaps.csv",
        report["institution"]["class_sparse_rows"],
    )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-db", type=Path, default=DEFAULT_BASE_DB)
    parser.add_argument("--institution-db", type=Path, default=DEFAULT_INSTITUTION_DB)
    parser.add_argument("--base-config", type=Path, default=DEFAULT_BASE_CONFIG)
    parser.add_argument("--institution-config", type=Path, default=DEFAULT_INSTITUTION_CONFIG)
    parser.add_argument("--output-dir", type=Path, default=DEFAULT_OUTPUT_DIR)
    parser.add_argument(
        "--stock-code",
        help="limit detailed output to one stock, for example 002929.SZ",
    )
    parser.add_argument(
        "--fail-on-repairable",
        action="store_true",
        help="return exit code 1 if an upstream row is missing from a presentation table",
    )
    args = parser.parse_args()

    for path in (args.base_db, args.institution_db, args.base_config, args.institution_config):
        if not path.is_file():
            parser.error(f"required file is missing: {path}")

    report = build_report(
        args.base_db,
        args.institution_db,
        _periods_from_config(args.base_config),
        _periods_from_config(args.institution_config),
        stock_code=args.stock_code,
    )
    write_report(report, args.output_dir)
    summary = {
        "status": report["status"],
        "base_repairable_stocks": report["base"]["repairable_gap_stocks"],
        "base_disclosure_gap_stocks": report["base"]["sparse_gap_stocks"],
        "institution_repairable_stocks": report["institution"]["repairable_gap_stocks"],
        "institution_disclosure_gap_stocks": report["institution"]["sparse_gap_stocks"],
        "institution_class_gap_stocks": report["institution"]["class_sparse_gap_stocks"],
        "institution_missing_periods": report["release_lag"]["institution_missing_periods"],
        "output_dir": str(args.output_dir.resolve()),
    }
    print(json.dumps(summary, ensure_ascii=False))
    if args.fail_on_repairable and report["status"] == "REPAIR_REQUIRED":
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
