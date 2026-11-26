#!/usr/bin/env python3
"""Create or verify a SHA256 manifest for a LuHui portable package."""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path

MANIFEST = "manifest.json"
REQUIRED = ("LuHuiMusic.exe", "backend/salt_player.py", "backend/sp/api.py",
            "backend/python/python.exe", "backend/requirements.lock")
FORBIDDEN_SUFFIXES = {".pfx", ".pem", ".key", ".env"}


def files(root: Path):
    for path in sorted(root.rglob("*")):
        if not path.is_file() or path.name == MANIFEST:
            continue
        relative = path.relative_to(root).as_posix()
        if path.suffix.lower() in FORBIDDEN_SUFFIXES or relative.startswith("data/"):
            continue
        yield relative, path


def create_manifest(root: Path) -> dict:
    rows = []
    for relative, path in files(root):
        rows.append({"path": relative, "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
                     "bytes": path.stat().st_size})
    data = {"schema": "luhui-portable-1", "files": rows}
    (root / MANIFEST).write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n",
                                 encoding="utf-8", newline="\n")
    return data


def verify(root: Path) -> dict:
    manifest = root / MANIFEST
    if not manifest.is_file():
        return {"ok": False, "error": "manifest missing"}
    try:
        data = json.loads(manifest.read_text(encoding="utf-8"))
        expected = {row["path"]: row["sha256"] for row in data["files"]}
    except Exception as exc:
        return {"ok": False, "error": f"manifest invalid: {exc}"}
    missing = [name for name in REQUIRED if not (root / name).is_file()]
    if missing:
        return {"ok": False, "error": "required files missing", "missing": missing}
    actual = {relative: hashlib.sha256(path.read_bytes()).hexdigest()
              for relative, path in files(root)}
    changed = sorted(name for name in expected if actual.get(name) != expected[name])
    added = sorted(set(actual) - set(expected))
    return {"ok": not changed and not added, "changed": changed, "added": added,
            "files": len(actual)}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("--create-manifest", action="store_true")
    args = parser.parse_args()
    result = create_manifest(args.root) if args.create_manifest else verify(args.root)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if (args.create_manifest or result["ok"]) else 1


if __name__ == "__main__":
    raise SystemExit(main())
