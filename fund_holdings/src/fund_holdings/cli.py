"""Command-line entrypoints for package-owned fund-holdings operations."""

from __future__ import annotations

import argparse
import importlib
import json
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from . import __version__
from .config import ConfigError, load_config
from .runtime import RunLockUnavailable, RuntimeSession, cleanup_stale_jobs, runtime_self_test


class CommandUnavailable(RuntimeError):
    """Raised when a concurrently delivered command module is not ready yet."""


def main(argv: Sequence[str] | None = None) -> int:
    parser = _build_parser()
    arguments = _normalize_legacy_args(list(argv) if argv is not None else sys.argv[1:])
    namespace = parser.parse_args(arguments)

    if namespace.command == "runtime" and namespace.runtime_action == "self-test":
        _print_result(runtime_self_test())
        return 0

    if namespace.command in {"fetch", "market-refresh", "company-track"}:
        try:
            result = _run_provider_command(namespace)
        except Exception as exc:
            print(f"{namespace.command} failed: {exc}", file=sys.stderr)
            return 1
        _print_result(result)
        return 0

    config_path = namespace.command_config or namespace.root_config
    try:
        config = load_config(config_path)
        if namespace.command == "runtime":
            _print_result({"removed": [str(path) for path in cleanup_stale_jobs(config)]})
            return 0
        with RuntimeSession(config, namespace.command):
            result = _run_command(namespace, config)
    except ConfigError as exc:
        print(f"Configuration error: {exc}", file=sys.stderr)
        return 2
    except RunLockUnavailable as exc:
        print(f"Run lock unavailable: {exc}", file=sys.stderr)
        return 3
    except CommandUnavailable as exc:
        print(f"Command unavailable: {exc}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        return 130
    except Exception as exc:
        print(f"{namespace.command} failed: {exc}", file=sys.stderr)
        return 1

    _print_result(result)
    if isinstance(result, int):
        return result
    if namespace.command in {"audit", "institution-audit"} and isinstance(result, dict):
        # Audit gates must fail closed for automation: a FAILED status exits 1
        # even though the audit itself ran without raising (F-05).
        status = str(result.get("status", "")).upper()
        if status and status != "PASSED":
            return 1
    return 0


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="fund-holdings", description="Fund holdings Q1/Q2 release operations")
    parser.add_argument("--config", dest="root_config", metavar="PATH", help="Baseline TOML path")
    parser.add_argument(
        "--institution-config",
        dest="institution_config",
        metavar="PATH",
        help="Optional Institution V2.2 TOML mounted by serve",
    )
    parser.add_argument("--version", action="version", version=__version__)
    subcommands = parser.add_subparsers(dest="command", required=True)

    build = _command_parser(subcommands, "build", "Build the V2 warehouse")
    build.add_argument("--run-id", help="Optional builder run identifier")

    audit = _command_parser(subcommands, "audit", "Run release audits")
    audit.add_argument("--hard", action="store_true", help="Run the hard audit")

    _command_parser(subcommands, "report", "Build the Chinese research report")

    export = _command_parser(subcommands, "export", "Export filtered Chinese CSV data")
    export.add_argument("--period")
    export.add_argument("--entity", choices=("stock", "industry"))
    export.add_argument("--count-unit", dest="count_unit", choices=("product", "share"))
    export.add_argument("--industry")
    export.add_argument("--concept")
    export.add_argument("--quality")
    export.add_argument("--min-fund-count", dest="min_fund_count", type=int)

    serve = _command_parser(subcommands, "serve", "Serve the local API and dashboard")
    serve.add_argument("--host", dest="serve_host", help="Bind host override")
    serve.add_argument("--port", dest="serve_port", type=int, help="Bind port override")
    serve.add_argument(
        "--allow-lan",
        action="store_true",
        help="Explicitly allow a 0.0.0.0 LAN bind",
    )

    _command_parser(subcommands, "institution-prepare", "Prepare the formal Institution V2.2 fetch universe")
    _command_parser(subcommands, "institution-normalize", "Normalize fetched company-holder ledgers")
    institution_build = _command_parser(subcommands, "institution-build", "Build the Institution V2.2 sidecar")
    institution_build.add_argument("--run-id", help="Optional institution builder run identifier")
    institution_audit = _command_parser(subcommands, "institution-audit", "Audit the Institution V2.2 release")
    institution_audit.add_argument("--hard", action="store_true", help="Run adversarial hard audit gates")
    institution_audit.add_argument("--write-manifest", action="store_true", help="Atomically publish audit evidence JSON")
    institution_report = _command_parser(subcommands, "institution-report", "Build the Chinese Institution V2.2 report")
    institution_report.add_argument("--hard", action="store_true", help="Require a hard audit before reporting")
    institution_export = _command_parser(subcommands, "institution-export", "Export Institution V2.2 research files")
    institution_export.add_argument("--hard", action="store_true", help="Require a hard audit before exporting")

    fetch = subcommands.add_parser("fetch", help="Fetch provisional 2026Q2 Tushare holdings")
    fetch.add_argument("--period", default="2026-06-30", help="Fixed provisional report period")
    fetch.add_argument("--raw-dir", required=True, metavar="PATH")
    fetch.add_argument("--ledger-path", required=True, metavar="PATH")
    fetch.add_argument("--snapshot-path", required=True, metavar="PATH")
    fetch.add_argument("--coverage-path", required=True, metavar="PATH")
    fetch.add_argument("--schema-db", metavar="PATH", help="Read-only Q1/V2 schema metadata database")
    fetch.add_argument("--metadata-db", metavar="PATH", help="Published metadata only, not disclosure evidence")
    fetch.add_argument("--schema-table", default="research.fund_holding_snapshot_ready")
    fetch.add_argument("--concurrency", type=int, default=4)
    fetch.add_argument("--retries", type=int, default=3)
    fetch.add_argument("--backoff-seconds", type=float, default=1.0)
    fetch.add_argument("--min-interval-seconds", type=float, default=60.0 / 200.0)
    fetch.add_argument("--page-size", type=int, default=5000)
    fetch.add_argument("--timeout-seconds", type=float, default=60.0)
    fetch.add_argument("--fallback-mode", choices=("none", "failed", "all"), default="none")
    fetch.add_argument("--fallback-fund", action="append", default=[], metavar="TS_CODE")

    market = subcommands.add_parser("market-refresh", help="Refresh the paginated Tushare market cache")
    market.add_argument("--cache-dir", required=True, metavar="PATH")
    market.add_argument("--start-date", default="20260516")
    market.add_argument("--end-date")
    market.add_argument("--refresh", action="store_true")
    market.add_argument("--max-attempts", type=int, default=3)
    market.add_argument("--page-size", type=int, default=5000)
    market.add_argument("--max-pages", type=int, default=100)
    market.add_argument("--min-interval-seconds", type=float, default=0.3)
    market.add_argument("--timeout-seconds", type=float, default=30.0)

    company = subcommands.add_parser("company-track", help="Fetch company-side Q2 holder evidence")
    company.add_argument("--output-dir", required=True, metavar="PATH")
    company.add_argument("--period", default="20260630")
    company.add_argument("--stock", action="append", default=[], metavar="TS_CODE")
    company.add_argument("--stock-file", metavar="PATH", help="One stock code per line")
    company.add_argument("--snapshot-path", metavar="PATH", help="Read distinct stock_code values from Parquet")
    company.add_argument("--max-universe", type=int, default=500)
    company.add_argument("--trade-start-date")
    company.add_argument("--trade-end-date")
    company.add_argument("--refresh", action="store_true")
    company.add_argument("--max-attempts", type=int, default=3)
    company.add_argument("--page-size", type=int, default=3000)
    company.add_argument("--max-pages", type=int, default=100)
    company.add_argument("--min-interval-seconds", type=float, default=0.3)
    company.add_argument("--timeout-seconds", type=float, default=30.0)

    runtime = _command_parser(subcommands, "runtime", "Inspect package-owned runtime state")
    runtime_subcommands = runtime.add_subparsers(dest="runtime_action", required=True)
    runtime_subcommands.add_parser("cleanup", help="Remove stale package-owned job records")
    runtime_subcommands.add_parser("self-test", help="Exercise lock safety in a temporary directory")
    return parser


