from __future__ import annotations

import json
from pathlib import Path

import duckdb
import pytest

from fund_holdings import fileutil, institution_builder, institution_ingest
from fund_holdings.institution_ingest import normalize_institution_holder_raw
from fund_holdings.institutions import (
    AliasRecord,
    AliasRegistry,
    InstitutionSubtype,
    PartyRole,
    RegistryMatch,
    RoleAssignment,
    VehicleIdentity,
)


FIELDS = [
    "ts_code",
    "ann_date",
    "end_date",
    "holder_name",
    "hold_amount",
    "hold_ratio",
    "hold_float_ratio",
    "hold_change",
    "holder_type",
]


def _write_ledger_page(
    root: Path,
    *,
    endpoint: str,
    stock_code: str,
    period: str,
    items: list[list[object]],
    fields: list[str] = FIELDS,
    page_index: int = 0,
    page_size: int = 100,
    source_range_rows: list[dict[str, object]] | None = None,
) -> dict[str, object]:
    safe_stock = stock_code.replace(".", "_")
    relative = f"raw/{endpoint}/{period}/{safe_stock}/page_{page_index:06}.json"
    provider_response = {"code": 0, "data": {"fields": fields, "items": items}}
    response_hash = fileutil.sha256_json(provider_response)
    raw = {
        "schema_version": "1.0.0",
        "kind": "institution_holder_tushare_raw_page",
        "endpoint": endpoint,
        "requested_stock_code": stock_code,
        "requested_period": period,
        "request": {
            "ts_code": stock_code,
            "period": period,
            "offset": page_index * page_size,
            "limit": page_size,
        },
        "pagination": {
            "page_index": page_index,
            "offset": page_index * page_size,
            "limit": page_size,
            "page_complete": True,
            "terminal": len(items) < page_size,
        },
        "fetched_at_utc": "2026-07-20T00:00:00Z",
        "response_sha256": response_hash,
        "provider_returned_periods": sorted({str(item[2]) for item in items}),
        "provider_announcement_dates": sorted({str(item[1]) for item in items}),
        "provider_announcement_version_fields": [
            field for field in institution_ingest.ANNOUNCEMENT_VERSION_FIELDS if field in fields
        ],
        "provider_response": provider_response,
    }
    if source_range_rows is not None:
        raw["acquisition_mode"] = "range_partition"
        raw["source_range_rows"] = source_range_rows
    path = root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(raw, ensure_ascii=False, sort_keys=True, indent=2), encoding="utf-8")
    return {
        "page_index": page_index,
        "offset": page_index * page_size,
        "limit": page_size,
        "row_count": len(items),
        "terminal": len(items) < page_size,
        "raw_path": relative,
        "raw_file_sha256": fileutil.sha256_file(path),
        "response_sha256": response_hash,
        "fields_sha256": fileutil.sha256_json(fields),
        "provider_returned_periods": raw["provider_returned_periods"],
        "provider_announcement_dates": raw["provider_announcement_dates"],
        "provider_announcement_version_fields": raw["provider_announcement_version_fields"],
    }


def _write_ledger(
    root: Path,
    *,
    endpoint: str,
    stock_code: str,
    period: str,
    pages: list[dict[str, object]],
    status: str = "COMPLETE",
    pagination_complete: bool = True,
) -> Path:
    safe_stock = stock_code.replace(".", "_")
    path = root / "ledger" / endpoint / period / f"{safe_stock}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    row_count = sum(int(page["row_count"]) for page in pages)
    provider_periods = sorted(
        {value for page in pages for value in page["provider_returned_periods"]}
    )
    indeterminate = status in {"EMPTY_PROVIDER_RESPONSE", "PERIOD_NOT_RETURNED"}
    ledger = {
        "schema_version": "1.0.0",
        "kind": "institution_holder_tushare_fetch_ledger",
        "endpoint": endpoint,
        "stock_code": stock_code,
        "requested_period": period,
        "status": status,
        "evidence_status": "INDETERMINATE" if indeterminate else "OBSERVED",
        "absence_interpretation": (
            "empty_or_unreturned_period_not_evidence_of_no_holding_or_exit"
            if indeterminate
            else None
        ),
        "page_size": 100,
        "pagination_complete": pagination_complete,
        "page_count": len(pages),
        "raw_row_count": row_count,
        "provider_returned_periods": provider_periods,
        "provider_announcement_dates": sorted(
            {value for page in pages for value in page["provider_announcement_dates"]}
        ),
        "provider_announcement_version_fields": sorted(
            {value for page in pages for value in page["provider_announcement_version_fields"]}
        ),
        "pages": pages,
        "failure": None if pagination_complete else {"error_type": "fixture", "message": "partial"},
        "updated_at_utc": "2026-07-20T00:00:00Z",
    }
    path.write_text(json.dumps(ledger, ensure_ascii=False, sort_keys=True, indent=2), encoding="utf-8")
    return path


