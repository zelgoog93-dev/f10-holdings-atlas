from __future__ import annotations

from pathlib import Path

import duckdb
import pytest

import fund_holdings.institution_audit as institution_audit
from fund_holdings.institution_audit import audit_institution_release
from fund_holdings.institution_config import load_institution_config, sha256_file
from fund_holdings.institution_export import export_institution_research
from fund_holdings.institution_report import build_institution_report

from test_institution_queries import _published_sidecar


def _check(result: dict, check_id: str) -> dict:
    return next(item for item in result["checks"] if item["id"] == check_id)


def _publish_artifacts(config) -> None:
    build_institution_report(config)
    export_institution_research(config)
    web_dist = config.output_db.parent / "web-dist"
    web_dist.mkdir(exist_ok=True)
    (web_dist / "index.html").write_text("<main>institution audit fixture</main>\n", encoding="utf-8")


def _write_normal_audit(config) -> dict:
    normal = audit_institution_release(config, write_manifest=True)
    assert normal["status"] == "PASSED"
    return normal


def _refresh_configured_base_hash(config):
    new_hash = sha256_file(config.base_db)
    content = config.config_path.read_text(encoding="utf-8")
    config.config_path.write_text(content.replace(config.base_sha256, new_hash), encoding="utf-8")
    refreshed = load_institution_config(config.config_path)
    with duckdb.connect(str(refreshed.output_db)) as connection:
        connection.execute("UPDATE meta.institution_run_manifest SET base_sha256 = ?", [new_hash])
        connection.execute("UPDATE meta.base_warehouse_reference SET base_sha256 = ?", [new_hash])
    return refreshed


def test_period_boundary_checks_only_formal_relations(tmp_path: Path) -> None:
    config = _published_sidecar(tmp_path)
    with duckdb.connect(str(config.output_db)) as connection:
        connection.execute("CREATE TABLE staging.nonformal_evidence_fixture (report_period_end DATE)")
        connection.execute(
            "INSERT INTO staging.nonformal_evidence_fixture VALUES (DATE '2024-02-20')"
        )

    result = audit_institution_release(config)

    boundary = _check(result, "formal_period_boundary_and_q2_exclusion")
    assert boundary["passed"] is True
    assert boundary["evidence"]["formal_min_period_end"] == "2023-03-31"


def test_period_boundary_rejects_q2_in_formal_relation(tmp_path: Path) -> None:
    config = _published_sidecar(tmp_path)
    with duckdb.connect(str(config.output_db)) as connection:
        connection.execute(
            "UPDATE presentation.institution_quadrant "
            "SET report_period_end = DATE '2026-06-30' "
            "WHERE rowid = (SELECT min(rowid) FROM presentation.institution_quadrant)"
        )

    result = audit_institution_release(config)

    boundary = _check(result, "formal_period_boundary_and_q2_exclusion")
    assert boundary["passed"] is False
    assert any(
        item["relation"] == "presentation.institution_quadrant"
        and "2026-06-30" in item["periods"]
        for item in boundary["evidence"]["violations"]
    )


def test_hard_audit_detects_artifact_drift_after_normal_audit(tmp_path: Path) -> None:
    config = _published_sidecar(tmp_path)
    _publish_artifacts(config)
    _write_normal_audit(config)

    report = config.report_dir / "机构持仓V2.2发布报告.md"
    report.write_text(report.read_text(encoding="utf-8") + "drift\n", encoding="utf-8")
    hard = audit_institution_release(config, hard=True)

    assert hard["status"] == "FAILED"
    contract = _check(hard, "hard_normal_audit_hash_contract")
    assert contract["passed"] is False
    assert "artifact_hashes" in contract["evidence"]["failures"]
    assert "report_outputs" in contract["evidence"]["artifact_differences"]


def test_hard_audit_rejects_empty_manager_mode_for_eligible_public_vehicles(tmp_path: Path) -> None:
    config = _published_sidecar(tmp_path)
    with duckdb.connect(str(config.output_db)) as connection:
        connection.execute("DELETE FROM bridge.vehicle_party_role WHERE party_role = 'MANAGER'")
        connection.execute("UPDATE mart.institution_class_period SET manager_count = 0")

    _publish_artifacts(config)
    _write_normal_audit(config)
    hard = audit_institution_release(config, hard=True)

    assert hard["status"] == "FAILED"
    manager = _check(hard, "hard_manager_mode_has_eligible_public_manager_mapping")
    assert manager["passed"] is False
    assert manager["evidence"]["eligible_public_vehicle_count"] > 0
    assert manager["evidence"]["mapped_manager_vehicle_count"] == 0


