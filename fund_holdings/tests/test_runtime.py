"""Tests for package-scoped run locking, heartbeat registration, and stale cleanup (F-05)."""

from __future__ import annotations

import json
import os
from pathlib import Path
from types import SimpleNamespace

import pytest

from fund_holdings.runtime import (
    PACKAGE_ID,
    RunLock,
    RunLockUnavailable,
    RuntimeSession,
    active_job_count,
    cleanup_stale_jobs,
    pid_is_alive,
    process_start_marker,
    runtime_self_test,
    utc_now,
)


def _config(tmp_path: Path) -> SimpleNamespace:
    return SimpleNamespace(
        run_lock=tmp_path / "runtime" / "fund_holdings.lock",
        jobs_dir=tmp_path / "runtime" / "jobs",
        heartbeat_seconds=1,
    )


def _stale_record(**overrides) -> dict:
    record = {
        "package": PACKAGE_ID,
        "command": "test",
        "job_id": "stale-job",
        "token": "stale-token",
        "pid": 0,  # pid 0 is never alive, so the record is stale by construction
        "process_start_marker": "unavailable",
        "created_at": utc_now(),
        "updated_at": utc_now(),
    }
    record.update(overrides)
    return record


def test_run_lock_acquire_refresh_release_cycle(tmp_path: Path) -> None:
    config = _config(tmp_path)
    lock = RunLock(config=config, command="build", job_id="job-1")
    lock.acquire()
    assert config.run_lock.is_file()
    payload = json.loads(config.run_lock.read_text(encoding="utf-8"))
    assert payload["package"] == PACKAGE_ID
    assert payload["command"] == "build"
    assert payload["pid"] == os.getpid()
    assert lock.refresh() is True
    lock.release()
    assert not config.run_lock.exists()
    # Double release is a no-op, and refresh without a token fails closed.
    lock.release()
    assert lock.refresh() is False


def test_second_lock_is_rejected_while_live_owner_holds(tmp_path: Path) -> None:
    config = _config(tmp_path)
    first = RunLock(config=config, command="build", job_id="job-1")
    first.acquire()
    second = RunLock(config=config, command="audit", job_id="job-2")
    with pytest.raises(RunLockUnavailable, match="fund_holdings"):
        second.acquire()
    first.release()


def test_stale_owned_lock_is_reclaimed(tmp_path: Path) -> None:
    config = _config(tmp_path)
    config.run_lock.parent.mkdir(parents=True, exist_ok=True)
    config.run_lock.write_text(json.dumps(_stale_record()) + "\n", encoding="utf-8")
    lock = RunLock(config=config, command="build", job_id="job-1")
    lock.acquire()
    assert lock.token is not None and lock.token != "stale-token"
    lock.release()


def test_foreign_lock_is_never_reclaimed(tmp_path: Path) -> None:
    config = _config(tmp_path)
    config.run_lock.parent.mkdir(parents=True, exist_ok=True)
    config.run_lock.write_text(json.dumps(_stale_record(package="other_tool")) + "\n", encoding="utf-8")
    with pytest.raises(RunLockUnavailable, match="not a verified stale"):
        RunLock(config=config, command="build", job_id="job-1").acquire()
    assert config.run_lock.is_file(), "foreign lock files must remain untouched"


def test_refresh_rejects_foreign_overwrite(tmp_path: Path) -> None:
    config = _config(tmp_path)
    lock = RunLock(config=config, command="build", job_id="job-1")
    lock.acquire()
    config.run_lock.write_text(json.dumps(_stale_record()) + "\n", encoding="utf-8")
    assert lock.refresh() is False


def test_runtime_session_registers_and_deregisters(tmp_path: Path) -> None:
    config = _config(tmp_path)
    with RuntimeSession(config, "build") as session:
        assert session.registration_path.is_file()
        record = json.loads(session.registration_path.read_text(encoding="utf-8"))
        assert record["package"] == PACKAGE_ID
        assert record["job_id"] == session.job_id
        assert active_job_count(config) == 1
        with pytest.raises(RunLockUnavailable):
            RuntimeSession(config, "audit").__enter__()
    assert not session.registration_path.exists()
    assert not config.run_lock.exists()
    assert active_job_count(config) == 0


def test_cleanup_stale_jobs_only_removes_stale_owned_records(tmp_path: Path) -> None:
    config = _config(tmp_path)
    config.jobs_dir.mkdir(parents=True)
    stale = config.jobs_dir / "stale.json"
    stale.write_text(json.dumps(_stale_record()), encoding="utf-8")
    live = config.jobs_dir / "live.json"
    live.write_text(
        json.dumps(
            _stale_record(pid=os.getpid(), process_start_marker=process_start_marker(os.getpid()))
        ),
        encoding="utf-8",
    )
    foreign = config.jobs_dir / "foreign.json"
    foreign.write_text(json.dumps(_stale_record(package="other_tool")), encoding="utf-8")
    garbage = config.jobs_dir / "garbage.json"
    garbage.write_text("not json", encoding="utf-8")

    removed = cleanup_stale_jobs(config)
    assert removed == [stale]
    assert live.is_file() and foreign.is_file() and garbage.is_file()
    assert active_job_count(config) == 1


def test_pid_helpers() -> None:
    assert pid_is_alive(os.getpid()) is True
    assert pid_is_alive(0) is False
    assert pid_is_alive(-1) is False
    marker = process_start_marker(os.getpid())
    assert marker is None or isinstance(marker, str)
    assert process_start_marker(0) is None


def test_runtime_self_test_passes() -> None:
    result = runtime_self_test()
    assert result["passed"] is True
