from __future__ import annotations

import html
import json
from dataclasses import dataclass
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence

import duckdb

from .export import CSV_RELEASE_FIELDS, resolved_release_metadata
from .queries import PUBLISHED_V21_PRESENTATION_COLUMNS, SCHEMA_VERSION, SUPPORTED_SCHEMA_VERSIONS, get_meta

MAX_PERIOD = date(2026, 3, 31)


@dataclass(frozen=True)
class ReportArtifacts:
    markdown: Path
    html: Path
    stock_csv: Path
    stock_parquet: Path
    industry_csv: Path
    industry_parquet: Path
    metadata: Path

    def as_dict(self) -> dict[str, str]:
        return {key: str(value) for key, value in self.__dict__.items()}


def _nested_value(value: Any, dotted_name: str) -> Any:
    current = value
    for part in dotted_name.split("."):
        if isinstance(current, Mapping):
            current = current.get(part)
        else:
            current = getattr(current, part, None)
        if current is None:
            return None
    return current


def _resolve_path(config: Any, explicit: Path | str | None, names: Sequence[str]) -> Path:
    if explicit is not None:
        return Path(explicit).expanduser().resolve()
    for name in names:
        candidate = _nested_value(config, name)
        if candidate:
            return Path(candidate).expanduser().resolve()
    raise ValueError(f"missing configured path; tried: {', '.join(names)}")


def _rows(conn: duckdb.DuckDBPyConnection, sql: str, params: Sequence[Any] = ()) -> list[dict[str, Any]]:
    cursor = conn.execute(sql, params)
    names = [item[0] for item in cursor.description]
    return [dict(zip(names, row, strict=True)) for row in cursor.fetchall()]


from .dbutil import relation_columns as _db_relation_columns, relation_exists as _db_relation_exists  # 8f: centralized in dbutil


def _table_exists(conn: duckdb.DuckDBPyConnection, schema: str, table: str) -> bool:
    return _db_relation_exists(conn, f"{schema}.{table}")


def _relation_columns(conn: duckdb.DuckDBPyConnection, relation: str) -> set[str]:
    return set(_db_relation_columns(conn, relation, raw=True))


def _require_v21_presentation_columns(conn: duckdb.DuckDBPyConnection) -> None:
    missing_by_relation: list[str] = []
    for relation, required in PUBLISHED_V21_PRESENTATION_COLUMNS.items():
        columns = _relation_columns(conn, relation)
        missing = [name for name in required if name not in columns]
        if missing:
            missing_by_relation.append(f"{relation}: {', '.join(missing)}")
    if missing_by_relation:
        raise RuntimeError("published 2.1.0 warehouse is missing presentation columns: " + "; ".join(missing_by_relation))


def _latest_manifest(conn: duckdb.DuckDBPyConnection) -> dict[str, Any]:
    if not _table_exists(conn, "meta", "run_manifest"):
        raise RuntimeError("meta.run_manifest is missing")
    manifests = _rows(conn, "SELECT * FROM meta.run_manifest")
    if not manifests:
        raise RuntimeError("meta.run_manifest is empty")

    def sort_key(row: Mapping[str, Any]) -> str:
        for name in ("completed_at", "finished_at_utc", "created_at_utc", "started_at", "started_at_utc", "run_id"):
            if row.get(name) is not None:
                return str(row[name])
        return ""

    manifest = max(manifests, key=sort_key)
    if str(manifest.get("status", "")).upper() != "PASSED":
        raise RuntimeError(f"warehouse is not published: manifest.status={manifest.get('status')!r}")
    version = str(manifest.get("schema_version", ""))
    if version not in SUPPORTED_SCHEMA_VERSIONS:
        raise RuntimeError(f"unsupported schema version: {version!r}")
    if version == SCHEMA_VERSION:
        _require_v21_presentation_columns(conn)
    return manifest