def _write_pair(
    root: Path,
    endpoint: str,
    items: list[list[object]],
    *,
    fields: list[str] = FIELDS,
    period: str = "20230331",
    status: str = "COMPLETE",
) -> None:
    page = _write_ledger_page(
        root,
        endpoint=endpoint,
        stock_code="600000.SH",
        period=period,
        fields=fields,
        items=items,
    )
    _write_ledger(
        root,
        endpoint=endpoint,
        stock_code="600000.SH",
        period=period,
        pages=[page],
        status=status,
    )


def _write_fetch_manifest(root: Path, stocks: list[str], periods: list[str]) -> None:
    payload = {
        "schema_version": "1.0.0",
        "kind": "institution_holder_tushare_fetch_manifest",
        "input": {"stock_codes": stocks, "periods": periods},
    }
    root.mkdir(parents=True, exist_ok=True)
    (root / "institution_holder_fetch_manifest.json").write_text(
        json.dumps(payload, sort_keys=True),
        encoding="utf-8",
    )


def test_emits_builder_ready_canonical_schema_and_exact_coverage(tmp_path: Path) -> None:
    raw_root = tmp_path / "raw-input"
    holder_fields = [*FIELDS, "ann_version"]
    _write_pair(
        raw_root,
        "top10_holders",
        [
            [
                "600000.SH",
                "20230428",
                "20230331",
                "  Example Securities Investment Fund  ",
                "1000.5",
                "1.25",
                "1.50",
                "12",
                "C",
                "2",
            ]
        ],
        fields=holder_fields,
    )
    _write_pair(
        raw_root,
        "top10_floatholders",
        [["600000.SH", "20230428", "20230331", "全国社保基金一一四组合", 800, 1.0, 1.1, 0, "C"]],
    )

    output = tmp_path / "normalized"
    manifest = normalize_institution_holder_raw(
        raw_root,
        output,
        expected_stock_codes=["600000.SH"],
        expected_periods=["20230331"],
        public_fund_reference={
            "Example Securities Investment Fund": {
                "product_id": "V21-PRODUCT-0001",
                "representative_share_code": "510300.SH",
                "manager_id": "MANAGER-1",
                "manager_name": "Example Manager",
                "entity_id": "ENTITY-1",
            }
        },
    )

    assert manifest["status"] == "PASSED"
    assert manifest["builder_normalized_dir"] == "."
    assert manifest["canonical_ready_dir"] == "canonical"
    company_paths, quarantine_source, coverage_source = institution_builder._partition_normalized_sources(
        institution_builder._normalized_parquets(output)
    )
    assert {path.name for path in company_paths} == {
        "top10_holders.parquet",
        "top10_floatholders.parquet",
    }
    assert quarantine_source == output / "institution_holder_quarantine.parquet"
    assert coverage_source == output / "institution_holder_coverage.parquet"
    holder_path = output / "canonical" / "top10_holders.parquet"
    with duckdb.connect(":memory:") as connection:
        row = connection.execute(
            """
            SELECT report_period_end, request_period_end, provider_returned_period_end,
                   raw_holder_name, normalized_holder_name, holder_type, observed_shares,
                   reported_ownership_ratio, ratio_denominator_definition,
                   announcement_version, source_row_id, original_unit, source_endpoint,
                   disclosure_scope, disclosure_scope_family, pagination_complete,
                   request_period_matched, latest_valid, unit_status, denominator_status,
                   institution_class, institution_subtype, classification_confidence,
                   classifier_rule_version, manual_review_status, vehicle_id, entity_id,
                   manager_id, manager_name, public_fund_product_id,
                   hold_amount_original, hold_ratio_original
            FROM read_parquet(?)
            """,
            [str(holder_path)],
        ).fetchone()
        assert row[0].isoformat() == "2023-03-31"
        assert row[1].isoformat() == "2023-03-31"
        assert row[2].isoformat() == "2023-03-31"
        assert row[3:10] == (
            "  Example Securities Investment Fund  ",
            "example securities investment fund",
            "C",
            1000.5,
            1.25,
            "TOTAL_SHARE_CAPITAL",
            "2",
        )
        assert len(row[10]) == 64
        assert row[11:20] == (
            "SHARES",
            "top10_holders",
            "COMPANY_TOP10_HOLDERS",
            "COMPANY_TOP10_TOTAL",
            True,
            True,
            True,
            "CLEAR",
            "CLEAR",
        )
        assert row[20:30] == (
            "PUBLIC_FUND",
            "OTHER_PUBLIC_FUND",
            "EXACT_REGISTRY",
            "institution-v2.2.0",
            "NOT_REQUIRED",
            "V21-PRODUCT-0001",
            "ENTITY-1",
            "MANAGER-1",
            "Example Manager",
            "V21-PRODUCT-0001",
        )
        assert row[30:] == ("1000.5", "1.25")

        coverage_columns = [
            item[0]
            for item in connection.execute(
                "DESCRIBE SELECT * FROM read_parquet(?)",
                [str(output / "institution_holder_coverage.parquet")],
            ).fetchall()
        ]
        coverage = connection.execute(
            """
            SELECT source_endpoint, disclosure_scope_family, status, pagination_complete,
                   request_period_matched, latest_valid, unit_status, denominator_status,
                   row_count, ledger_sha256
            FROM read_parquet(?) ORDER BY source_endpoint
            """,
            [str(output / "institution_holder_coverage.parquet")],
        ).fetchall()

        institution_builder._create_schemas(connection)
        institution_builder._create_tables(connection)
        for endpoint in institution_ingest.ENDPOINTS:
            institution_builder._load_normalized_company_parquet(
                    connection,
                    source_path=output / "canonical" / f"{endpoint}.parquet",
                    run_id="fixture-run",
                forced_quarantine=False,
            )
        institution_builder._load_normalized_company_parquet(
            connection,
            source_path=output / "institution_holder_quarantine.parquet",
            run_id="fixture-run",
            forced_quarantine=True,
        )
        institution_builder._load_normalization_coverage(
            connection,
            source_path=output / "institution_holder_coverage.parquet",
            run_id="fixture-run",
        )
        loaded = connection.execute("SELECT count(*) FROM staging.company_normalized").fetchone()[0]
        loaded_coverage = connection.execute(
            "SELECT count(*) FROM staging.institution_holder_coverage"
        ).fetchone()[0]

    assert coverage_columns == [name for name, _ in institution_ingest._COVERAGE_COLUMNS]
    assert coverage == [
        ("top10_floatholders", "COMPANY_TOP10_FLOAT", "COMPLETE", True, True, True, "CLEAR", "CLEAR", 1, coverage[0][-1]),
        ("top10_holders", "COMPANY_TOP10_TOTAL", "COMPLETE", True, True, True, "CLEAR", "CLEAR", 1, coverage[1][-1]),
    ]
    assert all(len(row[-1]) == 64 for row in coverage)
    assert loaded == 2
    assert loaded_coverage == 2
    assert not list(tmp_path.rglob("*.duckdb"))


