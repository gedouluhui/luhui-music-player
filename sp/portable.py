"""Shared read-only verification for final portable ZIP packages."""
from __future__ import annotations

import hashlib
import json
import zipfile
from pathlib import PurePosixPath

MANIFEST = "manifest.json"
REQUIRED = (
    "LuHuiMusic.exe", "LuHuiMusic.dll", "LuHuiMusic.deps.json",
    "LuHuiMusic.runtimeconfig.json", "LICENSE", "THIRD_PARTY_NOTICES.md",
    "backend/salt_player.py", "backend/sp/api.py", "backend/sp/audioplay.py",
    "backend/sp/bin/salt_audio.dll",
    "backend/web/index.html", "backend/python/python.exe",
    "backend/python/python312._pth", "backend/requirements.lock",
)
FORBIDDEN_SUFFIXES = {".pfx", ".pem", ".key", ".env", ".p12", ".jks"}
FORBIDDEN_NAMES = {".env", "credentials.json", "settings.json", "library.sqlite3"}


def forbidden(relative: str) -> bool:
    path = PurePosixPath(relative)
    public_ca_bundle = path.name.lower() in {"cacert.pem", "ca-bundle.crt"}
    return ((path.suffix.lower() in FORBIDDEN_SUFFIXES and not public_ca_bundle)
            or path.name.lower() in FORBIDDEN_NAMES
            or relative.startswith("data/")
            or "__pycache__" in path.parts)


def verify_zip(package) -> dict:
    try:
        with zipfile.ZipFile(package) as archive:
            infos = archive.infolist()
            names = [info.filename for info in infos if not info.is_dir()]
            if len(names) != len(set(names)):
                return {"ok": False, "error": "duplicate ZIP entries"}
            for name in names:
                path = PurePosixPath(name)
                if (path.is_absolute() or ".." in path.parts or "\\" in name
                        or name.startswith("/")):
                    return {"ok": False, "error": f"unsafe ZIP path: {name}"}
                if forbidden(name):
                    return {"ok": False, "error": f"forbidden package file: {name}"}
            if MANIFEST not in names:
                return {"ok": False, "error": "manifest missing"}
            data = json.loads(archive.read(MANIFEST).decode("utf-8"))
            if data.get("schema") != "luhui-portable-1":
                return {"ok": False, "error": "manifest schema unsupported"}
            expected = {row["path"]: row["sha256"] for row in data["files"]}
            actual = {name: hashlib.sha256(archive.read(name)).hexdigest()
                      for name in names if name != MANIFEST}
    except (OSError, zipfile.BadZipFile, KeyError, ValueError, json.JSONDecodeError) as exc:
        return {"ok": False, "error": f"ZIP invalid: {exc}"}
    missing = [name for name in REQUIRED if name not in actual]
    changed = sorted(name for name in expected if actual.get(name) != expected[name])
    added = sorted(set(actual) - set(expected))
    return {"ok": not missing and not changed and not added,
            "missing": missing, "changed": changed, "added": added,
            "files": len(actual)}
