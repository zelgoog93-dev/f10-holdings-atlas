"""Generate a 100% synthetic A-Share holdings warehouse for offline demo & review.

This script creates completely fictional tickers, fund products, prices, and
quarterly top-10 disclosures under the configured demo data directory and runs
the real ``fund_holdings`` DuckDB builder & audit pipeline so reviewers can
explore the API and React dashboard locally without any paid data credentials.
"""

from __future__ import annotations

import argparse
import csv
from datetime import date, timedelta
import math
from pathlib import Path
import sys
import tomllib

import duckdb

REPO_ROOT = Path(__file__).resolve().parents[1]
SRC_DIR = REPO_ROOT / "fund_holdings" / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from fund_holdings import builder, config as fh_config  # noqa: E402


HISTORICAL_PERIODS: tuple[tuple[str, str], ...] = (
    ("2022-12-31", "2023-01-20"),
    ("2023-03-31", "2023-04-21"),
    ("2023-06-30", "2023-07-21"),
    ("2023-09-30", "2023-10-24"),
    ("2023-12-31", "2024-01-22"),
    ("2024-03-31", "2024-04-22"),
    ("2024-06-30", "2024-07-22"),
    ("2024-09-30", "2024-10-24"),
    ("2024-12-31", "2025-01-21"),
    ("2025-03-31", "2025-04-22"),
    ("2025-06-30", "2025-07-21"),
    ("2025-09-30", "2025-10-24"),
    ("2025-12-31", "2026-01-21"),
    ("2026-03-31", "2026-04-22"),
)
SUPPLEMENTAL_PERIOD: tuple[str, str] = ("2026-06-30", "2026-07-21")
ALL_PERIODS: tuple[tuple[str, str], ...] = HISTORICAL_PERIODS + (SUPPLEMENTAL_PERIOD,)

# 100% fictional issuers and industries (synthetic demo only).
SYNTHETIC_STOCKS: tuple[dict[str, object], ...] = (
    {"code": "600901.SH", "name": "NorthStar Cloud", "l1": "Technology", "l2": "Cloud Software", "l3": "Infrastructure SaaS", "concepts": "AI Compute;Enterprise Cloud", "base_price": 42.0, "drift": 0.06, "float_w": 85000.0, "bias": 1.35},
    {"code": "600902.SH", "name": "Pacific Photonics", "l1": "Technology", "l2": "Semiconductors", "l3": "Optical Interconnect", "concepts": "AI Compute;Silicon Photonics", "base_price": 68.0, "drift": 0.08, "float_w": 52000.0, "bias": 1.45},
    {"code": "000903.SZ", "name": "Harbor Robotics", "l1": "Industrials", "l2": "Industrial Robotics", "l3": "Motion Control", "concepts": "Humanoid Robotics;Smart Factory", "base_price": 31.5, "drift": 0.05, "float_w": 64000.0, "bias": 1.15},
    {"code": "000904.SZ", "name": "Apex Grid Energy", "l1": "Utilities", "l2": "Clean Energy", "l3": "Grid Storage", "concepts": "Grid Modernization;Energy Storage", "base_price": 24.0, "drift": 0.03, "float_w": 110000.0, "bias": 0.90},
    {"code": "300905.SZ", "name": "Summit BioLabs", "l1": "Healthcare", "l2": "Biotechnology", "l3": "Diagnostics", "concepts": "Precision Medicine;Life Sciences", "base_price": 54.0, "drift": 0.02, "float_w": 46000.0, "bias": 0.70},
    {"code": "300906.SZ", "name": "Meridian Microchips", "l1": "Technology", "l2": "Semiconductors", "l3": "Edge Accelerators", "concepts": "AI Compute;Edge Inference", "base_price": 76.0, "drift": 0.07, "float_w": 49000.0, "bias": 1.30},
    {"code": "688907.SH", "name": "Horizon Neural Systems", "l1": "Technology", "l2": "Cloud Software", "l3": "Foundation Models", "concepts": "AI Compute;Autonomous Agents", "base_price": 88.0, "drift": 0.09, "float_w": 38000.0, "bias": 1.50},
    {"code": "688908.SH", "name": "Atlas Precision Optics", "l1": "Technology", "l2": "Precision Optics", "l3": "Lidar Sensors", "concepts": "Autonomous Mobility;Photonics", "base_price": 39.0, "drift": 0.04, "float_w": 41000.0, "bias": 1.05},
    {"code": "600909.SH", "name": "Cobalt Freight Grid", "l1": "Industrials", "l2": "Smart Logistics", "l3": "Automated Freight", "concepts": "Supply Chain AI;Smart Factory", "base_price": 18.5, "drift": -0.01, "float_w": 135000.0, "bias": 0.55},
    {"code": "000910.SZ", "name": "Alpine Consumer Devices", "l1": "Consumer", "l2": "Consumer Tech", "l3": "Wearable Hardware", "concepts": "Edge AI;Wearables", "base_price": 27.5, "drift": 0.01, "float_w": 92000.0, "bias": 0.65},
    {"code": "300911.SZ", "name": "Nova Solid Storage", "l1": "Utilities", "l2": "Clean Energy", "l3": "Solid-State Cells", "concepts": "Energy Storage;EV Supply Chain", "base_price": 47.0, "drift": 0.045, "float_w": 58000.0, "bias": 1.10},
    {"code": "688912.SH", "name": "Vertex Industrial Twin", "l1": "Technology", "l2": "Cloud Software", "l3": "Digital Twins", "concepts": "Smart Factory;Enterprise Cloud", "base_price": 62.0, "drift": 0.055, "float_w": 44000.0, "bias": 1.25},
)