def test_unknown_and_empty_periods_remain_review_and_noncomparable(tmp_path: Path) -> None:
    raw_root = tmp_path / "raw-input"
    _write_pair(
        raw_root,
        "top10_holders",
        [
            ["600000.SH", "20230428", "20221231", "Unknown mismatch", 100, 1.0, 1.0, 0, "C"],
            ["600000.SH", "20230428", "20230331", "全国社保基金一一四组合", 100, 1.0, 1.0, 0, "C"],
            ["600000.SH", "20230428", "20230331", "全国社保基金一一四组合", 101, 1.0, 1.0, 0, "C"],
        ],
    )
    _write_pair(raw_root, "top10_floatholders", [], status="EMPTY_PROVIDER_RESPONSE")

    output = tmp_path / "normalized"
    manifest = normalize_institution_holder_raw(
        raw_root,
        output,
        expected_stock_codes=["600000.SH"],
        expected_periods=["20230331"],
    )

    assert manifest["status"] == "INDETERMINATE_EMPTY_PROVIDER_RESPONSES"
    assert manifest["empty_provider_responses"][0]["status"] == "EMPTY_PROVIDER_RESPONSE"
    with duckdb.connect(":memory:") as connection:
        assert connection.execute(
            "SELECT count(*) FROM read_parquet(?)",
            [str(output / "canonical" / "top10_holders.parquet")],
        ).fetchone()[0] == 0
        reasons = ";".join(
            row[0]
            for row in connection.execute(
                "SELECT quarantine_reason FROM read_parquet(?)",
                [str(output / "institution_holder_quarantine.parquet")],
            ).fetchall()
        )
        empty_coverage = connection.execute(
            """
            SELECT status, pagination_complete, request_period_matched, latest_valid,
                   unit_status, denominator_status, row_count
            FROM read_parquet(?) WHERE source_endpoint = 'top10_floatholders'
            """,
            [str(output / "institution_holder_coverage.parquet")],
        ).fetchone()
    assert "provider_period_mismatch" in reasons
    assert "unclassified_holder" in reasons
    assert "unresolved_latest_version_conflict" in reasons
    assert empty_coverage == (
        "EMPTY_PROVIDER_RESPONSE",
        True,
        False,
        False,
        "UNKNOWN",
        "UNKNOWN",
        0,
    )


