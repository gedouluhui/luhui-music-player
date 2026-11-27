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

    def test_bundle_redacts_tokens_and_absolute_user_paths(self):
        with tempfile.TemporaryDirectory(prefix="salt-diag-redact-") as folder:
            data = Path(folder) / "SaltPlayerPro"
            (data / "logs").mkdir(parents=True)
            marker = "DIAG_SECRET_TOKEN_123"
            log = (data / "logs" / "backend.log")
            log.write_text(
                "GET /api/cover?token=" + marker + "&size=thumb\n"
                "X-Salt-Token: " + marker + "\n"
                "Salt-Token=" + marker + "; Path=/\n"
                r"C:\Users\Alice\Music\private.flac" + "\n"
                r"C:\Users\Alice Smith\Music\private song.flac" + "\n"
                r"\\fileserver\private share\music\song.flac" + "\n"
                "file:///C:/Users/Alice Smith/Music/private.flac\n"
                "(C:\\Users\\Alice Smith\\Music\\private.flac)\n"
                "/home/alice/music/private.flac\n"
                "ordinary diagnostic detail\n",
                encoding="utf-8")
            out = Path(folder) / "diag.zip"
            env = dict(os.environ, SALTPLAYER_DATA=str(data),
                       SALTPLAYER_API_TOKEN=marker)
            subprocess.run([sys.executable, str(ROOT / "tools" / "diagnostic_bundle.py"),
                            "--output", str(out)], check=True, capture_output=True, env=env)
            with zipfile.ZipFile(out) as archive:
                text = archive.read("logs/backend.log").decode("utf-8")
            self.assertNotIn(marker, text)
            self.assertNotIn("Alice", text)
            self.assertNotIn("Smith", text)
            self.assertNotIn("fileserver", text)
            self.assertNotIn("private share", text)
            self.assertNotIn("/home/alice", text)
            self.assertIn("[REDACTED]", text)
            self.assertIn("ordinary diagnostic detail", text)


if __name__ == "__main__":
    unittest.main()
