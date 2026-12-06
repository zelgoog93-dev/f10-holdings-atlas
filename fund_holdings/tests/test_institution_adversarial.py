from __future__ import annotations

import hashlib
import json
from datetime import date
from pathlib import Path

import duckdb
import pytest

from fund_holdings.institution_builder import build_institution_sidecar
from fund_holdings.institution_config import InstitutionConfigError, load_institution_config, sha256_file
from fund_holdings.institution_queries import (
    InstitutionQueryValidationError,
    get_institution,
    get_institution_quadrant,
    get_stock_institutions,
)


FIXTURE = Path(__file__).parent / "fixtures" / "institutions" / "adversarial_cases.json"
COMPANY_COLUMNS = (
    "report_period_end",
    "stock_code",
    "stock_name",
    "holder_name",
    "holder_name_normalized",
    "source_endpoint",
    "announcement_version",
    "vehicle_id",
    "institution_class",
    "institution_subtype",
    "manager_id",
    "manager_name",
    "hold_amount",
    "market_value",
    "pagination_complete",
    "request_period_matched",
    "latest_valid",
    "unit_status",
    "denominator_status",
    "account_id",
    "accounts_disjoint",
    "public_fund_product_id",
)


def _case_ids() -> set[str]:
    return set(json.loads(FIXTURE.read_text(encoding="utf-8"))["case_ids"])


def _write_base(path: Path) -> None:
    public_rows = [
        ("2025-12-31", "600001.SH", 100.0, 1000.0, "add"),
        ("2026-03-31", "600001.SH", 120.0, 1200.0, "add"),
    ]
    with duckdb.connect(str(path)) as connection:
        connection.execute("CREATE SCHEMA meta")
        connection.execute(
            "CREATE TABLE meta.schema_version AS "
            "SELECT 'base-run' AS run_id, '2.1.0' AS schema_version"
        )
        connection.execute(
            "CREATE TABLE meta.run_manifest AS "
            "SELECT 'base-run' AS run_id, '2.1.0' AS schema_version, 'PASSED' AS status, "
            "'2026-07-20T00:00:00Z' AS completed_at"
        )
        connection.execute("CREATE SCHEMA core")
        connection.execute(
            """
            CREATE TABLE core.fact_product_stock_disclosure (
                run_id VARCHAR, schema_version VARCHAR, product_id VARCHAR, product_name VARCHAR,
                representative_share_code VARCHAR, representative_share_name VARCHAR,
                stock_code VARCHAR, stock_name VARCHAR, industry_l2_name VARCHAR, concept_tags VARCHAR,
                report_period_end DATE, shares DOUBLE, market_value DOUBLE, fund_manager VARCHAR
            )
            """
        )
        for period, stock_code, shares, market_value, _action in public_rows:
            connection.execute(
                "INSERT INTO core.fact_product_stock_disclosure VALUES "
                "('base-run', '2.1.0', 'public-product-1', 'Public Active Fund', "
                "'000001.OF', 'Public Active Fund A', ?, 'Example Stock', 'Software', 'AI;Cloud', ?, ?, ?, 'Manager One')",
                [stock_code, period, shares, market_value],
            )
        connection.execute("CREATE SCHEMA mart")
        connection.execute(
            """
            CREATE TABLE mart.fact_full_transition (
                run_id VARCHAR, schema_version VARCHAR, report_period_end DATE,
                stock_code VARCHAR, product_id VARCHAR, action VARCHAR
            )
            """
        )
        for period, stock_code, _shares, _market_value, action in public_rows:
            connection.execute(
                "INSERT INTO mart.fact_full_transition VALUES ('base-run', '2.1.0', ?, ?, 'public-product-1', ?)",
                [period, stock_code, action],
            )
        connection.execute(
            """
            CREATE TABLE mart.fact_top10_transition (
                run_id VARCHAR, schema_version VARCHAR, report_period_end DATE,
                stock_code VARCHAR, product_id VARCHAR, action VARCHAR
            )
            """
        )
        connection.execute(
            "INSERT INTO mart.fact_top10_transition VALUES "
            "('base-run', '2.1.0', DATE '2026-03-31', '600001.SH', 'public-product-1', 'add')"
        )


