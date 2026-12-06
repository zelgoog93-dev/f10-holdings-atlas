"""Atomic Chinese research exports for a passed Institution V2.2 sidecar."""

from __future__ import annotations

import hashlib
import os
import shutil
import uuid
from pathlib import Path
from typing import Any

import duckdb

from .institution_audit import require_passed_institution_release
from .institution_config import InstitutionConfig, load_institution_config


_POSITION_FIELDS = (
    "报告期",
    "股票代码",
    "股票名称",
    "二级行业",
    "概念板块",
    "机构或产品ID",
    "机构或产品名称",
    "机构一级分类",
    "机构二级分类",
    "管理人",
    "观察股份",
    "观察市值",
    "持仓比例",
    "披露范围",
    "披露范围家族",
    "完整性标签",
    "是否观察下限",
    "来源权威",
    "范围可比",
    "范围事件",
    "经济动作",
    "观察资本流",
    "资本流空值原因",
    "分类置信度",
    "人工复核状态",
)
_CLASS_FIELDS = (
    "报告期",
    "机构一级分类",
    "披露范围家族",
    "完整性标签",
    "产品或组合数",
    "管理人数",
    "观察股份",
    "观察市值",
)


def export_institution_research(
    config: InstitutionConfig | str | Path,
    *,
    hard_audit: bool = False,
) -> dict[str, Any]:
    """Export Chinese CSV and Parquet research data after a failed-closed audit."""

    resolved = _as_config(config)
    audit = require_passed_institution_release(resolved, hard=hard_audit)
    resolved.export_dir.mkdir(parents=True, exist_ok=True)
    position_csv = resolved.export_dir / "机构持仓V2.2个股机构明细.csv"
    class_csv = resolved.export_dir / "机构持仓V2.2机构分类汇总.csv"
    quality_csv = resolved.export_dir / "机构持仓V2.2数据质量.csv"
    position_parquet = resolved.export_dir / "机构持仓V2.2个股机构明细.parquet"
    with duckdb.connect(str(resolved.output_db), read_only=True) as connection:
        release = _one(
            connection,
            "SELECT run_id, release_status, base_sha256 FROM meta.institution_run_manifest WHERE status = 'PASSED'",
        )
        position_row_count = int(connection.execute("SELECT count(*) FROM fact.observed_institution_position").fetchone()[0])
        class_row_count = int(connection.execute("SELECT count(*) FROM mart.institution_class_period").fetchone()[0])
        quality_row_count = int(connection.execute("SELECT count(*) FROM presentation.institution_quality_summary").fetchone()[0])
        _atomic_copy_csv(connection, _position_export_sql(csv_mode=True), position_csv)
        _atomic_copy_csv(connection, _class_export_sql(), class_csv)
        _atomic_copy_csv(connection, _quality_export_sql(), quality_csv)
        _atomic_copy_parquet(connection, _position_export_sql(csv_mode=False), position_parquet)
    return {
        "status": "PASSED",
        "audit_status": audit["status"],
        "run_id": release["run_id"],
        "release_status": release["release_status"],
        "base_sha256": release["base_sha256"],
        "position_row_count": position_row_count,
        "class_row_count": class_row_count,
        "quality_row_count": quality_row_count,
        "position_csv": str(position_csv),
        "class_csv": str(class_csv),
        "quality_csv": str(quality_csv),
        "position_parquet": str(position_parquet),
        "sha256": {
            "position_csv": _sha256(position_csv),
            "class_csv": _sha256(class_csv),
            "quality_csv": _sha256(quality_csv),
            "position_parquet": _sha256(position_parquet),
        },
    }


export = export_institution_research