def test_hard_audit_rejects_namespace_only_partial_manager_mappings(tmp_path: Path) -> None:
    config = _published_sidecar(tmp_path)
    with duckdb.connect(str(config.output_db)) as connection:
        connection.execute(
            """
            UPDATE staging.v21_public_source
            SET fund_manager = NULL,
                fund_company_namespace = CASE stock_code
                    WHEN '600001.SH' THEN 'Namespace Manager One'
                    ELSE 'Namespace Manager Two'
                END
            WHERE product_id = 'public-1'
            """
        )
        connection.execute(
            """
            UPDATE bridge.vehicle_party_role
            SET party_entity_id = 'MANAGER:namespace manager one', party_name = 'Namespace Manager One'
            WHERE party_role = 'MANAGER' AND vehicle_id = 'public-1'
            """
        )
        connection.execute(
            """
            UPDATE dim.institution_entity
            SET entity_id = 'MANAGER:namespace manager one', entity_name = 'Namespace Manager One'
            WHERE entity_id = 'MANAGER:public manager'
            """
        )

    _publish_artifacts(config)
    _write_normal_audit(config)
    hard = audit_institution_release(config, hard=True)

    assert hard["status"] == "FAILED"
    manager = _check(hard, "hard_manager_mode_has_eligible_public_manager_mapping")
    assert manager["passed"] is False
    assert manager["evidence"]["source_named_manager_descriptor_count"] == 2
    assert manager["evidence"]["matched_authoritative_manager_descriptor_count"] == 1
    assert manager["evidence"]["source_named_descriptors_missing_manager"] == 1


def test_hard_audit_reconciles_q1_public_actions_to_top10_transition_source(tmp_path: Path) -> None:
    config = _published_sidecar(tmp_path)
    with duckdb.connect(str(config.base_db)) as connection:
        connection.execute(
            """
            CREATE TABLE mart.fact_top10_transition (
                report_period_end DATE, stock_code VARCHAR, product_id VARCHAR, action VARCHAR
            )
            """
        )
        connection.execute(
            "INSERT INTO mart.fact_top10_transition VALUES (DATE '2026-03-31', '600001.SH', 'public-1', 'add')"
        )
    config = _refresh_configured_base_hash(config)
    with duckdb.connect(str(config.output_db)) as connection:
        connection.execute(
            """
            UPDATE fact.observed_institution_position
            SET position_action = 'UNKNOWN', action_evidence_source = NULL
            WHERE source_authority = 'V21_PRODUCT_DISCLOSURE'
              AND report_period_end = DATE '2026-03-31'
              AND stock_code = '600001.SH' AND vehicle_id = 'public-1'
            """
        )

    _publish_artifacts(config)
    _write_normal_audit(config)
    hard = audit_institution_release(config, hard=True)

    assert hard["status"] == "FAILED"
    actions = _check(hard, "hard_public_actions_reconcile_to_v21_transition")
    assert actions["passed"] is False
    assert actions["evidence"]["expected_action_marked_unknown_rows"] == 1


def test_hard_audit_rejects_index_evidence_collapsed_into_other_public_fund(tmp_path: Path) -> None:
    config = _published_sidecar(tmp_path)
    with duckdb.connect(str(config.output_db)) as connection:
        connection.execute(
            """
            UPDATE staging.v21_public_source
            SET product_name = '沪深300指数基金', representative_share_name = '指数份额', fund_type = '指数型'
            WHERE product_id = 'public-1'
            """
        )

    _publish_artifacts(config)
    _write_normal_audit(config)
    hard = audit_institution_release(config, hard=True)

    assert hard["status"] == "FAILED"
    subtype = _check(hard, "hard_public_subtypes_match_source_evidence")
    assert subtype["passed"] is False
    assert subtype["evidence"]["index_evidence_product_count"] == 1
    assert subtype["evidence"]["index_misclassified_product_count"] == 1


def test_classifier_package_drift_changes_implementation_aggregate_hash(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    config = _published_sidecar(tmp_path)
    package_dir = tmp_path / "implementation-package"
    classifier_dir = package_dir / "institutions"
    classifier_dir.mkdir(parents=True)
    (package_dir / "institution_audit.py").write_text("AUDIT = 1\n", encoding="utf-8")
    (package_dir / "institution_builder.py").write_text("BUILDER = 1\n", encoding="utf-8")
    classifier = classifier_dir / "classifier.py"
    classifier.write_text("CLASSIFIER = 'v1'\n", encoding="utf-8")

    monkeypatch.setattr(institution_audit, "__file__", str(package_dir / "institution_audit.py"))
    before = institution_audit._release_artifact_hashes(config)
    classifier.write_text("CLASSIFIER = 'v2'\n", encoding="utf-8")
    after = institution_audit._release_artifact_hashes(config)

    assert before["institution_implementation"]["sha256"] != after["institution_implementation"]["sha256"]
    assert before["aggregate_sha256"] != after["aggregate_sha256"]
    assert any(
        item["path"] == "institutions/classifier.py"
        for item in after["institution_implementation"]["files"]
    )
