"""Deterministic 100k-scale benchmark helpers and fixture isolation."""
from __future__ import annotations

import importlib.util
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("benchmark_scale", ROOT / "tools" / "benchmark_scale.py")
MODULE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MODULE)


class TestBenchmarkScale(unittest.TestCase):
    def setUp(self):
        self.old_env = dict(os.environ)
        self.addCleanup(self._restore_env)
        from sp import db
        self.addCleanup(self._close_db)

    def _restore_env(self):
        os.environ.clear()
        os.environ.update(self.old_env)

    @staticmethod
    def _close_db():
        from sp import db
        if db._CONN is not None:
            db._CONN.close()
            db._CONN = None

    def test_percentile_uses_linear_interpolation(self):
        self.assertAlmostEqual(MODULE.percentile([1, 2, 3, 4], 0.5), 2.5)
        self.assertAlmostEqual(MODULE.percentile([1, 2, 3, 4], 0.95), 3.85)
        self.assertEqual(MODULE.percentile([], 0.95), 0.0)

    def test_fixture_is_deterministic_and_isolated(self):
        with tempfile.TemporaryDirectory(prefix="salt-benchmark-") as folder:
            root = Path(folder)
            result = MODULE.build_fixture(root, 1000)
            self.assertEqual(result["tracks"], 1000)
            self.assertEqual(Path(result["db_path"]), root / "data" / "library.sqlite3")
            self.assertTrue(Path(result["db_path"]).is_file())
            from sp import db
            try:
                self.assertEqual(db.stats()["tracks"], 1000)
            finally:
                db._CONN.close()
                db._CONN = None

    def test_benchmark_includes_smart_rule_query_metrics(self):
        result = MODULE.run_benchmark(1000, 2)
        self.assertEqual(result["tracks"], 1000)
        self.assertGreater(result["rule_count"], 0)
        self.assertIn("rule_query_p50_ms", result)
        self.assertIn("rule_query_p95_ms", result)
        self.assertIn("rail_cold_ms", result)
        self.assertIn("broad_navigation_ms", result)
        self.assertNotIn("db_path", result)

    def test_build_fixture_resets_existing_connection(self):
        from sp import db
        with tempfile.TemporaryDirectory(prefix="salt-benchmark-reset-") as folder:
            first = MODULE.build_fixture(Path(folder) / "first", 10)
            self.assertEqual(first["tracks"], 10)
            old_connection = db._CONN
            db._CONN.close()
            db._CONN = None
        with tempfile.TemporaryDirectory(prefix="salt-benchmark-reset-") as folder:
            second = MODULE.build_fixture(Path(folder) / "second", 20)
            self.assertEqual(second["tracks"], 20)
            self.assertIsNot(db._CONN, old_connection)
            self.assertEqual(db.stats()["tracks"], 20)
            db._CONN.close()
            db._CONN = None


if __name__ == "__main__":
    unittest.main()