def _command_parser(
    subcommands: argparse._SubParsersAction[argparse.ArgumentParser],
    name: str,
    help_text: str,
) -> argparse.ArgumentParser:
    command = subcommands.add_parser(name, help=help_text, description=help_text)
    command.add_argument("--config", dest="command_config", metavar="PATH", help="Baseline TOML path")
    return command


def _resolve_serve_bind(namespace: argparse.Namespace, config: Any) -> tuple[str, int]:
    """Resolve a serve override without weakening the local-only config default."""

    host = (namespace.serve_host or config.bind_host).strip()
    port = namespace.serve_port if namespace.serve_port is not None else config.bind_port
    if host not in {"127.0.0.1", "0.0.0.0"}:
        raise ConfigError("serve host must be 127.0.0.1 or 0.0.0.0.")
    if host == "0.0.0.0" and not namespace.allow_lan:
        raise ConfigError("serve host 0.0.0.0 requires the explicit --allow-lan flag.")
    if not isinstance(port, int) or isinstance(port, bool) or not 1 <= port <= 65535:
        raise ConfigError("serve port must be an integer from 1 to 65535.")
    return host, port


def _run_command(namespace: argparse.Namespace, config: Any) -> object:
    if namespace.command.startswith("institution-"):
        institution_path = namespace.command_config or namespace.root_config
        if not institution_path:
            raise CommandUnavailable("Institution commands require --config <institution-v22 TOML>.")
        institution_config = _module("fund_holdings.institution_config").load_institution_config(
            institution_path
        )
        if namespace.command == "institution-prepare":
            return _module("fund_holdings.institution_workflow").prepare_institution_fetch_inputs(
                institution_config
            )
        if namespace.command == "institution-normalize":
            return _module("fund_holdings.institution_workflow").normalize_institution_inputs(
                institution_config
            )
        if namespace.command == "institution-build":
            return _module("fund_holdings.institution_builder").build_institution_sidecar(
                institution_config,
                run_id=namespace.run_id,
            )
        if namespace.command == "institution-audit":
            return _module("fund_holdings.institution_audit").audit_institution_release(
                institution_config,
                hard=namespace.hard,
                write_manifest=namespace.write_manifest,
            )
        if namespace.command == "institution-report":
            return _module("fund_holdings.institution_report").build_institution_report(
                institution_config,
                hard_audit=namespace.hard,
            )
        if namespace.command == "institution-export":
            return _module("fund_holdings.institution_export").export_institution_research(
                institution_config,
                hard_audit=namespace.hard,
            )
    if namespace.command == "build":
        return _module("fund_holdings.builder").build(config, run_id=namespace.run_id)
    if namespace.command == "audit":
        return _module("fund_holdings.audit").run_audit(config, hard=namespace.hard)
    if namespace.command == "report":
        return _module("fund_holdings.report").build_report(config)
    if namespace.command == "export":
        filters = {
            name: getattr(namespace, name)
            for name in ("period", "entity", "count_unit", "industry", "concept", "quality", "min_fund_count")
            if getattr(namespace, name) is not None
        }
        return _module("fund_holdings.export").write_filtered_export(config, **filters)
    if namespace.command == "serve":
        institution_config = None
        if namespace.institution_config:
            institution_config = _module("fund_holdings.institution_config").load_institution_config(
                namespace.institution_config
            )
        app = _module("fund_holdings.api").create_app(
            config,
            institution_config=institution_config,
        )
        try:
            uvicorn = importlib.import_module("uvicorn")
        except ModuleNotFoundError as exc:
            raise CommandUnavailable("serve requires the optional 'serve' dependency.") from exc
        bind_host, bind_port = _resolve_serve_bind(namespace, config)
        return uvicorn.run(app, host=bind_host, port=bind_port)
    raise CommandUnavailable(f"Unsupported command: {namespace.command}")


