from datetime import date
from pathlib import Path

import duckdb

from fund_holdings.builder import _create_schemas, create_directory_market_reference


MARKET_HEADER = (
    "ts_code,trade_date,close,pre_close,pct_chg,vol,amount,total_share,float_share,"
    "free_share,total_mv,circ_mv,turnover_rate,turnover_rate_f,volume_ratio,pe_ttm,pb,adj_factor\n"
)


def _write_market(path: Path, trade_date: str, close: float, adj_factor: float) -> None:
    path.write_text(
        MARKET_HEADER
        + f"688120.SH,{trade_date},{close},0,0,0,0,100,80,60,0,0,0,0,0,0,0,{adj_factor}\n",
        encoding="utf-8",
    )


def test_complete_market_cache_uses_exact_trade_file_and_latest_qfq_anchor(tmp_path: Path) -> None:
    (tmp_path / "trade_cal_20230101_20230104.csv").write_text(
        "exchange,cal_date,is_open,pretrade_date\n"
        "SSE,20230103,1,20221230\n"
        "SSE,20230104,1,20230103\n",
        encoding="utf-8",
    )
    _write_market(tmp_path / "market_20230103.csv", "20230103", 20.0, 1.0)
    _write_market(tmp_path / "market_20230104.csv", "20230104", 22.0, 2.0)

    with duckdb.connect() as conn:
        _create_schemas(conn)
        relation = create_directory_market_reference(conn, market_path=tmp_path, run_id="test")
        row = conn.execute(
            f"""
            SELECT price_trade_date, announcement_close_raw, announcement_close_qfq,
                   effective_float_shares, source_market_file, source_latest_adj_date
            FROM {relation}
            WHERE stock_code = '688120.SH' AND price_trade_date = DATE '2023-01-03'
            """
        ).fetchone()

    assert row == (
        date(2023, 1, 3),
        20.0,
        10.0,
        800_000.0,
        "market_20230103.csv",
        date(2023, 1, 4),
    )