def _company_rows() -> list[dict]:
    def row(
        period: str,
        holder: str,
        vehicle: str | None,
        shares: float,
        market_value: float,
        *,
        endpoint: str = "top10_holders",
        version: str = "v1",
        manager_id: str | None = "manager-1",
        manager_name: str | None = "Manager One",
        account_id: str | None = "account-1",
        accounts_disjoint: bool = True,
        stock_code: str = "600001.SH",
        public_fund_product_id: str | None = None,
        institution_class: str = "SOCIAL_PENSION",
        subtype: str = "NATIONAL_SOCIAL_SECURITY_PORTFOLIO",
        pagination_complete: bool = True,
        latest_valid: bool = True,
    ) -> dict:
        return {
            "report_period_end": period,
            "stock_code": stock_code,
            "stock_name": "Example Stock",
            "holder_name": holder,
            "holder_name_normalized": holder,
            "source_endpoint": endpoint,
            "announcement_version": version,
            "vehicle_id": vehicle,
            "institution_class": institution_class,
            "institution_subtype": subtype,
            "manager_id": manager_id,
            "manager_name": manager_name,
            "hold_amount": shares,
            "market_value": market_value,
            "pagination_complete": pagination_complete,
            "request_period_matched": True,
            "latest_valid": latest_valid,
            "unit_status": "CLEAR",
            "denominator_status": "CLEAR",
            "account_id": account_id,
            "accounts_disjoint": accounts_disjoint,
            "public_fund_product_id": public_fund_product_id,
        }

    rows = [
        # A complete prior/current pair. The current total and floating rows are identical evidence.
        row("2025-12-31", "Social 114", "social-114", 100.0, 2000.0),
        row("2026-03-31", "Social 114", "social-114", 120.0, 2400.0),
        row("2026-03-31", "Social 114", "social-114", 120.0, 2400.0, endpoint="top10_floatholders"),
        # Present only at the prior period: this must be an EXITED_TOP10 scope event only.
        row("2025-12-31", "Social Exit", "social-exit", 80.0, 1600.0),
        # Present only at the current period: this must be an ENTERED_TOP10 scope event only.
        row("2026-03-31", "Social Enter", "social-enter", 40.0, 800.0),
        # The current snapshot is fetched but explicitly partial, so the pair is not comparable.
        row("2025-12-31", "Social Partial", "social-partial", 30.0, 600.0, stock_code="600002.SH"),
        row("2026-03-31", "Social Partial", "social-partial", 31.0, 620.0, stock_code="600002.SH", pagination_complete=False),
        # One vehicle with two disjoint stable accounts and two managers: value is vehicle grain, count is manager grain.
        row("2026-03-31", "Social CoManaged", "social-comanaged", 10.0, 100.0, manager_id="manager-a", manager_name="Manager A", account_id="account-a"),
        row("2026-03-31", "Social CoManaged", "social-comanaged", 20.0, 200.0, manager_id="manager-b", manager_name="Manager B", account_id="account-b"),
        # Two ambiguous accounts: they must not be summed into a canonical position.
        row("2026-03-31", "Social Ambiguous", "social-ambiguous", 5.0, 50.0, account_id=None, accounts_disjoint=False),
        row("2026-03-31", "Social Ambiguous", "social-ambiguous", 7.0, 70.0, account_id=None, accounts_disjoint=False),
        # Company-side public evidence must not mint a second public-fund position.
        row(
            "2026-03-31",
            "Public Active Fund",
            "public-product-1",
            120.0,
            1200.0,
            manager_id=None,
            manager_name=None,
            account_id=None,
            institution_class="PUBLIC_FUND",
            subtype="ACTIVE_PUBLIC_FUND",
            endpoint="top10_floatholders",
            public_fund_product_id="public-product-1",
        ),
        # Internal capital is visible but excluded from external and active rollups.
        row(
            "2026-03-31",
            "Issuer Employee Stock Ownership Plan",
            "employee-plan-1",
            50.0,
            500.0,
            institution_class="EMPLOYEE_INTERNAL",
            subtype="EMPLOYEE_STOCK_OWNERSHIP_PLAN",
        ),
        # Custodian/nominee channel is evidence-only and not count eligible.
        row(
            "2026-03-31",
            "Custodian Registration Account",
            "custodian-1",
            60.0,
            600.0,
            institution_class="NOMINEE_CHANNEL",
            subtype="CUSTODIAN",
        ),
        row(
            "2026-03-31",
            "Nominee Holder",
            "nominee-1",
            70.0,
            700.0,
            institution_class="NOMINEE_CHANNEL",
            subtype="NOMINEE",
        ),
        # No vehicle identity means unresolved/unknown and must be quarantined.
        row(
            "2026-03-31",
            "Unresolved Holder",
            None,
            25.0,
            250.0,
            institution_class="UNCLASSIFIED",
            subtype="UNKNOWN",
            manager_id=None,
            manager_name=None,
            account_id=None,
            accounts_disjoint=False,
        ),
    ]
    return rows