def _run_provider_command(namespace: argparse.Namespace) -> object:
    if namespace.command == "fetch":
        return _module("fund_holdings.ingest").fetch_q2(
            raw_dir=namespace.raw_dir,
            ledger_path=namespace.ledger_path,
            snapshot_path=namespace.snapshot_path,
            coverage_path=namespace.coverage_path,
            period=namespace.period,
            schema_db=namespace.schema_db,
            metadata_db=namespace.metadata_db,
            schema_table=namespace.schema_table,
            concurrency=namespace.concurrency,
            retries=namespace.retries,
            backoff_seconds=namespace.backoff_seconds,
            min_interval_seconds=namespace.min_interval_seconds,
            page_size=namespace.page_size,
            timeout_seconds=namespace.timeout_seconds,
            fallback_mode=namespace.fallback_mode,
            fallback_fund_ids=tuple(namespace.fallback_fund),
        )
    if namespace.command == "market-refresh":
        return _module("fund_holdings.market_refresh").refresh_market_cache(
            cache_dir=namespace.cache_dir,
            start_date=namespace.start_date,
            end_date=namespace.end_date,
            refresh=namespace.refresh,
            max_attempts=namespace.max_attempts,
            page_size=namespace.page_size,
            max_pages=namespace.max_pages,
            min_interval_seconds=namespace.min_interval_seconds,
            timeout_seconds=namespace.timeout_seconds,
        )
    if namespace.command == "company-track":
        stocks = _company_stock_universe(namespace)
        if not stocks:
            raise ValueError("company-track requires --stock, --stock-file, or --snapshot-path with rows")
        return _module("fund_holdings.company_tracking").fetch_company_tracking(
            output_dir=namespace.output_dir,
            stock_universe=stocks,
            period=namespace.period,
            max_universe=namespace.max_universe,
            trade_start_date=namespace.trade_start_date,
            trade_end_date=namespace.trade_end_date,
            refresh=namespace.refresh,
            max_attempts=namespace.max_attempts,
            page_size=namespace.page_size,
            max_pages=namespace.max_pages,
            min_interval_seconds=namespace.min_interval_seconds,
            timeout_seconds=namespace.timeout_seconds,
        )
    raise CommandUnavailable(f"Unsupported provider command: {namespace.command}")


