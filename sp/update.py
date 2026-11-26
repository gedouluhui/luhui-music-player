"""Update package verification and staging helpers."""
from __future__ import annotations

import hashlib
import os
import shutil
import subprocess
from pathlib import Path

from .config import data_root


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _authenticode_valid(path: Path) -> bool:
    if os.name != "nt":
        return False
    escaped = str(path).replace("'", "''")
    script = ("$sig = Get-AuthenticodeSignature -LiteralPath '" + escaped + "'; "
              "if ($sig.Status -ne 'Valid') { exit 1 }")
    result = subprocess.run(["powershell.exe", "-NoProfile", "-Command", script],
                            capture_output=True, text=True, timeout=30)
    return result.returncode == 0


def verify_package(path: Path | str, expected_sha256: str, *,
                   allow_unsigned: bool = False) -> bool:
    package = Path(path)
    if not package.is_file() or _sha256(package) != expected_sha256.lower():
        return False
    if package.suffix.lower() in (".exe", ".msix"):
        return _authenticode_valid(package)
    return bool(allow_unsigned)


def stage_update(path: Path | str, expected_sha256: str, *,
                 allow_unsigned: bool = False) -> Path:
    package = Path(path)
    if not verify_package(package, expected_sha256, allow_unsigned=allow_unsigned):
        raise ValueError("update package verification failed")
    folder = data_root() / "updates"
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / package.name
    shutil.copy2(package, target)
    return target
