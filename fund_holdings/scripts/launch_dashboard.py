"""Start the local dashboard once, wait for health, and open its page."""

from __future__ import annotations

import argparse
from datetime import datetime
import ipaddress
import json
import os
from pathlib import Path
import signal
import socket
import subprocess
import sys
import time
from urllib.error import URLError
from urllib.request import ProxyHandler, build_opener
import webbrowser


REPO_ROOT = Path(__file__).resolve().parents[2]
PACKAGE_ROOT = REPO_ROOT / "fund_holdings"
PYTHON = Path(sys.executable)
RELEASE_CONFIGS = {
    "q1": REPO_ROOT / "config" / "q1-baseline.example.toml",
    "q2": REPO_ROOT / "config" / "q2-provisional.example.toml",
    "q3": REPO_ROOT / "config" / "q3-provisional.example.toml",
    "demo": REPO_ROOT / "config" / "demo-synthetic.example.toml",
}
INSTITUTION_CONFIG = REPO_ROOT / "config" / "institution-v22-q1.example.toml"
RUNTIME_DIR = PACKAGE_ROOT / "data" / "runtime"
STDOUT_LOG = RUNTIME_DIR / "dashboard_one_click.stdout.log"
STDERR_LOG = RUNTIME_DIR / "dashboard_one_click.stderr.log"
LOCAL_PAGE_URL = "http://127.0.0.1:8765/"
DIRECT_OPENER = build_opener(ProxyHandler({}))
RFC1918_NETWORKS = tuple(
    ipaddress.ip_network(value) for value in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")
)


def _healthy(page_url: str) -> bool:
    health_url = f"{page_url}api/v1/meta"
    institution_health_url = f"{page_url}api/v1/institution-types?period=2026-03-31"
    try:
        with DIRECT_OPENER.open(health_url, timeout=2) as response:
            if response.status != 200:
                return False
            payload = json.load(response)
            base_ready = payload.get("status") == "PASSED" and payload.get("manifest_status") == "PASSED"
        if not base_ready:
            return False
        with DIRECT_OPENER.open(institution_health_url, timeout=4) as response:
            if response.status != 200:
                return False
            institution_payload = json.load(response)
        return (
            institution_payload.get("institution_schema_version") == "2.2.0"
            and institution_payload.get("period") == "2026-03-31"
            and institution_payload.get("release_status") in {"PUBLIC_ONLY", "WITH_COMPANY_EVIDENCE"}
        )
    except (OSError, URLError, ValueError, json.JSONDecodeError):
        return False


RELEASE_MAX_PERIOD = {"q1": "2026-03-31", "q2": "2026-06-30"}


def _served_max_period(page_url: str) -> str | None:
    try:
        with DIRECT_OPENER.open(f"{page_url}api/v1/meta", timeout=2) as response:
            if response.status != 200:
                return None
            payload = json.load(response)
        periods = payload.get("periods") or []
        return str(periods[-1]) if periods else None
    except (OSError, URLError, ValueError, json.JSONDecodeError):
        return None


def _lan_ipv4() -> str:
    candidates = socket.gethostbyname_ex(socket.gethostname())[2]
    for candidate in candidates:
        address = ipaddress.ip_address(candidate)
        if any(address in network for network in RFC1918_NETWORKS):
            return candidate
    raise RuntimeError("No RFC1918 LAN IPv4 address was found.")


def _environment() -> dict[str, str]:
    environment = os.environ.copy()
    source_path = str(PACKAGE_ROOT / "src")
    existing = environment.get("PYTHONPATH")
    environment["PYTHONPATH"] = source_path if not existing else f"{source_path}{os.pathsep}{existing}"
    return environment


def _require_files(
    release_config: Path, *, python: Path | None = None, institution_config: Path | None = None,
) -> None:
    missing = [path for path in (python or PYTHON, release_config, institution_config or INSTITUTION_CONFIG)
               if not path.is_file()]
    if missing:
        formatted = ", ".join(str(path) for path in missing)
        raise FileNotFoundError(f"Required dashboard files are missing: {formatted}")


def _start_service(
    environment: dict[str, str], *, lan: bool, release_config: Path,
    python: Path | None = None, institution_config: Path | None = None,
) -> subprocess.Popen[bytes]:
    interpreter = python or PYTHON
    RUNTIME_DIR.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        [str(interpreter), "-m", "fund_holdings", "runtime", "--config", str(release_config), "cleanup"],
        cwd=REPO_ROOT,
        env=environment,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        check=False,
    )

    marker = f"\n=== one-click launch {datetime.now().astimezone().isoformat()} ===\n".encode("utf-8")
    with STDOUT_LOG.open("ab") as stdout_log, STDERR_LOG.open("ab") as stderr_log:
        stdout_log.write(marker)
        stderr_log.write(marker)
        creation_flags = subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.DETACHED_PROCESS
        command = [
            str(interpreter),
            "-m",
            "fund_holdings",
            "--config",
            str(release_config),
            "--institution-config",
            str(institution_config or INSTITUTION_CONFIG),
            "serve",
        ]
        if lan:
            command.extend(("--host", "0.0.0.0", "--allow-lan"))
        return subprocess.Popen(
            command,
            cwd=REPO_ROOT,
            env=environment,
            stdin=subprocess.DEVNULL,
            stdout=stdout_log,
            stderr=stderr_log,
            creationflags=creation_flags,
            close_fds=True,
        )


