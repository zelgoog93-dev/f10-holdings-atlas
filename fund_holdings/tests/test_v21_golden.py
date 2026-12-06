from __future__ import annotations

import json
from datetime import date
from pathlib import Path
from typing import Any

from fund_holdings import builder, queries


FIXTURE = Path(__file__).parent / "fixtures" / "v21" / "contract_cases.json"


def _cases() -> dict[str, Any]:
    return json.loads(FIXTURE.read_text(encoding="utf-8"))


def _quarter_shift(value: str, quarters: int) -> str:
    year, month, day = (int(part) for part in value.split("-"))
    quarter = (month - 1) // 3 + 1 + quarters
    year += (quarter - 1) // 4
    month = ((quarter - 1) % 4) * 3 + 3
    quarter_end_day = {3: 31, 6: 30, 9: 30, 12: 31}[month]
    return date(year, month, quarter_end_day).isoformat()


def _assert_strength(value: float | None) -> None:
    assert value is None or -1 <= value <= 1


def test_golden_fixture_quality_keeps_f10_verification_separate() -> None:
    quality = _cases()["quality"]
    grade_order = {grade: rank for rank, grade in enumerate("ABCDE")}

    assert quality["f10_verification_status"] == "summary_only_no_detail"
    assert quality["holding_quality_grade"] == "B"
    assert quality["valuation_quality_grade"] == "C"
    assert grade_order[quality["analysis_ready_grade"]] == max(
        grade_order[quality["holding_quality_grade"]],
        grade_order[quality["valuation_quality_grade"]],
    )
    assert quality["analysis_ready_grade"] == "C"
    assert quality["quality_grade"] == quality["analysis_ready_grade"]
    assert quality["quality_grade"] != quality["holding_quality_grade"]


def test_golden_fixture_qoq_yoy_baselines_are_exact_and_null_when_missing() -> None:
    rows = _cases()["period_rows"]
    by_period = {row["report_period_end"]: row for row in rows}

    for row in rows:
        period = row["report_period_end"]
        previous_quarter = _quarter_shift(period, -1)
        same_quarter_previous_year = _quarter_shift(period, -4)
        assert row["previous_quarter_period_end"] == (
            previous_quarter if previous_quarter in by_period else None
        )
        assert row["same_quarter_previous_year_period_end"] == (
            same_quarter_previous_year if same_quarter_previous_year in by_period else None
        )
        for suffix in ("qoq", "yoy"):
            baseline_key = "previous_quarter_period_end" if suffix == "qoq" else "same_quarter_previous_year_period_end"
            baseline_period = row[baseline_key]
            if baseline_period is None:
                assert row[f"holder_product_count_{suffix}_delta"] is None
                assert row[f"net_observed_capital_flow_qfq_{suffix}_delta"] is None
                assert row[f"migration_count_{suffix}_delta"] is None
                assert row[f"holder_product_count_{suffix}_delta"] != 0
            else:
                baseline = by_period[baseline_period]
                assert row[f"holder_product_count_{suffix}_delta"] == row["holder_product_count"] - baseline["holder_product_count"]
                assert row[f"net_observed_capital_flow_qfq_{suffix}_delta"] == row["net_observed_capital_flow_qfq"] - baseline["net_observed_capital_flow_qfq"]
                assert row[f"migration_count_{suffix}_delta"] == row["migration_count"] - baseline["migration_count"]


def test_golden_fixture_excludes_entered_and_exited_from_strict_amount() -> None:
    rows = _cases()["transition_rows"]
    continuous = [row for row in rows if row["action"] in {"add", "reduce", "flat"}]

    assert all(
        row["observed_capital_flow_qfq"] is None
        for row in rows
        if row["action"] in {"entered_top10", "exited_top10"}
    )
    assert sum(row["strict_observed_amount"] for row in rows) == sum(
        row["observed_capital_flow_qfq"] for row in continuous
    )
    assert all(row["amount_strength"] is None for row in rows if row["action"] in {"entered_top10", "exited_top10"})


def test_golden_fixture_strengths_are_bounded_or_null() -> None:
    for row in _cases()["period_rows"]:
        for field in ("breadth_strength", "amount_strength", "migration_strength"):
            _assert_strength(row[field])
        if row.get("breadth_denominator") == 0:
            assert row["breadth_strength"] is None
        if row.get("amount_denominator") == 0:
            assert row["amount_strength"] is None
        if row.get("migration_denominator") == 0:
            assert row["migration_strength"] is None
    for row in _cases()["transition_rows"]:
        _assert_strength(row["amount_strength"])
        if row.get("amount_denominator") == 0:
            assert row["amount_strength"] is None


