"""Diagnostic bundles must be useful without leaking library or settings."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]


class TestDiagnostics(unittest.TestCase):
    def test_bundle_excludes_user_data_and_secrets(self):
        with tempfile.TemporaryDirectory(prefix="salt-diag-") as folder:
            data = Path(folder) / "SaltPlayerPro"
            (data / "logs").mkdir(parents=True)
            (data / "logs" / "backend.log").write_text("synthetic error", encoding="utf-8")
            (data / "settings.json").write_text('{"token":"secret"}', encoding="utf-8")
            (data / "library.sqlite3").write_bytes(b"user library")
            out = Path(folder) / "diag.zip"
            env = dict(os.environ, SALTPLAYER_DATA=str(data))
            subprocess.run([sys.executable, str(ROOT / "tools" / "diagnostic_bundle.py"),
                            "--output", str(out)], check=True, capture_output=True, env=env)
            with zipfile.ZipFile(out) as archive:
                names = archive.namelist()
                self.assertIn("logs/backend.log", names)
                self.assertFalse(any("settings.json" in n or "library.sqlite3" in n for n in names))
                self.assertIn("environment.json", names)


if __name__ == "__main__":
    unittest.main()