def _write_company_parquet(path: Path, rows: list[dict]) -> None:
    with duckdb.connect() as connection:
        connection.execute(
            """
            CREATE TABLE normalized_company (
                report_period_end DATE, stock_code VARCHAR, stock_name VARCHAR,
                holder_name VARCHAR, holder_name_normalized VARCHAR, source_endpoint VARCHAR,
                announcement_version VARCHAR, vehicle_id VARCHAR, institution_class VARCHAR,
                institution_subtype VARCHAR, manager_id VARCHAR, manager_name VARCHAR,
                hold_amount DOUBLE, market_value DOUBLE, pagination_complete BOOLEAN,
                request_period_matched BOOLEAN, latest_valid BOOLEAN, unit_status VARCHAR,
                denominator_status VARCHAR, account_id VARCHAR, accounts_disjoint BOOLEAN
                , public_fund_product_id VARCHAR
            )
            """
        )
        connection.executemany(
            "INSERT INTO normalized_company VALUES (" + ", ".join("?" for _ in COMPANY_COLUMNS) + ")",
            [tuple(item[column] for column in COMPANY_COLUMNS) for item in rows],
        )
        connection.execute("COPY normalized_company TO ? (FORMAT PARQUET)", [str(path)])


def _write_coverage_parquet(path: Path) -> None:
    rows = [
        ("top10_holders", "COMPANY_TOP10_TOTAL", "COMPANY_TOP10_TOTAL", "600001.SH", "20251231", "20251231", "COMPLETE", True, True, True, "CLEAR", "CLEAR", 2, "fixture://600001/20251231", "1" * 64),
        ("top10_holders", "COMPANY_TOP10_TOTAL", "COMPANY_TOP10_TOTAL", "600001.SH", "20260331", "20260331", "COMPLETE", True, True, True, "CLEAR", "CLEAR", 7, "fixture://600001/20260331", "2" * 64),
        ("top10_holders", "COMPANY_TOP10_TOTAL", "COMPANY_TOP10_TOTAL", "600002.SH", "20251231", "20251231", "COMPLETE", True, True, True, "CLEAR", "CLEAR", 1, "fixture://600002/20251231", "3" * 64),
        ("top10_holders", "COMPANY_TOP10_TOTAL", "COMPANY_TOP10_TOTAL", "600002.SH", "20260331", "20260331", "PARTIAL", False, True, True, "CLEAR", "CLEAR", 1, "fixture://600002/20260331", "4" * 64),
        ("top10_floatholders", "COMPANY_TOP10_FLOAT", "COMPANY_TOP10_FLOAT", "600001.SH", "20260331", "20260331", "COMPLETE", True, True, True, "CLEAR", "CLEAR", 2, "fixture://600001/20260331/float", "5" * 64),
    ]
    with duckdb.connect() as connection:
        connection.execute(
            """
            CREATE TABLE coverage (
                source_endpoint VARCHAR, disclosure_scope VARCHAR,
                disclosure_scope_family VARCHAR, stock_code VARCHAR,
                requested_period VARCHAR, provider_returned_period VARCHAR,
                status VARCHAR, pagination_complete BOOLEAN,
                request_period_matched BOOLEAN, latest_valid BOOLEAN,
                unit_status VARCHAR, denominator_status VARCHAR,
                row_count BIGINT, ledger_path VARCHAR, ledger_sha256 VARCHAR
            )
            """
        )
        connection.executemany(
            "INSERT INTO coverage VALUES (" + ", ".join("?" for _ in range(15)) + ")",
            rows,
        )
        connection.execute("COPY coverage TO ? (FORMAT PARQUET)", [str(path)])


