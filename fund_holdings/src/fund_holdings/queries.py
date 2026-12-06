"""Read-only query helpers for the published fund-holdings V2 warehouse."""

from __future__ import annotations

import logging
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
import re
from typing import Any

from .disclosure import disclosure_summary

logger = logging.getLogger(__name__)


SCHEMA_VERSION = "2.1.0"
LEGACY_SCHEMA_VERSION = "2.0.0"
SUPPORTED_SCHEMA_VERSIONS = frozenset({LEGACY_SCHEMA_VERSION, SCHEMA_VERSION})
DEFAULT_PAGE_SIZE = 100
MAX_PAGE_SIZE = 500
DEFAULT_EXPORT_MAX_ROWS = 10_000
Q1_MAX_PERIOD_END = date(2026, 3, 31)

COVERAGE_RELATIONS = (
    "audit.fund_disclosure_coverage",
    "audit.q2_fund_disclosure_coverage",
    "staging.fund_disclosure_coverage_raw",
    "staging.share_disclosure_coverage",
    "staging.fund_disclosure_coverage",
    "staging.q2_fund_disclosure_coverage",
)
CONFIRMED_COVERAGE_STATUSES = frozenset(
    {
        "CONFIRMED",
        "DISCLOSED",
        "DISCLOSED_NO_A_SHARE_ROWS",
        "DISCLOSED_WITH_A_SHARE_ROWS",
        "INTERIM_COMPLETE",
        "QUARTERLY_COMPLETE",
    }
)
FAILED_COVERAGE_STATUSES = frozenset({"CALL_FAILED", "FAILED", "FETCH_FAILED", "ERROR"})
EXIT_INTERPRETATION_RELEASE_STATUSES = frozenset({"QUARTERLY_COMPLETE", "INTERIM_COMPLETE"})

COMPANY_TRACKING_RELATIONS = {
    "top10_holders": (
        "reference.company_top10_holders",
        "presentation.top10_holders",
        "presentation.company_top10_holders",
        "company_tracking.top10_holders",
        "staging.top10_holders",
        "main.top10_holders",
    ),
    "top10_floatholders": (
        "reference.company_top10_floatholders",
        "presentation.top10_floatholders",
        "presentation.top10_float_holders",
        "presentation.company_top10_floatholders",
        "company_tracking.top10_floatholders",
        "staging.top10_floatholders",
        "main.top10_floatholders",
    ),
    "stk_holdernumber": (
        "reference.company_holdernumber",
        "presentation.stk_holdernumber",
        "presentation.stock_holder_number",
        "company_tracking.stk_holdernumber",
        "staging.stk_holdernumber",
        "main.stk_holdernumber",
    ),
    "stk_holdertrade": (
        "reference.company_holdertrade",
        "presentation.stk_holdertrade",
        "presentation.stock_holder_trade",
        "company_tracking.stk_holdertrade",
        "staging.stk_holdertrade",
        "main.stk_holdertrade",
    ),
}

STOCK_QUADRANT = "presentation.stock_quadrant"
INDUSTRY_QUADRANT = "presentation.industry_quadrant"
STOCK_TIMELINE = "presentation.stock_timeline"
FUND_REVERSE_LOOKUP = "mart.fund_stock_reverse_lookup"
QUALITY_SUMMARY = "presentation.quality_summary"

COUNT_COLUMNS = {
    "product": {
        "holder_count": "holder_product_count",
        "add_count": "add_product_count",
        "reduce_count": "reduce_product_count",
        "entered_top10_count": "entered_top10_product_count",
        "exited_top10_count": "exited_top10_product_count",
        "x": "x_product",
        "y": "y_product",
    },
    "share": {
        "holder_count": "holder_share_count",
        "add_count": "add_share_count",
        "reduce_count": "reduce_share_count",
        "entered_top10_count": "entered_top10_share_count",
        "exited_top10_count": "exited_top10_share_count",
        "x": "x_share",
        "y": "y_share",
    },
}

V21_KEY_METRICS = (
    "holder_product_count",
    "net_breadth_product",
    "gross_action_product",
    "net_observed_capital_flow_qfq",
    "gross_observed_capital_flow_qfq",
    "breadth_strength",
    "amount_strength",
    "migration_strength",
    "observable_flow_coverage",
)
V21_METRIC_DELTA_COLUMNS = tuple(
    f"{metric}_{period}_delta" for metric in V21_KEY_METRICS for period in ("qoq", "yoy")
)
V21_COMMON_PRESENTATION_COLUMNS = (
    "net_breadth_product",
    "gross_action_product",
    "breadth_strength",
    "gross_observed_capital_flow_qfq",
    "amount_strength",
    "migration_strength",
    *V21_METRIC_DELTA_COLUMNS,
    "positive_streak_quarters",
    "positive_periods_latest4",
    "observable_flow_coverage",
    "holding_quality_grade",
    "valuation_quality_grade",
    "analysis_ready_grade",
    "verification_status",
)
V21_REPORT_PERIOD_COLUMNS = (
    "report_period_return_pct",
    "report_period_yoy_return_pct",
    "announcement_interval_return_pct",
    "report_period_price_trade_date",
    "report_period_raw_close",
    "report_period_qfq_close",
    "report_period_qfq_anchor_date",
    "report_period_price_source",
    "report_period_price_null_reason",
)
V21_PRICE_PROVENANCE_COLUMNS = (
    "price_observation_type",
    "price_is_derived",
)
V21_STOCK_PRESENTATION_COLUMNS = (
    *V21_COMMON_PRESENTATION_COLUMNS,
    *V21_REPORT_PERIOD_COLUMNS,
    *V21_PRICE_PROVENANCE_COLUMNS,
)
V21_INDUSTRY_PRICE_COLUMNS = (
    "constituent_median_report_period_return_pct",
    "disclosed_value_weighted_report_period_return_pct",
)
V21_INDUSTRY_PRESENTATION_COLUMNS = (
    *V21_COMMON_PRESENTATION_COLUMNS,
    *V21_INDUSTRY_PRICE_COLUMNS,
)
PUBLISHED_V21_PRESENTATION_COLUMNS = {
    STOCK_QUADRANT: V21_STOCK_PRESENTATION_COLUMNS,
    STOCK_TIMELINE: V21_STOCK_PRESENTATION_COLUMNS,
    INDUSTRY_QUADRANT: V21_INDUSTRY_PRESENTATION_COLUMNS,
}

QUADRANT_COMMON_COLUMNS = (
    "report_period_end",
    "industry_l2_name",
    "concept_tags",
    "quality_grade",
    *COUNT_COLUMNS["product"].values(),
    *COUNT_COLUMNS["share"].values(),
    "continuous_top10_product_count",
    "observable_flow_product_count",
    "net_observed_capital_flow_qfq",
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
    "recent_4_positive_period_count",
    "watch_pool_eligible",
    "watch_reason",
    "run_id",
    "schema_version",
)

STOCK_QUADRANT_COLUMNS = (
    "stock_code",
    "stock_name",
    *QUADRANT_COMMON_COLUMNS,
)

INDUSTRY_QUADRANT_COLUMNS = (
    "report_period_end",
    "industry_l2_name",
    "quality_grade",
    *COUNT_COLUMNS["product"].values(),
    *COUNT_COLUMNS["share"].values(),
    "continuous_top10_product_count",
    "observable_flow_product_count",
    "net_observed_capital_flow_qfq",
    "latest_announcement_date",
    "circulating_market_value",
    "top10_disclosed_market_value",
    "top10_disclosed_mv_pct_circ_mv",
    "recent_4_positive_period_count",
    "watch_pool_eligible",
    "watch_reason",
    "run_id",
    "schema_version",
)

STOCK_TIMELINE_COLUMNS = STOCK_QUADRANT_COLUMNS

FUND_REVERSE_LOOKUP_COLUMNS = (
    "report_period_end",
    "product_id",
    "product_name",
    "representative_share_code",
    "representative_share_name",
    "stock_code",
    "stock_name",
    "industry_l2_name",
    "top10_action",
    "previous_shares",
    "current_shares",
    "previous_market_value",
    "current_market_value",
    "observed_shares_delta",
    "observed_capital_flow_qfq",
    "quality_grade",
    "watch_reason",
    "run_id",
    "schema_version",
)

QUADRANT_ORDER_SQL = {
    "x_desc": '"x" DESC, "entity_id" ASC',
    "x_asc": '"x" ASC, "entity_id" ASC',
    "y_desc": '"y" DESC, "entity_id" ASC',
    "y_asc": '"y" ASC, "entity_id" ASC',
    "capital_flow_desc": '"net_observed_capital_flow_qfq" DESC NULLS LAST, "entity_id" ASC',
    "capital_flow_asc": '"net_observed_capital_flow_qfq" ASC NULLS LAST, "entity_id" ASC',
    "holder_count_desc": '"holder_count" DESC, "entity_id" ASC',
    "holder_count_asc": '"holder_count" ASC, "entity_id" ASC',
    "name_asc": '"entity_name" ASC, "entity_id" ASC',
    "name_desc": '"entity_name" DESC, "entity_id" ASC',
}

PERIOD_ORDER_SQL = {
    "period_desc": '"report_period_end" DESC',
    "period_asc": '"report_period_end" ASC',
}


from .query_common import QueryErrorBase  # 8h-3: shared error base


class QueryError(QueryErrorBase):
    """Base error with a stable HTTP-safe error code."""

    status_code = 500
    code = "query_error"


class QueryValidationError(QueryError):
    status_code = 422
    code = "invalid_parameter"


class PublishedDataError(QueryError):
    status_code = 503
    code = "published_data_unavailable"


@dataclass(frozen=True, slots=True)
class Release:
    run_id: str
    schema_version: str
    manifest_status: str