def _company_stock_universe(namespace: argparse.Namespace) -> tuple[str, ...]:
    stocks = {str(value).strip().upper() for value in namespace.stock if str(value).strip()}
    if namespace.stock_file:
        path = Path(namespace.stock_file).expanduser().resolve()
        stocks.update(line.strip().upper() for line in path.read_text(encoding="utf-8-sig").splitlines() if line.strip())
    if namespace.snapshot_path:
        path = Path(namespace.snapshot_path).expanduser().resolve()
        if not path.is_file():
            raise FileNotFoundError(f"snapshot does not exist: {path}")
        duckdb = importlib.import_module("duckdb")
        with duckdb.connect(":memory:") as conn:
            rows = conn.execute(
                "SELECT DISTINCT upper(trim(stock_code)) FROM read_parquet(?) WHERE stock_code IS NOT NULL",
                [str(path)],
            ).fetchall()
        stocks.update(row[0] for row in rows if row[0])
    return tuple(sorted(stocks))


def _module(name: str) -> Any:
    try:
        return importlib.import_module(name)
    except ModuleNotFoundError as exc:
        if exc.name == name:
            raise CommandUnavailable(f"{name} has not been delivered yet.") from exc
        raise


def _normalize_legacy_args(argv: list[str]) -> list[str]:
    aliases = {
        "--build": "build",
        "--audit": "audit",
        "--report": "report",
        "--export": "export",
        "--serve": "serve",
        "--fetch": "fetch",
        "--market-refresh": "market-refresh",
        "--company-track": "company-track",
        "dashboard": "serve",
    }
    for index, value in enumerate(argv):
        if value in aliases:
            return [*argv[:index], aliases[value], *argv[index + 1 :]]
    if "--command" in argv:
        index = argv.index("--command")
        if index + 1 < len(argv) and argv[index + 1] in {
            "build", "audit", "report", "export", "serve", "fetch", "market-refresh", "company-track"
        }:
            return [*argv[:index], argv[index + 1], *argv[index + 2 :]]
    return argv


def _print_result(result: object) -> None:
    if result is None or isinstance(result, int):
        return
    if isinstance(result, (dict, list, tuple)):
        print(json.dumps(result, ensure_ascii=False, indent=2, default=str))
        return
    print(result)


# Public API alias (F-05); the underscore name remains as a one-cycle alias.
build_parser = _build_parser