def _write_config(tmp_path: Path, base_hash: str, *, candidate_dir: str = "candidates") -> Path:
    config_path = tmp_path / "institution.toml"
    config_path.write_text(
        f"""
[release]
published_period_ends = ["2023-03-31", "2026-03-31"]

[institution]
enabled = true
schema_version = "2.2.0"
formal_max_period_end = "2026-03-31"
comparison_baseline = "2022-12-31"
count_unit_default = "manager"
base_sha256 = "{base_hash}"

[institution.paths]
base_db = "base.duckdb"
output_db = "sidecar.duckdb"
candidate_dir = "{candidate_dir}"
raw_dir = "raw"
normalized_dir = "normalized"
reference_dir = "reference"
report_dir = "reports"
export_dir = "exports"
runtime_dir = "runtime"
""".strip(),
        encoding="utf-8",
    )
    return config_path


def _fixture(tmp_path: Path, *, with_company_rows: bool = True):
    base_path = tmp_path / "base.duckdb"
    _write_base(base_path)
    normalized = tmp_path / "normalized"
    normalized.mkdir()
    if with_company_rows:
        _write_company_parquet(normalized / "company.parquet", _company_rows())
        _write_coverage_parquet(normalized / "institution_holder_coverage.parquet")
    base_hash = sha256_file(base_path)
    config = load_institution_config(_write_config(tmp_path, base_hash))
    return config, base_path, base_hash


def _read_rows(db: Path, sql: str, params: list | None = None):
    with duckdb.connect(str(db), read_only=True) as connection:
        return connection.execute(sql, params or []).fetchall()


def test_adversarial_fixture_declares_all_required_cases() -> None:
    assert _case_ids() == {
        "public_authority_identity_and_amounts",
        "company_scope_is_not_economic_action",
        "noncomparable_scope_is_fail_closed",
        "total_float_and_public_company_rows_are_evidence_only",
        "manager_and_vehicle_grains_are_distinct",
        "unknown_custodian_nominee_are_excluded",
        "query_inputs_are_parameterized",
        "base_hash_and_atomic_publication",
    }


def test_public_v21_identity_and_amounts_reconcile_exactly(tmp_path: Path) -> None:
    config, base_path, base_hash = _fixture(tmp_path, with_company_rows=False)
    result = build_institution_sidecar(config, "adversarial-public")

    assert result["status"] == "PASSED"
    assert result["base_sha256"] == base_hash
    rows = _read_rows(
        config.output_db,
        """
        SELECT report_period_end, vehicle_id, representative_share_code, observed_shares,
               observed_market_value, source_authority, position_action
        FROM fact.observed_institution_position
        WHERE source_authority = 'V21_PRODUCT_DISCLOSURE'
        ORDER BY report_period_end
        """,
    )
    assert rows == [
        (date(2025, 12, 31), "public-product-1", "000001.OF", 100.0, 1000.0, "V21_PRODUCT_DISCLOSURE", "ADD"),
        (date(2026, 3, 31), "public-product-1", "000001.OF", 120.0, 1200.0, "V21_PRODUCT_DISCLOSURE", "ADD"),
    ]
    assert sha256_file(base_path) == base_hash


