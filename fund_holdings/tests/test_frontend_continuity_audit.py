from __future__ import annotations

from datetime import date
import importlib.util
from pathlib import Path

import duckdb


SCRIPT = Path(__file__).parents[1] / "scripts" / "audit_frontend_continuity.py"
SPEC = importlib.util.spec_from_file_location("audit_frontend_continuity", SCRIPT)
assert SPEC is not None and SPEC.loader is not None
AUDIT = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(AUDIT)


PERIODS = [date(2025, 3, 31), date(2025, 6, 30), date(2025, 9, 30)]


def test_base_audit_separates_repairable_loss_from_disclosure_gap() -> None:
    with duckdb.connect() as connection:
        connection.execute(
            """
            CREATE SCHEMA staging;
            CREATE SCHEMA presentation;
            CREATE TABLE staging.stock_selection (
                stock_code VARCHAR, stock_name VARCHAR, report_period_end DATE
            );
            INSERT INTO staging.stock_selection VALUES
                ('000001.SZ', '平安银行', DATE '2025-03-31'),
                ('000001.SZ', '平安银行', DATE '2025-09-30'),
                ('000002.SZ', '万科A', DATE '2025-03-31');
            CREATE TABLE presentation.stock_timeline AS
            SELECT * FROM staging.stock_selection WHERE stock_code = '000001.SZ';
            """
        )

        report = AUDIT.audit_base(connection, PERIODS)

    assert report["repairable_gap_points"] == 1
    assert report["repairable_rows"][0]["stock_code"] == "000002.SZ"
    assert report["sparse_gap_points"] == 1
    assert report["sparse_rows"][0]["missing_periods"] == ["2025-06-30"]


def test_institution_audit_does_not_treat_class_absence_as_presentation_loss() -> None:
    with duckdb.connect() as connection:
        connection.execute(
            """
            CREATE SCHEMA fact;
            CREATE SCHEMA presentation;
            CREATE TABLE fact.observed_institution_position (
                report_period_end DATE,
                stock_code VARCHAR,
                stock_name VARCHAR,
                institution_class VARCHAR,
                disclosure_scope_family VARCHAR
            );
            INSERT INTO fact.observed_institution_position VALUES
                (DATE '2025-03-31', '000001.SZ', '平安银行', 'BANK_INSURANCE', 'COMPANY_TOP10_TOTAL'),
                (DATE '2025-09-30', '000001.SZ', '平安银行', 'BANK_INSURANCE', 'COMPANY_TOP10_TOTAL');
            CREATE TABLE presentation.stock_institution_timeline AS
            SELECT * FROM fact.observed_institution_position;
            """
        )

        report = AUDIT.audit_institution(connection, PERIODS)

    assert report["repairable_gap_points"] == 0
    assert report["sparse_gap_points"] == 1
    assert report["class_sparse_gap_points"] == 1
    assert report["class_sparse_rows"][0]["classification"] == "DISCLOSURE_CLASS_GAP"


def test_institution_audit_detects_upstream_presentation_loss() -> None:
    with duckdb.connect() as connection:
        connection.execute(
            """
            CREATE SCHEMA fact;
            CREATE SCHEMA presentation;
            CREATE TABLE fact.observed_institution_position (
                report_period_end DATE,
                stock_code VARCHAR,
                stock_name VARCHAR,
                institution_class VARCHAR,
                disclosure_scope_family VARCHAR
            );
            INSERT INTO fact.observed_institution_position VALUES
                (DATE '2025-03-31', '000001.SZ', '平安银行', 'BANK_INSURANCE', 'COMPANY_TOP10_TOTAL');
            CREATE TABLE presentation.stock_institution_timeline AS
            SELECT * FROM fact.observed_institution_position WHERE FALSE;
            """
        )

        report = AUDIT.audit_institution(connection, PERIODS)

    assert report["repairable_gap_points"] == 1
    assert report["repairable_gap_stocks"] == 1
    assert report["repairable_rows"][0]["classification"] == "UPSTREAM_PRESENTATION_LOSS"