@dataclass(frozen=True, slots=True)
class QueryResult:
    items: list[dict[str, Any]]
    total: int
    page: int
    page_size: int
    definitions: dict[str, str]
    applied_filters: dict[str, Any]

    def as_dict(self) -> dict[str, Any]:
        return {
            "items": self.items,
            "total": self.total,
            "page": self.page,
            "page_size": self.page_size,
            "definitions": self.definitions,
            "applied_filters": self.applied_filters,
        }


def get_meta(config: Any) -> dict[str, Any]:
    """Return the active V2 release and dashboard filter dimensions."""

    with read_connection(config) as (connection, release):
        columns = _require_columns(connection, STOCK_QUADRANT, STOCK_QUADRANT_COLUMNS)
        scope_parts, scope_params = _published_scope(columns, release)
        scope_sql = " AND ".join(scope_parts)
        period_rows = _fetch_dicts(
            connection,
            f"SELECT DISTINCT {_identifier(columns['report_period_end'])} AS report_period_end "
            f"FROM {STOCK_QUADRANT} WHERE {scope_sql} "
            "ORDER BY report_period_end ASC",
            scope_params,
        )
        industry_rows = _fetch_dicts(
            connection,
            f"SELECT DISTINCT {_identifier(columns['industry_l2_name'])} AS industry_l2_name "
            f"FROM {STOCK_QUADRANT} WHERE {scope_sql} "
            f"AND NULLIF(TRIM(CAST({_identifier(columns['industry_l2_name'])} AS VARCHAR)), '') IS NOT NULL "
            "ORDER BY industry_l2_name ASC",
            scope_params,
        )
        concept_rows = _fetch_dicts(
            connection,
            f"""
            SELECT DISTINCT TRIM(concept_tag) AS concept_tag
            FROM {STOCK_QUADRANT},
                 UNNEST(string_split(COALESCE(CAST({_identifier(columns['concept_tags'])} AS VARCHAR), ''), ';')) AS tags(concept_tag)
            WHERE {scope_sql} AND NULLIF(TRIM(concept_tag), '') IS NOT NULL
            ORDER BY concept_tag ASC
            """,
            scope_params,
        )
        periods = [row["report_period_end"] for row in period_rows]
        release_metadata = _release_metadata(connection, release, periods)
    return {
        "schema_version": release.schema_version,
        "run_id": release.run_id,
        "status": release.manifest_status,
        "manifest_status": release.manifest_status,
        **release_metadata,
        "periods": periods,
        "published_periods": periods,
        "industries": [row["industry_l2_name"] for row in industry_rows],
        "concepts": [row["concept_tag"] for row in concept_rows],
        "definitions": {
            "periods": "当前已发布且通过验收的报告期末日期",
            "industries": "当前发布数据中的二级行业",
            "concepts": "当前发布数据中的精确概念标签",
            "run_id": "当前发布仓库批次标识",
            "schema_version": "发布数据模式版本",
            "net_breadth_product": "产品净广度，等于连续前十大增持产品数减减持产品数；x_product 保留为兼容字段",
            "gross_action_product": "连续仓位动作数，等于增持产品数与减持产品数之和；新进和退出前十单列",
            "breadth_strength": "产品净广度除以连续仓位动作数；分母为零时为空",
            "gross_observed_capital_flow_qfq": "连续前十大可观测资金流绝对值之和（前复权）；新进和退出前十不计入",
            "amount_strength": "可观测净增持金额除以可观测资金流绝对值之和；分母为零时为空",
            "migration_strength": "新进前十产品数减退出前十产品数，再除以两者之和；分母为零时为空",
            "positive_streak_quarters": "截至本报告期连续满足净广度和可观测净增持金额均为正的季度数",
            "positive_periods_latest4": "截至本报告期最近四个报告期中净广度和可观测净增持金额均为正的期数",
            "observable_flow_coverage": "金额可观测产品数除以连续前十大产品数；分母为零时为空",
            "report_period_return_pct": "报告期末至紧邻前一报告期末的前复权收益率；每端对应期末实际交易日，可使用直接收盘、下一开市日 pre_close 或可靠披露隐含价格，并使用同一前复权锚点",
            "report_period_yoy_return_pct": "报告期末至上年同季度报告期末的前复权收益率；两端使用同一前复权锚点",
            "announcement_interval_return_pct": "本期公告截面至上一报告期公告截面的前复权收益率；两端使用同一前复权锚点",
            "constituent_median_report_period_return_pct": "二级行业成分股报告期前复权收益率中位数",
            "disclosed_value_weighted_report_period_return_pct": "以上期基金前十大披露市值加权的二级行业报告期前复权收益率",
            "report_period_price_trade_date": "报告期末当日或之前的最后实际交易日；不得用更早缓存日期冒充期末交易日",
            "report_period_raw_close": "报告期末价格交易日的原始收盘价",
            "report_period_qfq_close": "报告期末价格交易日的前复权收盘价",
            "report_period_qfq_anchor_date": "报告期价格和收益计算使用的共同前复权锚定日",
            "price_observation_type": "报告期价格观测类型：期末交易日直接收盘、紧邻下一开市日 pre_close 派生，或多份基金披露市值/股数中位数推导",
            "price_is_derived": "报告期价格是否为派生值；2022Q4 pre_close 基线须明确为 true",
            "holding_quality_grade": "持仓披露链路的质量等级",
            "valuation_quality_grade": "价格、流通股本和估值分母证据的质量等级",
            "analysis_ready_grade": "持仓质量与估值质量的保守综合等级；F10 核验状态不参与该等级",
            "verification_status": "外部核验状态。F10 仅用于外部核验和质量标注，不是持仓、动作或资金流的权威来源",
            "f10_scope": "F10 仅作外部核验；不得覆盖基金持仓、迁移动作、金额或价格的权威计算",
        },
    }


def get_filter_facets(
    config: Any,
    *,
    period: str | date | None = None,
    industry: str | None = None,
    concept: str | None = None,
) -> dict[str, Any]:
    """Return report-period facets constrained by the opposite dimension."""

    requested_period = _period_value(config, period)
    industry = _text_filter("industry", industry)
    concept = _text_filter("concept", concept)

    with read_connection(config) as (connection, release):
        columns = _require_columns(connection, STOCK_QUADRANT, STOCK_QUADRANT_COLUMNS)
        scope_parts, scope_params = _published_scope(columns, release)
        resolved_period = requested_period or _latest_period(
            connection,
            STOCK_QUADRANT,
            columns,
            scope_parts,
            scope_params,
        )
        if resolved_period is None:
            return {
                "period": None,
                "industries": [],
                "concepts": [],
                "selected_industry": industry,
                "selected_concept": concept,
            }

        base_parts = [*scope_parts, f"{_identifier(columns['report_period_end'])} = ?"]
        base_params = [*scope_params, resolved_period]
        industry_parts = list(base_parts)
        industry_params = list(base_params)
        if concept is not None:
            industry_parts.append(_concept_contains_sql(_identifier(columns["concept_tags"])))
            industry_params.append(concept)
        industry_rows = _fetch_dicts(
            connection,
            f"SELECT DISTINCT {_identifier(columns['industry_l2_name'])} AS industry_l2_name "
            f"FROM {STOCK_QUADRANT} WHERE {' AND '.join(industry_parts)} "
            f"AND NULLIF(TRIM(CAST({_identifier(columns['industry_l2_name'])} AS VARCHAR)), '') IS NOT NULL "
            "ORDER BY industry_l2_name ASC",
            industry_params,
        )

        concept_parts = list(base_parts)
        concept_params = list(base_params)
        if industry is not None:
            concept_parts.append(f"{_identifier(columns['industry_l2_name'])} = ?")
            concept_params.append(industry)
        concept_rows = _fetch_dicts(
            connection,
            f"""
            SELECT DISTINCT TRIM(concept_tag) AS concept_tag
            FROM {STOCK_QUADRANT},
                 UNNEST(string_split(COALESCE(CAST({_identifier(columns['concept_tags'])} AS VARCHAR), ''), ';')) AS tags(concept_tag)
            WHERE {' AND '.join(concept_parts)} AND NULLIF(TRIM(concept_tag), '') IS NOT NULL
            ORDER BY concept_tag ASC
            """,
            concept_params,
        )

    return {
        "period": _serialize(resolved_period),
        "industries": [row["industry_l2_name"] for row in industry_rows],
        "concepts": [row["concept_tag"] for row in concept_rows],
        "selected_industry": industry,
        "selected_concept": concept,
    }


