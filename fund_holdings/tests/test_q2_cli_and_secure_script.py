from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import duckdb
import pytest

from fund_holdings.cli import _company_stock_universe, _resolve_serve_bind, build_parser
from fund_holdings.config import ConfigError


def test_provider_commands_parse_without_baseline_config() -> None:
    parser = build_parser()
    market = parser.parse_args(["market-refresh", "--cache-dir", "cache"])
    company = parser.parse_args(
        ["company-track", "--output-dir", "company", "--stock", "600000.SH"]
    )

    assert market.command == "market-refresh"
    assert market.page_size == 5000
    assert company.command == "company-track"
    assert company.stock == ["600000.SH"]


def test_serve_lan_bind_requires_explicit_opt_in() -> None:
    parser = build_parser()
    config = SimpleNamespace(bind_host="127.0.0.1", bind_port=8765)

    local = parser.parse_args(["serve"])
    assert _resolve_serve_bind(local, config) == ("127.0.0.1", 8765)

    implicit_lan = parser.parse_args(["serve", "--host", "0.0.0.0"])
    with pytest.raises(ConfigError, match="--allow-lan"):
        _resolve_serve_bind(implicit_lan, config)

    explicit_lan = parser.parse_args(
        ["serve", "--host", "0.0.0.0", "--port", "8765", "--allow-lan"]
    )
    assert _resolve_serve_bind(explicit_lan, config) == ("0.0.0.0", 8765)


def test_company_stock_universe_combines_parquet_file_and_arguments(tmp_path: Path) -> None:
    snapshot = tmp_path / "snapshot.parquet"
    stock_file = tmp_path / "stocks.txt"
    stock_file.write_text("000001.SZ\n", encoding="utf-8")
    with duckdb.connect(":memory:") as conn:
        conn.execute("CREATE TABLE snapshot(stock_code VARCHAR)")
        conn.execute("INSERT INTO snapshot VALUES ('600000.SH'), ('600000.SH'), (NULL)")
        conn.execute("COPY snapshot TO ? (FORMAT PARQUET)", [str(snapshot)])

    namespace = build_parser().parse_args(
        [
            "company-track",
            "--output-dir",
            str(tmp_path / "company"),
            "--stock",
            "300750.sz",
            "--stock-file",
            str(stock_file),
            "--snapshot-path",
            str(snapshot),
        ]
    )

    assert _company_stock_universe(namespace) == ("000001.SZ", "300750.SZ", "600000.SH")