SYNTHETIC_MANAGERS: tuple[str, ...] = (
    "Demo Alpha Asset Management",
    "Demo Meridian Fund Management",
    "Demo Harbor Quantitative Partners",
    "Demo NorthStar Capital Management",
    "Demo Horizon Multi-Strategy Funds",
    "Demo Summit Equity Management",
)


def _price_at(stock: dict[str, object], period_idx: int) -> float:
    base = float(stock["base_price"])
    drift = float(stock["drift"])
    wave = 1.0 + 0.09 * math.sin(period_idx * 0.75 + hash(stock["code"]) % 7)
    return round(base * ((1.0 + drift) ** period_idx) * wave, 2)


def _build_period_rows(p_idx: int, period_end: str, ann_date: str) -> list[tuple[object, ...]]:
    rows: list[tuple[object, ...]] = []
    for fund_idx in range(24):
        manager = SYNTHETIC_MANAGERS[fund_idx % len(SYNTHETIC_MANAGERS)]
        base_name = f"Synthetic Focus Equity {fund_idx + 1:02d}"
        share_classes = (
            (("A", 900100 + fund_idx * 2), ("C", 900101 + fund_idx * 2))
            if fund_idx < 10
            else (("A", 900200 + fund_idx),)
        )
        for s_idx, stock in enumerate(SYNTHETIC_STOCKS):
            bias = float(stock["bias"])
            conviction = math.sin((fund_idx + 1) * 0.6 + (s_idx + 1) * 0.9 + p_idx * 0.35) + (bias - 0.85)
            if conviction < 0.05:
                continue
            px = _price_at(stock, p_idx)
            trend_mult = 1.0 + (bias - 0.95) * (p_idx * 0.14)
            base_shares = max(50_000.0, round(600_000.0 * max(0.25, conviction) * max(0.35, trend_mult), -2))
            for sc_label, sc_num in share_classes:
                shares = round(base_shares, 2)
                mv = round(shares * px, 2)
                rows.append(
                    (
                        f"{sc_num:06d}.OF",
                        stock["code"],
                        stock["name"],
                        date.fromisoformat(period_end),
                        date.fromisoformat(ann_date),
                        stock["l1"],
                        stock["l2"],
                        stock["l3"],
                        "synthetic_taxonomy",
                        stock["concepts"],
                        "synthetic_concepts",
                        f"{base_name}{sc_label}",
                        manager,
                        f"Portfolio Manager {(fund_idx % 8) + 1:02d}",
                        "Equity",
                        "stock",
                        "a_share",
                        0.012,
                        0.015,
                        0.065,
                        "synthetic_demo",
                        "official",
                        s_idx + 1,
                        shares,
                        mv,
                    )
                )
    return rows


SNAPSHOT_DDL = """(
    fund_share_code VARCHAR,
    stock_code VARCHAR,
    stock_name VARCHAR,
    report_period_end DATE,
    announcement_date DATE,
    industry_l1_name VARCHAR,
    industry_l2_name VARCHAR,
    industry_l3_name VARCHAR,
    industry_source VARCHAR,
    concept_tags VARCHAR,
    concept_source VARCHAR,
    fund_name VARCHAR,
    fund_company VARCHAR,
    fund_manager VARCHAR,
    fund_type VARCHAR,
    asset_type VARCHAR,
    asset_category VARCHAR,
    stock_mkv_ratio DOUBLE,
    stock_float_ratio DOUBLE,
    nav_pct DOUBLE,
    provider VARCHAR,
    source_rank VARCHAR,
    source_row_number BIGINT,
    shares DOUBLE,
    market_value DOUBLE
)"""