def _release_metadata(connection: Any, release: Release, periods: list[Any]) -> dict[str, Any]:
    manifest = _optional_metadata_row(connection, "meta.run_manifest", release)
    release_row = _optional_metadata_row(connection, "meta.release_metadata", release)
    metadata = {**manifest, **{key: value for key, value in release_row.items() if value is not None}}

    max_period_end = _date_text(metadata.get("max_period_end"))
    if not max_period_end and periods:
        max_period_end = _date_text(periods[-1])
    release_status = str(metadata.get("release_status") or "").strip().upper()
    if not release_status:
        release_status = "FETCHED_PARTIAL" if max_period_end and max_period_end > Q1_MAX_PERIOD_END.isoformat() else "INTERIM_COMPLETE"

    explicit_provisional = _optional_bool(metadata.get("is_provisional"))
    is_provisional = explicit_provisional if explicit_provisional is not None else (
        bool(max_period_end and max_period_end > Q1_MAX_PERIOD_END.isoformat())
        and release_status != "INTERIM_COMPLETE"
    )
    coverage = _coverage_metadata(
        connection,
        release,
        max_period_end=max_period_end,
        release_status=release_status,
        is_provisional=is_provisional,
    )
    coverage_as_of = str(
        coverage.get("coverage_as_of")
        or metadata.get("coverage_as_of")
        or metadata.get("completed_at")
        or ""
    ).strip() or None
    if (coverage_as_of and coverage.get("coverage_relation") == "staging.fund_disclosure_coverage_raw"
            and re.fullmatch(r"\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}:\d{2}(?:\.\d+)?", coverage_as_of)):
        # Native ingestion records UTC; DuckDB JSON inference can drop its offset.
        coverage_as_of = coverage_as_of.replace(" ", "T", 1) + "Z"

    explicit_exit_enabled = _optional_bool(metadata.get("exit_interpretation_enabled"))
    exit_interpretation_enabled = explicit_exit_enabled if explicit_exit_enabled is not None else (
        not is_provisional or release_status in EXIT_INTERPRETATION_RELEASE_STATUSES
    )
    confirmed_count = int(coverage["confirmed_count"])
    confirmed_ratio = float(coverage["confirmed_ratio"])
    result = {
        "release_status": release_status,
        "max_period_end": max_period_end,
        "is_provisional": is_provisional,
        "coverage_as_of": coverage_as_of,
        "exit_interpretation_enabled": exit_interpretation_enabled,
        "share_universe_count": int(coverage["share_universe_count"]),
        "product_universe_count": int(coverage["product_universe_count"]),
        "source_count": confirmed_count,
        "confirmed_count": confirmed_count,
        "confirmed_ratio": confirmed_ratio,
        "confirmed_coverage_count": confirmed_count,
        "confirmed_coverage_ratio": confirmed_ratio,
        "disclosed_with_a_share_count": int(coverage["disclosed_with_a_share_count"]),
        "disclosed_with_a_share_ratio": float(coverage["disclosed_with_a_share_ratio"]),
        "not_available_count": int(coverage["not_available_count"]),
        "not_available_ratio": float(coverage["not_available_ratio"]),
        "failed_count": int(coverage["failed_count"]),
        "failed_ratio": float(coverage["failed_ratio"]),
        "coverage_relation": coverage.get("coverage_relation"),
    }
    result["coverage"] = {
        "as_of": coverage_as_of,
        "share_universe_count": result["share_universe_count"],
        "product_universe_count": result["product_universe_count"],
        "confirmed": {"count": confirmed_count, "ratio": confirmed_ratio},
        "disclosed_with_a_share": {
            "count": result["disclosed_with_a_share_count"],
            "ratio": result["disclosed_with_a_share_ratio"],
        },
        "not_available": {"count": result["not_available_count"], "ratio": result["not_available_ratio"]},
        "failed": {"count": result["failed_count"], "ratio": result["failed_ratio"]},
    }
    details = _disclosure_details(connection, release, max_period_end, coverage.get("coverage_relation"))
    result.update(details)
    result["coverage"].update(details)
    return result


def _disclosure_details(
    connection: Any, release: Release, period: str | None, relation: str | None,
) -> dict[str, Any]:
    """Keep acquisition, raw-share evidence and mapped-product coverage separate."""
    if not relation or not period:
        return {}
    columns = _optional_columns(connection, relation)
    if not {"fund_share_code", "coverage_status", "request_state"}.issubset(columns):
        return {}
    conditions = ["report_period_end = ?"] if "report_period_end" in columns else ["TRUE"]
    params: list[Any] = [period] if "report_period_end" in columns else []
    if "run_id" in columns:
        conditions.append("run_id = ?")
        params.append(release.run_id)
    if "schema_version" in columns:
        conditions.append("schema_version = ?")
        params.append(release.schema_version)
    error = "error_category" if "error_category" in columns else "NULL AS error_category"
    rows = _fetch_dicts(connection, f"""
        SELECT fund_share_code, coverage_status, request_state, {error}
        FROM {relation} WHERE {' AND '.join(conditions)}
    """, params)
    summary = disclosure_summary(rows)
    details = {key: value for key, value in summary.items()
               if key not in {"share_universe_count", "confirmed_count", "failed_count"}}
    if _optional_columns(connection, "audit.product_identity_pending"):
        row = connection.execute("""
            SELECT count(DISTINCT fund_share_code), count(DISTINCT product_id)
            FROM audit.product_identity_pending WHERE report_period_end = ?
        """, [period]).fetchone()
        details["product_identity_pending_share_count"] = row[0]
        details["product_identity_pending_product_count"] = row[1]
    mapped = _optional_columns(connection, "staging.share_disclosure_coverage")
    required = {"fund_share_code", "report_period_end", "confirmed_current_disclosure"}
    if required.issubset(mapped):
        row = connection.execute("""
            SELECT count(DISTINCT fund_share_code),
                   count(DISTINCT CASE WHEN confirmed_current_disclosure THEN fund_share_code END)
            FROM staging.share_disclosure_coverage WHERE report_period_end = ?
        """, [period]).fetchone()
        details.update({"mapped_share_universe_count": row[0],
                        "mapped_confirmed_count": row[1],
                        "mapped_unconfirmed_count": row[0] - row[1]})
    products = _optional_columns(connection, "staging.fund_disclosure_coverage")
    if {"product_id", "report_period_end", "confirmed_current_disclosure"}.issubset(products):
        row = connection.execute("""
            SELECT count(DISTINCT product_id),
                   count(DISTINCT CASE WHEN confirmed_current_disclosure THEN product_id END)
            FROM staging.fund_disclosure_coverage WHERE report_period_end = ?
        """, [period]).fetchone()
        details.update({"mapped_product_universe_count": row[0],
                        "product_confirmed_count": row[1],
                        "product_unconfirmed_count": row[0] - row[1]})
        if "product_identity_pending_product_count" in details:
            details["identified_product_universe_count"] = (
                row[0] - details["product_identity_pending_product_count"]
            )
    return details


def _optional_metadata_row(connection: Any, relation: str, release: Release) -> dict[str, Any]:
    columns = _optional_columns(connection, relation)
    if not columns:
        return {}
    where_parts: list[str] = []
    params: list[Any] = []
    if "run_id" in columns:
        where_parts.append(f"{_identifier(columns['run_id'])} = ?")
        params.append(release.run_id)
    if "schema_version" in columns:
        where_parts.append(f"{_identifier(columns['schema_version'])} = ?")
        params.append(release.schema_version)
    order_column = next(
        (columns[name] for name in ("published_at", "completed_at", "updated_at", "created_at", "run_id") if name in columns),
        None,
    )
    where_sql = f" WHERE {' AND '.join(where_parts)}" if where_parts else ""
    order_sql = f" ORDER BY {_identifier(order_column)} DESC" if order_column else ""
    rows = _fetch_dicts(connection, f"SELECT * FROM {relation}{where_sql}{order_sql} LIMIT 1", params)
    return rows[0] if rows else {}


def _coverage_metadata(
    connection: Any,
    release: Release,
    *,
    max_period_end: str | None,
    release_status: str,
    is_provisional: bool,
) -> dict[str, Any]:
    relation = next((candidate for candidate in COVERAGE_RELATIONS if _optional_columns(connection, candidate)), None)
    if relation is None:
        share_count, product_count = _fallback_universe_counts(connection, max_period_end)
        complete_default = not is_provisional and release_status == "INTERIM_COMPLETE"
        confirmed_count = share_count if complete_default else 0
        disclosed_count = share_count if complete_default else 0
        return _coverage_result(
            share_count=share_count,
            product_count=product_count,
            confirmed_count=confirmed_count,
            disclosed_count=disclosed_count,
            not_available_count=0,
            failed_count=0,
            coverage_as_of=None,
            relation=None,
        )

    columns = _optional_columns(connection, relation)
    share_column = _first_existing_column(columns, "fund_share_code", "share_code", "representative_share_code")
    product_column = _first_existing_column(columns, "product_id", "fund_product_id")
    period_column = _first_existing_column(columns, "report_period_end", "period_end", "end_date", "query_period")
    status_column = _first_existing_column(columns, "coverage_status", "disclosure_status", "fetch_status", "status")
    confirmed_column = _first_existing_column(
        columns,
        "disclosure_confirmed",
        "is_confirmed_disclosure",
        "confirmed_current_disclosure",
        "has_confirmed_current_disclosure",
        "is_confirmed",
        "is_disclosed",
    )
    request_state_column = _first_existing_column(columns, "request_state", "state")
    error_column = _first_existing_column(columns, "error_category", "error", "failure_reason")
    a_share_count_column = _first_existing_column(columns, "a_share_row_count", "a_share_rows")
    coverage_as_of_column = _first_existing_column(columns, "coverage_as_of", "fetched_at_utc", "updated_at_utc")

    where_parts: list[str] = []
    params: list[Any] = []
    if "run_id" in columns:
        where_parts.append(f"{_identifier(columns['run_id'])} = ?")
        params.append(release.run_id)
    if "schema_version" in columns:
        where_parts.append(f"{_identifier(columns['schema_version'])} = ?")
        params.append(release.schema_version)
    if period_column and max_period_end:
        where_parts.append(f"{_normalized_date_sql(_identifier(period_column))} = ?")
        params.append(max_period_end.replace("-", ""))
    where_sql = " AND ".join(where_parts) if where_parts else "TRUE"

    status_sql = (
        f"upper(coalesce(cast({_identifier(status_column)} AS VARCHAR), ''))" if status_column else "''"
    )
    confirmed_statuses = _sql_string_list(CONFIRMED_COVERAGE_STATUSES)
    failed_statuses = _sql_string_list(FAILED_COVERAGE_STATUSES)
    confirmation_parts = [f"{status_sql} IN ({confirmed_statuses})"]
    if confirmed_column:
        confirmation_parts.insert(0, f"coalesce({_identifier(confirmed_column)}, FALSE)")
    confirmed_predicate = "(" + " OR ".join(confirmation_parts) + ")"
    disclosed_predicate = f"{status_sql} = 'DISCLOSED_WITH_A_SHARE_ROWS'"
    if a_share_count_column:
        disclosed_predicate = (
            f"({disclosed_predicate} OR ({confirmed_predicate} AND "
            f"coalesce({_identifier(a_share_count_column)}, 0) > 0))"
        )
    not_available_predicate = f"{status_sql} = 'NOT_AVAILABLE'"
    failed_parts = [f"{status_sql} IN ({failed_statuses})", f"contains({status_sql}, 'FAIL')"]
    if request_state_column:
        request_state_sql = f"upper(coalesce(cast({_identifier(request_state_column)} AS VARCHAR), ''))"
        failed_parts.append(f"contains({request_state_sql}, 'FAIL')")
    if error_column:
        failed_parts.append(f"nullif(trim(cast({_identifier(error_column)} AS VARCHAR)), '') IS NOT NULL")
    failed_predicate = "(" + " OR ".join(failed_parts) + ")"

    basis_sql = f"cast({_identifier(share_column)} AS VARCHAR)" if share_column else None
    share_count_sql = f"count(DISTINCT {basis_sql})" if basis_sql else "count(*)"
    product_count_sql = (
        f"count(DISTINCT cast({_identifier(product_column)} AS VARCHAR))" if product_column else "0"
    )
    coverage_as_of_sql = (
        f"max(cast({_identifier(coverage_as_of_column)} AS VARCHAR))" if coverage_as_of_column else "NULL"
    )
    rows = _fetch_dicts(
        connection,
        f"""
        SELECT
            {share_count_sql} AS share_universe_count,
            {product_count_sql} AS product_universe_count,
            {_conditional_count_sql(basis_sql, confirmed_predicate)} AS confirmed_count,
            {_conditional_count_sql(basis_sql, disclosed_predicate)} AS disclosed_with_a_share_count,
            {_conditional_count_sql(basis_sql, not_available_predicate)} AS not_available_count,
            {_conditional_count_sql(basis_sql, failed_predicate)} AS failed_count,
            {coverage_as_of_sql} AS coverage_as_of
        FROM {relation}
        WHERE {where_sql}
        """,
        params,
    )
    row = rows[0] if rows else {}
    share_count = int(row.get("share_universe_count") or 0)
    product_count = int(row.get("product_universe_count") or 0)
    if product_count == 0 and share_column:
        product_count = _mapped_product_universe_count(
            connection,
            relation=relation,
            share_column=share_column,
            where_sql=where_sql,
            params=params,
        )
    return _coverage_result(
        share_count=share_count,
        product_count=product_count,
        confirmed_count=int(row.get("confirmed_count") or 0),
        disclosed_count=int(row.get("disclosed_with_a_share_count") or 0),
        not_available_count=int(row.get("not_available_count") or 0),
        failed_count=int(row.get("failed_count") or 0),
        coverage_as_of=row.get("coverage_as_of"),
        relation=relation,
    )