def test_duplicate_versions_keep_one_objective_latest_and_audit_losers(tmp_path: Path) -> None:
    raw_root = tmp_path / "raw-input"
    fields = [*FIELDS, "ann_version"]
    _write_pair(
        raw_root,
        "top10_holders",
        [
            ["600000.SH", "20230428", "20230331", "全国社保基金一一四组合", 100, 1, 1, 0, "C", "1"],
            ["600000.SH", "20230428", "20230331", "全国社保基金一一四组合", 100, 1, 1, 0, "C", "1"],
            ["600000.SH", "20230428", "20230331", "全国社保基金一一四组合", 101, 1, 1, 0, "C", "2"],
            ["600000.SH", "20230428", "20230331", "全国社保基金一一五组合", 200, 2, 2, 0, "C", "2"],
            ["600000.SH", "20230428", "20230331", "全国社保基金一一五组合", 201, 2, 2, 0, "C", "2"],
            ["600000.SH", "20230428", "20230331", "全国社保基金一一六组合", 300, 3, 3, 0, "C", None],
            ["600000.SH", "20230501", "20230331", "全国社保基金一一六组合", 301, 3, 3, 0, "C", None],
        ],
        fields=fields,
    )

    output = tmp_path / "normalized"
    manifest = normalize_institution_holder_raw(raw_root, output)

    assert manifest["status"] == "PASSED_WITH_QUARANTINE"
    with duckdb.connect(":memory:") as connection:
        retained = connection.execute(
            """
            SELECT observed_shares, announcement_version, latest_valid
            FROM read_parquet(?) ORDER BY observed_shares
            """,
            [str(output / "canonical" / "top10_holders.parquet")],
        ).fetchall()
        reasons = [
            row[0]
            for row in connection.execute(
                "SELECT quarantine_reason FROM read_parquet(?)",
                [str(output / "institution_holder_quarantine.parquet")],
            ).fetchall()
        ]
        latest_coverage = connection.execute(
            "SELECT latest_valid FROM read_parquet(?)",
            [str(output / "institution_holder_coverage.parquet")],
        ).fetchone()[0]
    assert retained == [(101.0, "2", True), (301.0, None, True)]
    assert sum("duplicate_source_row_loser" in reason for reason in reasons) == 1
    assert sum("superseded_provider_version" in reason for reason in reasons) == 2
    assert sum("unresolved_latest_version_conflict" in reason for reason in reasons) == 2
    assert latest_coverage is False


