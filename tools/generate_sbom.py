#!/usr/bin/env python3
"""Generate a compact runtime SBOM from installed package metadata."""
from __future__ import annotations

import argparse
import json
import sys
from importlib.metadata import PackageNotFoundError, metadata, version
from pathlib import Path

ROOT_PACKAGES = ("numpy", "scipy", "mutagen", "Pillow", "PyAudioWPatch", "imageio-ffmpeg")


def license_of(name: str) -> str:
    info = metadata(name)
    value = info.get("License-Expression")
    if value:
        return value.strip()
    for classifier in info.get_all("Classifier") or []:
        if classifier.startswith("License ::"):
            return classifier.split("::")[-1].strip()
    value = info.get("License")
    if value and len(value.strip()) < 200:
        return value.strip()
    return "UNKNOWN"


def build() -> dict:
    components = []
    missing = []
    for name in ROOT_PACKAGES:
        try:
            components.append({"name": name, "version": version(name),
                               "license": license_of(name)})
        except PackageNotFoundError:
            missing.append(name)
    components.sort(key=lambda row: row["name"].lower())
    return {"schema": "luhui-sbom-1", "components": components,
            "needs_review": [row["name"] for row in components
                             if row["license"] == "UNKNOWN"],
            "missing": missing}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    data = build()
    text = json.dumps(data, ensure_ascii=False, indent=2) + "\n"
    if args.output:
        args.output.write_text(text, encoding="utf-8", newline="\n")
    else:
        print(text, end="")
    if args.check and data["missing"]:
        print("missing runtime packages: " + ", ".join(data["missing"]), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
