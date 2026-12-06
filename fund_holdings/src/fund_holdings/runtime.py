"""Package-scoped run ownership, locking, and heartbeat support."""

from __future__ import annotations

import ctypes
import json
import os
import threading
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from typing import Any, TYPE_CHECKING

if TYPE_CHECKING:
    from .config import Config


PACKAGE_ID = "fund_holdings"


class RunLockUnavailable(RuntimeError):
    """Raised when a live package-owned run already holds the lock."""


from .timeutil import now_utc as utc_now  # 8c: centralized in timeutil


def process_start_marker(pid: int) -> str | None:
    """Return a stable creation marker for one PID when the OS exposes it."""

    if pid <= 0:
        return None
    if os.name == "nt":
        return _windows_process_start_marker(pid)
    proc_path = Path("/proc") / str(pid)
    try:
        return f"proc-ctime-ns:{proc_path.stat().st_ctime_ns}"
    except OSError:
        return None


def pid_is_alive(pid: int) -> bool:
    """Check one PID only; this package never scans processes by name."""

    if pid <= 0:
        return False
    if os.name == "nt":
        return _windows_pid_is_alive(pid)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False
    return True


def cleanup_stale_jobs(config: Config) -> list[Path]:
    """Remove stale records written by this package from its own registry only."""

    removed: list[Path] = []
    if not config.jobs_dir.is_dir():
        return removed
    for path in config.jobs_dir.glob("*.json"):
        record = _read_json(path)
        if _is_stale_owned_record(record):
            try:
                path.unlink()
                removed.append(path)
            except FileNotFoundError:
                pass
    return removed


def active_job_count(config: Config) -> int:
    """Count live records from this package registry, never OS process names."""

    if not config.jobs_dir.is_dir():
        return 0
    count = 0
    for path in config.jobs_dir.glob("*.json"):
        record = _read_json(path)
        if isinstance(record, dict) and record.get("package") == PACKAGE_ID and not _is_stale_owned_record(record):
            count += 1
    return count