def generate_demo(config_path: Path, run_id: str) -> Path:
    with config_path.open("rb") as handle:
        raw_cfg = tomllib.load(handle)
    base_dir = config_path.parent
    legacy_db = (base_dir / raw_cfg["paths"]["legacy_db"]).resolve()
    market_cache = (base_dir / raw_cfg["paths"]["market_cache"]).resolve()
    output_dir = (base_dir / raw_cfg["paths"]["output_dir"]).resolve()
    supp_snapshot = (base_dir / raw_cfg["source"]["supplemental_snapshot"]).resolve()
    supp_coverage = (base_dir / raw_cfg["source"]["supplemental_coverage"]).resolve()

    for directory in (legacy_db.parent, market_cache, output_dir, supp_snapshot.parent):
        directory.mkdir(parents=True, exist_ok=True)

    # Clear stale demo CSVs if re-running
    for existing in market_cache.glob("*.csv"):
        existing.unlink()

    # 1. Write synthetic trade calendar + market price CSVs into gitignored demo cache
    cal_rows: list[dict[str, str]] = []
    start_day = date(2022, 12, 20)
    end_day = date(2026, 7, 31)
    prev_open = date(2022, 12, 19)
    cur = start_day
    while cur <= end_day:
        is_open = cur.weekday() < 5 and cur != date(2023, 1, 2)
        cal_rows.append(
            {
                "exchange": "SSE",
                "cal_date": cur.strftime("%Y%m%d"),
                "is_open": "1" if is_open else "0",
                "pretrade_date": prev_open.strftime("%Y%m%d"),
            }
        )
        if is_open:
            prev_open = cur
        cur += timedelta(days=1)

    with (market_cache / "trade_cal_20221220_20260731.csv").open(
        "w", encoding="utf-8", newline=""
    ) as handle:
        writer = csv.DictWriter(handle, fieldnames=["exchange", "cal_date", "is_open", "pretrade_date"])
        writer.writeheader()
        writer.writerows(cal_rows)

    def _write_market_day(target_date: date, p_idx: int, bump: float = 1.0) -> None:
        ymd = target_date.strftime("%Y%m%d")
        mpath = market_cache / f"market_{ymd}.csv"
        with mpath.open("w", encoding="utf-8", newline="") as handle:
            writer = csv.DictWriter(
                handle,
                fieldnames=[
                    "ts_code",
                    "trade_date",
                    "close",
                    "pre_close",
                    "adj_factor",
                    "total_share",
                    "float_share",
                    "free_share",
                ],
            )
            writer.writeheader()
            for stock in SYNTHETIC_STOCKS:
                px = round(_price_at(stock, p_idx) * bump, 2)
                float_w = float(stock["float_w"])
                writer.writerow(
                    {
                        "ts_code": stock["code"],
                        "trade_date": ymd,
                        "close": f"{px:.2f}",
                        "pre_close": f"{px * 0.992:.2f}",
                        "adj_factor": "1.0000",
                        "total_share": f"{float_w * 1.15:.2f}",
                        "float_share": f"{float_w:.2f}",
                        "free_share": f"{float_w * 0.85:.2f}",
                    }
                )

    # First trading day of 2023 lets the builder derive 2022-12-30 baseline via pre_close
    _write_market_day(date(2023, 1, 3), 0, bump=1.008)
    for p_idx, (period_end, ann_date) in enumerate(ALL_PERIODS):
        for idx_kind, target_day in enumerate((period_end, ann_date)):
            if period_end == "2022-12-31" and idx_kind == 0:
                continue
            d_obj = date.fromisoformat(target_day)
            while d_obj.weekday() >= 5:
                d_obj -= timedelta(days=1)
            _write_market_day(d_obj, p_idx, bump=1.015 if idx_kind == 1 else 1.0)

    # 2. Build historical legacy DuckDB (2022Q4 .. 2026Q1)
    if legacy_db.exists():
        legacy_db.unlink()

    historical_rows: list[tuple[object, ...]] = []
    for p_idx, (period_end, ann_date) in enumerate(HISTORICAL_PERIODS):
        historical_rows.extend(_build_period_rows(p_idx, period_end, ann_date))

    calibrated_rows: list[tuple[object, ...]] = []
    for period_end, _ in HISTORICAL_PERIODS[1:]:
        for stock in SYNTHETIC_STOCKS:
            calibrated_rows.append(
                (
                    stock["code"],
                    stock["name"],
                    stock["l2"],
                    date.fromisoformat(period_end),
                    "f10_deep_reconciled",
                    "ok",
                    "reconciled",
                    0.0012,
                    False,
                    "aligned",
                    None,
                    "demo_f10_cal_v1",
                    "2026-04-25T00:00:00Z",
                )
            )

    with duckdb.connect(str(legacy_db)) as conn:
        conn.execute("CREATE SCHEMA research")
        conn.execute(f"CREATE TABLE research.fund_holding_snapshot_ready {SNAPSHOT_DDL}")
        conn.executemany(
            "INSERT INTO research.fund_holding_snapshot_ready VALUES ("
            + ", ".join(["?"] * 25)
            + ")",
            historical_rows,
        )
        conn.execute(
            """
            CREATE TABLE research.stock_report_period_trend_calibrated (
                stock_code VARCHAR,
                stock_name VARCHAR,
                industry_l2_name VARCHAR,
                report_period_end DATE,
                calibration_source VARCHAR,
                f10_fetch_status VARCHAR,
                f10_reconcile_status VARCHAR,
                f10_abs_summary_market_value_pct_circ_mv_diff DOUBLE,
                correction_recommended BOOLEAN,
                attribution_main_reason VARCHAR,
                attribution_secondary_reason VARCHAR,
                calibration_run_id VARCHAR,
                calibration_created_at_utc VARCHAR
            )
            """
        )
        conn.executemany(
            "INSERT INTO research.stock_report_period_trend_calibrated VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            calibrated_rows,
        )

    # 3. Write 2026Q2 supplemental snapshot + coverage Parquets
    supp_rows = _build_period_rows(len(HISTORICAL_PERIODS), *SUPPLEMENTAL_PERIOD)
    counts_by_share: dict[str, int] = {}
    for row in supp_rows:
        code = str(row[0])
        counts_by_share[code] = counts_by_share.get(code, 0) + 1

    all_share_codes = sorted({str(row[0]) for row in historical_rows})
    coverage_rows = [
        (
            code,
            date.fromisoformat(SUPPLEMENTAL_PERIOD[0]),
            "DISCLOSED_WITH_A_SHARE_ROWS" if counts_by_share.get(code, 0) > 0 else "DISCLOSED_NO_A_SHARE_ROWS",
            counts_by_share.get(code, 0),
        )
        for code in all_share_codes
    ]

    with duckdb.connect(":memory:") as conn:
        conn.execute(f"CREATE TABLE supp {SNAPSHOT_DDL}")
        conn.executemany(
            "INSERT INTO supp VALUES (" + ", ".join(["?"] * 25) + ")",
            supp_rows,
        )
        conn.execute(f"COPY supp TO {builder.sql_literal(supp_snapshot)} (FORMAT PARQUET)")

        conn.execute(
            """
            CREATE TABLE cov (
                fund_share_code VARCHAR,
                report_period_end DATE,
                coverage_status VARCHAR,
                row_count BIGINT
            )
            """
        )
        conn.executemany("INSERT INTO cov VALUES (?, ?, ?, ?)", coverage_rows)
        conn.execute(f"COPY cov TO {builder.sql_literal(supp_coverage)} (FORMAT PARQUET)")

    # 4. Materialize the analytical DuckDB warehouse using the real builder & audit gates
    cfg = fh_config.load_config(config_path)
    result = builder.build(cfg, run_id=run_id)
    print(
        f"Built synthetic demo warehouse: {cfg.output_db} "
        f"(historical_rows={len(historical_rows)}, q2_rows={len(supp_rows)}, status={result.get('status')})"
    )
    print(f"Start the local server with:\n  python -B -m fund_holdings serve --config {config_path}")
    return cfg.output_db


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--config",
        type=Path,
        default=REPO_ROOT / "config" / "demo-synthetic.example.toml",
        help="Path to the synthetic demo TOML configuration.",
    )
    parser.add_argument(
        "--run-id",
        default="demo_synthetic_v1",
        help="Run identifier recorded in meta.run_manifest.",
    )
    args = parser.parse_args()
    generate_demo(args.config.resolve(), args.run_id)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
