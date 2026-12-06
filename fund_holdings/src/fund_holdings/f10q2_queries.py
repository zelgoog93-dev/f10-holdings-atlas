"""Read-only queries for the F10 Q2 stock-side evidence sidecar (scheme B).

The sidecar (fund_holdings/data/f10_q2_stockside.duckdb) is verification-tier
evidence from the Eastmoney datacenter stock-side F10 channel.  It is never an
authoritative holdings source; responses always carry authority_tier =
"verification_only".
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import duckdb

from .query_common import fetch_dicts
from .queries import PublishedDataError, QueryValidationError, _config_value

AUTHORITY_TIER = "verification_only"
SOURCE = "eastmoney_datacenter_stock_side_f10"
REPORT_DATE = "2026-06-30"
MAX_HOLDER_ROWS = 200

_STOCK_CODE_RE = re.compile(r"^(\d{6})(?:\.(SH|SZ|BJ))?$", re.IGNORECASE)


def _sidecar_path(config: Any) -> Path:
    output_db = _config_value(config, "output_db")
    if output_db is None:
        raise PublishedDataError("Config must provide output_db to locate the F10 Q2 sidecar")
    return Path(output_db).resolve().parent / "f10_q2_stockside.duckdb"


def _connection(config: Any) -> duckdb.DuckDBPyConnection:
    path = _sidecar_path(config)
    if not path.is_file():
        raise PublishedDataError(f"F10 Q2 stock-side sidecar does not exist: {path}")
    return duckdb.connect(str(path), read_only=True)


def _validate_stock_code(value: Any) -> str:
    if not isinstance(value, str):
        raise QueryValidationError("stock_code must be text")
    match = _STOCK_CODE_RE.fullmatch(value.strip())
    if not match:
        raise QueryValidationError("stock_code must be six digits with optional .SH, .SZ, or .BJ")
    plain, exchange = match.groups()
    return f"{plain}.{(exchange or 'SH').upper()}" if exchange else plain.upper()


def get_f10_q2_overview(config: Any) -> dict[str, Any]:
    """Coverage overview for the Q2 stock-side evidence."""

    with _connection(config) as connection:
        info = {row["key"]: row["value"] for row in fetch_dicts(connection, "SELECT * FROM meta.build_info", [])}
        aggregate = connection.execute(
            """
            SELECT
                count(*) AS org_summary_rows,
                count(DISTINCT query_stock_code) AS summary_stocks,
                count(*) FILTER (WHERE ORG_TYPE_NAME = '基金') AS fund_type_rows,
                count(DISTINCT query_stock_code) FILTER (WHERE ORG_TYPE_NAME = '基金') AS fund_type_stocks,
                sum(TRY_CAST(HOLD_VALUE AS DOUBLE)) FILTER (WHERE ORG_TYPE_NAME = '基金') AS fund_hold_value_total
            FROM f10q2.org_summary
            """
        ).fetchone()
        detail = connection.execute(
            """
            SELECT
                count(*) AS fund_detail_rows,
                count(DISTINCT query_stock_code) AS detail_stocks,
                count(DISTINCT HOLDER_NAME) AS detail_holders,
                count(DISTINCT PARENT_ORG_NAME) AS detail_companies,
                sum(TOTAL_SHARES) AS detail_total_shares,
                sum(HOLD_VALUE) AS detail_total_value
            FROM f10q2.fund_detail
            """
        ).fetchone()
    return {
        "authority_tier": AUTHORITY_TIER,
        "source": SOURCE,
        "report_date": REPORT_DATE,
        "build_info": info,
        "summary": {
            "org_summary_rows": aggregate[0],
            "summary_stocks": aggregate[1],
            "fund_type_rows": aggregate[2],
            "fund_type_stocks": aggregate[3],
            "fund_hold_value_total": aggregate[4],
        },
        "detail": {
            "fund_detail_rows": detail[0],
            "detail_stocks": detail[1],
            "detail_holders": detail[2],
            "detail_companies": detail[3],
            "detail_total_shares": detail[4],
            "detail_total_value": detail[5],
        },
        "note": "Verification-tier evidence from the Eastmoney datacenter; not an authoritative holdings source.",
    }


def get_f10_q2_stock(config: Any, stock_code: str, *, holder_limit: int = 50) -> dict[str, Any]:
    """Per-stock Q2 institution summary plus fund holder detail where deep-fetched."""

    if not isinstance(holder_limit, int) or isinstance(holder_limit, bool) or not 1 <= holder_limit <= MAX_HOLDER_ROWS:
        raise QueryValidationError(f"holder_limit must be an integer between 1 and {MAX_HOLDER_ROWS}")
    code = _validate_stock_code(stock_code)
    with _connection(config) as connection:
        summary = fetch_dicts(
            connection,
            """
            SELECT ORG_TYPE_NAME AS org_type_name, HOULD_NUM AS hould_num,
                   HOLD_VALUE AS hold_value, TOTALSHARES_RATIO AS totalshares_ratio,
                   FREESHARES_RATIO AS freeshares_ratio, HOLDCHA AS holdcha,
                   HOLDCHA_NUM AS holdcha_num, HOLDCHA_RATIO AS holdcha_ratio,
                   HOLDCHA_VALUE AS holdcha_value, QCHANGE_RATE AS qchange_rate,
                   FREE_MARKET_CAP AS free_market_cap
            FROM f10q2.org_summary
            WHERE query_stock_code = ? OR SECUCODE = ?
            ORDER BY ORG_TYPE_NAME
            """,
            [code, code],
        )
        holder_total = connection.execute(
            "SELECT count(*) FROM f10q2.fund_detail WHERE query_stock_code = ? OR SECUCODE = ?",
            [code, code],
        ).fetchone()[0]
        holders = fetch_dicts(
            connection,
            """
            SELECT HOLDER_CODE AS holder_code, HOLDER_NAME AS holder_name,
                   PARENT_ORG_NAME AS parent_org_name, ORG_TYPE AS org_type,
                   TOTAL_SHARES AS total_shares, HOLD_VALUE AS hold_value,
                   NETVALUE_RATIO AS netvalue_ratio,
                   FREE_SHARES_RATIO AS freeshares_ratio,
                   TOTAL_SHARES_RATIO AS totalshares_ratio
            FROM f10q2.fund_detail
            WHERE query_stock_code = ? OR SECUCODE = ?
            ORDER BY HOLD_VALUE DESC NULLS LAST
            LIMIT ?
            """,
            [code, code, holder_limit],
        )
    return {
        "authority_tier": AUTHORITY_TIER,
        "source": SOURCE,
        "report_date": REPORT_DATE,
        "stock_code": code,
        "org_summary": summary,
        "has_fund_detail": holder_total > 0,
        "fund_holders_total": holder_total,
        "fund_holders": holders,
    }
