"""Verified update staging and atomic portable-package application."""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import zipfile
from pathlib import Path

from . import release
from .config import data_root
from .portable import verify_zip


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _authenticode_info(path: Path) -> tuple[bool, str]:
    if os.name != "nt":
        return False, ""
    escaped = str(path).replace("'", "''")
    script = ("$sig = Get-AuthenticodeSignature -LiteralPath '" + escaped + "'; "
              "if ($sig.Status -ne 'Valid') { exit 1 }; "
              "Write-Output $sig.SignerCertificate.Thumbprint")
    result = subprocess.run(["powershell.exe", "-NoProfile", "-Command", script],
                            capture_output=True, text=True, timeout=30)
    return result.returncode == 0, result.stdout.strip().upper()


def _manifest_valid(package: Path, expected_sha256: str, manifest: dict | None) -> bool:
    if manifest is None:
        return True
    if isinstance(manifest, dict) and manifest.get("schema") == release.SCHEMA:
        return release.verify_release_manifest(package, manifest)
    if not isinstance(manifest, dict) or manifest.get("schema") != "luhui-update-1":
        return False
    version = str(manifest.get("version") or "")
    if not re.fullmatch(r"\d+\.\d+\.\d+(?:-[0-9A-Za-z.-]+)?", version):
        return False
    return (manifest.get("package") == package.name
            and str(manifest.get("sha256") or "").lower() == expected_sha256.lower())


def verify_package(path: Path | str, expected_sha256: str, *,
                   allow_unsigned: bool = False, publisher_thumbprint: str | None = None,
                   manifest: dict | None = None) -> bool:
    package = Path(path)
    if not package.is_file():
        return False
    actual = _sha256(package)
    if actual != expected_sha256.lower() or not _manifest_valid(package, actual, manifest):
        return False
    if package.suffix.lower() in (".exe", ".msix"):
        valid, signer = _authenticode_info(package)
        if not valid:
            return False
        return not publisher_thumbprint or signer.strip().upper() == publisher_thumbprint.strip().upper()
    if isinstance(manifest, dict) and manifest.get("schema") == release.SCHEMA:
        return _manifest_valid(package, actual, manifest)
    return bool(allow_unsigned)


def stage_update(path: Path | str, expected_sha256: str, *,
                 allow_unsigned: bool = False, publisher_thumbprint: str | None = None,
                 manifest: dict | None = None) -> Path:
    package = Path(path)
    if not verify_package(package, expected_sha256, allow_unsigned=allow_unsigned,
                          publisher_thumbprint=publisher_thumbprint, manifest=manifest):
        raise ValueError("update package verification failed")
    folder = data_root() / "updates"
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / package.name
    if target.is_file() and _sha256(target) == expected_sha256.lower():
        return target
    fd, temporary = tempfile.mkstemp(prefix=".stage-", suffix=".tmp", dir=folder)
    os.close(fd)
    staged = Path(temporary)
    try:
        shutil.copy2(package, staged)
        if _sha256(staged) != expected_sha256.lower():
            raise ValueError("staged update hash mismatch")
        with staged.open("r+b") as handle:
            os.fsync(handle.fileno())
        os.replace(staged, target)
    finally:
        staged.unlink(missing_ok=True)
    return target


def prepare_update(path: Path | str, install_root: Path | str, expected_sha256: str, *,
                   parent_pid: int, allow_unsigned: bool = False,
                   publisher_thumbprint: str | None = None,
                   manifest: dict | None = None) -> dict:
    staged = stage_update(path, expected_sha256, allow_unsigned=allow_unsigned,
                          publisher_thumbprint=publisher_thumbprint, manifest=manifest)
    checked = verify_zip(staged)
    if not checked.get("ok"):
        raise ValueError("portable manifest verification failed")
    job_path = staged.parent / f"update-{time.time_ns()}.json"
    python_path = Path(sys.executable)
    pythonw = python_path.with_name("pythonw.exe")
    if pythonw.is_file():
        python_path = pythonw
    job = {"package": str(staged), "install_dir": str(Path(install_root).resolve()),
           "sha256": expected_sha256.lower(), "parent_pid": int(parent_pid),
           "allow_unsigned": bool(allow_unsigned),
           "publisher_thumbprint": publisher_thumbprint, "manifest": manifest,
           "release_public_key": os.environ.get("SALTPLAYER_RELEASE_PUBLIC_KEY") or ""}
    temporary = job_path.with_suffix(".tmp")
    temporary.write_text(json.dumps(job, ensure_ascii=False, indent=2) + "\n",
                         encoding="utf-8", newline="\n")
    os.replace(temporary, job_path)
    return {"ok": True, "python_path": str(python_path),
            "helper_path": str(Path(__file__).with_name("update_helper.py")),
            "job_path": str(job_path)}


def apply_portable_update(path: Path | str, install_root: Path | str,
                          expected_sha256: str, *, allow_unsigned: bool = False,
                          publisher_thumbprint: str | None = None,
                          manifest: dict | None = None) -> dict:
    package = Path(path)
    install = Path(install_root).resolve()
    if not install.is_dir():
        return {"ok": False, "error": "install directory missing"}
    if not verify_package(package, expected_sha256, allow_unsigned=allow_unsigned,
                          publisher_thumbprint=publisher_thumbprint, manifest=manifest):
        return {"ok": False, "error": "update package verification failed"}
    checked = verify_zip(package)
    if not checked.get("ok"):
        return {"ok": False, "error": "portable manifest verification failed", "detail": checked}
    staging = install.with_name(install.name + f".update-{time.time_ns()}")
    backup = install.with_name(install.name + f".rollback-{time.time_ns()}")
    staging.mkdir(parents=False, exist_ok=False)
    try:
        with zipfile.ZipFile(package) as archive:
            archive.extractall(staging)
        os.replace(install, backup)
        try:
            os.replace(staging, install)
        except BaseException:
            os.replace(backup, install)
            raise
        return {"ok": True, "path": str(install), "rollback": str(backup)}
    except Exception as exc:
        return {"ok": False, "error": f"atomic update failed: {exc}"}
    finally:
        shutil.rmtree(staging, ignore_errors=True)


def rollback_portable_update(install_root: Path | str, backup_root: Path | str) -> dict:
    install = Path(install_root).resolve()
    backup = Path(backup_root).resolve()
    if not install.is_dir() or not backup.is_dir():
        return {"ok": False, "error": "rollback directory missing"}
    failed = install.with_name(install.name + f".failed-{time.time_ns()}")
    os.replace(install, failed)
    try:
        os.replace(backup, install)
    except BaseException:
        os.replace(failed, install)
        raise
    return {"ok": True, "path": str(install), "failed_copy": str(failed)}
