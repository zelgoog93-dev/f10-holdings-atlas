"""Atomically publish the verified Vite build into the configured dashboard directory."""

from __future__ import annotations

import hashlib
import argparse
import json
import os
from pathlib import Path
import shutil
import sys
import uuid


PACKAGE_ROOT = Path(__file__).resolve().parents[1]
SOURCE = PACKAGE_ROOT / "web" / "dist"
TARGET = PACKAGE_ROOT / "data" / "web-dist"


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, help="Explicit release configuration")
    args = parser.parse_args()
    source = SOURCE.resolve()
    target = TARGET.resolve()
    if args.config:
        from fund_holdings.config import load_config
        config = load_config(args.config)
        target = config.web_dist_path
        if target == config.output_dir or not target.is_relative_to(config.output_dir):
            raise RuntimeError("Dashboard target escaped the configured output directory")
    if source.parent.parent != PACKAGE_ROOT or (not args.config and target.parent != PACKAGE_ROOT / "data"):
        raise RuntimeError("Dashboard publish paths escaped the package root")
    if not (source / "index.html").is_file():
        raise FileNotFoundError(f"Vite build is missing: {source / 'index.html'}")
    target.parent.mkdir(parents=True, exist_ok=True)

    temporary = target.parent / f".{target.name}.{uuid.uuid4().hex}.tmp"
    backup = target.parent / f".{target.name}.{uuid.uuid4().hex}.backup"
    try:
        shutil.copytree(source, temporary)
        assets = {
            str(path.relative_to(temporary)).replace("\\", "/"): _sha256(path)
            for path in sorted(temporary.rglob("*"))
            if path.is_file()
        }
        (temporary / "build_manifest.json").write_text(
            json.dumps({"status": "PASSED", "assets": assets}, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        if target.exists():
            os.replace(target, backup)
        os.replace(temporary, target)
    except Exception:
        if not target.exists() and backup.exists():
            os.replace(backup, target)
        shutil.rmtree(temporary, ignore_errors=True)
        raise

    print(json.dumps({"status": "PASSED", "target": str(target), "backup": str(backup),
                      "asset_count": len(assets)}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
