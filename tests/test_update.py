"""Update package hash and production signature policy."""
from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
with tempfile.TemporaryDirectory(prefix="salt-update-import-") as folder:
    with mock.patch.dict(os.environ, {"SALTPLAYER_DATA": folder}):
        from sp import update


PORTABLE_SPEC = importlib.util.spec_from_file_location(
    "verify_portable", ROOT / "packaging" / "verify_portable.py")
PORTABLE = importlib.util.module_from_spec(PORTABLE_SPEC)
PORTABLE_SPEC.loader.exec_module(PORTABLE)


def _portable_zip(folder: Path, marker: bytes = b"new") -> Path:
    stage = folder / "stage"
    stage.mkdir()
    files = {
        "LuHuiMusic.exe": marker, "LuHuiMusic.dll": b"dll",
        "LuHuiMusic.deps.json": b"{}", "LuHuiMusic.runtimeconfig.json": b"{}",
        "LICENSE": b"license", "THIRD_PARTY_NOTICES.md": b"notices",
        "backend/salt_player.py": b"pass", "backend/sp/api.py": b"pass",
        "backend/sp/audioplay.py": b"pass", "backend/web/index.html": b"html",
        "backend/python/python.exe": b"python", "backend/python/python312._pth": b"import site",
        "backend/requirements.lock": b"numpy==1",
    }
    for name, data in files.items():
        path = stage / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
    PORTABLE.create_manifest(stage)
    package = folder / "portable.zip"
    PORTABLE.create_zip(stage, package)
    return package


class TestUpdate(unittest.TestCase):
    def test_tampered_package_is_rejected(self):
        with tempfile.TemporaryDirectory(prefix="salt-update-") as folder:
            package = Path(folder) / "app.zip"
            package.write_bytes(b"good")
            expected = hashlib.sha256(b"good").hexdigest()
            self.assertTrue(update.verify_package(package, expected, allow_unsigned=True))
            package.write_bytes(b"evil")
            self.assertFalse(update.verify_package(package, expected, allow_unsigned=True))

    def test_unsigned_zip_is_rejected_for_production(self):
        with tempfile.TemporaryDirectory(prefix="salt-update-") as folder:
            package = Path(folder) / "app.zip"
            package.write_bytes(b"good")
            expected = hashlib.sha256(b"good").hexdigest()
            self.assertFalse(update.verify_package(package, expected, allow_unsigned=False))

    def test_update_manifest_requires_matching_hash_and_pinned_publisher(self):
        with tempfile.TemporaryDirectory(prefix="salt-update-manifest-") as folder:
            package = Path(folder) / "app.exe"
            package.write_bytes(b"good")
            digest = hashlib.sha256(b"good").hexdigest()
            manifest = {"schema": "luhui-update-1", "version": "1.1.1",
                        "package": package.name, "sha256": digest,
                        "publisher_thumbprint": "ABC"}
            with mock.patch.object(update, "_authenticode_info", return_value=(True, "abc")):
                self.assertTrue(update.verify_package(
                    package, digest, publisher_thumbprint="ABC", manifest=manifest))
                self.assertFalse(update.verify_package(
                    package, digest, publisher_thumbprint="DEF", manifest=manifest))
            bad = dict(manifest, sha256="0" * 64)
            self.assertFalse(update.verify_package(
                package, digest, publisher_thumbprint="ABC", manifest=bad))

    def test_portable_apply_swaps_directory_and_keeps_rollback(self):
        with tempfile.TemporaryDirectory(prefix="salt-update-apply-") as folder:
            root = Path(folder)
            package = _portable_zip(root)
            install = root / "install"
            install.mkdir()
            (install / "old.txt").write_bytes(b"old")
            digest = hashlib.sha256(package.read_bytes()).hexdigest()
            result = update.apply_portable_update(
                package, install, digest, allow_unsigned=True)
            self.assertTrue(result["ok"])
            self.assertEqual((install / "LuHuiMusic.exe").read_bytes(), b"new")
            self.assertFalse((install / "old.txt").exists())
            backups = list(root.glob("install.rollback-*"))
            self.assertEqual(len(backups), 1)
            self.assertEqual((backups[0] / "old.txt").read_bytes(), b"old")

    def test_portable_apply_failure_restores_original_directory(self):
        with tempfile.TemporaryDirectory(prefix="salt-update-rollback-") as folder:
            root = Path(folder)
            package = _portable_zip(root)
            install = root / "install"
            install.mkdir()
            (install / "old.txt").write_bytes(b"old")
            digest = hashlib.sha256(package.read_bytes()).hexdigest()
            real_replace = update.os.replace
            calls = 0

            def fail_second(src, dst):
                nonlocal calls
                calls += 1
                if calls == 2:
                    raise OSError("injected swap failure")
                return real_replace(src, dst)

            with mock.patch.object(update.os, "replace", side_effect=fail_second):
                result = update.apply_portable_update(
                    package, install, digest, allow_unsigned=True)
            self.assertFalse(result["ok"])
            self.assertEqual((install / "old.txt").read_bytes(), b"old")
            self.assertFalse((install / "LuHuiMusic.exe").exists())


if __name__ == "__main__":
    unittest.main()
