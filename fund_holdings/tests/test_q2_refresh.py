from __future__ import annotations

from dataclasses import replace
from datetime import date
from pathlib import Path

import duckdb
import pytest
from fund_holdings.disclosure import disclosure_summary

from fund_holdings import q2_refresh
from fund_holdings.config import Config


def test_acquisition_complete_is_not_disclosure_complete() -> None:
    rows = [
        {"fund_share_code": "A", "coverage_status": "DISCLOSED_WITH_A_SHARE_ROWS"},
        {"fund_share_code": "B", "coverage_status": "NOT_AVAILABLE",
         "request_state": "EMPTY_UNCONFIRMED"},
    ]
    summary = disclosure_summary(rows)
    assert summary["acquisition_complete"] is True
    assert summary["coverage_complete"] is False
    assert summary["empty_unconfirmed_count"] == 1
    assert summary["unconfirmed_count"] == 1


def test_unknown_empty_unrequested_and_failure_are_not_interchangeable() -> None:
    summary = disclosure_summary([
        {"fund_share_code": "A", "request_state": "NOT_REQUESTED_NONE"},
        {"fund_share_code": "B", "request_state": "EMPTY_UNCONFIRMED"},
        {"fund_share_code": "C", "coverage_status": "CALL_FAILED"},
        {"fund_share_code": "D", "request_state": "NO_TARGET_PERIOD_FALLBACK"},
    ])
    assert summary["acquisition_complete"] is False
    assert summary["unrequested_count"] == summary["empty_unconfirmed_count"] == 1
    assert summary["failed_count"] == summary["other_unconfirmed_count"] == 1
    assert disclosure_summary([])["coverage_complete"] is False


def test_conflicting_share_coverage_fails_closed() -> None:
    with pytest.raises(ValueError, match="conflicting coverage"):
        disclosure_summary([
            {"fund_share_code": "A", "coverage_status": "DISCLOSED_WITH_A_SHARE_ROWS"},
            {"fund_share_code": "A", "coverage_status": "NOT_AVAILABLE"},
        ])


def test_unknown_request_history_cannot_claim_completed_acquisition() -> None:
    summary = disclosure_summary([{"fund_share_code": "A", "coverage_status": "NOT_AVAILABLE"}])
    assert summary["unknown_request_count"] == 1
    assert summary["acquisition_complete"] is False


def _config(tmp_path: Path) -> Config:
    config_path = tmp_path / "release.toml"
    config_path.write_text("test-release", encoding="utf-8")
    return Config(
        config_path=config_path, project_name="fund_holdings", schema_version="2.1.0",
        comparison_baseline=date(2022, 12, 31), published_period_start=date(2023, 3, 31),
        max_period_end=date(2026, 6, 30), max_period_label="2026Q2",
        published_period_ends=(date(2023, 3, 31), date(2026, 6, 30)),
        release_status="QUARTERLY_COMPLETE", full_disclosure_period_ends=(date(2022, 12, 31),),
        legacy_snapshot_table="research.snapshot", legacy_read_only=True,
        supplemental_snapshot=None, supplemental_coverage=None, company_tracking_dir=None,
        legacy_db=tmp_path / "legacy.duckdb", market_cache=tmp_path / "market",
        output_dir=tmp_path, output_db=tmp_path / "production.duckdb",
        report_dir=tmp_path / "reports", export_dir=tmp_path / "exports",
        web_dist_path=tmp_path / "web", web_dist_fallback_path=tmp_path / "web-fallback",
        runtime_dir=tmp_path / "runtime", run_lock=tmp_path / "runtime" / "lock",
        jobs_dir=tmp_path / "runtime" / "jobs", heartbeat_seconds=15,
        bind_host="127.0.0.1", bind_port=8765,
    )


def _prepared_run(tmp_path: Path) -> q2_refresh.Q2Refresh:
    config = _config(tmp_path)
    config.output_db.write_bytes(b"previous database")
    run = q2_refresh.Q2Refresh(config, tmp_path / "q2-test-run")
    run.work_dir.mkdir()
    run.snapshot.write_bytes(b"snapshot")
    run.coverage.write_bytes(b"coverage")
    run.candidate.write_bytes(b"candidate database")
    run._state("BUILD_VERIFIED", snapshot_sha256=q2_refresh.file_sha256(run.snapshot),
               coverage_sha256=q2_refresh.file_sha256(run.coverage),
               candidate_sha256=q2_refresh.file_sha256(run.candidate),
               baseline_sha256=q2_refresh.file_sha256(config.output_db))
    return run


def test_publication_retains_candidate_and_recoverable_previous_release(tmp_path, monkeypatch) -> None:
    run = _prepared_run(tmp_path)
    monkeypatch.setattr(q2_refresh, "_run_read_only_release_audits",
                        lambda *args: ({"status": "PASSED"}, {"status": "PASSED"}))
    receipt = run.publish()
    assert receipt["state"] == "PUBLISHED"
    assert run.config.output_db.read_bytes() == run.candidate.read_bytes()
    assert Path(receipt["backup"]).read_bytes() == b"previous database"


