"""Portable package manifest, secret rejection and final-ZIP verification."""
from __future__ import annotations

import importlib.util
import tempfile
import unittest
import warnings
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("verify_portable", ROOT / "packaging" / "verify_portable.py")
MODULE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MODULE)


def make_root(root: Path) -> None:
    files = {
        "LuHuiMusic.exe": b"exe",
        "LuHuiMusic.dll": b"dll",
        "LuHuiMusic.deps.json": b"{}",
        "LuHuiMusic.runtimeconfig.json": b"{}",
        "LICENSE": b"license",
        "THIRD_PARTY_NOTICES.md": b"notices",
        "backend/salt_player.py": b"pass",
        "backend/sp/api.py": b"pass",
        "backend/sp/audioplay.py": b"pass",
        "backend/sp/bin/salt_audio.dll": b"rust-audio-core",
        "backend/web/index.html": b"html",
        "backend/python/python.exe": b"python",
        "backend/python/python312._pth": b"import site",
        "backend/requirements.lock": b"numpy==1",
    }
    for name, data in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)


class TestPortable(unittest.TestCase):
    def test_manifest_detects_tampering(self):
        with tempfile.TemporaryDirectory(prefix="salt-portable-") as folder:
            root = Path(folder)
            make_root(root)
            MODULE.create_manifest(root)
            self.assertTrue(MODULE.verify(root)["ok"])
            (root / "backend" / "salt_player.py").write_bytes(b"evil")
            self.assertFalse(MODULE.verify(root)["ok"])

    def test_forbidden_secret_file_rejects_manifest_creation_and_verification(self):
        with tempfile.TemporaryDirectory(prefix="salt-portable-secret-") as folder:
            root = Path(folder)
            make_root(root)
            (root / "backend" / ".env").write_text("TOKEN=secret", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "forbidden"):
                MODULE.create_manifest(root)
            self.assertFalse(MODULE.verify(root)["ok"])

    def test_missing_rust_audio_core_is_rejected(self):
        with tempfile.TemporaryDirectory(prefix="salt-portable-rust-") as folder:
            root = Path(folder)
            make_root(root)
            (root / "backend" / "sp" / "bin" / "salt_audio.dll").unlink()
            MODULE.create_manifest(root)
            result = MODULE.verify(root)
            self.assertFalse(result["ok"])
            self.assertIn("backend/sp/bin/salt_audio.dll", result["missing"])

    def test_missing_runtime_files_are_rejected(self):
        with tempfile.TemporaryDirectory(prefix="salt-portable-required-") as folder:
            root = Path(folder)
            make_root(root)
            (root / "LuHuiMusic.dll").unlink()
            MODULE.create_manifest(root)
            result = MODULE.verify(root)
            self.assertFalse(result["ok"])
            self.assertIn("LuHuiMusic.dll", result["missing"])

    def test_final_zip_is_verified_instead_of_only_stage_directory(self):
        with tempfile.TemporaryDirectory(prefix="salt-portable-zip-") as folder:
            root = Path(folder) / "stage"
            root.mkdir()
            make_root(root)
            MODULE.create_manifest(root)
            package = Path(folder) / "portable.zip"
            with zipfile.ZipFile(package, "w") as archive:
                for path in sorted(root.rglob("*")):
                    if path.is_file():
                        archive.write(path, path.relative_to(root).as_posix())
            self.assertTrue(MODULE.verify_zip(package)["ok"])
            with warnings.catch_warnings(), zipfile.ZipFile(package, "w") as archive:
                warnings.simplefilter("ignore", UserWarning)
                for path in sorted(root.rglob("*")):
                    if path.is_file():
                        archive.write(path, path.relative_to(root).as_posix())
                archive.writestr("LuHuiMusic.exe", b"tampered")
            self.assertFalse(MODULE.verify_zip(package)["ok"])

    def test_zip_creation_is_byte_reproducible_across_file_timestamps(self):
        with tempfile.TemporaryDirectory(prefix="salt-portable-repro-") as folder:
            root = Path(folder) / "stage"
            root.mkdir()
            make_root(root)
            MODULE.create_manifest(root)
            first = Path(folder) / "first.zip"
            second = Path(folder) / "second.zip"
            MODULE.create_zip(root, first)
            for path in root.rglob("*"):
                if path.is_file():
                    path.touch()
            MODULE.create_zip(root, second)
            self.assertEqual(first.read_bytes(), second.read_bytes())
            self.assertTrue(MODULE.verify_zip(first)["ok"])

    def test_no_zip_mode_does_not_delete_existing_archive(self):
        script = (ROOT / "packaging" / "build_portable.ps1").read_text(encoding="utf-8")
        self.assertRegex(script, r"if \(-not \$NoZip\) \{[\s\S]*?if \(Test-Path \$Zip\)")
        self.assertNotRegex(script, r"if \(Test-Path \$Stage\)[^\n]*\n(?:[^\n]*\n){0,2}if \(Test-Path \$Zip\)")

    def test_zip_path_traversal_and_duplicate_entries_are_rejected(self):
        with tempfile.TemporaryDirectory(prefix="salt-portable-traversal-") as folder:
            package = Path(folder) / "bad.zip"
            with zipfile.ZipFile(package, "w") as archive:
                archive.writestr("../evil.txt", b"bad")
            self.assertFalse(MODULE.verify_zip(package)["ok"])
            with warnings.catch_warnings(), zipfile.ZipFile(package, "w") as archive:
                warnings.simplefilter("ignore", UserWarning)
                archive.writestr("manifest.json", "{}")
                archive.writestr("manifest.json", "{}")
            self.assertFalse(MODULE.verify_zip(package)["ok"])


if __name__ == "__main__":
    unittest.main()
