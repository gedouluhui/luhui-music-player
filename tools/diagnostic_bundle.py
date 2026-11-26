#!/usr/bin/env python3
"""Create a privacy-safe diagnostic zip without library or settings contents."""
from __future__ import annotations

import argparse
import json
import os
import platform
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from sp import __version__  # noqa: E402
from sp.config import data_root  # noqa: E402


def create(output: Path) -> Path:
    output.parent.mkdir(parents=True, exist_ok=True)
    environment = {
        "app_version": __version__,
        "python": platform.python_version(),
        "os": platform.platform(),
        "machine": platform.machine(),
    }
    with zipfile.ZipFile(output, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("environment.json", json.dumps(environment, indent=2) + "\n")
        logs = data_root() / "logs"
        if logs.is_dir():
            for path in sorted(logs.glob("*.log")):
                try:
                    data = path.read_bytes()[-1_000_000:]
                except OSError:
                    continue
                archive.writestr("logs/" + path.name, data)
    return output


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    path = create(args.output)
    print(path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