def _position_export_sql(*, csv_mode: bool) -> str:
    lower_bound = (
        "CASE WHEN p.disclosure_scope_family <> 'PUBLIC_FUND' THEN 'True' ELSE 'False' END"
        if csv_mode
        else "p.disclosure_scope_family <> 'PUBLIC_FUND'"
    )
    return f"""
        WITH manager_names AS (
            SELECT run_id, vehicle_id,
                   string_agg(DISTINCT party_name, '；' ORDER BY party_name) AS manager_names
            FROM bridge.vehicle_party_role
            WHERE party_role = 'MANAGER'
            GROUP BY run_id, vehicle_id
        ), scope_events AS (
            SELECT run_id, report_period_end, stock_code, vehicle_id, disclosure_scope_family,
                   string_agg(DISTINCT scope_event, '；' ORDER BY scope_event) AS scope_events
            FROM fact.institution_scope_event
            GROUP BY run_id, report_period_end, stock_code, vehicle_id, disclosure_scope_family
        )
        SELECT cast(p.report_period_end AS VARCHAR) AS "报告期",
               p.stock_code AS "股票代码", p.stock_name AS "股票名称",
               p.industry_l2_name AS "二级行业", p.concept_tags AS "概念板块",
               p.vehicle_id AS "机构或产品ID", v.vehicle_name AS "机构或产品名称",
               p.institution_class AS "机构一级分类", p.institution_subtype AS "机构二级分类",
               m.manager_names AS "管理人", p.observed_shares AS "观察股份",
               p.observed_market_value AS "观察市值", p.reported_ownership_ratio AS "持仓比例",
               p.disclosure_scope AS "披露范围", p.disclosure_scope_family AS "披露范围家族",
               CASE WHEN p.disclosure_scope_family = 'PUBLIC_FUND' THEN 'PUBLIC_FUND_DISCLOSURE'
                    WHEN p.disclosure_scope_family = 'COMPANY_TOP10_TOTAL' THEN 'LOWER_BOUND_COMPANY_TOP10_TOTAL'
                    ELSE 'LOWER_BOUND_COMPANY_TOP10_FLOAT' END AS "完整性标签",
               {lower_bound} AS "是否观察下限", p.source_authority AS "来源权威",
               p.scope_comparable AS "范围可比", e.scope_events AS "范围事件",
               p.position_action AS "经济动作", p.observed_capital_flow AS "观察资本流",
               p.action_null_reason AS "资本流空值原因",
               p.classification_confidence AS "分类置信度",
               p.manual_review_status AS "人工复核状态"
        FROM fact.observed_institution_position p
        JOIN dim.investment_vehicle v ON v.run_id = p.run_id AND v.vehicle_id = p.vehicle_id
        LEFT JOIN manager_names m ON m.run_id = p.run_id AND m.vehicle_id = p.vehicle_id
        LEFT JOIN scope_events e ON e.run_id = p.run_id AND e.report_period_end = p.report_period_end
                               AND e.stock_code = p.stock_code AND e.vehicle_id = p.vehicle_id
                               AND e.disclosure_scope_family = p.disclosure_scope_family
        ORDER BY p.report_period_end, p.stock_code, p.vehicle_id
        """


def _class_export_sql() -> str:
    return """
        SELECT cast(report_period_end AS VARCHAR) AS "报告期",
               institution_class AS "机构一级分类",
               disclosure_scope_family AS "披露范围家族",
               completeness_scope AS "完整性标签", vehicle_count AS "产品或组合数",
               manager_count AS "管理人数", observed_shares AS "观察股份",
               observed_market_value AS "观察市值"
        FROM mart.institution_class_period
        ORDER BY report_period_end, institution_class, disclosure_scope_family
        """


def _quality_export_sql() -> str:
    return """
        SELECT metric AS "质量项", metric_value AS "数量", detail AS "说明"
        FROM presentation.institution_quality_summary ORDER BY metric
        """


_as_config = InstitutionConfig.from_any  # 8b: centralized in institution_config


def _one(connection: duckdb.DuckDBPyConnection, sql: str) -> dict[str, Any]:
    rows = _rows(connection, sql)
    if len(rows) != 1:
        raise RuntimeError("Institution export expected exactly one passed manifest")
    return rows[0]


def _rows(connection: duckdb.DuckDBPyConnection, sql: str) -> list[dict[str, Any]]:
    cursor = connection.execute(sql)
    names = [item[0] for item in cursor.description]
    return [dict(zip(names, row, strict=True)) for row in cursor.fetchall()]


def _atomic_copy_csv(connection: duckdb.DuckDBPyConnection, sql: str, path: Path) -> None:
    body = path.parent / f".{path.name}.{uuid.uuid4().hex}.body"
    temporary = path.parent / f".{path.name}.{uuid.uuid4().hex}.tmp"
    try:
        connection.execute(f"COPY ({sql}) TO ? (FORMAT CSV, HEADER)", [str(body)])
        with temporary.open("wb") as target, body.open("rb") as source:
            target.write(b"\xef\xbb\xbf")
            shutil.copyfileobj(source, target, length=8 * 1024 * 1024)
            target.flush()
            os.fsync(target.fileno())
        os.replace(temporary, path)
    except Exception:
        temporary.unlink(missing_ok=True)
        raise
    finally:
        body.unlink(missing_ok=True)


def _atomic_copy_parquet(connection: duckdb.DuckDBPyConnection, sql: str, path: Path) -> None:
    temporary = path.parent / f".{path.name}.{uuid.uuid4().hex}.tmp"
    try:
        connection.execute(f"COPY ({sql}) TO ? (FORMAT PARQUET, COMPRESSION ZSTD)", [str(temporary)])
        with temporary.open("r+b") as handle:
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    except Exception:
        temporary.unlink(missing_ok=True)
        raise


from .fileutil import sha256_file as _sha256  # 8a: centralized in fileutil
