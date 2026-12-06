"""Restartable Q2 acquisition, candidate verification and guarded publication."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
from dataclasses import replace
from pathlib import Path
from typing import Any

import duckdb

from .builder import build
from .builder_publish import _run_read_only_release_audits
from .config import Config
from .disclosure import disclosure_summary
from .ingest import fetch_q2
from .normalization import now_utc, safe_run_id, sql_literal
from .runtime import RuntimeSession


def file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(8 * 1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    with temporary.open("w", encoding="utf-8") as handle:
        json.dump(payload, handle, ensure_ascii=False, indent=2, default=str)
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(temporary, path)


def _coverage(path: Path) -> dict[str, Any]:
    with duckdb.connect() as conn:
        cursor = conn.execute("SELECT * FROM read_parquet(?)", [str(path)])
        columns = [column[0] for column in cursor.description]
        rows = [dict(zip(columns, row, strict=True)) for row in cursor.fetchall()]
    return disclosure_summary(rows)


def _manifest(path: Path) -> dict[str, Any]:
    with duckdb.connect(str(path), read_only=True) as conn:
        cursor = conn.execute("SELECT * FROM meta.run_manifest")
        rows = cursor.fetchall()
        if len(rows) != 1:
            raise RuntimeError("expected exactly one published manifest")
        return dict(zip([column[0] for column in cursor.description], rows[0], strict=True))


def compare_q2_keys(candidate: Path, published: Path) -> dict[str, int]:
    """Reject silent loss of already published share/stock/period facts."""
    with duckdb.connect(str(candidate), read_only=True) as conn:
        conn.execute(f"ATTACH {sql_literal(published)} AS previous (READ_ONLY)")
        row = conn.execute("""
            WITH current_keys AS (
                SELECT fund_share_code, stock_code, report_period_end
                FROM core.fact_share_stock_disclosure
                WHERE report_period_end = DATE '2026-06-30'
            ), previous_keys AS (
                SELECT fund_share_code, stock_code, report_period_end
                FROM previous.core.fact_share_stock_disclosure
                WHERE report_period_end = DATE '2026-06-30'
            )
            SELECT (SELECT count(*) FROM current_keys),
                   (SELECT count(*) FROM previous_keys),
                   (SELECT count(*) FROM (SELECT * FROM previous_keys
                                         EXCEPT SELECT * FROM current_keys)),
                   (SELECT count(*) FROM (SELECT * FROM current_keys
                                         EXCEPT SELECT * FROM previous_keys))
        """).fetchone()
    return dict(zip(("candidate_keys", "previous_keys", "lost_keys", "new_keys"), row, strict=True))


class Q2Refresh:
    """Explicit phases retain raw evidence and a candidate before changing production."""

    def __init__(self, config: Config, work_dir: Path) -> None:
        if str(config.max_period_end) != "2026-06-30":
            raise ValueError("Q2 refresh requires the 2026-06-30 release config")
        self.config = config
        self.work_dir = work_dir.resolve()
        if self.work_dir == config.output_dir.resolve():
            raise ValueError("work_dir must be an isolated run directory")
        self.run_id = safe_run_id(self.work_dir.name)
        self.receipt_path = self.work_dir / "refresh_receipt.json"
        self.snapshot = self.work_dir / "snapshot.parquet"
        self.coverage = self.work_dir / "coverage.parquet"
        self.candidate = self.work_dir / "candidate.duckdb"
        self.receipt = (
            json.loads(self.receipt_path.read_text(encoding="utf-8"))
            if self.receipt_path.exists() else {}
        )
        config_hash = file_sha256(config.config_path)
        if self.receipt and self.receipt["config_sha256"] != config_hash:
            raise RuntimeError("release config changed; start a new run")
        self.receipt.update({"run_id": self.run_id, "config_path": str(config.config_path),
                             "config_sha256": config_hash, "period": "2026-06-30"})

    def _state(self, state: str, **evidence: Any) -> None:
        self.receipt.update({"state": state, "updated_at": now_utc(), **evidence})
        _write_json(self.receipt_path, self.receipt)

    def fetch(self) -> dict[str, Any]:
        if self.receipt.get("state") in {"FETCH_VERIFIED", "BUILD_VERIFIED", "PUBLISHED"}:
            raise RuntimeError("fetch already completed; start a new run for fresh data")
        self._state("FETCHING", baseline_manifest=_manifest(self.config.output_db))

        def progress(event: dict[str, Any]) -> None:
            self._state("FETCHING", progress=event)
            print(json.dumps(event, ensure_ascii=False), flush=True)

        result = fetch_q2(
            raw_dir=self.work_dir / "raw", ledger_path=self.work_dir / "task_ledger.jsonl",
            snapshot_path=self.snapshot, coverage_path=self.coverage,
            schema_db=self.config.legacy_db, schema_table=self.config.legacy_snapshot_table,
            metadata_db=self.config.output_db, fallback_mode="all", progress=progress,
        )
        coverage = _coverage(self.coverage)
        self._state(
            "FETCH_VERIFIED" if coverage["acquisition_complete"] else "FETCH_INCOMPLETE",
            fetch=result, coverage=coverage, snapshot_sha256=file_sha256(self.snapshot),
            coverage_sha256=file_sha256(self.coverage),
            interim_source_proof=False,
        )
        if not coverage["acquisition_complete"]:
            raise RuntimeError("acquisition has failed or unrequested shares; production unchanged")
        return self.receipt

    def _check_inputs(self) -> None:
        for path, key in ((self.snapshot, "snapshot_sha256"),
                          (self.coverage, "coverage_sha256")):
            if file_sha256(path) != self.receipt.get(key):
                raise RuntimeError("acquired input changed after verification")

    def _candidate_config(self) -> Config:
        return replace(self.config, output_db=self.candidate,
                       supplemental_snapshot=self.snapshot, supplemental_coverage=self.coverage)

    def validate_product_metadata(self) -> dict[str, int]:
        with duckdb.connect(str(self.candidate), read_only=True) as conn:
            conn.execute(f"ATTACH {sql_literal(self.config.output_db)} AS previous (READ_ONLY)")
            row = conn.execute("""
                WITH current_shares AS (
                    SELECT DISTINCT fund_share_code, product_id,
                           nullif(trim(share_name), '') IS NOT NULL
                           AND nullif(trim(fund_company_namespace), '') IS NOT NULL AS identified
                    FROM core.fact_share_stock_disclosure WHERE report_period_end='2026-06-30'
                ), previous_shares AS (
                    SELECT DISTINCT fund_share_code, product_id,
                           nullif(trim(share_name), '') IS NOT NULL
                           AND nullif(trim(fund_company_namespace), '') IS NOT NULL AS identified
                    FROM previous.core.fact_share_stock_disclosure WHERE report_period_end='2026-06-30'
                )
                SELECT count(*) FILTER (WHERE NOT p.identified),
                       count(*) FILTER (WHERE NOT n.identified),
                       count(*) FILTER (WHERE NOT p.identified AND n.identified),
                       count(*) FILTER (WHERE p.identified AND n.product_id IS DISTINCT FROM p.product_id)
                FROM current_shares n JOIN previous_shares p USING(fund_share_code)
            """).fetchone()
        result = dict(zip(("previous_unidentified_shares", "current_unidentified_shares",
                           "metadata_completed_shares", "known_identity_changes"), row, strict=True))
        if result["known_identity_changes"]:
            raise RuntimeError("known fund identities changed; explicit source adjudication required")
        self._state(self.receipt["state"], product_metadata_comparison=result)
        return result

    def build(self) -> dict[str, Any]:
        if self.receipt.get("state") not in {"FETCH_VERIFIED", "BUILDING", "BUILD_FAILED"}:
            raise RuntimeError("build requires a verified acquisition")
        self._check_inputs()
        if self.config.release_status == "INTERIM_COMPLETE":
            raise RuntimeError(
                "fund_portfolio period rows do not prove complete interim reports; "
                "a separate full-report source-proof workflow is required"
            )
        baseline_hash = file_sha256(self.config.output_db)
        company = self.config.company_tracking_dir
        company_quality = company / "company_tracking_quality_ledger.json" if company else None
        verification_inputs: dict[str, Any] = {"company_tracking_refreshed": False}
        if company_quality and company_quality.is_file():
            quality = json.loads(company_quality.read_text(encoding="utf-8"))
            verification_inputs.update({
                "company_quality_path": str(company_quality),
                "company_quality_sha256": file_sha256(company_quality),
                "company_quality": {key: quality.get(key) for key in
                                    ("period", "quality_status", "updated_at_utc", "holder_trade_window")},
                "company_stock_universe_count": len(quality.get("stock_universe", [])),
            })
        self._state("BUILDING", baseline_sha256=baseline_hash,
                    supplementary_verification_inputs=verification_inputs)
        result = build(self._candidate_config(), run_id=self.run_id)
        comparison = compare_q2_keys(self.candidate, self.config.output_db)
        if comparison["lost_keys"]:
            self._state("BUILD_FAILED", comparison=comparison)
            raise RuntimeError("published Q2 keys disappeared; adjudicate source revisions first")
        self._state("BUILD_VERIFIED", build=result, comparison=comparison,
                    candidate_sha256=file_sha256(self.candidate))
        return self.receipt

    def publish(self) -> dict[str, Any]:
        # Share the existing package lock with legacy writers and the service.
        # A live owner is a blocker, never grounds for killing a recorded PID.
        with RuntimeSession(self.config, "q2-publish"):
            return self._publish_verified()

    def rebuild(self) -> dict[str, Any]:
        """Retain a superseded audited candidate before rebuilding identical inputs."""
        if self.receipt.get("state") != "BUILD_VERIFIED":
            raise RuntimeError("rebuild requires an audited, unpublished candidate")
        self._check_inputs()
        candidate_hash = file_sha256(self.candidate)
        if candidate_hash != self.receipt["candidate_sha256"]:
            raise RuntimeError("candidate changed before rebuild")
        archive = self.work_dir / f"candidate.{candidate_hash[:16]}.superseded.duckdb"
        if archive.exists() or self.candidate.resolve().parent != self.work_dir:
            raise RuntimeError("unsafe or previously used candidate archive")
        os.replace(self.candidate, archive)
        superseded = self.receipt.get("superseded_candidates", [])
        superseded.append({"path": str(archive), "sha256": candidate_hash,
                           "build": self.receipt.get("build"),
                           "wind_verification": self.receipt.pop("wind_verification", None)})
        self._state("FETCH_VERIFIED", superseded_candidates=superseded)
        return self.build()

    def _publish_verified(self) -> dict[str, Any]:
        if self.receipt.get("state") not in {"BUILD_VERIFIED", "PUBLISH_FAILED"}:
            raise RuntimeError("publish requires a verified candidate")
        self._check_inputs()
        if file_sha256(self.candidate) != self.receipt["candidate_sha256"]:
            raise RuntimeError("candidate changed after audit")
        if file_sha256(self.config.output_db) != self.receipt["baseline_sha256"]:
            raise RuntimeError("production changed during refresh; rebase before publication")
        candidate_config = self._candidate_config()
        normal, hard = _run_read_only_release_audits(candidate_config, self.candidate)
        target = self.config.output_db
        staged = target.with_name(f".{target.stem}.{self.run_id}.publish.duckdb")
        backup = target.with_name(f"{target.stem}.{self.run_id}.previous.duckdb")
        if backup.exists() or staged.exists():
            raise RuntimeError("publication paths already exist; inspect recovery evidence")
        shutil.copy2(self.candidate, staged)
        if file_sha256(staged) != self.receipt["candidate_sha256"]:
            staged.unlink()
            raise RuntimeError("staged publication hash differs")
        if file_sha256(target) != self.receipt["baseline_sha256"]:
            staged.unlink()
            raise RuntimeError("production changed while preparing publication")
        self._state("PUBLISHING", backup=str(backup))
        try:
            os.replace(target, backup)
            try:
                os.replace(staged, target)
                _run_read_only_release_audits(candidate_config, target)
            except Exception:
                os.replace(backup, target)
                raise
        except Exception:
            staged.unlink(missing_ok=True)
            self._state("PUBLISH_FAILED")
            raise
        self._state("PUBLISHED", published_db=str(target), normal_audit=normal["status"],
                    hard_audit=hard["status"], published_sha256=file_sha256(target))
        return self.receipt