def test_scope_events_never_fabricate_new_exit_or_flow(tmp_path: Path) -> None:
    config, _base_path, _base_hash = _fixture(tmp_path)
    build_institution_sidecar(config, "adversarial-scope")

    events = _read_rows(
        config.output_db,
        """
        SELECT vehicle_id, scope_event, scope_comparable
        FROM fact.institution_scope_event
        WHERE report_period_end = DATE '2026-03-31'
          AND disclosure_scope_family = 'COMPANY_TOP10_TOTAL'
          AND vehicle_id IN ('social-enter', 'social-exit', 'social-114')
        ORDER BY vehicle_id
        """,
    )
    assert events == [
        ("social-114", "CONTINUED_TOP10", True),
        ("social-enter", "ENTERED_TOP10", True),
        ("social-exit", "EXITED_TOP10", True),
    ]
    assert _read_rows(
        config.output_db,
        """
        SELECT vehicle_id, position_action, observed_capital_flow
        FROM fact.observed_institution_position
        WHERE report_period_end = DATE '2026-03-31'
          AND vehicle_id IN ('social-enter', 'social-114')
        ORDER BY vehicle_id
        """,
    ) == [("social-114", "UNKNOWN", None), ("social-enter", "UNKNOWN", None)]
    assert _read_rows(
        config.output_db,
        """
        SELECT vehicle_id, position_action
        FROM fact.observed_institution_position
        WHERE vehicle_id = 'social-exit'
          AND report_period_end = DATE '2026-03-31'
        """,
    ) == []


def test_partial_company_page_is_quarantined_and_never_becomes_authoritative_position(tmp_path: Path) -> None:
    config, _base_path, _base_hash = _fixture(tmp_path)
    build_institution_sidecar(config, "adversarial-noncomparable")

    assert _read_rows(
        config.output_db,
        """
        SELECT is_quarantined, quarantine_reason
        FROM fact.holder_disclosure_observation
        WHERE vehicle_id = 'social-partial' AND report_period_end = DATE '2026-03-31'
        """,
    ) == [(True, "PAGINATION_INCOMPLETE_OR_MISSING")]
    assert _read_rows(
        config.output_db,
        """
        SELECT position_action, observed_capital_flow
        FROM fact.observed_institution_position
        WHERE vehicle_id = 'social-partial' AND report_period_end = DATE '2026-03-31'
        """,
    ) == []


def test_total_float_and_company_public_evidence_do_not_double_count(tmp_path: Path) -> None:
    config, _base_path, _base_hash = _fixture(tmp_path)
    build_institution_sidecar(config, "adversarial-dedup")

    assert _read_rows(
        config.output_db,
        """
        SELECT observed_shares, observed_market_value, source_observation_count
        FROM fact.observed_institution_position
        WHERE vehicle_id = 'social-114' AND report_period_end = DATE '2026-03-31'
        """,
    ) == [(120.0, 2400.0, 1)]
    assert _read_rows(
        config.output_db,
        """
        SELECT observed_shares, observed_market_value, source_observation_count
        FROM fact.observed_institution_position
        WHERE vehicle_id = 'public-product-1' AND report_period_end = DATE '2026-03-31'
        """,
    ) == [(120.0, 1200.0, 1)]
    assert _read_rows(
        config.output_db,
        """
        SELECT count(*)
        FROM audit.institution_dedup_conflict
        WHERE conflict_type = 'PUBLIC_FUND_V21_AUTHORITY'
          AND vehicle_id = 'public-product-1'
        """,
    ) == [(1,)]


def test_manager_count_is_distinct_from_vehicle_count_and_amount_stays_vehicle_grain(tmp_path: Path) -> None:
    config, _base_path, _base_hash = _fixture(tmp_path)
    build_institution_sidecar(config, "adversarial-grain")

    assert _read_rows(
        config.output_db,
        """
        SELECT observed_shares, observed_market_value
        FROM fact.observed_institution_position
        WHERE vehicle_id = 'social-comanaged' AND report_period_end = DATE '2026-03-31'
        """,
    ) == [(30.0, 300.0)]
    assert _read_rows(
        config.output_db,
        """
        SELECT vehicle_count, manager_count, observed_shares, observed_market_value
        FROM mart.stock_institution_period
        WHERE stock_code = '600001.SH' AND institution_class = 'SOCIAL_PENSION'
          AND report_period_end = DATE '2026-03-31'
          AND disclosure_scope_family = 'COMPANY_TOP10_TOTAL'
        """,
    ) == [(3, 3, 190.0, 3500.0)]
    assert _read_rows(
        config.output_db,
        """
        SELECT vehicle_count, manager_count, observed_shares, observed_market_value
        FROM mart.institution_stock_period
        WHERE institution_id = 'social-comanaged' AND report_period_end = DATE '2026-03-31'
        """,
    ) == [(1, 2, 30.0, 300.0)]
    assert _read_rows(
        config.output_db,
        """
        SELECT count(*)
        FROM fact.observed_institution_position
        WHERE vehicle_id = 'social-ambiguous' AND report_period_end = DATE '2026-03-31'
        """,
    ) == [(0,)]


