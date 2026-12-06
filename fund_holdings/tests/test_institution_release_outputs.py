from __future__ import annotations

import csv
from pathlib import Path

import duckdb
import pyarrow.parquet as pq
import pytest

from fund_holdings.institution_audit import (
    InstitutionReleaseAuditError,
    audit_institution_release,
    require_passed_institution_release,
)
from fund_holdings.institution_export import export_institution_research
from fund_holdings.institution_report import build_institution_report

# The fixture constructs a fresh V2.1 base, normalised company evidence and a
# V2.2 sidecar under pytest's tmp_path; production DuckDB files are never used.
from test_institution_queries import _published_sidecar


def _check(result: dict, check_id: str) -> dict:
    return next(item for item in result["checks"] if item["id"] == check_id)


def test_passed_release_produces_readable_chinese_report_and_research_exports(tmp_path: Path) -> None:
    config = _published_sidecar(tmp_path)

    # Report/export creation is a normal pre-publication step.  The release
    # manifests are written only after all attestable artifacts exist.
    report = build_institution_report(config)
    exports = export_institution_research(config)
    web_dist = config.output_db.parent / "web-dist"
    web_dist.mkdir()
    (web_dist / "index.html").write_text("<main>Institution V2.2</main>\n", encoding="utf-8")

    normal = audit_institution_release(config, write_manifest=True)
    audit = audit_institution_release(config, hard=True, write_manifest=True)

    assert normal["status"] == "PASSED"
    assert audit["status"] == "PASSED"
    assert audit["formal_max_period_end"] == "2026-03-31"
    assert audit["q2_included"] is False
    assert Path(audit["manifest_path"]).parent == config.runtime_dir
    assert Path(audit["manifest_path"]).is_file()
    assert _check(audit, "coverage_completeness_and_status_semantics")["passed"] is True
    assert _check(audit, "adversarial_scope_identity_and_legacy_guards")["passed"] is True

    markdown = Path(report["markdown_path"])
    html = Path(report["html_path"])
    position_csv = Path(exports["position_csv"])
    position_parquet = Path(exports["position_parquet"])
    assert markdown.is_file() and html.is_file()
    assert "公司前十大股东、前十大流通股东只代表已观察到的下限" in markdown.read_text(encoding="utf-8")
    assert "经济动作与资本流均为未知或空值" in html.read_text(encoding="utf-8")
    assert position_csv.read_bytes().startswith(b"\xef\xbb\xbf")
    with position_csv.open(encoding="utf-8-sig", newline="") as handle:
        rows = list(csv.DictReader(handle))
    assert rows and "报告期" in rows[0] and "机构或产品ID" in rows[0]
    company_row = next(row for row in rows if row["披露范围家族"] == "COMPANY_TOP10_TOTAL")
    assert company_row["是否观察下限"] == "True"
    assert company_row["经济动作"] == "UNKNOWN"
    assert company_row["观察资本流"] == ""
    parquet = pq.read_table(position_parquet)
    assert "机构或产品ID" in parquet.column_names
    assert parquet.num_rows == exports["position_row_count"]


def test_scope_disappearance_or_company_flow_violation_blocks_all_publication(tmp_path: Path) -> None:
    config = _published_sidecar(tmp_path)
    with duckdb.connect(str(config.output_db)) as connection:
        connection.execute(
            """
            UPDATE fact.observed_institution_position
            SET position_action = 'EXIT', observed_capital_flow = -999.0
            WHERE source_authority = 'COMPANY_HOLDER_OBSERVATION'
            """
        )

    audit = audit_institution_release(config, hard=True)

    assert audit["status"] == "FAILED"
    guard = _check(audit, "adversarial_scope_identity_and_legacy_guards")
    assert guard["passed"] is False
    assert guard["evidence"]["company_scope_rows_with_economic_action_or_flow"] == 1
    with pytest.raises(InstitutionReleaseAuditError):
        require_passed_institution_release(config, hard=True)
    with pytest.raises(InstitutionReleaseAuditError):
        build_institution_report(config)
    with pytest.raises(InstitutionReleaseAuditError):
        export_institution_research(config)
    assert not config.report_dir.exists()
    assert not config.export_dir.exists()


def test_q2_or_nonformal_period_is_a_failed_closed_release_boundary(tmp_path: Path) -> None:
    config = _published_sidecar(tmp_path)
    with duckdb.connect(str(config.output_db)) as connection:
        connection.execute(
            "UPDATE fact.observed_institution_position SET report_period_end = DATE '2026-06-30' "
            "WHERE source_authority = 'COMPANY_HOLDER_OBSERVATION'"
        )

    audit = audit_institution_release(config)

    assert audit["status"] == "FAILED"
    boundary = _check(audit, "formal_period_boundary_and_q2_exclusion")
    assert boundary["passed"] is False
    assert any("2026-06-30" in item["periods"] for item in boundary["evidence"]["violations"])
