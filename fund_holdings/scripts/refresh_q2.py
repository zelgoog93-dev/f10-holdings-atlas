"""Run Q2 phases without storing or printing provider credentials."""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import tomllib
from fund_holdings.q2_refresh import Q2Refresh

from fund_holdings.config import load_config


def load_token() -> None:
    if os.environ.get("TUSHARE_TOKEN"):
        return
    raise RuntimeError("TUSHARE_TOKEN environment variable is required")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", required=True, type=Path)
    parser.add_argument("--work-dir", required=True, type=Path)
    parser.add_argument("--phase", choices=("fetch", "build", "rebuild", "verify", "publish", "status", "all"), required=True)
    parser.add_argument("--wind-adapter", type=Path)
    parser.add_argument("--wind-sandbox", type=Path)
    args = parser.parse_args()
    run = Q2Refresh(load_config(args.config), args.work_dir)
    try:
        if args.phase in {"fetch", "all"}:
            load_token()
            run.fetch()
        if args.phase in {"build", "all"}:
            run.build()
        if args.phase == "rebuild":
            run.rebuild()
        if args.phase == "verify":
            if run.receipt.get("state") != "BUILD_VERIFIED":
                raise RuntimeError("verify requires an audited candidate")
            if not args.wind_adapter or not args.wind_sandbox:
                raise RuntimeError("verify requires wind-adapter and wind-sandbox")
            run.validate_product_metadata()
            from fund_holdings.verification import refresh_wind_reconciliation
            result = refresh_wind_reconciliation(
                source_db=run.candidate, sandbox_db=args.wind_sandbox,
                adapter_path=args.wind_adapter,
            )
            run._state("BUILD_VERIFIED", wind_verification=result)
        if args.phase in {"publish", "all"}:
            run.validate_product_metadata()
            run.publish()
        if args.phase in {"publish", "status", "all"} and run.receipt.get("state") == "PUBLISHED":
            from fund_holdings.queries import get_meta
            meta = get_meta(run.config)
            if meta["run_id"] != run.run_id:
                raise RuntimeError("served production release no longer matches this run")
            keys = ("run_id", "release_status", "coverage_as_of", "acquisition_complete",
                    "coverage_complete", "share_universe_count", "confirmed_count",
                    "unconfirmed_count", "empty_unconfirmed_count", "failed_count",
                    "unrequested_count", "mapped_share_universe_count", "mapped_unconfirmed_count",
                    "mapped_product_universe_count", "product_confirmed_count", "product_unconfirmed_count")
            keys += ("product_identity_pending_share_count", "identified_product_universe_count")
            run._state("PUBLISHED", published_coverage={key: meta.get(key) for key in keys})
    except Exception as exc:
        message = str(exc)
        token = os.environ.get("TUSHARE_TOKEN")
        if token:
            message = message.replace(token, "[REDACTED]")
        failed_states = {"FETCHING": "FETCH_FAILED", "BUILDING": "BUILD_FAILED"}
        if run.receipt.get("state") in failed_states:
            run._state(failed_states[run.receipt["state"]],
                       error_type=type(exc).__name__, error=message)
        print(json.dumps({"status": "FAILED", "error_type": type(exc).__name__,
                          "error": message,
                          "receipt": str(run.receipt_path)}, ensure_ascii=False), flush=True)
        return 1
    print(json.dumps({"status": run.receipt["state"], "receipt": str(run.receipt_path),
                      "coverage": run.receipt.get("coverage"),
                      "comparison": run.receipt.get("comparison")}, ensure_ascii=False), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
