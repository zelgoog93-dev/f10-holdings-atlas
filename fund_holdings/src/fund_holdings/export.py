"""CSV serialization for the read-only fund-holdings API."""

from __future__ import annotations

import csv
from dataclasses import dataclass
from io import StringIO
import os
from pathlib import Path
from collections.abc import Mapping
from typing import Any
from uuid import uuid4

from .queries import DEFAULT_EXPORT_MAX_ROWS, QueryValidationError, _config_value, get_meta, get_quadrant


CSV_RELEASE_FIELDS = (
    ("release_status", "发布状态"),
    ("is_provisional", "是否暂定"),
    ("coverage_as_of", "覆盖截至"),
    ("source_count", "已确认源份额数"),
    ("share_universe_count", "份额代码全集数"),
    ("product_universe_count", "基金产品全集数"),
    ("confirmed_count", "已确认披露数"),
    ("confirmed_ratio", "已确认披露率"),
    ("disclosed_with_a_share_count", "含A股披露数"),
    ("disclosed_with_a_share_ratio", "含A股披露率"),
    ("not_available_count", "尚未披露数"),
    ("not_available_ratio", "尚未披露率"),
    ("failed_count", "抓取失败数"),
    ("failed_ratio", "抓取失败率"),
)


CSV_COLUMNS = (
    ("report_period_end", "报告期末"),
    ("entity", "对象类型"),
    ("entity_id", "对象代码"),
    ("entity_name", "对象名称"),
    ("industry_l2_name", "二级行业"),
    ("concept_tags", "概念标签"),
    ("quality_grade", "数据质量等级"),
    ("count_unit", "计数口径"),
    ("holder_count", "持有数量"),
    ("add_count", "增加数量"),
    ("reduce_count", "减少数量"),
    ("entered_top10_count", "进入前十数量"),
    ("exited_top10_count", "退出前十数量"),
    ("x", "连续前十大净增持数量"),
    ("y", "前十大净新进数量（辅助）"),
    ("continuous_top10_product_count", "连续前十大产品数"),
    ("observable_flow_product_count", "金额可观测产品数"),
    ("net_observed_capital_flow_qfq", "可观测净增持金额（前复权）"),
    ("net_breadth_product", "产品净广度"),
    ("gross_action_product", "连续仓位动作数"),
    ("breadth_strength", "广度强度"),
    ("gross_observed_capital_flow_qfq", "可观测资金流总额（前复权）"),
    ("amount_strength", "金额强度"),
    ("migration_strength", "迁移强度"),
    ("holder_product_count_qoq_delta", "持有产品数环比变动"),
    ("holder_product_count_yoy_delta", "持有产品数同比变动"),
    ("net_breadth_product_qoq_delta", "产品净广度环比变动"),
    ("net_breadth_product_yoy_delta", "产品净广度同比变动"),
    ("gross_action_product_qoq_delta", "连续仓位动作数环比变动"),
    ("gross_action_product_yoy_delta", "连续仓位动作数同比变动"),
    ("net_observed_capital_flow_qfq_qoq_delta", "可观测净增持金额环比变动（前复权）"),
    ("net_observed_capital_flow_qfq_yoy_delta", "可观测净增持金额同比变动（前复权）"),
    ("gross_observed_capital_flow_qfq_qoq_delta", "可观测资金流总额环比变动（前复权）"),
    ("gross_observed_capital_flow_qfq_yoy_delta", "可观测资金流总额同比变动（前复权）"),
    ("breadth_strength_qoq_delta", "广度强度环比变动"),
    ("breadth_strength_yoy_delta", "广度强度同比变动"),
    ("amount_strength_qoq_delta", "金额强度环比变动"),
    ("amount_strength_yoy_delta", "金额强度同比变动"),
    ("migration_strength_qoq_delta", "迁移强度环比变动"),
    ("migration_strength_yoy_delta", "迁移强度同比变动"),
    ("observable_flow_coverage", "可观测资金流覆盖率"),
    ("observable_flow_coverage_qoq_delta", "可观测资金流覆盖率环比变动"),
    ("observable_flow_coverage_yoy_delta", "可观测资金流覆盖率同比变动"),
    ("positive_streak_quarters", "连续正向季度数"),
    ("positive_periods_latest4", "近四期正向期数（v2.1）"),
    ("latest_announcement_date", "最新公告日"),
    ("price_trade_date", "价格交易日"),
    ("raw_close", "原始收盘价"),
    ("qfq_close", "前复权收盘价"),
    ("qfq_anchor_date", "前复权锚定日"),
    ("price_observation_type", "报告期价格观测类型"),
    ("price_is_derived", "报告期价格是否派生"),
    ("report_period_return_pct", "报告期环比收益率（前复权）"),
    ("report_period_yoy_return_pct", "报告期同比收益率（前复权）"),
    ("announcement_interval_return_pct", "公告截面环比收益率（前复权）"),
    ("constituent_median_report_period_return_pct", "行业成分股报告期收益率中位数（前复权）"),
    ("disclosed_value_weighted_report_period_return_pct", "行业披露市值加权报告期收益率（前复权）"),
    ("report_period_price_trade_date", "报告期价格交易日"),
    ("report_period_raw_close", "报告期原始收盘价"),
    ("report_period_qfq_close", "报告期前复权收盘价"),
    ("report_period_qfq_anchor_date", "报告期前复权锚定日"),
    ("report_period_price_source", "报告期价格来源"),
    ("report_period_price_null_reason", "报告期价格缺失原因（含 missing_exact_period_end_price）"),
    ("circulating_market_value", "流通市值"),
    ("top10_disclosed_shares", "前十大披露持股数"),
    ("top10_disclosed_market_value", "前十大披露市值"),
    ("top10_disclosed_shares_pct_circulating_shares", "前十大披露持股占流通股本比例"),
    ("top10_disclosed_mv_pct_circ_mv", "前十大披露市值占流通市值比例"),
    ("price_source", "价格来源"),
    ("holding_quality_grade", "持仓质量等级"),
    ("valuation_quality_grade", "估值质量等级"),
    ("analysis_ready_grade", "研究就绪等级"),
    ("verification_status", "外部核验状态"),
    ("recent_4_positive_period_count", "近四期正向次数"),
    ("watch_pool_eligible", "观察池候选"),
    ("watch_reason", "观察原因"),
)


