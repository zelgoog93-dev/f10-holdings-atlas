"""Manifest, quality checks, indexes and audited publication (step 8i)."""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import is_dataclass, replace
from pathlib import Path
from typing import Any
import duckdb
from .audit import run_audit
from .normalization import (
    SCHEMA_VERSION,
    now_utc,
    sql_literal,
)
from .builder_common import SCHEMA_VERSION

def _update_manifest(
    conn: duckdb.DuckDBPyConnection,
    *,
    completed_at: str,
    exclusion_reason: str = "excluded_after_2026q1",
) -> None:
    conn.execute(
        """
        UPDATE meta.run_manifest
        SET
            completed_at = ?,
            source_snapshot_rows = (SELECT count(*) FROM staging.source_snapshot),
            standard_input_rows = (SELECT count(*) FROM staging.scoped_snapshot),
            excluded_nonstandard_rows = (
                SELECT count(*) FROM audit.snapshot_duplicate_conflict
                WHERE audit_reason LIKE 'excluded_%'
            ),
            excluded_after_2026q1_rows = (
                SELECT count(*) FROM audit.snapshot_duplicate_conflict
                WHERE audit_reason = 'excluded_after_2026q1'
            ),
            excluded_after_release_cap_rows = (
                SELECT count(*) FROM audit.snapshot_duplicate_conflict
                WHERE audit_reason = ?
            ),
            duplicate_key_count = (
                SELECT count(*) FROM (
                    SELECT fund_share_code, stock_code, report_period_end
                    FROM audit.snapshot_duplicate_conflict
                    WHERE audit_reason = 'duplicate_loser'
                    GROUP BY 1, 2, 3
                )
            ),
            duplicate_loser_count = (
                SELECT count(*) FROM audit.snapshot_duplicate_conflict WHERE audit_reason = 'duplicate_loser'
            ),
            duplicate_announcement_date_change_count = (
                SELECT count(*) FROM audit.snapshot_duplicate_conflict
                WHERE audit_reason = 'duplicate_loser' AND announcement_date IS DISTINCT FROM winner_announcement_date
            ),
            duplicate_share_change_count = (
                SELECT count(*) FROM audit.snapshot_duplicate_conflict
                WHERE audit_reason = 'duplicate_loser' AND shares IS DISTINCT FROM winner_shares
            ),
            duplicate_market_value_change_count = (
                SELECT count(*) FROM audit.snapshot_duplicate_conflict
                WHERE audit_reason = 'duplicate_loser' AND market_value IS DISTINCT FROM winner_market_value
            ),
            duplicate_max_announcement_lag_days = (
                SELECT max(date_diff('day', announcement_date, winner_announcement_date))
                FROM audit.snapshot_duplicate_conflict WHERE audit_reason = 'duplicate_loser'
            ),
            f10_quality_metadata_rows = (SELECT count(*) FROM staging.f10_quality_metadata)
        """,
        [completed_at, exclusion_reason],
    )



def _store_quality_checks(conn: duckdb.DuckDBPyConnection, *, run_id: str, checks: list[dict], audit_level: str) -> None:
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS audit.quality_check (
            run_id VARCHAR,
            schema_version VARCHAR,
            audit_level VARCHAR,
            check_name VARCHAR,
            status VARCHAR,
            passed BOOLEAN,
            metric_value VARCHAR,
            expected_value VARCHAR,
            details VARCHAR,
            expected VARCHAR,
            observed VARCHAR,
            detail VARCHAR,
            checked_at_utc VARCHAR
        )
        """
    )
    checked_at = now_utc()
    if checks:
        conn.executemany(
            "INSERT INTO audit.quality_check VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            [
                (
                    run_id,
                    SCHEMA_VERSION,
                    audit_level,
                    check["name"],
                    "PASSED" if check["passed"] else "FAILED",
                    check["passed"],
                    str(check["observed"]),
                    str(check["expected"]),
                    check["detail"],
                    str(check["expected"]),
                    str(check["observed"]),
                    check["detail"],
                    checked_at,
                )
                for check in checks
            ],
        )
    if audit_level == "source_metadata":
        conn.execute(
            f"""
            INSERT INTO audit.quality_check
            SELECT {sql_literal(run_id)}, {sql_literal(SCHEMA_VERSION)}, {sql_literal(audit_level)},
                   'f10_quality_metadata:' || coalesce(calibration_source, 'unknown'),
                   'PASSED', TRUE,
                   cast(count(*) AS VARCHAR), 'quality_metadata_only',
                   'legacy calibrated stock-period evidence; calibration run exclusions declared by release config [f10]',
                   'quality_metadata_only', cast(count(*) AS VARCHAR),
                   'legacy calibrated stock-period evidence; calibration run exclusions declared by release config [f10]', {sql_literal(checked_at)}
            FROM staging.f10_quality_metadata
            GROUP BY calibration_source
            """
        )



def _create_indexes(conn: duckdb.DuckDBPyConnection) -> None:
    for statement in (
        "CREATE INDEX idx_product_stock_period ON core.fact_product_stock_disclosure(product_id, stock_code, report_period_end)",
        "CREATE INDEX idx_share_stock_period ON core.fact_share_stock_disclosure(fund_share_code, stock_code, report_period_end)",
        "CREATE INDEX idx_top10_stock_period ON mart.fact_top10_transition(stock_code, report_period_end)",
        "CREATE INDEX idx_reverse_product_period ON mart.fund_stock_reverse_lookup(product_id, report_period_end)",
    ):
        conn.execute(statement)



class _OutputDbAuditConfig:
    def __init__(self, source: Any, output_db: Path) -> None:
        self._source = source
        self.output_db = output_db

    def __getattr__(self, name: str) -> Any:
        return getattr(self._source, name)



def _audit_config_for_path(config: Any, output_db: Path) -> Any:
    """Override only output_db while preserving the complete release policy."""

    if isinstance(config, Mapping):
        configured = dict(config)
        configured["output_db"] = output_db
        return configured
    if is_dataclass(config) and not isinstance(config, type):
        try:
            return replace(config, output_db=output_db)
        except TypeError:
            pass
    return _OutputDbAuditConfig(config, output_db)



def _run_read_only_release_audits(config: Any, db_path: Path) -> tuple[dict, dict]:
    audit_config = _audit_config_for_path(config, db_path)
    normal_audit = run_audit(audit_config, hard=False)
    hard_audit = run_audit(audit_config, hard=True)
    if normal_audit["status"] != "PASSED" or hard_audit["status"] != "PASSED":
        failed_checks = [
            {
                "audit": "hard" if audit_result["hard"] else "normal",
                "name": check["name"],
                "observed": check["observed"],
                "detail": check["detail"],
            }
            for audit_result in (normal_audit, hard_audit)
            for check in audit_result["checks"]
            if not check["passed"]
        ]
        raise RuntimeError(
            "read-only normal or hard audit failed before publication: " + repr(failed_checks)
        )
    if normal_audit["file_sha256"] != hard_audit["file_sha256"]:
        raise RuntimeError("normal and hard audit hashes differ")
    return normal_audit, hard_audit



def _publish_after_audits(config: Any, temp_path: Path, target_path: Path) -> tuple[dict, dict]:
    temporary_normal, _ = _run_read_only_release_audits(config, temp_path)
    os.replace(temp_path, target_path)
    published_normal, published_hard = _run_read_only_release_audits(config, target_path)
    if temporary_normal["file_sha256"] != published_normal["file_sha256"]:
        raise RuntimeError("published warehouse hash differs from the audited temporary warehouse")
    return published_normal, published_hard