@dataclass(slots=True)
class RunLock:
    config: Config
    command: str
    job_id: str
    token: str | None = None

    @property
    def path(self) -> Path:
        return self.config.run_lock

    def acquire(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        for attempt in range(2):
            token = uuid.uuid4().hex
            payload = self._payload(token)
            try:
                with self.path.open("x", encoding="utf-8") as handle:
                    json.dump(payload, handle, sort_keys=True)
                    handle.write("\n")
                self.token = token
                return
            except FileExistsError:
                if attempt == 0 and self._reclaim_stale_lock():
                    continue
                raise RunLockUnavailable(self._busy_message())

        raise RunLockUnavailable(self._busy_message())

    def refresh(self) -> bool:
        if not self.token:
            return False
        current = _read_json(self.path)
        if not _is_our_record(current, self.token):
            return False
        payload = dict(current)
        payload["updated_at"] = utc_now()
        _write_json(self.path, payload)
        return True

    def release(self) -> None:
        if not self.token:
            return
        current = _read_json(self.path)
        if _is_our_record(current, self.token):
            try:
                self.path.unlink()
            except FileNotFoundError:
                pass
        self.token = None

    def _payload(self, token: str) -> dict[str, Any]:
        now = utc_now()
        return {
            "package": PACKAGE_ID,
            "command": self.command,
            "job_id": self.job_id,
            "token": token,
            "pid": os.getpid(),
            "process_start_marker": process_start_marker(os.getpid()),
            "created_at": now,
            "updated_at": now,
        }

    def _reclaim_stale_lock(self) -> bool:
        record = _read_json(self.path)
        if not _is_stale_owned_record(record):
            return False
        try:
            self.path.unlink()
        except FileNotFoundError:
            return True
        return True

    def _busy_message(self) -> str:
        record = _read_json(self.path)
        if isinstance(record, dict) and record.get("package") == PACKAGE_ID:
            return "Another fund_holdings job owns the run lock."
        return "Run lock exists but is not a verified stale fund_holdings lock."


class RuntimeSession:
    """Register the current package job and keep its lock heartbeat current."""

    def __init__(self, config: Config, command: str) -> None:
        self.config = config
        self.command = command
        self.job_id = f"{command}-{uuid.uuid4().hex}"
        self._lock = RunLock(config=config, command=command, job_id=self.job_id)
        self._stop = threading.Event()
        self._heartbeat: threading.Thread | None = None

    def __enter__(self) -> RuntimeSession:
        cleanup_stale_jobs(self.config)
        if active_job_count(self.config):
            raise RunLockUnavailable("Another fund_holdings job is registered.")
        self._lock.acquire()
        try:
            self._write_registration()
            self._heartbeat = threading.Thread(
                target=self._heartbeat_loop,
                name="fund-holdings-heartbeat",
                daemon=True,
            )
            self._heartbeat.start()
        except BaseException:
            self._remove_registration()
            self._lock.release()
            raise
        return self

    def __exit__(self, exc_type: object, exc_value: object, traceback: object) -> None:
        self.close()

    def close(self) -> None:
        self._stop.set()
        if self._heartbeat and self._heartbeat.is_alive():
            self._heartbeat.join(timeout=max(1, self.config.heartbeat_seconds + 1))
        self._remove_registration()
        self._lock.release()

    @property
    def registration_path(self) -> Path:
        return self.config.jobs_dir / f"{self.job_id}.json"

    def _record(self) -> dict[str, Any]:
        now = utc_now()
        return {
            "package": PACKAGE_ID,
            "command": self.command,
            "job_id": self.job_id,
            "token": self._lock.token,
            "pid": os.getpid(),
            "process_start_marker": process_start_marker(os.getpid()),
            "lock_path": str(self.config.run_lock),
            "created_at": now,
            "updated_at": now,
        }

    def _write_registration(self) -> None:
        self.config.jobs_dir.mkdir(parents=True, exist_ok=True)
        existing = _read_json(self.registration_path)
        record = self._record()
        if isinstance(existing, dict) and _is_our_record(existing, self._lock.token):
            record["created_at"] = existing.get("created_at", record["created_at"])
        _write_json(self.registration_path, record)

    def _remove_registration(self) -> None:
        current = _read_json(self.registration_path)
        if _is_our_record(current, self._lock.token):
            try:
                self.registration_path.unlink()
            except FileNotFoundError:
                pass

    def _heartbeat_loop(self) -> None:
        while not self._stop.wait(self.config.heartbeat_seconds):
            try:
                if not self._lock.refresh():
                    return
                self._write_registration()
            except OSError:
                return


def runtime_self_test() -> dict[str, object]:
    """Exercise package-scoped locking in a temporary directory."""

    with TemporaryDirectory(prefix="fund_holdings_runtime_") as temporary_dir:
        root = Path(temporary_dir)
        config = SimpleNamespace(
            run_lock=root / "runtime" / "fund_holdings.lock",
            jobs_dir=root / "runtime" / "jobs",
            heartbeat_seconds=1,
        )
        primary = RuntimeSession(config, "self-test")
        primary.__enter__()
        lock_rejected = False
        try:
            try:
                RuntimeSession(config, "self-test").__enter__()
            except RunLockUnavailable:
                lock_rejected = True
        finally:
            primary.close()

        stale_lock = {
            "package": PACKAGE_ID,
            "command": "self-test",
            "job_id": "stale",
            "token": "stale",
            "pid": 0,
            "process_start_marker": "unavailable",
            "created_at": utc_now(),
            "updated_at": utc_now(),
        }
        config.run_lock.parent.mkdir(parents=True, exist_ok=True)
        _write_json(config.run_lock, stale_lock)
        reclaimed = RuntimeSession(config, "self-test")
        reclaimed.__enter__()
        try:
            stale_reclaimed = reclaimed._lock.token is not None
            registry_is_scoped = all(
                (_read_json(path) or {}).get("package") == PACKAGE_ID
                for path in config.jobs_dir.glob("*.json")
            )
        finally:
            reclaimed.close()

    if not lock_rejected or not stale_reclaimed or not registry_is_scoped:
        raise AssertionError("fund_holdings runtime self-test failed")
    return {
        "passed": True,
        "lock_rejected": lock_rejected,
        "stale_reclaimed": stale_reclaimed,
        "registry_scoped": registry_is_scoped,
    }


def _is_our_record(record: object, token: str | None) -> bool:
    return isinstance(record, dict) and record.get("package") == PACKAGE_ID and record.get("token") == token


def _is_stale_owned_record(record: object) -> bool:
    if not isinstance(record, dict) or record.get("package") != PACKAGE_ID:
        return False
    pid = record.get("pid")
    if not isinstance(pid, int) or not pid_is_alive(pid):
        return True
    expected_marker = record.get("process_start_marker")
    current_marker = process_start_marker(pid)
    return bool(expected_marker and current_marker and expected_marker != current_marker)


def _read_json(path: Path) -> dict[str, Any] | None:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (FileNotFoundError, OSError, json.JSONDecodeError):
        return None
    return value if isinstance(value, dict) else None


def _write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    try:
        temporary.write_text(json.dumps(payload, sort_keys=True) + "\n", encoding="utf-8")
        temporary.replace(path)
    finally:
        try:
            temporary.unlink()
        except FileNotFoundError:
            pass


def _windows_process_start_marker(pid: int) -> str | None:
    try:
        from ctypes import wintypes

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        open_process = kernel32.OpenProcess
        open_process.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
        open_process.restype = wintypes.HANDLE
        get_process_times = kernel32.GetProcessTimes
        get_process_times.argtypes = (
            wintypes.HANDLE,
            ctypes.POINTER(wintypes.FILETIME),
            ctypes.POINTER(wintypes.FILETIME),
            ctypes.POINTER(wintypes.FILETIME),
            ctypes.POINTER(wintypes.FILETIME),
        )
        get_process_times.restype = wintypes.BOOL
        close_handle = kernel32.CloseHandle
        close_handle.argtypes = (wintypes.HANDLE,)
        close_handle.restype = wintypes.BOOL
        handle = open_process(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not handle:
            return None
        try:
            created = wintypes.FILETIME()
            exited = wintypes.FILETIME()
            kernel = wintypes.FILETIME()
            user = wintypes.FILETIME()
            if not get_process_times(handle, ctypes.byref(created), ctypes.byref(exited), ctypes.byref(kernel), ctypes.byref(user)):
                return None
            ticks = (created.dwHighDateTime << 32) | created.dwLowDateTime
            return f"windows-filetime:{ticks}"
        finally:
            close_handle(handle)
    except (AttributeError, OSError):
        return None


def _windows_pid_is_alive(pid: int) -> bool:
    try:
        from ctypes import wintypes

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        open_process = kernel32.OpenProcess
        open_process.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
        open_process.restype = wintypes.HANDLE
        close_handle = kernel32.CloseHandle
        close_handle.argtypes = (wintypes.HANDLE,)
        close_handle.restype = wintypes.BOOL
        handle = open_process(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not handle:
            return ctypes.get_last_error() != 87  # ERROR_INVALID_PARAMETER means no such PID.
        try:
            return True
        finally:
            close_handle(handle)
    except (AttributeError, OSError):
        return True