def _coverage_result(
    *,
    share_count: int,
    product_count: int,
    confirmed_count: int,
    disclosed_count: int,
    not_available_count: int,
    failed_count: int,
    coverage_as_of: Any,
    relation: str | None,
) -> dict[str, Any]:
    def ratio(count: int) -> float:
        return round(count / share_count, 6) if share_count else 0.0

    return {
        "share_universe_count": share_count,
        "product_universe_count": product_count,
        "confirmed_count": confirmed_count,
        "confirmed_ratio": ratio(confirmed_count),
        "disclosed_with_a_share_count": disclosed_count,
        "disclosed_with_a_share_ratio": ratio(disclosed_count),
        "not_available_count": not_available_count,
        "not_available_ratio": ratio(not_available_count),
        "failed_count": failed_count,
        "failed_ratio": ratio(failed_count),
        "coverage_as_of": coverage_as_of,
        "coverage_relation": relation,
    }


def _fallback_universe_counts(connection: Any, max_period_end: str | None) -> tuple[int, int]:
    for relation in ("staging.share_enriched", FUND_REVERSE_LOOKUP):
        columns = _optional_columns(connection, relation)
        if not columns:
            continue
        share_column = _first_existing_column(columns, "fund_share_code", "representative_share_code")
        product_column = _first_existing_column(columns, "product_id")
        if not share_column and not product_column:
            continue
        period_column = _first_existing_column(columns, "report_period_end", "period_end")
        where_sql = ""
        params: list[Any] = []
        if period_column and max_period_end:
            where_sql = f" WHERE {_normalized_date_sql(_identifier(period_column))} = ?"
            params.append(max_period_end.replace("-", ""))
        share_sql = f"count(DISTINCT {_identifier(share_column)})" if share_column else "0"
        product_sql = f"count(DISTINCT {_identifier(product_column)})" if product_column else "0"
        row = connection.execute(
            f"SELECT {share_sql}, {product_sql} FROM {relation}{where_sql}", params
        ).fetchone()
        if row:
            return int(row[0] or 0), int(row[1] or 0)
    return 0, 0


def _mapped_product_universe_count(
    connection: Any,
    *,
    relation: str,
    share_column: str,
    where_sql: str,
    params: list[Any],
) -> int:
    mapping_columns = _optional_columns(connection, "staging.share_enriched")
    mapping_share = _first_existing_column(mapping_columns, "fund_share_code", "representative_share_code")
    mapping_product = _first_existing_column(mapping_columns, "product_id")
    mapping_period = _first_existing_column(mapping_columns, "report_period_end", "period_end")
    if not mapping_share or not mapping_product:
        return 0
    mapping_order = (
        f"{_identifier(mapping_period)} DESC NULLS LAST, " if mapping_period else ""
    ) + f"cast({_identifier(mapping_product)} AS VARCHAR) ASC"
    row = connection.execute(
        f"""
        WITH coverage_shares AS (
            SELECT DISTINCT cast({_identifier(share_column)} AS VARCHAR) AS share_code
            FROM {relation}
            WHERE {where_sql}
        ), ranked_product_mapping AS (
            SELECT cast({_identifier(mapping_share)} AS VARCHAR) AS share_code,
                   cast({_identifier(mapping_product)} AS VARCHAR) AS product_id,
                   row_number() OVER (
                       PARTITION BY cast({_identifier(mapping_share)} AS VARCHAR)
                       ORDER BY {mapping_order}
                   ) AS mapping_rank
            FROM staging.share_enriched
            WHERE {_identifier(mapping_product)} IS NOT NULL
        ), product_mapping AS (
            SELECT share_code, product_id
            FROM ranked_product_mapping
            WHERE mapping_rank = 1
        )
        SELECT count(DISTINCT product_mapping.product_id)
        FROM coverage_shares
        JOIN product_mapping USING (share_code)
        """,
        params,
    ).fetchone()
    return int(row[0] or 0) if row else 0


def _conditional_count_sql(basis_sql: str | None, predicate: str) -> str:
    if basis_sql:
        return f"count(DISTINCT CASE WHEN {predicate} THEN {basis_sql} END)"
    return f"sum(CASE WHEN {predicate} THEN 1 ELSE 0 END)"


def _sql_string_list(values: Any) -> str:
    return ", ".join("'" + str(value).replace("'", "''") + "'" for value in sorted(values))


def _first_existing_column(columns: Mapping[str, str], *names: str) -> str | None:
    return next((columns[name] for name in names if name in columns), None)


def _normalized_date_sql(expression: str) -> str:
    return f"replace(replace(substr(cast({expression} AS VARCHAR), 1, 10), '-', ''), '/', '')"


def _date_text(value: Any) -> str | None:
    serialized = _serialize(value)
    if serialized in (None, ""):
        return None
    text = str(serialized).strip()
    compact = text.replace("-", "")
    if re.fullmatch(r"\d{8}", compact):
        return f"{compact[:4]}-{compact[4:6]}-{compact[6:8]}"
    return text[:10]


def _optional_bool(value: Any) -> bool | None:
    if value is None or value == "":
        return None
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    normalized = str(value).strip().lower()
    if normalized in {"true", "1", "yes", "y"}:
        return True
    if normalized in {"false", "0", "no", "n"}:
        return False
    return None


def get_quadrant(
    config: Any,
    *,
    period: str | date | None = None,
    entity: str = "stock",
    count_unit: str = "product",
    industry: str | None = None,
    concept: str | None = None,
    quality: str | None = None,
    min_fund_count: int | None = None,
    watch_pool: bool | None = None,
    page: int = 1,
    page_size: int = DEFAULT_PAGE_SIZE,
    order: str = "x_desc",
    _page_size_cap: int | None = None,
) -> QueryResult:
    """Return one current-period stock or industry quadrant page.

    The warehouse stores product and share-code metrics together.  This helper
    selects the requested canonical metric set and exposes stable friendly
    aliases such as ``holder_count`` and ``x``.
    """

    entity = _choice("entity", entity, {"stock", "industry"})
    count_unit = _choice("count_unit", count_unit, set(COUNT_COLUMNS))
    order = _choice("order", order, set(QUADRANT_ORDER_SQL))
    requested_period = _period_value(config, period)
    industry = _text_filter("industry", industry)
    concept = _text_filter("concept", concept)
    quality = _quality_filter(quality)
    min_fund_count = _minimum_fund_count(min_fund_count)
    watch_pool = _boolean_filter("watch_pool", watch_pool)
    page, page_size = _pagination(config, page, page_size, cap=_page_size_cap)

    relation = STOCK_QUADRANT if entity == "stock" else INDUSTRY_QUADRANT
    required = STOCK_QUADRANT_COLUMNS if entity == "stock" else INDUSTRY_QUADRANT_COLUMNS
    selected_counts = COUNT_COLUMNS[count_unit]

    with read_connection(config) as (connection, release):
        columns = _require_columns(connection, relation, required)
        where_parts, params = _published_scope(columns, release)
        _append_quadrant_filters(
            where_parts,
            params,
            columns,
            relation=relation,
            industry=industry,
            concept=concept,
            quality=quality,
            min_fund_count=min_fund_count,
            watch_pool=watch_pool,
            holder_column=selected_counts["holder_count"],
        )

        resolved_period = requested_period
        if resolved_period is None:
            resolved_period = _latest_period(connection, relation, columns, where_parts, params)
        if resolved_period is not None:
            where_parts.append(f"{_identifier(columns['report_period_end'])} = ?")
            params.append(resolved_period)

        where_sql = " AND ".join(where_parts)
        total = _count_rows(connection, relation, where_sql, params)
        select_sql = _quadrant_select(columns, entity, selected_counts)
        query = (
            f"SELECT {select_sql} FROM {relation} WHERE {where_sql} "
            f"ORDER BY {QUADRANT_ORDER_SQL[order]} LIMIT ? OFFSET ?"
        )
        rows = _fetch_dicts(connection, query, [*params, page_size, (page - 1) * page_size])

    for row in rows:
        row["count_unit"] = count_unit
    return QueryResult(
        items=rows,
        total=total,
        page=page,
        page_size=page_size,
        definitions=_quadrant_definitions(count_unit),
        applied_filters={
            "period": _serialize(resolved_period),
            "entity": entity,
            "count_unit": count_unit,
            "industry": industry,
            "concept": concept,
            "quality": quality,
            "min_fund_count": min_fund_count,
            "watch_pool": watch_pool,
            "order": order,
        },
    )


