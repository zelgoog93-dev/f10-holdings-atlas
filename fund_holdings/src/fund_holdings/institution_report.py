"""Chinese research report publication for a passed Institution V2.2 sidecar."""

from __future__ import annotations

import hashlib
import html
import os
import tempfile
from datetime import date
from pathlib import Path
from typing import Any

import duckdb

from .institution_audit import require_passed_institution_release
from .institution_config import InstitutionConfig, load_institution_config


def build_institution_report(
    config: InstitutionConfig | str | Path,
    *,
    hard_audit: bool = False,
) -> dict[str, Any]:
    """Create Markdown and standalone HTML from a passed, read-only sidecar."""

    resolved = _as_config(config)
    audit = require_passed_institution_release(resolved, hard=hard_audit)
    with duckdb.connect(str(resolved.output_db), read_only=True) as connection:
        release = _one(
            connection,
            """
            SELECT run_id, release_status, base_sha256, completed_at
            FROM meta.institution_run_manifest WHERE status = 'PASSED'
            """,
        )
        report_period = _one(
            connection,
            "SELECT max(report_period_end) AS report_period_end FROM mart.institution_class_period",
        )["report_period_end"]
        category_rows = _rows(
            connection,
            """
            SELECT institution_class, disclosure_scope_family, completeness_scope,
                   vehicle_count, manager_count, observed_shares, observed_market_value
            FROM mart.institution_class_period
            WHERE report_period_end = ?
            ORDER BY observed_market_value DESC NULLS LAST, institution_class, disclosure_scope_family
            """,
            [report_period],
        )
        stock_rows = _rows(
            connection,
            """
            SELECT stock_code, stock_name, industry_l2_name, concept_tags, institution_class,
                   disclosure_scope_family, vehicle_count, manager_count, observed_shares,
                   observed_market_value, net_breadth, observed_net_capital_change,
                   ownership_float_ratio, add_vehicle_count, reduce_vehicle_count,
                   entered_scope_vehicle_count, exited_scope_vehicle_count,
                   classification_quality, completeness_scope
            FROM presentation.institution_quadrant
            WHERE report_period_end = ?
            ORDER BY observed_market_value DESC NULLS LAST, stock_code, institution_class
            LIMIT 30
            """,
            [report_period],
        )
        quality_rows = _rows(
            connection,
            """
            SELECT metric, metric_value, detail
            FROM presentation.institution_quality_summary
            ORDER BY metric
            """,
        )
        position_count = _one(
            connection,
            "SELECT count(*) AS n FROM fact.observed_institution_position",
        )["n"]
        company_position_count = _one(
            connection,
            """
            SELECT count(*) AS n FROM fact.observed_institution_position
            WHERE source_authority = 'COMPANY_HOLDER_OBSERVATION'
            """,
        )["n"]

    context = {
        "run_id": release["run_id"],
        "release_status": release["release_status"],
        "base_sha256": release["base_sha256"],
        "report_period": _format_date(report_period),
        "position_count": position_count,
        "company_position_count": company_position_count,
        "audit_status": audit["status"],
    }
    markdown = _render_markdown(context, category_rows, stock_rows, quality_rows)
    html_document = _render_html(context, category_rows, stock_rows, quality_rows)

    resolved.report_dir.mkdir(parents=True, exist_ok=True)
    markdown_path = resolved.report_dir / "机构持仓V2.2发布报告.md"
    html_path = resolved.report_dir / "机构持仓V2.2发布报告.html"
    _atomic_text(markdown_path, markdown)
    _atomic_text(html_path, html_document)
    return {
        "status": "PASSED",
        "run_id": context["run_id"],
        "report_period_end": context["report_period"],
        "audit_status": audit["status"],
        "markdown_path": str(markdown_path),
        "html_path": str(html_path),
        "markdown_sha256": _sha256(markdown_path),
        "html_sha256": _sha256(html_path),
    }


generate_institution_report = build_institution_report
report = build_institution_report


_as_config = InstitutionConfig.from_any  # 8b: centralized in institution_config


