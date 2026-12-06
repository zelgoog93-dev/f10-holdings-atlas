from pathlib import Path
from types import SimpleNamespace

import duckdb
from fund_holdings.verification import refresh_wind_reconciliation


def test_wind_source_cache_is_rebound_even_when_cached_tables_exist(tmp_path: Path) -> None:
    source, sandbox = tmp_path / "source.db", tmp_path / "wind.db"
    with duckdb.connect(str(source)) as connection:
        connection.execute("CREATE SCHEMA meta")
        connection.execute("""
            CREATE TABLE meta.run_manifest AS SELECT 'current-run' AS run_id,
                '2.1.0' AS schema_version, 'PASSED' AS status,
                DATE '2026-06-30' AS max_period_end
        """)
    with duckdb.connect(str(sandbox)) as connection:
        connection.execute("CREATE SCHEMA wind_reconcile")
        connection.execute("CREATE TABLE wind_reconcile.old_cache AS SELECT 'stale' AS run_id")
    events = []

    def refresh(connection, *, source_database):
        events.append("rebind")
        connection.execute("UPDATE wind_reconcile.old_cache SET run_id='current-run'")

    def reconcile(connection, *, source_database):
        events.append("compare")
        assert connection.execute("SELECT run_id FROM wind_reconcile.old_cache").fetchone()[0] == "current-run"
        return {"summary": []}

    result = refresh_wind_reconciliation(
        source_db=source, sandbox_db=sandbox, adapter_path=tmp_path / "unused.py",
        backend=SimpleNamespace(initialize_schema=lambda connection: None,
                                _refresh_source_snapshot=refresh,
                                build_reconciliation=reconcile,
                                status_summary=lambda connection: {"complete": False}),
    )
    assert events == ["rebind", "compare"]
    assert result["source_run_id"] == "current-run"
    assert result["production_write_enabled"] is False
    assert result["tasks"]["complete"] is False
    with duckdb.connect(str(sandbox), read_only=True) as connection:
        assert connection.execute("SELECT source_run_id FROM wind_reconcile.source_binding").fetchone()[0] == "current-run"