def get_stock(
    config: Any,
    stock_code: str,
    *,
    period: str | date | None = None,
    count_unit: str = "product",
    quality: str | None = None,
    page: int = 1,
    page_size: int = DEFAULT_PAGE_SIZE,
    order: str = "period_desc",
) -> dict[str, Any]:
    """Return one stock summary, its full timeline, and current-period funds."""

    stock_code = _stock_code(stock_code)
    period = _period_value(config, period)
    count_unit = _choice("count_unit", count_unit, set(COUNT_COLUMNS))
    quality = _quality_filter(quality)
    order = _choice("order", order, set(PERIOD_ORDER_SQL))
    page, page_size = _pagination(config, page, page_size)
    return _entity_detail(
        config,
        entity="stock",
        entity_value=stock_code,
        period=period,
        count_unit=count_unit,
        quality=quality,
        page=page,
        page_size=page_size,
        order=order,
    )


def get_industry(
    config: Any,
    industry_name: str,
    *,
    period: str | date | None = None,
    count_unit: str = "product",
    quality: str | None = None,
    page: int = 1,
    page_size: int = DEFAULT_PAGE_SIZE,
    order: str = "period_desc",
    **_: Any,
) -> dict[str, Any]:
    """Return one industry summary, timeline, and current-period fund rows."""

    industry_name = _text_filter("industry_name", industry_name, required=True)
    period = _period_value(config, period)
    count_unit = _choice("count_unit", count_unit, set(COUNT_COLUMNS))
    quality = _quality_filter(quality)
    order = _choice("order", order, set(PERIOD_ORDER_SQL))
    page, page_size = _pagination(config, page, page_size)
    return _entity_detail(
        config,
        entity="industry",
        entity_value=industry_name,
        period=period,
        count_unit=count_unit,
        quality=quality,
        page=page,
        page_size=page_size,
        order=order,
    )


def get_fund(
    config: Any,
    product_id: str,
    *,
    period: str | date | None = None,
    count_unit: str = "product",
    quality: str | None = None,
    page: int = 1,
    page_size: int = DEFAULT_PAGE_SIZE,
    order: str = "period_desc",
) -> dict[str, Any]:
    """Return one product summary, action timeline, and reverse lookup rows."""

    product_id = _text_filter("product_id", product_id, max_length=256, required=True)
    period = _period_value(config, period)
    _choice("count_unit", count_unit, set(COUNT_COLUMNS))
    quality = _quality_filter(quality)
    order = _choice("order", order, set(PERIOD_ORDER_SQL))
    page, page_size = _pagination(config, page, page_size)
    with read_connection(config) as (connection, release):
        columns = _require_columns(connection, FUND_REVERSE_LOOKUP, FUND_REVERSE_LOOKUP_COLUMNS)
        where_parts, params = _published_scope(columns, release)
        where_parts.append(f"{_identifier(columns['product_id'])} = ?")
        params.append(product_id)
        if quality is not None:
            where_parts.append(f"{_identifier(columns['quality_grade'])} = ?")
            params.append(quality)
        available_period = period or _latest_period(connection, FUND_REVERSE_LOOKUP, columns, where_parts, params)
        detail_where = list(where_parts)
        detail_params = list(params)
        if available_period is not None:
            detail_where.append(f"{_identifier(columns['report_period_end'])} = ?")
            detail_params.append(available_period)
        total = _count_rows(connection, FUND_REVERSE_LOOKUP, " AND ".join(detail_where), detail_params)
        holdings = _fetch_dicts(
            connection,
            f"SELECT * FROM {FUND_REVERSE_LOOKUP} WHERE {' AND '.join(detail_where)} "
            f"ORDER BY {_identifier(columns['current_market_value'])} DESC NULLS LAST, "
            f"{_identifier(columns['stock_code'])} ASC LIMIT ? OFFSET ?",
            [*detail_params, page_size, (page - 1) * page_size],
        )
        timeline = _fetch_dicts(
            connection,
            f"""
            SELECT {_identifier(columns['report_period_end'])} AS report_period_end,
                   count(*) AS holder_count,
                   count(*) FILTER (WHERE {_identifier(columns['top10_action'])} = 'add') AS add_count,
                   count(*) FILTER (WHERE {_identifier(columns['top10_action'])} = 'reduce') AS reduce_count,
                   count(*) FILTER (WHERE {_identifier(columns['top10_action'])} = 'entered_top10') AS entered_top10_count,
                   count(*) FILTER (WHERE {_identifier(columns['top10_action'])} = 'exited_top10') AS exited_top10_count
            FROM {FUND_REVERSE_LOOKUP}
            WHERE {' AND '.join(where_parts)}
            GROUP BY 1 ORDER BY 1 ASC
            """,
            params,
        )
    first = holdings[0] if holdings else {}
    return {
        "fund": {
            "product_id": product_id,
            "product_name": first.get("product_name", product_id),
            "quality_grade": first.get("quality_grade"),
        },
        "timeline": timeline,
        "funds": holdings,
        "holdings": holdings,
        "total": total,
        "page": page,
        "page_size": page_size,
        "selected_period": _serialize(available_period),
        "count_unit": count_unit,
    }


def get_quality(
    config: Any,
    *,
    period: str | date | None = None,
    quality: str | None = None,
    page: int = 1,
    page_size: int = DEFAULT_PAGE_SIZE,
    order: str = "period_desc",
) -> dict[str, Any]:
    """Return quality-grade buckets and the deterministic stock watch pool."""

    period = _period_value(config, period)
    quality = _quality_filter(quality)
    order = _choice("order", order, set(PERIOD_ORDER_SQL))
    page, page_size = _pagination(config, page, page_size)
    with read_connection(config) as (connection, release):
        columns = _require_columns(connection, STOCK_QUADRANT, STOCK_QUADRANT_COLUMNS)
        where_parts, params = _published_scope(columns, release)
        selected_period = period or _latest_period(connection, STOCK_QUADRANT, columns, where_parts, params)
        if selected_period is not None:
            where_parts.append(f"{_identifier(columns['report_period_end'])} = ?")
            params.append(selected_period)
        if quality is not None:
            where_parts.append(f"{_identifier(columns['quality_grade'])} = ?")
            params.append(quality)
        where_sql = " AND ".join(where_parts)
        summary = _fetch_dicts(
            connection,
            f"""
            SELECT {_identifier(columns['quality_grade'])} AS grade,
                   count(*) AS count,
                   count(*) FILTER (WHERE {_identifier(columns['watch_pool_eligible'])}) AS eligible_count
            FROM {STOCK_QUADRANT}
            WHERE {where_sql}
            GROUP BY 1 ORDER BY 1 ASC
            """,
            params,
        )
        watch_total = int(
            connection.execute(
                f"SELECT count(*) FROM {STOCK_QUADRANT} WHERE {where_sql} "
                f"AND {_identifier(columns['watch_pool_eligible'])}",
                params,
            ).fetchone()[0]
        )
        watch_fields = (
            "stock_code",
            "stock_name",
            "industry_l2_name",
            "quality_grade",
            "watch_reason",
            "report_period_end",
            *V21_STOCK_PRESENTATION_COLUMNS,
        )
        watch_columns_sql = ", ".join(_optional_alias(columns, name) for name in watch_fields)
        watch_pool = _fetch_dicts(
            connection,
            f"""
            SELECT {watch_columns_sql}
            FROM {STOCK_QUADRANT}
            WHERE {where_sql} AND {_identifier(columns['watch_pool_eligible'])}
            ORDER BY {_identifier(columns['x_product'])} DESC,
                     {_identifier(columns['net_observed_capital_flow_qfq'])} DESC NULLS LAST,
                     {_identifier(columns['stock_code'])} ASC
            LIMIT ? OFFSET ?
            """,
            [*params, page_size, (page - 1) * page_size],
        )
    return {
        "summary": summary,
        "watch_pool": watch_pool,
        "total": watch_total,
        "page": page,
        "page_size": page_size,
        "selected_period": _serialize(selected_period),
    }


from .query_common import open_readonly_connection as _qc_open_readonly_connection  # 8h-3: shared skeleton


@contextmanager
def read_connection(config: Any) -> Iterator[tuple[Any, Release]]:
    """Open exactly one read-only DuckDB connection for a helper invocation."""

    database_path = _database_path(config)
    with _qc_open_readonly_connection(
        database_path,
        error_cls=PublishedDataError,
        missing_message=f"Published V2 DuckDB does not exist: {database_path}",
        import_message="DuckDB is required for read-only API queries",
        connect_message="Published V2 DuckDB cannot be opened read-only",
    ) as connection:
        yield connection, _verify_release(connection)


