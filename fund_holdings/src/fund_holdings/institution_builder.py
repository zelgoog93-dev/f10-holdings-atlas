"""Atomic DuckDB builder for the additive Institution Holdings V2.2 sidecar."""

from __future__ import annotations

import os
import re
import shutil
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any, Iterable

import duckdb

from .institution_config import (
    BASE_SCHEMA_VERSION,
    INSTITUTION_SCHEMA_VERSION,
    InstitutionConfig,
    InstitutionConfigError,
    load_institution_config,
    sha256_file,
    verify_base_sha256,
)
from .institutions import InstitutionSubtype, InstitutionTopClass, TRUTH_TABLE
from .periods import quarter_ends as _grid_quarter_ends
from .dbutil import quote_identifier as _identifier, sql_literal as _sql_literal
from .timeutil import new_run_id as _tu_new_run_id, now_utc as _now_utc, safe_run_id as _safe_run_id


from .institution_ddl import (
    BUILDER_VERSION,
    COMPANY_FLOAT_SCOPE,
    COMPANY_FLOAT_SCOPE_FAMILY,
    COMPANY_SCOPE_FAMILIES,
    COMPANY_SOURCE_AUTHORITY,
    COMPANY_TOTAL_SCOPE,
    COMPANY_TOTAL_SCOPE_FAMILY,
    PUBLIC_SCOPE,
    PUBLIC_SCOPE_FAMILY,
    PUBLIC_SOURCE_AUTHORITY,
    VALID_CLASSES,
    VALID_SUBTYPES,
    _create_schemas,
    _create_tables,
)
from .institution_base import (
    _append_public_action_source,
    _create_metadata,
    _create_public_action_source,
    _create_public_authority,
    _create_v21_product_registry,
    _create_v21_stock_metrics,
    _materialize_taxonomy,
    _verify_base_release,
)
from .institution_load import (
    _first_alias,
    _first_column,
    _load_normalization_coverage,
    _load_normalized_company_parquet,
    _normalized_parquets,
    _partition_normalized_sources,
    _relation_columns,
    _require_relation_columns,
    _source_date,
    _source_number,
    _source_text,
    _sql_list,
)
from .institution_facts import (
    _formal_quarter_ends,
    _materialize_company_evidence,
    _materialize_dimensions,
    _materialize_scope_events,
)
from .institution_marts import (
    _materialize_marts,
    _prune_comparison_baseline_from_formal_facts,
)
from .institution_gates import (
    _create_indexes,
    _materialize_presentation,
    _validate_release_gates,
)

_as_config = InstitutionConfig.from_any  # 8b: centralized in institution_config

def build_institution_sidecar(
    config: InstitutionConfig | str | Path,
    run_id: str | None = None,
) -> dict[str, Any]:
    """Build a V2.2 sidecar without opening the V2.1 base for writing."""

    resolved = _as_config(config)
    base_sha256 = verify_base_sha256(resolved)
    run_id = _safe_run_id(run_id or _new_run_id())
    target_path = resolved.output_db
    target_path.parent.mkdir(parents=True, exist_ok=True)
    temp_path = target_path.with_name(f".{target_path.stem}.{run_id}.tmp{target_path.suffix}")
    if temp_path.exists():
        temp_path.unlink()
    duckdb_temp_directory = resolved.runtime_dir / "duckdb-temp" / run_id
    if duckdb_temp_directory.exists():
        shutil.rmtree(duckdb_temp_directory)
    duckdb_temp_directory.mkdir(parents=True, exist_ok=True)

    source_paths = _normalized_parquets(resolved.normalized_dir)
    company_paths, quarantine_path, coverage_path = _partition_normalized_sources(source_paths)
    started_at = _now_utc()
    try:
        with duckdb.connect(str(temp_path)) as connection:
            _set_duckdb_limits(connection, resolved, duckdb_temp_directory)
            connection.execute(f"ATTACH {_sql_literal(resolved.base_db)} AS base (READ_ONLY)")
            base_release = _verify_base_release(connection)
            _create_schemas(connection)
            _create_tables(connection)
            _materialize_taxonomy(connection)
            _create_metadata(
                connection,
                config=resolved,
                run_id=run_id,
                started_at=started_at,
                base_release=base_release,
                base_sha256=base_sha256,
                normalized_parquet_count=len(source_paths),
            )
            _create_public_authority(connection, config=resolved, run_id=run_id)
            for source_path in company_paths:
                _load_normalized_company_parquet(
                    connection,
                    source_path=source_path,
                    run_id=run_id,
                    forced_quarantine=False,
                )
            if quarantine_path is not None:
                _load_normalized_company_parquet(
                    connection,
                    source_path=quarantine_path,
                    run_id=run_id,
                    forced_quarantine=True,
                )
            if coverage_path is not None:
                _load_normalization_coverage(connection, source_path=coverage_path, run_id=run_id)
            _materialize_company_evidence(connection, config=resolved, run_id=run_id)
            _materialize_dimensions(connection, run_id=run_id)
            _materialize_scope_events(connection, config=resolved, run_id=run_id)
            _materialize_marts(connection, config=resolved, run_id=run_id)
            _prune_comparison_baseline_from_formal_facts(
                connection,
                config=resolved,
                run_id=run_id,
            )
            _materialize_presentation(connection, run_id=run_id)
            release_status = "PUBLIC_ONLY" if not source_paths else "WITH_COMPANY_EVIDENCE"
            _validate_release_gates(connection, config=resolved, run_id=run_id)
            connection.execute(
                "UPDATE meta.institution_run_manifest "
                "SET status = 'PASSED', release_status = ?, completed_at = ? WHERE run_id = ?",
                [release_status, _now_utc(), run_id],
            )
            _create_indexes(connection)

        if verify_base_sha256(resolved) != base_sha256:
            raise InstitutionConfigError("V2.1 base SHA-256 changed while the sidecar was building")
        os.replace(temp_path, target_path)
        return {
            "status": "PASSED",
            "run_id": run_id,
            "base_schema_version": BASE_SCHEMA_VERSION,
            "institution_schema_version": INSTITUTION_SCHEMA_VERSION,
            "release_status": "PUBLIC_ONLY" if not source_paths else "WITH_COMPANY_EVIDENCE",
            "base_sha256": base_sha256,
            "output_db": str(target_path),
            "file_sha256": sha256_file(target_path),
            "normalized_parquet_count": len(source_paths),
        }
    except Exception:
        if temp_path.exists():
            temp_path.unlink()
        raise
    finally:
        shutil.rmtree(duckdb_temp_directory, ignore_errors=True)


def _set_duckdb_limits(
    connection: duckdb.DuckDBPyConnection,
    config: InstitutionConfig,
    temp_directory: Path,
) -> None:
    connection.execute(f"SET memory_limit = {_sql_literal(config.duckdb_memory_limit)}")
    connection.execute(f"SET max_temp_directory_size = {_sql_literal(config.duckdb_max_temp_directory_size)}")
    connection.execute(f"SET temp_directory = {_sql_literal(temp_directory)}")
    connection.execute(f"SET threads = {config.duckdb_threads}")
    connection.execute("SET preserve_insertion_order = false")


def _new_run_id() -> str:
    return _tu_new_run_id("institution_v2_2_")

# Mirrors the package's V2.1 builder entrypoint naming without altering its CLI wiring.
build = build_institution_sidecar
