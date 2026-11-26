"""Update package hash and production signature policy."""
from __future__ import annotations

import hashlib
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
with tempfile.TemporaryDirectory(prefix="salt-update-import-") as folder:
    with mock.patch.dict(os.environ, {"SALTPLAYER_DATA": folder}):
        from sp import update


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


if __name__ == "__main__":
    unittest.main()
