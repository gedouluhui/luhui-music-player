"""Documentation gate must check content, not merely file existence."""
from __future__ import annotations

import importlib.util
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("run_ci", ROOT / "tools" / "run_ci.py")
MODULE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MODULE)


class TestDocsGate(unittest.TestCase):
    def test_empty_required_document_is_rejected(self):
        with tempfile.TemporaryDirectory(prefix="salt-docs-gate-") as folder:
            root = Path(folder)
            for name in MODULE.REQUIRED_DOCS:
                path = root / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text("", encoding="utf-8")
            with mock.patch.object(MODULE, "ROOT", root):
                self.assertFalse(MODULE.docs_gate())

    def test_stale_runtime_reference_is_rejected(self):
        with tempfile.TemporaryDirectory(prefix="salt-docs-gate-") as folder:
            root = Path(folder)
            for name in MODULE.REQUIRED_DOCS:
                path = root / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text("# Document\n.NET 8\n1.1.0\n", encoding="utf-8")
            with mock.patch.object(MODULE, "ROOT", root):
                self.assertFalse(MODULE.docs_gate())


if __name__ == "__main__":
    unittest.main()