def _run_lock_path(config_path: Path) -> Path:
    import tomllib

    with config_path.open("rb") as handle:
        raw = tomllib.load(handle)
    value = raw["paths"]["run_lock"]
    path = Path(value)
    return path if path.is_absolute() else (config_path.parent / path).resolve()


def _stop_registered_service(run_lock: Path) -> bool:
    """Stop the package-owned dashboard service recorded in run_lock, if present."""

    try:
        record = json.loads(run_lock.read_text(encoding="utf-8"))
    except (OSError, ValueError, json.JSONDecodeError):
        return False
    if record.get("package") != "fund_holdings" or record.get("command") != "serve":
        return False
    pid = record.get("pid")
    expected_marker = record.get("process_start_marker")
    if not isinstance(pid, int) or pid <= 0 or not isinstance(expected_marker, str):
        return False

    source_path = str(PACKAGE_ROOT / "src")
    if source_path not in sys.path:
        sys.path.insert(0, source_path)
    from fund_holdings.runtime import pid_is_alive, process_start_marker

    if not pid_is_alive(pid) or process_start_marker(pid) != expected_marker:
        return False
    if os.name == "nt":
        completed = subprocess.run(
            ["taskkill.exe", "/PID", str(pid), "/T", "/F"],
            capture_output=True,
            check=False,
            timeout=15,
        )
        if completed.returncode != 0 and pid_is_alive(pid):
            raise RuntimeError("Windows could not stop the registered dashboard process.")
    else:
        os.kill(pid, signal.SIGTERM)

    deadline = time.monotonic() + 15
    while time.monotonic() < deadline:
        if not pid_is_alive(pid):
            return True
        time.sleep(0.2)
    raise RuntimeError("The registered dashboard process did not stop in time.")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, help="Explicit release config outside this worktree")
    parser.add_argument("--python", type=Path, help="Explicit validated Python interpreter")
    parser.add_argument("--institution-config", type=Path, help="Independent institution release config")
    parser.add_argument("--stop-only", action="store_true", help="Explicitly stop only the verified registered dashboard")
    parser.add_argument("--no-open", action="store_true", help="check/start the service without opening a browser")
    parser.add_argument("--lan", action="store_true", help="bind to all IPv4 interfaces for LAN access")
    parser.add_argument(
        "--release",
        choices=tuple(RELEASE_CONFIGS),
        default=os.environ.get("FUND_HOLDINGS_RELEASE", "q1"),
        help="baseline release config: q1 (authoritative Q1) or q2 (2026Q2 provisional, includes all Q1 periods)",
    )
    args = parser.parse_args()
    release_config = args.config.resolve() if args.config else RELEASE_CONFIGS[args.release]
    if args.stop_only:
        run_lock = _run_lock_path(release_config)
        if not run_lock.exists():
            print("No dashboard service is registered for this release.")
            return 0
        if _stop_registered_service(run_lock):
            print("The verified registered dashboard service was stopped.")
            return 0
        print("No verified dashboard owner found; existing processes were left unchanged.", file=sys.stderr)
        return 1

    try:
        _require_files(release_config, python=args.python, institution_config=args.institution_config)
    except FileNotFoundError as error:
        print(f"ERROR: {error}", file=sys.stderr)
        return 2

    try:
        lan_ip = _lan_ipv4() if args.lan else None
    except RuntimeError as error:
        print(f"ERROR: {error}", file=sys.stderr)
        return 2
    target_page_url = f"http://{lan_ip}:8765/" if lan_ip else LOCAL_PAGE_URL

    needs_restart = False
    if _healthy(target_page_url):
        served = _served_max_period(target_page_url)
        wanted = RELEASE_MAX_PERIOD[args.release]
        if served == wanted:
            print("Dashboard service is already running.")
        else:
            print(f"Switching the dashboard service to the {args.release} release (currently serving through {served})...")
            needs_restart = True
    elif args.lan and _healthy(LOCAL_PAGE_URL):
        print("Restarting the registered dashboard service for LAN access...")
        needs_restart = True
    if needs_restart:
        for candidate in RELEASE_CONFIGS.values():
            try:
                _stop_registered_service(_run_lock_path(candidate))
            except RuntimeError as error:
                print(f"ERROR: {error}", file=sys.stderr)
                return 1
    if needs_restart or not _healthy(target_page_url):
        print("Starting dashboard service...")
        process = _start_service(_environment(), lan=args.lan, release_config=release_config,
                                 python=args.python, institution_config=args.institution_config)
        deadline = time.monotonic() + 45
        while time.monotonic() < deadline:
            if _healthy(target_page_url):
                break
            if process.poll() is not None:
                print(f"ERROR: dashboard service exited with code {process.returncode}.", file=sys.stderr)
                print(f"See log: {STDERR_LOG}", file=sys.stderr)
                return 1
            time.sleep(0.5)
        else:
            print("ERROR: dashboard health check timed out.", file=sys.stderr)
            print(f"See log: {STDERR_LOG}", file=sys.stderr)
            return 1
        print("Dashboard service is ready.")

    print(f"Release: {args.release} ({release_config.name})")
    print(f"Local: {LOCAL_PAGE_URL}")
    if lan_ip:
        print(f"LAN:   {target_page_url}")
    if not args.no_open and not webbrowser.open(LOCAL_PAGE_URL, new=2):
        print("The browser could not be opened automatically; use the URL above.", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