def test_unknown_custodian_nominee_and_internal_flags_are_fail_closed(tmp_path: Path) -> None:
    config, _base_path, _base_hash = _fixture(tmp_path)
    build_institution_sidecar(config, "adversarial-eligibility")

    assert _read_rows(
        config.output_db,
        """
        SELECT count(*)
        FROM fact.observed_institution_position
        WHERE vehicle_id IN ('custodian-1', 'nominee-1')
        """,
    ) == [(0,)]
    assert _read_rows(
        config.output_db,
        """
        SELECT is_count_eligible, is_external_institution, is_active_secondary_market,
               is_employee_internal_capital
        FROM fact.observed_institution_position
        WHERE vehicle_id = 'employee-plan-1'
        """,
    ) == [(True, False, False, True)]
    assert _read_rows(
        config.output_db,
        """
        SELECT queue_reason, count(*)
        FROM quality.institution_classification_queue
        WHERE raw_holder_name = 'Unresolved Holder'
        GROUP BY queue_reason
        """,
    ) == [("UNRESOLVED_VEHICLE", 1)]


def test_queries_resolve_six_digits_and_reject_injection(tmp_path: Path) -> None:
    config, _base_path, _base_hash = _fixture(tmp_path, with_company_rows=False)
    build_institution_sidecar(config, "adversarial-query")

    result = get_stock_institutions(config, "600001", period="2026Q1", page_size=10)
    assert result.total == 1
    assert result.items[0]["stock_code"] == "600001.SH"
    with pytest.raises(InstitutionQueryValidationError):
        get_stock_institutions(config, "600001.SH; DROP TABLE fact.observed_institution_position")
    with pytest.raises(InstitutionQueryValidationError):
        get_institution(config, "PUBLIC_FUND:public-product-1' OR 1=1 --", period="2026Q1")
    injected = get_institution_quadrant(config, period="2026Q1", concept="AI' OR 1=1 --")
    assert injected.total == 0


def test_base_is_byte_identical_and_failed_build_does_not_replace_published_sidecar(tmp_path: Path) -> None:
    config, base_path, base_hash = _fixture(tmp_path, with_company_rows=False)
    build_institution_sidecar(config, "adversarial-atomic-success")
    base_bytes_before = base_path.read_bytes()
    output_bytes_before = config.output_db.read_bytes()
    output_hash_before = hashlib.sha256(output_bytes_before).hexdigest()

    with base_path.open("ab") as handle:
        handle.write(b"tamper")
    with pytest.raises(InstitutionConfigError, match="SHA-256"):
        build_institution_sidecar(config, "adversarial-hash-failure")
    assert config.output_db.read_bytes() == output_bytes_before
    assert hashlib.sha256(config.output_db.read_bytes()).hexdigest() == output_hash_before

    # Restore only the temporary fixture to exercise a failure after a temp output exists.
    base_path.write_bytes(base_bytes_before)
    assert sha256_file(base_path) == base_hash
    invalid = config.normalized_dir / "broken.parquet"
    invalid.write_bytes(b"not a parquet file")
    with pytest.raises(Exception):
        build_institution_sidecar(config, "adversarial-source-failure")
    assert config.output_db.read_bytes() == output_bytes_before
    assert not list(config.output_db.parent.glob(".sidecar.adversarial-source-failure.tmp.duckdb"))
    assert sha256_file(base_path) == base_hash


def test_config_rejects_path_escape_before_any_build(tmp_path: Path) -> None:
    base_path = tmp_path / "base.duckdb"
    _write_base(base_path)
    digest = sha256_file(base_path)
    with pytest.raises(InstitutionConfigError, match="candidate_dir"):
        load_institution_config(_write_config(tmp_path, digest, candidate_dir="../outside"))
