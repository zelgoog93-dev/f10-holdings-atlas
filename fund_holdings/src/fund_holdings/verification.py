"""Bind verification-only Wind comparisons to a specific published candidate."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from typing import Any

import duckdb

from .normalization import now_utc
from .q2_refresh import _manifest, file_sha256


def refresh_wind_reconciliation(
    *, source_db: Path, sandbox_db: Path, adapter_path: Path,
    backend: Any | None = None,
) -> dict[str, Any]:
    """Rebind cached source keys before reconciliation; never write source facts."""
    source_db, sandbox_db = source_db.resolve(), sandbox_db.resolve()
    if source_db == sandbox_db:
        raise ValueError("verification sandbox must differ from authoritative source")
    if not sandbox_db.is_file():
        raise FileNotFoundError("existing Wind sandbox required")
    manifest = _manifest(source_db)
    if str(manifest.get("max_period_end")) != "2026-06-30" or manifest.get("status") != "PASSED":
        raise ValueError("Wind comparison requires an audited Q2 candidate")
    source_hash = file_sha256(source_db)
    if backend is None:
        specification = importlib.util.spec_from_file_location("q2_wind_adapter", adapter_path)
        if specification is None or specification.loader is None:
            raise RuntimeError("unable to load the configured Wind adapter")
        backend = importlib.util.module_from_spec(specification)
        sys.modules[specification.name] = backend
        specification.loader.exec_module(backend)
    with duckdb.connect(str(sandbox_db)) as connection:
        backend.initialize_schema(connection)
        # The legacy adapter refreshes only when its cached tables are absent.
        # Explicit rebinding prevents comparisons against a previous Q2 run.
        backend._refresh_source_snapshot(connection, source_database=source_db)
        result = backend.build_reconciliation(connection, source_database=source_db)
        tasks = backend.status_summary(connection)
        if file_sha256(source_db) != source_hash:
            raise RuntimeError("authoritative source changed during reconciliation")
        connection.execute("""
            CREATE OR REPLACE TABLE wind_reconcile.source_binding AS
            SELECT ?::VARCHAR AS source_run_id, ?::VARCHAR AS source_schema_version,
                   ?::VARCHAR AS source_sha256, ?::VARCHAR AS source_db,
                   ?::VARCHAR AS reconciled_at, 'keys_only'::VARCHAR AS comparison_scope,
                   FALSE AS production_write_enabled
        """, [manifest["run_id"], manifest["schema_version"], source_hash,
              str(source_db), now_utc()])
    return {**result, "tasks": tasks, "source_run_id": manifest["run_id"],
            "source_sha256": source_hash, "comparison_scope": "keys_only",
            "production_write_enabled": False}