def _entity_detail(
    config: Any,
    *,
    entity: str,
    entity_value: str,
    period: date | None,
    count_unit: str,
    quality: str | None,
    page: int,
    page_size: int,
    order: str,
) -> dict[str, Any]:
    relation = STOCK_TIMELINE if entity == "stock" else INDUSTRY_QUADRANT
    required = STOCK_TIMELINE_COLUMNS if entity == "stock" else INDUSTRY_QUADRANT_COLUMNS
    entity_column = "stock_code" if entity == "stock" else "industry_l2_name"
    selected_counts = COUNT_COLUMNS[count_unit]
    post_report_tracking: dict[str, Any] | None = None

    with read_connection(config) as (connection, release):
        columns = _require_columns(connection, relation, required)
        if entity == "stock":
            entity_value = _resolve_stock_code(connection, relation, columns, release, entity_value)
        where_parts, params = _published_scope(columns, release)
        where_parts.append(f"{_identifier(columns[entity_column])} = ?")
        params.append(entity_value)
        if quality is not None:
            where_parts.append(f"{_identifier(columns['quality_grade'])} = ?")
            params.append(quality)
        available_period = period or _latest_period(connection, relation, columns, where_parts, params)
        timeline = _fetch_dicts(
            connection,
            f"SELECT {_quadrant_select(columns, entity, selected_counts)} "
            f"FROM {relation} WHERE {' AND '.join(where_parts)} "
            f"ORDER BY {PERIOD_ORDER_SQL['period_asc']}",
            params,
        )

        reverse_columns = _require_columns(connection, FUND_REVERSE_LOOKUP, FUND_REVERSE_LOOKUP_COLUMNS)
        detail_where, detail_params = _published_scope(reverse_columns, release)
        detail_where.append(f"{_identifier(reverse_columns[entity_column])} = ?")
        detail_params.append(entity_value)
        if available_period is not None:
            detail_where.append(f"{_identifier(reverse_columns['report_period_end'])} = ?")
            detail_params.append(available_period)
        if quality is not None:
            detail_where.append(f"{_identifier(reverse_columns['quality_grade'])} = ?")
            detail_params.append(quality)
        detail_where_sql = " AND ".join(detail_where)
        total = _count_rows(connection, FUND_REVERSE_LOOKUP, detail_where_sql, detail_params)
        funds = _fetch_dicts(
            connection,
            f"SELECT * FROM {FUND_REVERSE_LOOKUP} WHERE {detail_where_sql} "
            f"ORDER BY {_identifier(reverse_columns['current_market_value'])} DESC NULLS LAST, "
            f"{_identifier(reverse_columns['product_id'])} ASC LIMIT ? OFFSET ?",
            [*detail_params, page_size, (page - 1) * page_size],
        )
        if entity == "stock":
            post_report_tracking = _post_report_tracking(connection, entity_value, available_period)

    latest = timeline[-1] if timeline else {}
    if entity == "stock":
        summary_key = "stock"
        summary = {
            "stock_code": entity_value,
            "stock_name": latest.get("stock_name", entity_value),
            "quality_grade": latest.get("quality_grade"),
        }
    else:
        summary_key = "industry"
        summary = {
            "industry_name": entity_value,
            "quality_grade": latest.get("quality_grade"),
        }
    for name in ("holding_quality_grade", "valuation_quality_grade", "analysis_ready_grade", "verification_status"):
        summary[name] = latest.get(name)
    result = {
        summary_key: summary,
        "summary": summary,
        "timeline": timeline,
        "funds": funds,
        "total": total,
        "page": page,
        "page_size": page_size,
        "selected_period": _serialize(available_period),
        "count_unit": count_unit,
        "order": order,
    }
    if post_report_tracking is not None:
        result["post_report_tracking"] = post_report_tracking
    return result


def _post_report_tracking(connection: Any, stock_code: str, period: Any) -> dict[str, Any]:
    sections = {
        endpoint: _tracking_section(connection, endpoint, stock_code, period)
        for endpoint in COMPANY_TRACKING_RELATIONS
    }
    holder_number = sections["stk_holdernumber"]
    holder_number.update(_holder_number_qoq(holder_number["items"]))

    statuses = [section["status"] for section in sections.values()]
    if all(status == "table_not_published" for status in statuses):
        status = "not_published"
        reason = "company_tracking_tables_not_published"
    elif all(status == "available" for status in statuses):
        status = "available"
        reason = None
    elif any(status == "available" for status in statuses):
        status = "partial"
        reason = "company_tracking_partially_available"
    else:
        status = "indeterminate"
        reason = "company_tracking_has_no_conclusive_rows_for_stock_period"

    as_of_values = [section.get("as_of") for section in sections.values() if section.get("as_of")]
    return {
        "status": status,
        "reason": reason,
        "stock_code": stock_code,
        "report_period_end": _date_text(period),
        "as_of": max(as_of_values) if as_of_values else None,
        "evidence_only": True,
        "evidence_role": "company_side_reference_only",
        "top10_holders": sections["top10_holders"],
        "top10_floatholders": sections["top10_floatholders"],
        "holder_number": holder_number,
        "holder_trades": sections["stk_holdertrade"],
    }


def _tracking_section(connection: Any, endpoint: str, stock_code: str, period: Any) -> dict[str, Any]:
    relation = _tracking_relation(connection, endpoint)
    if relation is None:
        return {
            "status": "table_not_published",
            "reason": f"{endpoint}_table_not_published",
            "source_relation": None,
            "row_count": 0,
            "as_of": None,
            "evidence_only": True,
            "items": [],
        }

    columns = _optional_columns(connection, relation)
    stock_column = _first_existing_column(columns, "ts_code", "stock_code", "symbol", "code")
    if not stock_column:
        return {
            "status": "schema_mismatch",
            "reason": f"{endpoint}_stock_code_column_missing",
            "source_relation": relation,
            "row_count": 0,
            "as_of": None,
            "evidence_only": True,
            "items": [],
        }

    target_period = _date_text(period)
    target_compact = target_period.replace("-", "") if target_period else None
    where_parts = [f"upper(cast({_identifier(stock_column)} AS VARCHAR)) = ?"]
    params: list[Any] = [stock_code.upper()]
    if endpoint in {"top10_holders", "top10_floatholders"}:
        period_column = _first_existing_column(columns, "end_date", "report_period_end", "query_period")
        if period_column and target_compact:
            where_parts.append(f"{_normalized_date_sql(_identifier(period_column))} = ?")
            params.append(target_compact)
    elif endpoint == "stk_holdernumber":
        query_period = _first_existing_column(columns, "query_period")
        end_date = _first_existing_column(columns, "end_date", "report_period_end")
        if end_date and target_compact:
            where_parts.append(f"{_normalized_date_sql(_identifier(end_date))} <= ?")
            params.append(target_compact)
        elif query_period and target_compact:
            where_parts.append(f"{_normalized_date_sql(_identifier(query_period))} = ?")
            params.append(target_compact)
    else:
        query_period = _first_existing_column(columns, "query_period", "report_period_end")
        if query_period and target_compact:
            where_parts.append(f"{_normalized_date_sql(_identifier(query_period))} = ?")
            params.append(target_compact)

    order_sql = _tracking_order_sql(endpoint, columns)
    limit = 10 if endpoint in {"top10_holders", "top10_floatholders"} else 8 if endpoint == "stk_holdernumber" else 30
    items = _fetch_dicts(
        connection,
        f"SELECT * FROM {relation} WHERE {' AND '.join(where_parts)}{order_sql} LIMIT ?",
        [*params, limit],
    )
    as_of = _tracking_as_of(items)
    if items:
        status = "available"
        reason = None
    else:
        status = "indeterminate"
        reason = (
            "company_holdertrade_no_rows_indeterminate_not_evidence_of_no_trade"
            if endpoint == "stk_holdertrade"
            else f"{endpoint}_no_rows_for_stock_period_indeterminate"
        )
    return {
        "status": status,
        "reason": reason,
        "source_relation": relation,
        "row_count": len(items),
        "as_of": as_of,
        "evidence_only": True,
        "items": items,
    }


def _tracking_relation(connection: Any, endpoint: str) -> str | None:
    return next(
        (relation for relation in COMPANY_TRACKING_RELATIONS[endpoint] if _optional_columns(connection, relation)),
        None,
    )


def _tracking_order_sql(endpoint: str, columns: Mapping[str, str]) -> str:
    candidates = {
        "top10_holders": (("rank", "ASC"), ("hold_amount", "DESC"), ("holder_name", "ASC")),
        "top10_floatholders": (("rank", "ASC"), ("hold_amount", "DESC"), ("holder_name", "ASC")),
        "stk_holdernumber": (("end_date", "DESC"), ("report_period_end", "DESC"), ("ann_date", "DESC")),
        "stk_holdertrade": (("ann_date", "DESC"), ("close_date", "DESC"), ("begin_date", "DESC")),
    }[endpoint]
    terms = [f"{_identifier(columns[name])} {direction} NULLS LAST" for name, direction in candidates if name in columns]
    return f" ORDER BY {', '.join(terms)}" if terms else ""


def _tracking_as_of(items: list[dict[str, Any]]) -> str | None:
    values = [
        str(value)
        for item in items
        for name in ("fetched_at_utc", "updated_at_utc", "coverage_as_of")
        if (value := item.get(name)) not in (None, "")
    ]
    return max(values) if values else None


def _holder_number_qoq(items: list[dict[str, Any]]) -> dict[str, Any]:
    current = items[0] if items else None
    previous = items[1] if len(items) > 1 else None
    current_count = _numeric_value(current.get("holder_num")) if current else None
    previous_count = _numeric_value(previous.get("holder_num")) if previous else None
    qoq_change = current_count - previous_count if current_count is not None and previous_count is not None else None
    qoq_ratio = qoq_change / previous_count if qoq_change is not None and previous_count not in (None, 0) else None
    return {
        "current": current,
        "previous": previous,
        "qoq_change": qoq_change,
        "qoq_ratio": qoq_ratio,
        "qoq_status": (
            "available"
            if qoq_change is not None
            else "previous_period_not_available"
            if current is not None
            else "current_period_not_available"
        ),
    }