def test_exact_registry_and_alias_inputs_publish_without_fuzzy_matching(tmp_path: Path) -> None:
    raw_root = tmp_path / "raw-input"
    _write_pair(
        raw_root,
        "top10_holders",
        [
            ["600000.SH", "20230428", "20230331", "Internal Alias A", 100, 1, 1, 0, "C"],
            ["600000.SH", "20230428", "20230331", "Internal Registry B", 200, 2, 2, 0, "C"],
            ["600000.SH", "20230428", "20230331", "Near Alias A", 300, 3, 3, 0, "C"],
        ],
    )
    alias_identity = VehicleIdentity(
        vehicle_id="PRIVATE-ALIAS-A",
        namespace="TEST",
        canonical_components=(("id", "a"),),
    )
    aliases = AliasRegistry(
        [
            AliasRecord(
                alias="Internal Alias A",
                canonical_name="Canonical Private A",
                subtype=InstitutionSubtype.PRIVATE_SECURITIES_FUND,
                vehicle_identity=alias_identity,
            )
        ]
    )
    registry_identity = VehicleIdentity(
        vehicle_id="SOCIAL-REGISTRY-B",
        namespace="TEST",
        canonical_components=(("id", "b"),),
    )
    registry = RegistryMatch(
        registry_identifier="REG-B",
        canonical_name="Canonical Social B",
        subtype=InstitutionSubtype.NATIONAL_SOCIAL_SECURITY_PORTFOLIO,
        vehicle_identity=registry_identity,
        roles=(RoleAssignment(PartyRole.MANAGER, "Registry Manager", "MANAGER-B"),),
    )

    output = tmp_path / "normalized"
    normalize_institution_holder_raw(
        raw_root,
        output,
        alias_registry=aliases,
        registry_matches={"Internal Registry B": registry},
    )

    with duckdb.connect(":memory:") as connection:
        rows = connection.execute(
            """
            SELECT raw_holder_name, vehicle_id, classification_confidence, manager_id, manager_name
            FROM read_parquet(?) ORDER BY raw_holder_name
            """,
            [str(output / "canonical" / "top10_holders.parquet")],
        ).fetchall()
        review = connection.execute(
            """
            SELECT institution_class, manual_review_status, quarantine_reason
            FROM read_parquet(?) WHERE raw_holder_name = 'Near Alias A'
            """,
            [str(output / "institution_holder_quarantine.parquet")],
        ).fetchone()
    assert rows == [
        ("Internal Alias A", "PRIVATE-ALIAS-A", "EXACT_ALIAS", None, None),
        ("Internal Registry B", "SOCIAL-REGISTRY-B", "EXACT_REGISTRY", "MANAGER-B", "Registry Manager"),
    ]
    assert review[0:2] == ("UNCLASSIFIED", "PENDING")
    assert "unclassified_holder" in review[2]


def test_coverage_preserves_failed_and_missing_period_ledgers(tmp_path: Path) -> None:
    raw_root = tmp_path / "raw-input"
    _write_fetch_manifest(raw_root, ["600000.SH"], ["20230331", "20230630"])
    page = _write_ledger_page(
        raw_root,
        endpoint="top10_holders",
        stock_code="600000.SH",
        period="20230331",
        items=[],
    )
    _write_ledger(
        raw_root,
        endpoint="top10_holders",
        stock_code="600000.SH",
        period="20230331",
        pages=[page],
        status="FAILED",
        pagination_complete=False,
    )

    output = tmp_path / "normalized"
    manifest = normalize_institution_holder_raw(raw_root, output)

    assert manifest["status"] == "INCOMPLETE_RAW_FETCH"
    with duckdb.connect(":memory:") as connection:
        rows = connection.execute(
            """
            SELECT source_endpoint, requested_period, status, pagination_complete,
                   request_period_matched, latest_valid, ledger_path, ledger_sha256
            FROM read_parquet(?) ORDER BY source_endpoint, requested_period
            """,
            [str(output / "institution_holder_coverage.parquet")],
        ).fetchall()
    assert len(rows) == 4
    assert rows[2][0:6] == ("top10_holders", "20230331", "FAILED", False, False, False)
    assert len(rows[2][7]) == 64
    missing = [row for row in rows if row[2] == "MISSING_LEDGER"]
    assert len(missing) == 3
    assert all(row[7] is None for row in missing)