def _period_label(value: date) -> str:
    quarter = ((value.month - 1) // 3) + 1
    return f"{value.year}Q{quarter}"


def _configured_max_period(config: Any) -> date:
    value = _nested_value(config, "max_period_end") or _nested_value(config, "release.max_period_end")
    if value is None:
        return MAX_PERIOD
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    try:
        return date.fromisoformat(str(value))
    except ValueError as exc:
        raise ValueError(f"invalid configured max_period_end: {value!r}") from exc


def _release_title_suffix(release_status: str, is_provisional: bool) -> str:
    if not is_provisional:
        return ""
    if release_status == "QUARTERLY_COMPLETE":
        return "（季度前十大封印）"
    return "（部分披露暂定）"


def _release_boundary_notice(release_meta: Mapping[str, Any], label: str) -> str:
    status = str(release_meta.get("release_status") or "INTERIM_COMPLETE").upper()
    if not bool(release_meta.get("is_provisional")):
        return "当前发布已通过本版本既定数据口径和审计门禁。"

    confirmed = int(release_meta.get("confirmed_count") or 0)
    universe = int(release_meta.get("share_universe_count") or 0)
    ratio = float(release_meta.get("confirmed_ratio") or 0.0)
    as_of = release_meta.get("coverage_as_of") or "-"
    if bool(release_meta.get("exit_interpretation_enabled")):
        boundary = "季度前十大披露已封印，可解释前十大退出；半年报完整持仓仍待单独封印。"
    else:
        boundary = "尚未披露的基金不得生成退出动作，当前退出字段不具备全市场解释力。"
    return (
        f"{label} 为 {status} 暂定发布：截至 {as_of}，已确认披露份额 "
        f"{confirmed:,}/{universe:,}（{ratio * 100:.2f}%）。{boundary}"
    )


def _fmt(value: Any, *, percent: bool = False) -> str:
    if value is None:
        return "-"
    if isinstance(value, bool):
        return "是" if value else "否"
    if isinstance(value, (date, datetime)):
        return value.strftime("%Y-%m-%d")
    if isinstance(value, float):
        if percent:
            return f"{value * 100:.4f}%"
        if abs(value) >= 100_000_000:
            return f"{value / 100_000_000:.2f}亿"
        if abs(value) >= 10_000:
            return f"{value / 10_000:.2f}万"
        return f"{value:,.4f}".rstrip("0").rstrip(".")
    if isinstance(value, int):
        return f"{value:,}"
    return str(value).replace("\n", " ").strip() or "-"


def _delta_label(row: Mapping[str, Any], field: str) -> str:
    return f"QoQ {_fmt(row.get(f'{field}_qoq_delta'))}；YoY {_fmt(row.get(f'{field}_yoy_delta'))}"


def _net_breadth_value(row: Mapping[str, Any]) -> Any:
    value = row.get("net_breadth_product")
    return row.get("x_product") if value is None else value


def _strength_label(row: Mapping[str, Any]) -> str:
    return (
        f"广度 {_fmt(row.get('breadth_strength'), percent=True)}；"
        f"金额 {_fmt(row.get('amount_strength'), percent=True)}；"
        f"迁移 {_fmt(row.get('migration_strength'), percent=True)}"
    )


def _return_label(row: Mapping[str, Any]) -> str:
    return (
        f"环比 {_fmt(row.get('report_period_return_pct'), percent=True)}；"
        f"同比 {_fmt(row.get('report_period_yoy_return_pct'), percent=True)}；"
        f"公告间 {_fmt(row.get('announcement_interval_return_pct'), percent=True)}"
    )


def _industry_return_label(row: Mapping[str, Any]) -> str:
    return (
        f"中位数 {_fmt(row.get('constituent_median_report_period_return_pct'), percent=True)}；"
        f"披露市值加权 {_fmt(row.get('disclosed_value_weighted_report_period_return_pct'), percent=True)}"
    )


def _price_provenance_label(row: Mapping[str, Any]) -> str:
    if row.get("report_period_price_trade_date") is None:
        return (
            "无报告期有效价格；"
            f"公告 {_fmt(row.get('price_trade_date'))} / QFQ {_fmt(row.get('qfq_close'))}"
            "（公告日价格不可作为期末价格）"
        )
    period = (
        f"期末 {_fmt(row.get('report_period_price_trade_date'))} / "
        f"QFQ {_fmt(row.get('report_period_qfq_close'))} / "
        f"{_fmt(row.get('price_observation_type'))} / "
        f"派生 {_fmt(row.get('price_is_derived'))}"
    )
    source = (
        f"来源 {_fmt(row.get('report_period_price_source'))} / "
        f"缺失 {_fmt(row.get('report_period_price_null_reason'))}"
    )
    return f"{period}；{source}"


def _analysis_quality_label(row: Mapping[str, Any]) -> str:
    compatibility_grade = row.get("quality_grade")
    return (
        f"持仓 {_fmt(row.get('holding_quality_grade') or compatibility_grade)}；"
        f"估值 {_fmt(row.get('valuation_quality_grade') or compatibility_grade)}；"
        f"就绪 {_fmt(row.get('analysis_ready_grade') or compatibility_grade)}；"
        f"核验 {_fmt(row.get('verification_status'))}"
    )


WATCH_REASON_LABELS = {
    "quality_grade_ok": "质量为 A/B",
    "quality_grade_not_A_or_B": "质量非 A/B",
    "x_product_ok": "净增持为正",
    "x_product_not_positive": "净增持未转正",
    "y_product_ok": "净新进为正",
    "y_product_not_positive": "净新进未转正",
    "net_observed_capital_flow_qfq_ok": "可观测净增持金额为正",
    "net_observed_capital_flow_qfq_not_positive": "可观测净增持金额未转正",
    "holder_product_count_ok": "持有产品数不少于 5",
    "holder_product_count_below_5": "持有产品数少于 5",
    "recent_4_positive_period_count_ok": "近四期至少三期正向",
    "recent_4_positive_period_count_below_3": "近四期正向不足三期",
}


def _watch_reason_cn(value: Any) -> str:
    tokens = [token.strip() for token in str(value or "").replace("；", ";").split(";") if token.strip()]
    if not tokens:
        return "-"
    return "；".join(WATCH_REASON_LABELS.get(token, token) for token in tokens)


def _markdown_table(headers: Sequence[str], rows: Iterable[Sequence[Any]]) -> str:
    def cell(value: Any) -> str:
        return _fmt(value).replace("|", "\\|")

    lines = ["| " + " | ".join(headers) + " |", "| " + " | ".join("---" for _ in headers) + " |"]
    lines.extend("| " + " | ".join(cell(value) for value in row) + " |" for row in rows)
    return "\n".join(lines)


def _html_table(headers: Sequence[str], rows: Iterable[Sequence[Any]]) -> str:
    head = "".join(f"<th>{html.escape(header)}</th>" for header in headers)
    body = "".join(
        "<tr>" + "".join(f"<td>{html.escape(_fmt(value))}</td>" for value in row) + "</tr>"
        for row in rows
    )
    return f"<div class=\"table-wrap\"><table><thead><tr>{head}</tr></thead><tbody>{body}</tbody></table></div>"


def _copy_query(conn: duckdb.DuckDBPyConnection, sql: str, path: Path, kind: str) -> None:
    quoted = str(path).replace("'", "''")
    if kind == "csv":
        conn.execute(f"COPY ({sql}) TO '{quoted}' (FORMAT CSV, HEADER, DELIMITER ',')")
    elif kind == "parquet":
        conn.execute(f"COPY ({sql}) TO '{quoted}' (FORMAT PARQUET, COMPRESSION ZSTD)")
    else:
        raise ValueError(f"unsupported export kind: {kind}")


STOCK_EXPORT_FIELDS = (
    ("report_period_end", "报告期末"),
    ("stock_code", "股票代码"),
    ("stock_name", "股票名称"),
    ("industry_l2_name", "二级行业"),
    ("concept_tags", "概念板块"),
    ("quality_grade", "质量等级"),
    ("holding_quality_grade", "持仓质量等级"),
    ("valuation_quality_grade", "估值质量等级"),
    ("analysis_ready_grade", "研究就绪等级"),
    ("verification_status", "外部核验状态"),
    ("holder_product_count", "持有产品数"),
    ("add_product_count", "增持产品数"),
    ("reduce_product_count", "减持产品数"),
    ("entered_top10_product_count", "新进前十产品数"),
    ("exited_top10_product_count", "退出前十产品数"),
    ("x_product", "连续前十净增持产品数（兼容）"),
    ("y_product", "前十净新进产品数（兼容）"),
    ("net_breadth_product", "产品净广度"),
    ("gross_action_product", "连续仓位动作数"),
    ("breadth_strength", "广度强度"),
    ("gross_observed_capital_flow_qfq", "可观测资金流总额_前复权"),
    ("amount_strength", "金额强度"),
    ("migration_strength", "迁移强度"),
    ("holder_product_count_qoq_delta", "持有产品数环比变动"),
    ("holder_product_count_yoy_delta", "持有产品数同比变动"),
    ("net_breadth_product_qoq_delta", "产品净广度环比变动"),
    ("net_breadth_product_yoy_delta", "产品净广度同比变动"),
    ("gross_action_product_qoq_delta", "连续仓位动作数环比变动"),
    ("gross_action_product_yoy_delta", "连续仓位动作数同比变动"),
    ("net_observed_capital_flow_qfq_qoq_delta", "可观测净增持金额环比变动_前复权"),
    ("net_observed_capital_flow_qfq_yoy_delta", "可观测净增持金额同比变动_前复权"),
    ("gross_observed_capital_flow_qfq_qoq_delta", "可观测资金流总额环比变动_前复权"),
    ("gross_observed_capital_flow_qfq_yoy_delta", "可观测资金流总额同比变动_前复权"),
    ("breadth_strength_qoq_delta", "广度强度环比变动"),
    ("breadth_strength_yoy_delta", "广度强度同比变动"),
    ("amount_strength_qoq_delta", "金额强度环比变动"),
    ("amount_strength_yoy_delta", "金额强度同比变动"),
    ("migration_strength_qoq_delta", "迁移强度环比变动"),
    ("migration_strength_yoy_delta", "迁移强度同比变动"),
    ("observable_flow_coverage", "可观测资金流覆盖率"),
    ("observable_flow_coverage_qoq_delta", "可观测资金流覆盖率环比变动"),
    ("observable_flow_coverage_yoy_delta", "可观测资金流覆盖率同比变动"),
    ("continuous_top10_product_count", "连续前十产品数"),
    ("observable_flow_product_count", "金额可观测产品数"),
    ("net_observed_capital_flow_qfq", "可观测净增持金额_前复权"),
    ("positive_streak_quarters", "连续正向季度数"),
    ("positive_periods_latest4", "近四期正向期数（v2.1）"),
    ("recent_4_positive_period_count", "近四期正向期数（兼容）"),
    ("holder_share_count", "持有份额代码数"),
    ("x_share", "连续前十净增持份额数"),
    ("y_share", "前十净新进份额数"),
    ("latest_announcement_date", "最晚公告日"),
    ("price_trade_date", "公告日价格交易日"),
    ("raw_close", "公告日原始收盘价"),
    ("qfq_close", "公告日前复权收盘价"),
    ("qfq_anchor_date", "公告日前复权锚定日"),
    ("price_source", "公告日价格来源"),
    ("price_observation_type", "报告期价格观测类型"),
    ("price_is_derived", "报告期价格是否派生"),
    ("price_null_reason", "公告日价格缺失原因"),
    ("report_period_return_pct", "报告期环比收益率_前复权"),
    ("report_period_yoy_return_pct", "报告期同比收益率_前复权"),
    ("announcement_interval_return_pct", "公告截面环比收益率_前复权"),
    ("constituent_median_report_period_return_pct", "行业成分股报告期收益率中位数_前复权"),
    ("disclosed_value_weighted_report_period_return_pct", "行业披露市值加权报告期收益率_前复权"),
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
    ("watch_pool_eligible", "观察池入选"),
    ("watch_reason", "入选原因"),
    ("run_id", "运行批次"),
    ("schema_version", "数据契约版本"),
)

INDUSTRY_EXPORT_FIELDS = tuple(
    field
    for field in STOCK_EXPORT_FIELDS
    if field[0]
    not in {
        "stock_code",
        "stock_name",
        "concept_tags",
        "price_trade_date",
        "raw_close",
        "qfq_close",
        "qfq_anchor_date",
        "price_source",
        "price_observation_type",
        "price_is_derived",
        "price_null_reason",
        "report_period_return_pct",
        "report_period_yoy_return_pct",
        "announcement_interval_return_pct",
        "report_period_price_trade_date",
        "report_period_raw_close",
        "report_period_qfq_close",
        "report_period_qfq_anchor_date",
        "report_period_price_source",
        "report_period_price_null_reason",
        "top10_disclosed_shares",
        "top10_disclosed_shares_pct_circulating_shares",
    }
)


from .dbutil import quote_identifier as _identifier, sql_value_literal as _sql_literal  # 8d/8e: centralized in dbutil


def _export_projection(columns: set[str], fields: Sequence[tuple[str, str]]) -> str:
    projections = []
    for field, header in fields:
        expression = _identifier(field) if field in columns else "CAST(NULL AS VARCHAR)"
        projections.append(f"{expression} AS {_identifier(header)}")
    return ",\n            ".join(projections)


def _release_export_projection(release_meta: Mapping[str, Any]) -> str:
    values = resolved_release_metadata(release_meta)
    return ",\n            ".join(
        f"{_sql_literal(values[field])} AS {_identifier(header)}"
        for field, header in CSV_RELEASE_FIELDS
    )


def _canonical_stock_export_sql(
    period: date,
    columns: set[str],
    release_meta: Mapping[str, Any],
) -> str:
    return f"""
        SELECT
            {_release_export_projection(release_meta)},
            {_export_projection(columns, STOCK_EXPORT_FIELDS)}
        FROM presentation.stock_quadrant
        WHERE report_period_end = DATE '{period.isoformat()}'
        ORDER BY watch_pool_eligible DESC, x_product DESC, net_observed_capital_flow_qfq DESC NULLS LAST,
                 holder_product_count DESC, stock_code
    """


def _canonical_industry_export_sql(
    period: date,
    columns: set[str],
    release_meta: Mapping[str, Any],
) -> str:
    return f"""
        SELECT
            {_release_export_projection(release_meta)},
            {_export_projection(columns, INDUSTRY_EXPORT_FIELDS)}
        FROM presentation.industry_quadrant
        WHERE report_period_end = DATE '{period.isoformat()}'
        ORDER BY watch_pool_eligible DESC, x_product DESC, net_observed_capital_flow_qfq DESC NULLS LAST,
                 holder_product_count DESC, industry_l2_name
    """


def _render_html(
    *,
    title: str,
    generated_at: str,
    summary: Sequence[str],
    stock_rows: Sequence[Mapping[str, Any]],
    industry_rows: Sequence[Mapping[str, Any]],
    quality_rows: Sequence[Mapping[str, Any]],
    manifest: Mapping[str, Any],
    schema_version: str,
    release_meta: Mapping[str, Any],
    boundary_notice: str,
) -> str:
    stock_table = _html_table(
        [
            "股票",
            "二级行业",
            "当前净广度",
            "净广度 QoQ/YoY",
            "当前净金额",
            "净金额 QoQ/YoY",
            "强度",
            "收益率",
            "价格与溯源",
            "分析质量",
            "入选原因",
        ],
        (
            (
                f"{row['stock_code']} {row['stock_name']}",
                row.get("industry_l2_name"),
                _net_breadth_value(row),
                _delta_label(row, "net_breadth_product"),
                _fmt(row.get("net_observed_capital_flow_qfq")),
                _delta_label(row, "net_observed_capital_flow_qfq"),
                _strength_label(row),
                _return_label(row),
                _price_provenance_label(row),
                _analysis_quality_label(row),
                _watch_reason_cn(row.get("watch_reason")),
            )
            for row in stock_rows
        ),
    )
    industry_table = _html_table(
        ["二级行业", "当前净广度", "净广度 QoQ/YoY", "当前净金额", "净金额 QoQ/YoY", "强度", "行业价格", "可观测覆盖", "连续正向", "分析质量", "入选原因"],
        (
            (
                row.get("industry_l2_name"),
                _net_breadth_value(row),
                _delta_label(row, "net_breadth_product"),
                _fmt(row.get("net_observed_capital_flow_qfq")),
                _delta_label(row, "net_observed_capital_flow_qfq"),
                _strength_label(row),
                _industry_return_label(row),
                _fmt(row.get("observable_flow_coverage"), percent=True),
                f"连续 {_fmt(row.get('positive_streak_quarters'))}；近四期 {_fmt(row.get('positive_periods_latest4'))}",
                _analysis_quality_label(row),
                _watch_reason_cn(row.get("watch_reason")),
            )
            for row in industry_rows
        ),
    )
    quality_table = _html_table(
        ["检查项", "状态", "实际值", "期望值", "说明"],
        (
            (
                row.get("check_name"),
                row.get("status"),
                row.get("metric_value"),
                row.get("expected_value"),
                row.get("details") or row.get("details_json"),
            )
            for row in quality_rows
        ),
    )
    summary_html = "".join(f"<li>{html.escape(item)}</li>" for item in summary)
    run_id = html.escape(str(manifest.get("run_id", "-")))
    release_status = html.escape(str(release_meta.get("release_status") or "INTERIM_COMPLETE"))
    return f"""<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>{html.escape(title)}</title>
<style>
:root {{ color-scheme: light; --ink:#17202a; --muted:#667085; --line:#d8dee8; --paper:#fff; --band:#f4f7fa; --good:#177245; --bad:#b42318; --accent:#1769aa; }}
* {{ box-sizing:border-box; }}
body {{ margin:0; color:var(--ink); background:#e9edf2; font:14px/1.65 "Segoe UI","Microsoft YaHei",sans-serif; letter-spacing:0; }}
main {{ width:min(1120px,calc(100% - 32px)); margin:24px auto; background:var(--paper); border:1px solid var(--line); }}
header,section {{ padding:24px 28px; border-bottom:1px solid var(--line); }}
header {{ background:var(--band); }}
h1 {{ margin:0 0 6px; font-size:28px; font-weight:700; }}
h2 {{ margin:0 0 14px; font-size:19px; }}
p,ul {{ margin:8px 0; }}
.meta {{ color:var(--muted); }}
.notice {{ border-left:4px solid var(--accent); padding:10px 12px; background:#eef6fc; }}
.table-wrap {{ overflow:auto; border:1px solid var(--line); }}
table {{ border-collapse:collapse; width:100%; min-width:760px; }}
th,td {{ padding:8px 10px; border-bottom:1px solid var(--line); text-align:left; vertical-align:top; white-space:nowrap; }}
th {{ background:var(--band); font-size:12px; }}
td:last-child {{ white-space:normal; min-width:220px; }}
code {{ font-family:Consolas,monospace; }}
@media (max-width:640px) {{ main {{ width:100%; margin:0; border:0; }} header,section {{ padding:18px 16px; }} h1 {{ font-size:22px; }} }}
@media print {{ body {{ background:#fff; }} main {{ width:100%; margin:0; border:0; }} }}
</style>
</head>
<body><main>
<header><h1>{html.escape(title)}</h1><div class="meta">生成时间：{html.escape(generated_at)}　运行批次：<code>{run_id}</code>　契约：{html.escape(schema_version)}　发布状态：<code>{release_status}</code></div></header>
<section><h2>发布边界</h2><div class="notice">{html.escape(boundary_notice)}</div></section>
<section><h2>结论摘要</h2><ul>{summary_html}</ul></section>
<section><h2>口径与使用边界</h2><div class="notice">当前净广度、QoQ、YoY 和强度均以产品口径计算。可观测金额及其强度仅使用连续前十大持仓，新进/退出前十不估算金额。报告期价格对应期末当日或之前的最后实际交易日，可来自直接收盘、紧邻下一开市日的 pre_close，或多份基金披露市值/股数的稳健中位数；较早缓存交易日无效，缺失时标记 missing_exact_period_end_price。所有派生价格均显式标注来源。</div></section>
<section><h2>个股观察池</h2><p>仅列质量 A/B、X 与可观测净增持金额同为正、持有产品数不少于 5、近四期至少三期正向的标的；逐项原因来自确定性规则，不使用黑盒评分。</p>{stock_table}</section>
<section><h2>二级行业发散</h2><p>行业动作先在“基金产品 × 二级行业”粒度分类，每个产品在一个行业每期只计一次。</p>{industry_table}</section>
<section><h2>数据质量</h2><p>F10 仅用于外部核验和质量标注，不能覆盖基金持仓、迁移动作、资金流或价格的权威计算；被排除的标定批次以发布配置 [f10] 显式声明为准，不进入权威结果。</p>{quality_table}</section>
<section><h2>研究提示</h2><p>本报告是披露数据筛选工具，不构成买卖建议。对入选标的还需结合流动性、估值、业绩与公告后的价格变化进行二次判断。</p></section>
</main></body></html>"""


def build_report(
    config: Any = None,
    *,
    db_path: Path | str | None = None,
    report_dir: Path | str | None = None,
) -> dict[str, str]:
    warehouse = _resolve_path(
        config,
        db_path,
        ("output_db", "paths.output_db", "paths.warehouse", "warehouse.output_db"),
    )
    output = _resolve_path(
        config,
        report_dir,
        ("report_dir", "paths.report_dir", "paths.reports", "output.report_dir"),
    )
    if not warehouse.is_file():
        raise FileNotFoundError(warehouse)
    output.mkdir(parents=True, exist_ok=True)

    query_config: dict[str, Any] = {"output_db": warehouse}
    configured_schema = _nested_value(config, "schema_version") or _nested_value(config, "project.schema_version")
    if configured_schema:
        query_config["schema_version"] = str(configured_schema)
    release_meta = get_meta(query_config)
    expected_max_period = _configured_max_period(config)

    generated = datetime.now(timezone.utc).replace(microsecond=0).isoformat()
    with duckdb.connect(str(warehouse), read_only=True) as conn:
        manifest = _latest_manifest(conn)
        schema_version = str(manifest["schema_version"])
        stock_columns = _relation_columns(conn, "presentation.stock_quadrant")
        industry_columns = _relation_columns(conn, "presentation.industry_quadrant")
        latest_period = conn.execute("SELECT max(report_period_end) FROM presentation.stock_quadrant").fetchone()[0]
        if latest_period is None or latest_period > expected_max_period:
            raise RuntimeError(f"invalid latest report period: {latest_period!r}")
        if latest_period != expected_max_period:
            raise RuntimeError(f"expected latest period {expected_max_period}, got {latest_period}")
        metadata_max_period = release_meta.get("max_period_end")
        if metadata_max_period and date.fromisoformat(str(metadata_max_period)) != latest_period:
            raise RuntimeError(
                f"release metadata max period {metadata_max_period} does not match presentation {latest_period}"
            )

        totals = _rows(
            conn,
            """
            SELECT count(*) AS stock_count,
                   count(*) FILTER (WHERE holder_product_count > 0) AS current_holder_stock_count,
                   count(*) FILTER (WHERE holder_product_count = 0) AS exit_only_stock_count,
                   sum(holder_product_count) AS holder_product_stock_count,
                   sum(add_product_count) AS add_count,
                   sum(reduce_product_count) AS reduce_count,
                   sum(entered_top10_product_count) AS entered_count,
                   sum(exited_top10_product_count) AS exited_count,
                   sum(net_observed_capital_flow_qfq) AS net_observed_capital_flow_qfq,
                   count(*) FILTER (WHERE net_observed_capital_flow_qfq IS NOT NULL) AS observable_flow_stock_count,
                   count(*) FILTER (WHERE x_product > 0 AND coalesce(net_observed_capital_flow_qfq, 0) > 0) AS positive_quadrant_count,
                   count(*) FILTER (WHERE watch_pool_eligible) AS watch_pool_count,
                   count(*) FILTER (WHERE holder_product_count > 0 AND qfq_close IS NOT NULL) AS qfq_covered_count,
                   count(*) FILTER (WHERE holder_product_count > 0 AND circulating_market_value IS NOT NULL AND circulating_market_value > 0) AS denominator_covered_count
            FROM presentation.stock_quadrant
            WHERE report_period_end = ?
            """,
            [latest_period],
        )[0]
        product_totals = _rows(
            conn,
            """
            SELECT
                (SELECT count(DISTINCT product_id)
                 FROM core.fact_product_stock_disclosure WHERE report_period_end = ?) AS product_count,
                (SELECT count(DISTINCT fund_share_code)
                 FROM core.fact_share_stock_disclosure WHERE report_period_end = ?) AS share_code_count,
                (SELECT sum(market_value)
                 FROM core.fact_product_stock_disclosure WHERE report_period_end = ?) AS product_market_value,
                (SELECT sum(market_value)
                 FROM core.fact_share_stock_disclosure WHERE report_period_end = ?) AS share_market_value
            """,
            [latest_period, latest_period, latest_period, latest_period],
        )[0]
        stock_rows = _rows(
            conn,
            """
            SELECT *
            FROM presentation.stock_quadrant
            WHERE report_period_end = ? AND watch_pool_eligible
            ORDER BY x_product DESC, net_observed_capital_flow_qfq DESC NULLS LAST,
                     holder_product_count DESC, stock_code
            LIMIT 30
            """,
            [latest_period],
        )
        industry_rows = _rows(
            conn,
            """
            SELECT *
            FROM presentation.industry_quadrant
            WHERE report_period_end = ?
            ORDER BY watch_pool_eligible DESC, x_product DESC, net_observed_capital_flow_qfq DESC NULLS LAST,
                     holder_product_count DESC, industry_l2_name
            LIMIT 30
            """,
            [latest_period],
        )
        quality_rows = _rows(
            conn,
            """
            SELECT *
            FROM audit.quality_check
            WHERE audit_level IN ('publication', 'hard_prepublication', 'source_metadata')
            QUALIFY row_number() OVER (
                PARTITION BY check_name
                ORDER BY CASE audit_level
                    WHEN 'publication' THEN 1
                    WHEN 'hard_prepublication' THEN 2
                    ELSE 3
                END
            ) = 1
            ORDER BY status DESC, check_name
            """,
        )

        label = _period_label(latest_period)
        stock_sql = _canonical_stock_export_sql(latest_period, stock_columns, release_meta)
        industry_sql = _canonical_industry_export_sql(latest_period, industry_columns, release_meta)
        stock_csv = output / f"{label}_个股四象限.csv"
        stock_parquet = output / f"{label}_个股四象限.parquet"
        industry_csv = output / f"{label}_二级行业四象限.csv"
        industry_parquet = output / f"{label}_二级行业四象限.parquet"
        _copy_query(conn, stock_sql, stock_csv, "csv")
        _copy_query(conn, stock_sql, stock_parquet, "parquet")
        _copy_query(conn, industry_sql, industry_csv, "csv")
        _copy_query(conn, industry_sql, industry_parquet, "parquet")

    stock_count = int(totals.get("stock_count") or 0)
    current_holder_stock_count = int(totals.get("current_holder_stock_count") or 0)
    exit_only_stock_count = int(totals.get("exit_only_stock_count") or 0)
    qfq_covered = int(totals.get("qfq_covered_count") or 0)
    denominator_covered = int(totals.get("denominator_covered_count") or 0)
    product_market_value = float(product_totals.get("product_market_value") or 0.0)
    share_market_value = float(product_totals.get("share_market_value") or 0.0)
    share_class_overcount = share_market_value / product_market_value - 1.0 if product_market_value else 0.0
    label = _period_label(latest_period)
    boundary_notice = _release_boundary_notice(release_meta, label)
    summary = [
        boundary_notice,
        f"{label} 共覆盖 {stock_count:,} 只动作股票，其中当前前十大仍持有 {current_holder_stock_count:,} 只、仅退出动作 {exit_only_stock_count:,} 只；家数与可观测金额同为正 {int(totals.get('positive_quadrant_count') or 0):,} 只，严格观察池 {int(totals.get('watch_pool_count') or 0):,} 只。",
        f"原始份额代码 {int(product_totals.get('share_code_count') or 0):,} 个，归并为基金产品 {int(product_totals.get('product_count') or 0):,} 个；若直接相加份额类别，披露市值会比代表份额口径高 {share_class_overcount * 100:.2f}%。",
        f"产品口径动作：增持 {int(totals.get('add_count') or 0):,}、减持 {int(totals.get('reduce_count') or 0):,}、新进前十 {int(totals.get('entered_count') or 0):,}、退出前十 {int(totals.get('exited_count') or 0):,}。",
        f"连续前十大可观测净增持金额合计 {_fmt(totals.get('net_observed_capital_flow_qfq'))}，金额可观测股票 {int(totals.get('observable_flow_stock_count') or 0):,}/{stock_count:,}；新进/退出前十不估算买卖金额。",
        f"当前持有股票的公告日 QFQ 价格覆盖 {qfq_covered:,}/{current_holder_stock_count:,}，流通市值分母覆盖 {denominator_covered:,}/{current_holder_stock_count:,}；仅退出动作没有当期持仓明细价格，缺失原因单列且不以零填充。",
        "个股表同时展示当前净广度、QoQ、YoY、广度/金额/迁移强度、报告期收益和价格溯源；报告期收益以共同前复权锚点计算。",
        "观察池规则为质量 A/B、净增持产品数>0、可观测净增持金额>0、产品数不少于 5、最近四期至少三期双正；不采用累计进出或黑盒评分。",
    ]

    stock_md = _markdown_table(
        ["股票", "二级行业", "当前净广度", "净广度 QoQ/YoY", "当前净金额", "净金额 QoQ/YoY", "强度", "收益率", "价格与溯源", "分析质量", "入选原因"],
        (
            (
                f"{row['stock_code']} {row['stock_name']}",
                row.get("industry_l2_name"),
                _net_breadth_value(row),
                _delta_label(row, "net_breadth_product"),
                _fmt(row.get("net_observed_capital_flow_qfq")),
                _delta_label(row, "net_observed_capital_flow_qfq"),
                _strength_label(row),
                _return_label(row),
                _price_provenance_label(row),
                _analysis_quality_label(row),
                _watch_reason_cn(row.get("watch_reason")),
            )
            for row in stock_rows
        ),
    )
    industry_md = _markdown_table(
        ["二级行业", "当前净广度", "净广度 QoQ/YoY", "当前净金额", "净金额 QoQ/YoY", "强度", "行业价格", "可观测覆盖", "连续正向", "分析质量", "入选原因"],
        (
            (
                row.get("industry_l2_name"),
                _net_breadth_value(row),
                _delta_label(row, "net_breadth_product"),
                _fmt(row.get("net_observed_capital_flow_qfq")),
                _delta_label(row, "net_observed_capital_flow_qfq"),
                _strength_label(row),
                _industry_return_label(row),
                _fmt(row.get("observable_flow_coverage"), percent=True),
                f"连续 {_fmt(row.get('positive_streak_quarters'))}；近四期 {_fmt(row.get('positive_periods_latest4'))}",
                _analysis_quality_label(row),
                _watch_reason_cn(row.get("watch_reason")),
            )
            for row in industry_rows
        ),
    )
    quality_md = _markdown_table(
        ["检查项", "状态", "实际值", "期望值", "说明"],
        (
            (
                row.get("check_name"),
                row.get("status"),
                row.get("metric_value"),
                row.get("expected_value"),
                row.get("details") or row.get("details_json"),
            )
            for row in quality_rows
        ),
    )
    release_status = str(release_meta.get("release_status") or "INTERIM_COMPLETE").upper()
    title = f"{label} A股基金前十大持仓迁移报告{_release_title_suffix(release_status, bool(release_meta.get('is_provisional')))}"
    summary_md = "".join(f"- {item}\n" for item in summary)
    markdown = f"""# {title}

生成时间：{generated}  
运行批次：`{manifest.get('run_id', '-')}`  
数据契约：`{schema_version}`
发布状态：`{release_status}`  
是否暂定：`{bool(release_meta.get('is_provisional'))}`

## 发布边界

{boundary_notice}

## 结论摘要

{summary_md}
## 口径与使用边界

当前净广度 = 连续前十大增持产品数 - 减持产品数；连续仓位动作数仅包含增持和减持，新进/退出前十另列。可观测资金流与金额强度仅使用连续前十，严格排除新进/退出前十。QoQ 为紧邻前一季度，YoY 为上年同季度。报告期价格对应期末当日或之前的最后实际交易日，可来自直接收盘、紧邻下一开市日的 `pre_close`，或同报告期基金披露市值/股数的稳健中位数；较早缓存交易日无效，缺失时必须写入 `missing_exact_period_end_price`。所有派生价格均需标明来源。

## 个股观察池

仅列质量 A/B、净增持产品数与可观测净增持金额同为正、持有产品数不少于 5、近四期至少三期双正的标的；逐项原因来自确定性规则，不使用黑盒评分。

{stock_md}

## 二级行业发散

行业动作先在“基金产品 × 二级行业”粒度分类，每个产品在一个行业每期只计一次。

{industry_md}

## 数据质量

F10 仅作为外部核验和质量标注；不得覆盖基金持仓、迁移动作、资金流或价格的权威计算。被排除的标定批次以发布配置 [f10] 显式声明为准，不进入权威结果。

{quality_md}

## 研究提示

本报告是披露数据筛选工具，不构成买卖建议。对入选标的还需结合流动性、估值、业绩与公告后的价格变化进行二次判断。
"""

    md_path = output / f"{title}.md"
    html_path = output / f"{title}.html"
    metadata_path = output / f"{label}_报告元数据.json"
    md_path.write_text(markdown, encoding="utf-8")
    html_path.write_text(
        _render_html(
            title=title,
            generated_at=generated,
            summary=summary,
            stock_rows=stock_rows,
            industry_rows=industry_rows,
            quality_rows=quality_rows,
            manifest=manifest,
            schema_version=schema_version,
            release_meta=release_meta,
            boundary_notice=boundary_notice,
        ),
        encoding="utf-8",
    )
    artifacts = ReportArtifacts(
        markdown=md_path,
        html=html_path,
        stock_csv=stock_csv,
        stock_parquet=stock_parquet,
        industry_csv=industry_csv,
        industry_parquet=industry_parquet,
        metadata=metadata_path,
    )
    metadata_path.write_text(
        json.dumps(
            {
                "run_id": manifest.get("run_id"),
                "schema_version": schema_version,
                "report_period_end": latest_period.isoformat(),
                "release_status": release_status,
                "is_provisional": bool(release_meta.get("is_provisional")),
                "coverage_as_of": release_meta.get("coverage_as_of"),
                "source_count": release_meta.get("source_count"),
                "exit_interpretation_enabled": bool(release_meta.get("exit_interpretation_enabled")),
                "coverage": release_meta.get("coverage"),
                "generated_at_utc": generated,
                "source_db": str(warehouse),
                "artifacts": artifacts.as_dict(),
                "summary": totals,
            },
            ensure_ascii=False,
            indent=2,
            default=str,
        ),
        encoding="utf-8",
    )
    return artifacts.as_dict()