def _numeric_value(value: Any) -> float | None:
    if value in (None, "") or isinstance(value, bool):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _timeline_query(
    config: Any,
    *,
    relation: str,
    required: tuple[str, ...],
    filters: dict[str, Any],
    page: int,
    page_size: int,
    order: str,
    definitions: dict[str, str],
    optional_filters: bool = False,
) -> QueryResult:
    with read_connection(config) as (connection, release):
        columns = _require_columns(connection, relation, required)
        where_parts, params = _published_scope(columns, release)
        for name, value in filters.items():
            if value is None:
                continue
            column = columns.get(name)
            if column is None:
                if optional_filters:
                    continue
                raise PublishedDataError(f"{relation} is missing required filter column: {name}")
            where_parts.append(f"{_identifier(column)} = ?")
            params.append(value)
        where_sql = " AND ".join(where_parts)
        total = _count_rows(connection, relation, where_sql, params)
        if "report_period_end" in columns:
            order_sql = PERIOD_ORDER_SQL[order]
        elif order != "period_desc":
            raise PublishedDataError(f"{relation} does not expose report_period_end for ordering")
        else:
            order_sql = '"run_id" DESC'
        rows = _fetch_dicts(
            connection,
            f"SELECT * FROM {relation} WHERE {where_sql} ORDER BY {order_sql} LIMIT ? OFFSET ?",
            [*params, page_size, (page - 1) * page_size],
        )
    return QueryResult(
        items=rows,
        total=total,
        page=page,
        page_size=page_size,
        definitions=definitions,
        applied_filters={name: _serialize(value) for name, value in {**filters, "order": order}.items()},
    )


def _quadrant_select(columns: dict[str, str], entity: str, selected_counts: dict[str, str]) -> str:
    entity_id = "stock_code" if entity == "stock" else "industry_l2_name"
    entity_name = "stock_name" if entity == "stock" else "industry_l2_name"
    terms = [
        _alias(columns["report_period_end"], "report_period_end"),
        _alias(columns[entity_id], "entity_id"),
        _alias(columns[entity_name], "entity_name"),
    ]
    if entity == "stock":
        terms.extend((_alias(columns["stock_code"], "stock_code"), _alias(columns["stock_name"], "stock_name")))
    for name in (
        "industry_l2_name",
        "concept_tags",
        "quality_grade",
        *selected_counts.values(),
        "continuous_top10_product_count",
        "observable_flow_product_count",
        "added_observed_shares",
        "reduced_observed_shares",
        "entered_top10_current_shares",
        "exited_top10_previous_shares",
        "net_observed_shares_delta",
        "gross_observed_shares_delta",
        "net_observed_capital_flow_qfq",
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
        "recent_4_positive_period_count",
        "watch_pool_eligible",
        "watch_reason",
        "run_id",
        "schema_version",
        *V21_STOCK_PRESENTATION_COLUMNS,
        *V21_INDUSTRY_PRICE_COLUMNS,
    ):
        alias = next((friendly for friendly, canonical in selected_counts.items() if canonical == name), name)
        terms.append(_optional_alias(columns, name, alias))
    return ", ".join(terms)


def _append_quadrant_filters(
    where_parts: list[str],
    params: list[Any],
    columns: dict[str, str],
    *,
    relation: str,
    industry: str | None,
    concept: str | None,
    quality: str | None,
    min_fund_count: int,
    watch_pool: bool | None,
    holder_column: str,
) -> None:
    if industry is not None:
        where_parts.append(f"{_identifier(columns['industry_l2_name'])} = ?")
        params.append(industry)
    if concept is not None:
        if "concept_tags" in columns:
            where_parts.append(_concept_contains_sql(_identifier(columns["concept_tags"])))
        else:
            outer_name = relation.rsplit(".", 1)[-1]
            where_parts.append(
                f"""EXISTS (
                    SELECT 1 FROM {STOCK_QUADRANT} concept_stock
                    WHERE concept_stock.run_id = {outer_name}.run_id
                      AND concept_stock.schema_version = {outer_name}.schema_version
                      AND concept_stock.report_period_end = {outer_name}.report_period_end
                      AND concept_stock.industry_l2_name = {outer_name}.industry_l2_name
                      AND {_concept_contains_sql('concept_stock.concept_tags')}
                )"""
            )
        params.append(concept)
    if quality is not None:
        where_parts.append(f"{_identifier(columns['quality_grade'])} = ?")
        params.append(quality)
    if min_fund_count:
        where_parts.append(f"{_identifier(columns[holder_column])} >= ?")
        params.append(min_fund_count)
    if watch_pool is not None:
        where_parts.append(f"{_identifier(columns['watch_pool_eligible'])} = ?")
        params.append(watch_pool)


def _verify_release(connection: Any) -> Release:
    schema_columns = _columns(connection, "meta.schema_version")
    if "schema_version" not in schema_columns:
        raise PublishedDataError("meta.schema_version is missing schema_version")
    schema_rows = _fetch_dicts(
        connection,
        f"SELECT {_identifier(schema_columns['schema_version'])} AS schema_version FROM meta.schema_version",
        [],
    )
    versions = {str(row["schema_version"]) for row in schema_rows if row["schema_version"] is not None}
    if len(versions) != 1 or not versions.issubset(SUPPORTED_SCHEMA_VERSIONS):
        supported = ", ".join(sorted(SUPPORTED_SCHEMA_VERSIONS))
        raise PublishedDataError(f"Published database schema_version must be one of: {supported}")
    schema_version = next(iter(versions))

    manifest_columns = _columns(connection, "meta.run_manifest")
    for required in ("run_id", "status", "schema_version"):
        if required not in manifest_columns:
            raise PublishedDataError(f"meta.run_manifest is missing {required}")
    order_column = next(
        (
            manifest_columns[name]
            for name in ("published_at", "completed_at", "updated_at", "created_at", "run_id")
            if name in manifest_columns
        ),
        None,
    )
    if order_column is None:  # Kept for defensive completeness; run_id is required above.
        raise PublishedDataError("meta.run_manifest does not have a deterministic release order")
    manifest = _fetch_dicts(
        connection,
        "SELECT "
        f"{_identifier(manifest_columns['run_id'])} AS run_id, "
        f"{_identifier(manifest_columns['status'])} AS status, "
        f"{_identifier(manifest_columns['schema_version'])} AS schema_version "
        "FROM meta.run_manifest "
        f"ORDER BY {_identifier(order_column)} DESC LIMIT 1",
        [],
    )
    if not manifest:
        raise PublishedDataError("meta.run_manifest is empty")
    active = manifest[0]
    if active["status"] != "PASSED" or active["schema_version"] != schema_version:
        raise PublishedDataError(f"Latest manifest is not PASSED for schema version {schema_version}")
    if active["run_id"] in (None, ""):
        raise PublishedDataError("Latest manifest has no run_id")
    if schema_version == SCHEMA_VERSION:
        _require_v21_presentation_columns(connection)
    return Release(run_id=str(active["run_id"]), schema_version=schema_version, manifest_status="PASSED")


def _require_v21_presentation_columns(connection: Any) -> None:
    missing_by_relation: list[str] = []
    for relation, required in PUBLISHED_V21_PRESENTATION_COLUMNS.items():
        columns = _columns(connection, relation)
        missing = [name for name in required if name not in columns]
        if missing:
            missing_by_relation.append(f"{relation}: {', '.join(missing)}")
    if missing_by_relation:
        raise PublishedDataError(
            "Published 2.1.0 database is missing required presentation columns: " + "; ".join(missing_by_relation)
        )


def _require_columns(connection: Any, relation: str, required: tuple[str, ...]) -> dict[str, str]:
    columns = _columns(connection, relation)
    missing = [name for name in required if name not in columns]
    if missing:
        raise PublishedDataError(f"{relation} is missing contract columns: {', '.join(missing)}")
    return columns


from .dbutil import relation_columns as _db_relation_columns  # 8f: centralized in dbutil


def _columns(connection: Any, relation: str) -> dict[str, str]:
    try:
        return _db_relation_columns(connection, relation, raw=True)
    except Exception as exc:
        raise PublishedDataError(f"Required V2 relation is unavailable: {relation}") from exc


def _optional_columns(connection: Any, relation: str) -> dict[str, str]:
    try:
        return _db_relation_columns(connection, relation, raw=True)
    except Exception:
        if relation not in _OPTIONAL_MISSING_LOGGED:
            _OPTIONAL_MISSING_LOGGED.add(relation)
            logger.info("optional relation unavailable, returning no columns: %s", relation)
        return {}


_OPTIONAL_MISSING_LOGGED: set[str] = set()


def _published_scope(columns: dict[str, str], release: Release) -> tuple[list[str], list[Any]]:
    for name in ("run_id", "schema_version"):
        if name not in columns:
            raise PublishedDataError(f"Published relation is missing {name}")
    return (
        [
            f"{_identifier(columns['run_id'])} = ?",
            f"{_identifier(columns['schema_version'])} = ?",
        ],
        [release.run_id, release.schema_version],
    )


def _latest_period(
    connection: Any,
    relation: str,
    columns: dict[str, str],
    where_parts: list[str],
    params: list[Any],
) -> Any:
    row = _fetch_dicts(
        connection,
        f"SELECT MAX({_identifier(columns['report_period_end'])}) AS report_period_end "
        f"FROM {relation} WHERE {' AND '.join(where_parts)}",
        params,
    )
    return row[0]["report_period_end"] if row else None


def _count_rows(connection: Any, relation: str, where_sql: str, params: list[Any]) -> int:
    row = connection.execute(f"SELECT COUNT(*) FROM {relation} WHERE {where_sql}", params).fetchone()
    return int(row[0]) if row else 0


from .query_common import resolve_database_path as _qc_resolve_database_path  # 8h-2: centralized in query_common