def test_publication_rolls_back_on_post_publish_audit_failure(tmp_path, monkeypatch) -> None:
    run = _prepared_run(tmp_path)
    calls = 0

    def audit(*args):
        nonlocal calls
        calls += 1
        if calls == 2:
            raise RuntimeError("post publication failure")
        return {"status": "PASSED"}, {"status": "PASSED"}

    monkeypatch.setattr(q2_refresh, "_run_read_only_release_audits", audit)
    with pytest.raises(RuntimeError, match="post publication failure"):
        run.publish()
    assert run.config.output_db.read_bytes() == b"previous database"
    assert run.candidate.read_bytes() == b"candidate database"
    assert run.receipt["state"] == "PUBLISH_FAILED"


@pytest.mark.parametrize("changed", ["candidate", "production", "snapshot"])
def test_publication_rejects_changed_evidence_before_any_write(tmp_path, monkeypatch, changed) -> None:
    run = _prepared_run(tmp_path)
    path = {"candidate": run.candidate, "production": run.config.output_db,
            "snapshot": run.snapshot}[changed]
    path.write_bytes(b"changed")
    before = run.config.output_db.read_bytes()
    with pytest.raises(RuntimeError, match="changed"):
        run.publish()
    assert run.config.output_db.read_bytes() == before
    assert not list(tmp_path.glob("*.previous.duckdb"))


def test_q2_key_comparison_uses_published_fact_grain(tmp_path) -> None:
    previous, candidate = tmp_path / "previous.db", tmp_path / "candidate.db"
    for path, codes in ((previous, ["A", "B"]), (candidate, ["A", "C"])):
        with duckdb.connect(str(path)) as conn:
            conn.execute("CREATE SCHEMA core")
            conn.execute("CREATE TABLE core.fact_share_stock_disclosure "
                         "(fund_share_code VARCHAR, stock_code VARCHAR, report_period_end DATE)")
            conn.executemany("INSERT INTO core.fact_share_stock_disclosure VALUES (?, 'X', '2026-06-30')",
                             [(code,) for code in codes])
    assert q2_refresh.compare_q2_keys(candidate, previous) == {
        "candidate_keys": 2, "previous_keys": 2, "lost_keys": 1, "new_keys": 1,
    }


def test_complete_period_rows_cannot_automatically_promote_interim_release(tmp_path) -> None:
    run = _prepared_run(tmp_path)
    run.config = replace(run.config, release_status="INTERIM_COMPLETE")
    run._state("FETCH_VERIFIED", coverage={"coverage_complete": True})
    with pytest.raises(RuntimeError, match="separate full-report source-proof"):
        run.build()


def test_rebuild_archives_an_audited_candidate_without_discarding_evidence(tmp_path, monkeypatch) -> None:
    run = _prepared_run(tmp_path)
    monkeypatch.setattr(run, "build", lambda: run.receipt)
    run.rebuild()
    archive = Path(run.receipt["superseded_candidates"][0]["path"])
    assert archive.read_bytes() == b"candidate database"
    assert run.config.output_db.read_bytes() == b"previous database"
    assert run.receipt["state"] == "FETCH_VERIFIED"


@pytest.mark.parametrize("change_known_identity", [False, True])
def test_metadata_completion_is_separate_from_known_identity_changes(tmp_path, change_known_identity) -> None:
    config = _config(tmp_path)
    run = q2_refresh.Q2Refresh(config, tmp_path / "metadata-run")
    run.work_dir.mkdir()
    for path, current in ((config.output_db, False), (run.candidate, True)):
        with duckdb.connect(str(path)) as connection:
            connection.execute("CREATE SCHEMA core")
            connection.execute("CREATE TABLE core.fact_share_stock_disclosure "
                               "(fund_share_code VARCHAR, product_id VARCHAR, share_name VARCHAR, "
                               "fund_company_namespace VARCHAR, report_period_end DATE)")
            connection.executemany("INSERT INTO core.fact_share_stock_disclosure VALUES (?, ?, ?, ?, '2026-06-30')", [
                ("missing", "completed" if current else "unknown", "Filled name" if current else None,
                 "Manager" if current else None),
                ("known", "changed" if current and change_known_identity else "stable", "Known name", "Manager"),
            ])
    run._state("BUILD_VERIFIED")
    if change_known_identity:
        with pytest.raises(RuntimeError, match="known fund identities changed"):
            run.validate_product_metadata()
    else:
        result = run.validate_product_metadata()
        assert result["metadata_completed_shares"] == 1
        assert result["known_identity_changes"] == 0