def test_out_of_grid_range_rows_are_quarantined_as_evidence(tmp_path: Path) -> None:
    raw_root = tmp_path / "raw-input"
    _write_pair(
        raw_root,
        "top10_holders",
        [["600000.SH", "20230428", "20230331", "全国社保基金一一四组合", 100, 1, 1, 0, "C"]],
    )
    _write_pair(raw_root, "top10_floatholders", [], status="PERIOD_NOT_RETURNED")
    provider_row = {
        "ts_code": "600000.SH",
        "ann_date": "20260430",
        "end_date": "20260401",
        "holder_name": "全国社保基金一一四组合",
        "hold_amount": 110,
        "hold_ratio": 1.1,
        "hold_float_ratio": 1.1,
        "hold_change": 10,
        "holder_type": "C",
    }
    range_response = {
        "code": 0,
        "data": {
            "fields": FIELDS,
            "items": [
                ["600000.SH", "20230428", "20230331", "全国社保基金一一四组合", 100, 1, 1, 0, "C"],
                [provider_row[field] for field in FIELDS],
            ],
        },
    }
    response_hash = fileutil.sha256_json(range_response)
    range_raw_path = raw_root / "raw_range" / "top10_holders" / "600000_SH" / "page_000000.json"
    range_raw_path.parent.mkdir(parents=True, exist_ok=True)
    range_raw_path.write_text(
        json.dumps(
            {
                "schema_version": "1.0.0",
                "kind": "institution_holder_tushare_range_raw_page",
                "endpoint": "top10_holders",
                "requested_stock_code": "600000.SH",
                "pagination": {"page_complete": True, "terminal": True},
                "fetched_at_utc": "2026-07-20T00:00:00Z",
                "response_sha256": response_hash,
                "provider_response": range_response,
            },
            ensure_ascii=False,
            sort_keys=True,
        ),
        encoding="utf-8",
    )
    evidence = {
        "schema_version": "1.0.0",
        "kind": "institution_holder_tushare_out_of_grid_evidence",
        "endpoint": "top10_holders",
        "stock_code": "600000.SH",
        "updated_at_utc": "2026-07-20T00:00:00Z",
        "rows": [
            {
                "source_range_page_path": "raw_range/top10_holders/600000_SH/page_000000.json",
                "source_range_response_sha256": response_hash,
                "source_row_index": 1,
                "provider_row": provider_row,
            }
        ],
    }
    evidence_path = raw_root / "evidence" / "out_of_grid" / "top10_holders" / "600000_SH.json"
    evidence_path.parent.mkdir(parents=True, exist_ok=True)
    evidence_path.write_text(json.dumps(evidence, ensure_ascii=False), encoding="utf-8")

    output = tmp_path / "normalized"
    manifest = normalize_institution_holder_raw(raw_root, output)

    assert manifest["out_of_grid_row_count"] == 1
    with duckdb.connect(":memory:") as connection:
        row = connection.execute(
            """
            SELECT provider_returned_period, latest_valid, quarantine_reason
            FROM read_parquet(?) WHERE provider_returned_period = '20260401'
            """,
            [str(output / "institution_holder_quarantine.parquet")],
        ).fetchone()
    assert row[0:2] == ("20260401", False)
    assert "provider_period_outside_requested_grid" in row[2]


def test_range_partition_uses_original_provider_row_identity(tmp_path: Path) -> None:
    raw_root = tmp_path / "raw-input"
    source_hash = "b" * 64
    page = _write_ledger_page(
        raw_root,
        endpoint="top10_holders",
        stock_code="600000.SH",
        period="20230331",
        items=[
            ["600000.SH", "20230428", "20230331", "全国社保基金一一四组合", 100, 1, 1, 0, "C"]
        ],
        source_range_rows=[
            {
                "source_range_page_path": "raw_range/top10_holders/600000_SH/page_000001.json",
                "source_range_response_sha256": source_hash,
                "source_row_index": 7,
            }
        ],
    )
    _write_ledger(
        raw_root,
        endpoint="top10_holders",
        stock_code="600000.SH",
        period="20230331",
        pages=[page],
    )

    output = tmp_path / "normalized"
    normalize_institution_holder_raw(raw_root, output)

    with duckdb.connect(":memory:") as connection:
        source_row_id = connection.execute(
            "SELECT source_row_id FROM read_parquet(?)",
            [str(output / "canonical" / "top10_holders.parquet")],
        ).fetchone()[0]
    assert source_row_id == institution_ingest._source_row_id(source_hash, 7)


def test_streaming_writer_failure_does_not_replace_published_outputs(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    raw_root = tmp_path / "raw-input"
    _write_pair(
        raw_root,
        "top10_holders",
        [["600000.SH", "20230428", "20230331", "全国社保基金一一四组合", 100, 1, 1, 0, "C"]],
    )
    output = tmp_path / "normalized"
    normalize_institution_holder_raw(raw_root, output)
    published = {
        path.relative_to(output).as_posix(): fileutil.sha256_file(path)
        for path in output.rglob("*")
        if path.is_file()
    }

    original_close = institution_ingest._StagedNormalizationOutputs.close_writers

    def close_then_fail(self: institution_ingest._StagedNormalizationOutputs) -> None:
        original_close(self)
        raise OSError("synthetic writer failure after close")

    monkeypatch.setattr(
        institution_ingest._StagedNormalizationOutputs,
        "close_writers",
        close_then_fail,
    )
    with pytest.raises(OSError, match="synthetic writer failure"):
        normalize_institution_holder_raw(raw_root, output)

    assert {
        path.relative_to(output).as_posix(): fileutil.sha256_file(path)
        for path in output.rglob("*")
        if path.is_file()
    } == published
    assert not list(output.parent.glob(".normalized.normalization-staging-*"))