def _database_path(config: Any) -> Path:
    def _schema_validator(resolved_config: Any) -> None:
        configured_schema = _config_value(resolved_config, "schema_version")
        if configured_schema is not None and configured_schema not in SUPPORTED_SCHEMA_VERSIONS:
            supported = ", ".join(sorted(SUPPORTED_SCHEMA_VERSIONS))
            raise PublishedDataError(f"Config schema_version must be one of: {supported}")

    return _qc_resolve_database_path(
        config,
        keys=("output_db", "database_path"),
        error_cls=PublishedDataError,
        missing_message="Config must provide output_db for the published V2 database",
        schema_validator=_schema_validator,
    )


from .query_common import config_value as _config_value  # 8h: centralized in query_common


from .query_common import parse_period_value as _qc_parse_period_value  # 8h-2: centralized in query_common


def _period_value(config: Any, value: str | date | None) -> date | None:
    value = _qc_parse_period_value(value, error_cls=QueryValidationError)
    if value is None:
        return None
    allowed = _config_value(config, "published_period_ends")
    if allowed is not None:
        allowed_dates = {item if isinstance(item, date) else date.fromisoformat(str(item)) for item in allowed}
        if value not in allowed_dates:
            raise QueryValidationError("period is not a published release period")
    elif value < date(2023, 3, 31) or value > date(2026, 3, 31) or (value.month, value.day) not in {
        (3, 31),
        (6, 30),
        (9, 30),
        (12, 31),
    }:
        raise QueryValidationError("period is outside the published 2023Q1 to 2026Q1 range")
    return value


def _choice(name: str, value: Any, allowed: set[str]) -> str:
    if not isinstance(value, str) or value not in allowed:
        raise QueryValidationError(f"{name} must be one of: {', '.join(sorted(allowed))}")
    return value


from .query_common import make_text_validator as _qc_make_text_validator  # 8h: centralized in query_common


def _text_filter(name: str, value: Any, *, max_length: int = 128, required: bool = False) -> str | None:
    return _qc_text_validator(name, value, max_length=max_length, required=required)


_qc_text_validator = _qc_make_text_validator(QueryValidationError, default_max_length=128)


def _quality_filter(value: Any) -> str | None:
    normalized = _text_filter("quality", value, max_length=64)
    if normalized is None or normalized.lower() == "all":
        return None
    normalized = normalized.upper()
    if normalized not in {"A", "B", "C", "D", "E"}:
        raise QueryValidationError("quality must be A, B, C, D, E, or all")
    return normalized


def _stock_code(value: Any) -> str:
    code = _text_filter("stock_code", value, max_length=32, required=True)
    if any(char not in "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789._-" for char in code):
        raise QueryValidationError("stock_code contains unsupported characters")
    return code.upper()


def _resolve_stock_code(
    connection: Any,
    relation: str,
    columns: dict[str, str],
    release: Release,
    stock_code: str,
) -> str:
    if not re.fullmatch(r"\d{6}", stock_code):
        return stock_code
    scope_parts, scope_params = _published_scope(columns, release)
    code_sql = f"UPPER(TRIM(CAST({_identifier(columns['stock_code'])} AS VARCHAR)))"
    matches = _fetch_dicts(
        connection,
        f"SELECT DISTINCT {code_sql} AS stock_code FROM {relation} "
        f"WHERE {' AND '.join(scope_parts)} AND split_part({code_sql}, '.', 1) = ? "
        "ORDER BY stock_code ASC",
        [*scope_params, stock_code],
    )
    if len(matches) > 1:
        raise QueryValidationError("stock_code matches multiple exchanges; include .SH, .SZ, or .BJ")
    return matches[0]["stock_code"] if matches else stock_code


from .query_common import minimum_count as _qc_minimum_count  # 8h: centralized in query_common


def _minimum_fund_count(value: Any) -> int:
    if value is None:
        return 0
    return _qc_minimum_count(value, error_cls=QueryValidationError, name="min_fund_count")


def _boolean_filter(name: str, value: Any) -> bool | None:
    if value is None:
        return None
    if not isinstance(value, bool):
        raise QueryValidationError(f"{name} must be true or false")
    return value


from .query_common import resolve_page as _qc_resolve_page  # 8h-2: centralized in query_common


def _pagination(config: Any, page: Any, page_size: Any, *, cap: int | None = None) -> tuple[int, int]:
    cap = cap or _config_value(config, "api_max_page_size") or MAX_PAGE_SIZE
    return _qc_resolve_page(page, page_size, cap=cap, validation_error=QueryValidationError, data_error=PublishedDataError)


def _quadrant_definitions(count_unit: str) -> dict[str, str]:
    count_label = "基金产品数" if count_unit == "product" else "基金份额代码数"
    definitions = {
        "count_unit": "计数口径：product 为基金产品，share 为基金份额代码",
        "holder_count": f"持有该标的的{count_label}",
        "add_count": f"前十大重仓股增加的{count_label}",
        "reduce_count": f"前十大重仓股减少的{count_label}",
        "entered_top10_count": f"进入前十大的{count_label}",
        "exited_top10_count": f"退出前十大的{count_label}",
        "x": "增加数量减减少数量",
        "y": "进入前十数量减退出前十数量，仅作披露范围变化的辅助指标",
        "net_observed_capital_flow_qfq": "连续两期均在前十大持仓的股数变化乘各基金公告日前复权价；新进和退出前十不计金额",
        "added_observed_shares": "连续两期均在前十大且增持的直接披露股数增量合计",
        "reduced_observed_shares": "连续两期均在前十大且减持的直接披露股数减量绝对值合计",
        "entered_top10_current_shares": "新进前十产品的当期披露持股数，仅表示边界规模，不等于实际买入量",
        "exited_top10_previous_shares": "退出前十产品的上期披露持股数，仅表示边界规模，不等于实际卖出量",
        "net_observed_shares_delta": "连续两期均在前十大产品的直接披露持股数净变化",
        "gross_observed_shares_delta": "连续两期均在前十大产品的直接披露持股数变化绝对值合计",
        "observable_flow_product_count": "具有可观测净增持金额的连续前十大基金产品数",
        "top10_disclosed_shares_pct_circulating_shares": "当前前十大披露持股数占最新公告日流通股本比例，不代表全部基金持股比例",
        "top10_disclosed_mv_pct_circ_mv": "前十大披露市值占流通市值比例，不代表总持股比例",
        "watch_pool_eligible": "是否满足观察池筛选条件",
        "net_breadth_product": "产品净广度；等于连续前十大增持产品数减减持产品数，兼容字段 x_product 保持不变",
        "gross_action_product": "连续仓位动作数；等于增持产品数与减持产品数之和，新进和退出前十单列",
        "breadth_strength": "产品净广度除以连续仓位动作数；分母为零时为空",
        "gross_observed_capital_flow_qfq": "连续前十大可观测资金流绝对值之和（前复权）；新进和退出前十不计入",
        "amount_strength": "可观测净增持金额除以可观测资金流绝对值之和；分母为零时为空",
        "migration_strength": "新进前十产品数减退出前十产品数，再除以两者之和；分母为零时为空",
        "positive_streak_quarters": "截至本报告期连续正向季度数",
        "positive_periods_latest4": "截至本报告期最近四个报告期内的正向期数",
        "observable_flow_coverage": "金额可观测产品数占连续前十大产品数的比例；分母为零时为空",
        "report_period_return_pct": "报告期末至上一个报告期末的前复权收益率；每端对应期末实际交易日，可使用直接收盘、下一开市日 pre_close 或可靠披露隐含价格，并使用共同锚点",
        "report_period_yoy_return_pct": "报告期末至上年同季度期末的前复权收益率，使用共同锚点",
        "announcement_interval_return_pct": "本期公告截面至上一报告期公告截面的前复权收益率，使用共同锚点",
        "report_period_price_trade_date": "报告期末当日或之前的最后实际交易日；不得以更早缓存交易日作为期末价格",
        "report_period_raw_close": "报告期价格交易日的原始收盘价",
        "report_period_qfq_close": "报告期价格交易日的前复权收盘价",
        "report_period_qfq_anchor_date": "报告期价格和收益使用的共同前复权锚定日",
        "report_period_price_source": "报告期价格来源",
        "report_period_price_null_reason": "报告期价格缺失原因；无法取得期末交易日收盘、紧邻下一开市日 pre_close 或可靠披露隐含价格时为 missing_exact_period_end_price",
        "price_observation_type": "报告期价格观测类型；直接收盘、下一开市日 pre_close 派生和披露隐含中位价必须区分",
        "price_is_derived": "报告期价格是否为派生值；2022Q4 pre_close 基线为 true",
        "holding_quality_grade": "持仓披露链路质量等级",
        "valuation_quality_grade": "价格、流通股本和估值分母质量等级",
        "analysis_ready_grade": "持仓质量与估值质量的保守综合等级；F10 核验状态不参与",
        "verification_status": "外部核验状态；F10 仅用于外部核验和质量标注，不覆盖权威持仓或迁移结果",
        "constituent_median_report_period_return_pct": "二级行业成分股报告期前复权收益率中位数",
        "disclosed_value_weighted_report_period_return_pct": "以上期基金前十大披露市值加权的二级行业报告期前复权收益率",
    }
    for metric in V21_KEY_METRICS:
        definitions[f"{metric}_qoq_delta"] = f"{metric} 相对紧邻前一报告期的变化值"
        definitions[f"{metric}_yoy_delta"] = f"{metric} 相对上年同季度报告期的变化值"
    return definitions


def _alias(column: str, alias: str) -> str:
    return f"{_identifier(column)} AS {_identifier(alias)}"


def _optional_alias(columns: dict[str, str], name: str, alias: str | None = None) -> str:
    alias = alias or name
    return _alias(columns[name], alias) if name in columns else f"NULL AS {_identifier(alias)}"


from .dbutil import quote_identifier as _identifier  # 8e: centralized in dbutil


from .query_common import concept_contains_sql as _concept_contains_sql  # 8h: centralized
from .query_common import fetch_dicts as _fetch_dicts, serialize_value as _serialize
