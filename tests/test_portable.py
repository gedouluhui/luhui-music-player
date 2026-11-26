"""Portable package manifest creation and tamper detection."""
from __future__ import annotations

import importlib.util
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("verify_portable", ROOT / "packaging" / "verify_portable.py")
MODULE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MODULE)


class TestPortable(unittest.TestCase):
    def test_manifest_detects_tampering(self):
        with tempfile.TemporaryDirectory(prefix="salt-portable-") as folder:
            root = Path(folder)
            (root / "backend" / "python").mkdir(parents=True)
            (root / "LuHuiMusic.exe").write_bytes(b"exe")
            (root / "backend" / "salt_player.py").write_text("pass", encoding="utf-8")
            (root / "backend" / "sp").mkdir()
            (root / "backend" / "sp" / "api.py").write_text("pass", encoding="utf-8")
            (root / "backend" / "python" / "python.exe").write_bytes(b"python")
            (root / "backend" / "requirements.lock").write_text("numpy==1", encoding="utf-8")
            MODULE.create_manifest(root)
            self.assertTrue(MODULE.verify(root)["ok"])
            (root / "backend" / "salt_player.py").write_text("evil", encoding="utf-8")
            self.assertFalse(MODULE.verify(root)["ok"])


if __name__ == "__main__":
    unittest.main()
