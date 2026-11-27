#!/usr/bin/env python3
"""Create or verify a SHA256 manifest for a LuHui portable stage or final ZIP."""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
import zipfile
from pathlib import Path, PurePosixPath

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from sp.portable import MANIFEST, REQUIRED, forbidden, verify_zip  # noqa: E402

_forbidden = forbidden


def files(root: Path):
    for path in sorted(root.rglob("*")):
        if not path.is_file() or path.name == MANIFEST:
            continue
        relative = path.relative_to(root).as_posix()
        if "__pycache__" in PurePosixPath(relative).parts or path.suffix.lower() == ".pyc":
            continue
        if _forbidden(relative):
            raise ValueError(f"forbidden package file: {relative}")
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


def _verify_rows(root: str, expected: dict, actual: dict) -> dict:
    present = set(actual)
    missing = [name for name in REQUIRED if name not in present]
    changed = sorted(name for name in expected if actual.get(name) != expected[name])
    added = sorted(present - set(expected))
    return {"ok": not missing and not changed and not added, "root": root,
            "missing": missing, "changed": changed, "added": added,
            "files": len(actual)}


def create_zip(root: Path, output: Path) -> Path:
    if not (root / MANIFEST).is_file():
        raise ValueError("manifest missing")
    output.parent.mkdir(parents=True, exist_ok=True)
    entries = list(files(root))
    entries.append((MANIFEST, root / MANIFEST))
    with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_DEFLATED,
                         compresslevel=9, strict_timestamps=False) as archive:
        for relative, path in sorted(entries):
            info = zipfile.ZipInfo(relative, date_time=(1980, 1, 1, 0, 0, 0))
            info.compress_type = zipfile.ZIP_DEFLATED
            info.create_system = 0
            info.external_attr = 0o100644 << 16
            archive.writestr(info, path.read_bytes(), compress_type=zipfile.ZIP_DEFLATED,
                             compresslevel=9)
    return output


def verify(root: Path) -> dict:
    manifest = root / MANIFEST
    if not manifest.is_file():
        return {"ok": False, "error": "manifest missing"}
    try:
        actual = {relative: hashlib.sha256(path.read_bytes()).hexdigest()
                  for relative, path in files(root)}
        data = json.loads(manifest.read_text(encoding="utf-8"))
        if data.get("schema") != "luhui-portable-1":
            return {"ok": False, "error": "manifest schema unsupported"}
        expected = {row["path"]: row["sha256"] for row in data["files"]}
    except ValueError as exc:
        return {"ok": False, "error": str(exc)}
    except Exception as exc:
        return {"ok": False, "error": f"manifest invalid: {exc}"}
    return _verify_rows(str(root), expected, actual)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("--create-manifest", action="store_true")
    parser.add_argument("--zip", type=Path)
    args = parser.parse_args()
    if args.create_manifest:
        if not args.root.is_dir():
            parser.error("--create-manifest requires a stage directory")
        create_manifest(args.root)
        return 0
    if args.zip is not None:
        if not args.root.is_dir():
            parser.error("--zip requires a stage directory")
        create_zip(args.root, args.zip)
        print(args.zip)
        return 0
    result = verify_zip(args.root) if args.root.is_file() else verify(args.root)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