@dataclass(frozen=True, slots=True)
class ExportResult:
    """In-memory CSV returned to the API without writing an output artifact."""

    content: bytes
    filename: str
    total: int
    definitions: dict[str, str]


def write_filtered_export(config: Any, **filters: Any) -> dict[str, Any]:
    """Atomically persist the CLI export under the configured export directory."""

    result = export_filtered(config, **filters)
    export_dir = Path(config.export_dir)
    export_dir.mkdir(parents=True, exist_ok=True)
    entity = filters.get("entity") or "stock"
    period = filters.get("period") or "latest"
    count_unit = filters.get("count_unit") or "product"
    filename = f"基金持仓筛选_{entity}_{period}_{count_unit}.csv"
    destination = export_dir / filename
    temporary = export_dir / f".{filename}.{uuid4().hex}.tmp"
    try:
        temporary.write_bytes(result.content)
        os.replace(temporary, destination)
    finally:
        temporary.unlink(missing_ok=True)
    return {
        "csv": str(destination),
        "rows": result.total,
        "bytes": len(result.content),
    }


def export_filtered(config: Any, **filters: Any) -> ExportResult:
    """Return the current filtered quadrant result as UTF-8 BOM CSV.

    CSV export intentionally reads the same V2 query helper as the API and
    never writes a file or accesses legacy tables.
    """

    max_rows = _config_value(config, "api_export_max_rows")
    max_rows = DEFAULT_EXPORT_MAX_ROWS if max_rows is None else max_rows
    if isinstance(max_rows, bool) or not isinstance(max_rows, int) or max_rows < 1:
        raise QueryValidationError("api_export_max_rows must be a positive integer")

    requested_entity = filters.get("entity") or "stock"
    requested_count_unit = filters.get("count_unit") or "product"
    filters.pop("page", None)
    filters["page"] = 1
    filters["page_size"] = max_rows
    result = get_quadrant(config, _page_size_cap=max_rows, **filters)
    if result.total > max_rows:
        raise QueryValidationError(f"export is limited to {max_rows} rows; narrow the filters")

    output = StringIO(newline="")
    writer = csv.DictWriter(
        output,
        fieldnames=[header for _, header in CSV_COLUMNS],
        extrasaction="ignore",
        lineterminator="\n",
    )
    writer.writeheader()
    for item in result.items:
        row = {header: _csv_value(item.get(field)) for field, header in CSV_COLUMNS}
        row["对象类型"] = "股票" if requested_entity == "stock" else "二级行业"
        row["计数口径"] = "基金产品" if requested_count_unit == "product" else "基金份额代码"
        writer.writerow(row)
    content = csv_with_release_metadata(
        output.getvalue().encode("utf-8-sig"),
        get_meta(config),
    )
    return ExportResult(
        content=content,
        filename="基金持仓筛选.csv",
        total=result.total,
        definitions=result.definitions,
    )


def _csv_value(value: Any) -> Any:
    if value is None:
        return ""
    if isinstance(value, (list, tuple)):
        return "；".join(str(item) for item in value)
    return value


def resolved_release_metadata(metadata: Mapping[str, Any]) -> dict[str, Any]:
    """Return the release fields that must travel with every detached export."""

    values = {field: metadata.get(field) for field, _ in CSV_RELEASE_FIELDS}
    if values["source_count"] is None:
        values["source_count"] = metadata.get("confirmed_count")
    return values


def csv_with_release_metadata(content: bytes, metadata: Mapping[str, Any]) -> bytes:
    """Prepend release and coverage columns to a UTF-8 BOM CSV payload."""

    source = StringIO(content.decode("utf-8-sig"), newline="")
    reader = csv.DictReader(source)
    release_headers = [header for _, header in CSV_RELEASE_FIELDS]
    original_fields = [field for field in (reader.fieldnames or []) if field not in release_headers]
    output = StringIO(newline="")
    writer = csv.DictWriter(output, fieldnames=[*release_headers, *original_fields], lineterminator="\n")
    writer.writeheader()
    values = resolved_release_metadata(metadata)
    release_values = {
        header: _csv_metadata_value(values[field]) for field, header in CSV_RELEASE_FIELDS
    }
    for row in reader:
        writer.writerow({**release_values, **row})
    return output.getvalue().encode("utf-8-sig")


def _csv_metadata_value(value: Any) -> Any:
    if value is None:
        return ""
    if isinstance(value, bool):
        return str(value).lower()
    return value