def test_golden_fixture_action_strength_definitions_exclude_flat_and_migration() -> None:
    row = _cases()["frontend_payload"]["quadrant"]["items"][0]

    assert row["gross_action_product"] == row["add_product_count"] + row["reduce_product_count"]
    assert row["gross_action_product"] != (
        row["add_product_count"] + row["reduce_product_count"] + row["flat_product_count"]
    )
    assert row["net_breadth_product"] == row["add_product_count"] - row["reduce_product_count"]
    assert row["breadth_strength"] == row["net_breadth_product"] / row["gross_action_product"]
    assert row["amount_strength"] == (
        row["net_observed_capital_flow_qfq"] / row["gross_observed_capital_flow_qfq"]
    )
    assert row["migration_strength"] == (
        (row["entered_top10_product_count"] - row["exited_top10_product_count"])
        / (row["entered_top10_product_count"] + row["exited_top10_product_count"])
    )


def test_golden_fixture_price_dates_use_report_period_and_common_qfq_anchor() -> None:
    rows = _cases()["period_rows"]
    anchors = {row["qfq_anchor_date"] for row in rows}

    assert len(anchors) == 1
    assert all(row["report_period_price_trade_date"] <= row["report_period_end"] for row in rows)


def test_golden_fixture_published_periods_stop_at_q1_2026() -> None:
    periods = _cases()["published_periods"]

    assert periods == list(builder.STANDARD_PERIODS[1:])
    assert len(periods) == 13
    assert max(periods) == "2026-03-31"
    assert all(period <= "2026-03-31" for period in periods)
    assert "2026-06-30" not in periods
    assert builder.PUBLISHED_END_PERIOD == "2026-03-31"


def test_golden_fixture_deduplicates_product_within_industry() -> None:
    rows = _cases()["industry_rows"]
    software = [row for row in rows if row["industry_l2_name"] == "software"]
    expected = _cases()["industry_expected"]["software"]
    unique_products = {row["product_id"] for row in software}
    add_products = {row["product_id"] for row in software if row["action"] == "add"}
    reduce_products = {row["product_id"] for row in software if row["action"] == "reduce"}

    assert len(unique_products) == expected["unique_product_count"]
    assert len(add_products) == expected["add_product_count"]
    assert len(reduce_products) == expected["reduce_product_count"]


def test_v21_quality_and_metric_columns_are_part_of_backend_contract() -> None:
    expected = {
        "holding_quality_grade",
        "quality_grade",
        "valuation_quality_grade",
        "analysis_ready_grade",
        "verification_status",
        "holder_product_count_qoq_delta",
        "holder_product_count_yoy_delta",
        "net_breadth_product_qoq_delta",
        "net_breadth_product_yoy_delta",
        "gross_action_product_qoq_delta",
        "gross_action_product_yoy_delta",
        "net_observed_capital_flow_qfq_qoq_delta",
        "net_observed_capital_flow_qfq_yoy_delta",
        "gross_observed_capital_flow_qfq_qoq_delta",
        "gross_observed_capital_flow_qfq_yoy_delta",
        "breadth_strength_qoq_delta",
        "breadth_strength_yoy_delta",
        "amount_strength_qoq_delta",
        "amount_strength_yoy_delta",
        "migration_strength_qoq_delta",
        "migration_strength_yoy_delta",
        "observable_flow_coverage_qoq_delta",
        "observable_flow_coverage_yoy_delta",
        "breadth_strength",
        "amount_strength",
        "migration_strength",
        "constituent_median_report_period_return_pct",
        "disclosed_value_weighted_report_period_return_pct",
        "report_period_price_trade_date",
        "report_period_raw_close",
        "report_period_qfq_close",
        "report_period_qfq_anchor_date",
        "report_period_price_source",
        "report_period_price_null_reason",
        "price_observation_type",
        "price_is_derived",
    }
    common = set(queries.QUADRANT_COMMON_COLUMNS)
    reverse = set(queries.FUND_REVERSE_LOOKUP_COLUMNS)
    presentation = (
        set(queries.V21_COMMON_PRESENTATION_COLUMNS)
        | set(queries.V21_REPORT_PERIOD_COLUMNS)
        | set(queries.V21_PRICE_PROVENANCE_COLUMNS)
        | set(queries.V21_INDUSTRY_PRICE_COLUMNS)
    )

    assert expected <= common | reverse | presentation
    selection = queries._quadrant_select(
        {name: name for name in common | presentation | {"stock_code", "stock_name"}},
        "stock",
        queries.COUNT_COLUMNS["product"],
    )
    assert all(f'"{name}"' in selection for name in expected if name in presentation)