def _render_markdown(
    context: dict[str, Any],
    category_rows: list[dict[str, Any]],
    stock_rows: list[dict[str, Any]],
    quality_rows: list[dict[str, Any]],
) -> str:
    lines = [
        "# 机构持仓 V2.2 发布报告",
        "",
        f"报告期：`{context['report_period']}`  ",
        f"运行：`{context['run_id']}`  ",
        f"发布状态：`{context['release_status']}`  ",
        f"V2.1 基础库哈希：`{context['base_sha256']}`",
        "",
        "## 口径与限制",
        "",
        "- 正式范围为 2023Q1 至 2026Q1，2026Q2 未纳入本报告。",
        "- 公募基金使用 V2.1 产品披露主源；产品 ID 与 V2.1 完全一致。",
        "- 公司前十大股东、前十大流通股东只代表已观察到的下限，不代表全部机构持仓。",
        "- 公司前十大名单进入或退出只说明披露范围变化；没有完整连续可比证据时，经济动作和资本流均为未知或空值。",
        "- 管理人数量和产品/组合数量分别展示，未将共同管理产品的金额重复分摊。",
        "",
        "## 发布摘要",
        "",
        f"- 规范经济持仓：`{_number(context['position_count'])}` 条。",
        f"- 公司前十大观察持仓：`{_number(context['company_position_count'])}` 条，全部以观察下限解释。",
        f"- 审计状态：`{context['audit_status']}`。",
        "",
        "## 分类汇总",
        "",
        _markdown_table(
            [
                "机构一级分类",
                "披露范围",
                "完整性标签",
                "产品/组合数",
                "管理人数",
                "观察股份",
                "观察市值",
            ],
            [
                [
                    row["institution_class"],
                    row["disclosure_scope_family"],
                    row["completeness_scope"],
                    _number(row["vehicle_count"]),
                    _number(row["manager_count"]),
                    _number(row["observed_shares"]),
                    _number(row["observed_market_value"]),
                ]
                for row in category_rows
            ],
        ),
        "",
        "## 个股观察摘要",
        "",
        _markdown_table(
            [
                "股票",
                "二级行业",
                "机构分类",
                "范围",
                "产品/组合",
                "管理人",
                "观察市值",
                "净广度",
                "经济流/变化",
                "分类质量",
            ],
            [
                [
                    f"{row['stock_code']} {row.get('stock_name') or ''}".strip(),
                    row.get("industry_l2_name") or "--",
                    row["institution_class"],
                    row["completeness_scope"],
                    _number(row["vehicle_count"]),
                    _number(row["manager_count"]),
                    _number(row["observed_market_value"]),
                    _number(row["net_breadth"]),
                    _number(row["observed_net_capital_change"]),
                    row["classification_quality"],
                ]
                for row in stock_rows
            ],
        ),
        "",
        "## 数据质量",
        "",
        _markdown_table(
            ["质量项", "数量", "说明"],
            [[row["metric"], _number(row["metric_value"]), row["detail"]] for row in quality_rows],
        ),
        "",
        "## 使用边界",
        "",
        "本报告不将价格上涨造成的市值变化解释为净买入，不将公司前十大消失解释为清仓，不将未披露或接口空响应解释为零持仓。",
        "",
    ]
    return "\n".join(lines)


