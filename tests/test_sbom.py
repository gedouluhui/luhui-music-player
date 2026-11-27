"""SBOM generation includes runtime dependencies and flags unknown licenses."""
from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


class TestSbom(unittest.TestCase):
    def test_sbom_contains_runtime_packages_and_review_bucket(self):
        with tempfile.TemporaryDirectory(prefix="salt-sbom-") as folder:
            output = Path(folder) / "sbom.json"
            subprocess.run([sys.executable, str(ROOT / "tools" / "generate_sbom.py"),
                            "--output", str(output)], check=True, capture_output=True)
            data = json.loads(output.read_text(encoding="utf-8"))
            names = {row["name"].lower() for row in data["components"]}
            self.assertIn("numpy", names)
            self.assertIn("scipy", names)
            self.assertIn("needs_review", data)


if __name__ == "__main__":
    unittest.main()