def _render_html(
    context: dict[str, Any],
    category_rows: list[dict[str, Any]],
    stock_rows: list[dict[str, Any]],
    quality_rows: list[dict[str, Any]],
) -> str:
    def cells(values: list[Any]) -> str:
        return "".join(f"<td>{html.escape(str(value))}</td>" for value in values)

    category_html = "\n".join(
        "<tr>" + cells([
            row["institution_class"], row["disclosure_scope_family"], row["completeness_scope"],
            _number(row["vehicle_count"]), _number(row["manager_count"]),
            _number(row["observed_shares"]), _number(row["observed_market_value"]),
        ]) + "</tr>"
        for row in category_rows
    )
    stock_html = "\n".join(
        "<tr>" + cells([
            row["stock_code"], row.get("stock_name") or "--", row.get("industry_l2_name") or "--",
            row["institution_class"], row["completeness_scope"], _number(row["vehicle_count"]),
            _number(row["manager_count"]), _number(row["observed_market_value"]),
            _number(row["net_breadth"]), _number(row["observed_net_capital_change"]),
            row["classification_quality"],
        ]) + "</tr>"
        for row in stock_rows
    )
    quality_html = "\n".join(
        "<tr>" + cells([row["metric"], _number(row["metric_value"]), row["detail"]]) + "</tr>"
        for row in quality_rows
    )
    return f"""<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>机构持仓 V2.2 发布报告</title>
<style>
body{{font-family:"Microsoft YaHei",Arial,sans-serif;margin:32px;color:#17212b;background:#f7f8fa;line-height:1.55}}
main{{max-width:1320px;margin:auto;background:#fff;padding:32px;border:1px solid #d9dee5;border-radius:6px}}
h1,h2{{margin:0 0 12px;color:#12344d}} h2{{margin-top:32px;font-size:20px}} .meta{{color:#52606d}}
.notice{{border-left:4px solid #d28b00;background:#fff7df;padding:12px 16px;margin:18px 0}}
table{{width:100%;border-collapse:collapse;font-size:13px;margin-top:12px}} th,td{{border:1px solid #d9dee5;padding:8px;text-align:left;vertical-align:top}}
th{{background:#edf2f7;color:#17212b;white-space:nowrap}} tr:nth-child(even){{background:#fbfcfd}}
@media(max-width:760px){{body{{margin:0}}main{{border:0;padding:16px}}table{{display:block;overflow-x:auto;white-space:nowrap}}}}
</style></head><body><main>
<h1>机构持仓 V2.2 发布报告</h1>
<p class="meta">报告期：{html.escape(context['report_period'])} | 运行：{html.escape(context['run_id'])} | 发布状态：{html.escape(context['release_status'])}</p>
<p class="meta">V2.1 基础库哈希：<code>{html.escape(context['base_sha256'])}</code></p>
<div class="notice">公司前十大股东/流通股东数据仅为已观察到的持仓下限。前十大名单变化不等于买入、卖出或清仓；缺少完整连续可比证据时，经济动作与资本流均为未知或空值。</div>
<h2>分类汇总</h2><table><thead><tr><th>机构一级分类</th><th>披露范围</th><th>完整性标签</th><th>产品/组合数</th><th>管理人数</th><th>观察股份</th><th>观察市值</th></tr></thead><tbody>{category_html}</tbody></table>
<h2>个股观察摘要</h2><table><thead><tr><th>股票代码</th><th>股票名称</th><th>二级行业</th><th>机构分类</th><th>完整性</th><th>产品/组合</th><th>管理人</th><th>观察市值</th><th>净广度</th><th>经济流/变化</th><th>分类质量</th></tr></thead><tbody>{stock_html}</tbody></table>
<h2>数据质量</h2><table><thead><tr><th>质量项</th><th>数量</th><th>说明</th></tr></thead><tbody>{quality_html}</tbody></table>
<h2>使用边界</h2><p>正式范围为 2023Q1 至 2026Q1，2026Q2 未纳入。公募基金以 V2.1 产品披露为权威主源，管理人数量与产品/组合数量分别展示，金额不在共同管理人之间重复分摊。</p>
</main></body></html>\n"""


def _markdown_table(headers: list[str], rows: list[list[Any]]) -> str:
    output = ["| " + " | ".join(headers) + " |", "| " + " | ".join("---" for _ in headers) + " |"]
    for row in rows:
        output.append("| " + " | ".join(str(value).replace("|", "\\|").replace("\n", " ") for value in row) + " |")
    return "\n".join(output)


def _one(connection: duckdb.DuckDBPyConnection, sql: str, params: list[Any] | None = None) -> dict[str, Any]:
    rows = _rows(connection, sql, params)
    if len(rows) != 1:
        raise RuntimeError("Institution report expected exactly one release row")
    return rows[0]


def _rows(connection: duckdb.DuckDBPyConnection, sql: str, params: list[Any] | None = None) -> list[dict[str, Any]]:
    cursor = connection.execute(sql, params or [])
    names = [item[0] for item in cursor.description]
    return [dict(zip(names, row, strict=True)) for row in cursor.fetchall()]


def _format_date(value: Any) -> str:
    if isinstance(value, date):
        return value.isoformat()
    return str(value)


def _number(value: Any) -> str:
    if value is None:
        return "--"
    if isinstance(value, float):
        return f"{value:,.4f}".rstrip("0").rstrip(".")
    return f"{value:,}" if isinstance(value, int) else str(value)


from .fileutil import write_text_atomic as _fu_write_text_atomic  # 8g: centralized in fileutil


def _atomic_text(path: Path, text: str) -> None:
    _fu_write_text_atomic(path, text, fsync=True, newline="\n")


from .fileutil import sha256_file as _sha256  # 8a: centralized in fileutil
