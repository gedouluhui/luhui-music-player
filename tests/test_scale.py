"""Cursor pagination and product-level page size regressions."""
from __future__ import annotations

import json
import os
import sys
import tempfile
import threading
import unittest
import urllib.parse
import urllib.request
from contextlib import ExitStack
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def _isolated_env(root: Path):
    return {
        "SALTPLAYER_DATA": str(root / "data"),
        "LOCALAPPDATA": str(root),
        "XDG_DATA_HOME": str(root),
        "SALTPLAYER_API_TOKEN": "",
    }


with tempfile.TemporaryDirectory(prefix="salt-scale-import-") as folder:
    with mock.patch.dict(os.environ, _isolated_env(Path(folder))):
        from sp import api, db


class TestScalePagination(unittest.TestCase):
    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.root = Path(self.stack.enter_context(
            tempfile.TemporaryDirectory(prefix="salt-scale-test-")))
        self.stack.enter_context(mock.patch.dict(os.environ, _isolated_env(self.root)))
        for name, value in (("_CONN", None), ("_LOCK", threading.RLock()),
                            ("_COUNT_CACHE", {}), ("_WRITE_GEN", 0)):
            self.stack.enter_context(mock.patch.object(db, name, value))
        db.conn()
        lid = db.add_library(r"C:\music", "scale")
        for start in range(0, 1200, 200):
            stmts = []
            for i in range(start, start + 200):
                stmts.extend(db.upsert_statements({
                    "path": rf"C:\music\song-{i:05d}.flac",
                    "title": f"Song {i:05d}",
                    "artist": f"Artist {i % 30:02d}",
                    "album": f"Album {i // 2:04d}",
                    "duration": 60.0,
                    "library_id": lid,
                    "playable": 1,
                    "missing": 0,
                }, now=1.0 + i))
            db.batch(stmts)
        self.server = api.Server(0)
        self.url = self.server.start()
        self.addCleanup(self._close_db)
        self.addCleanup(self.server.stop)

    def _close_db(self):
        if db._CONN is not None:
            db._CONN.close()
            db._CONN = None

    def get(self, path: str):
        request = urllib.request.Request(self.url + path,
            headers={"X-Salt-Token": self.server.api_token})
        with urllib.request.urlopen(request, timeout=10) as response:
            return json.loads(response.read())

    def test_cursor_pages_do_not_overlap_or_skip(self):
        first = self.get("/api/tracks?limit=200")
        self.assertIn("next_cursor", first)
        self.assertEqual(len(first["items"]), 200)
        cursor = urllib.parse.quote(first["next_cursor"], safe="")
        second = self.get("/api/tracks?limit=200&cursor=" + cursor)
        self.assertEqual(len(second["items"]), 200)
        self.assertNotEqual(first["items"][-1]["id"], second["items"][0]["id"])
        self.assertEqual(first["total"], 1200)
        self.assertEqual(second["total"], 1200)
        self.assertFalse(first["truncated"])

    def test_oversized_page_is_clamped_and_reported(self):
        result = self.get("/api/tracks?limit=5000")
        self.assertEqual(len(result["items"]), 1000)
        self.assertTrue(result["truncated"])
        self.assertIn("next_cursor", result)

    def test_descending_sort_does_not_duplicate_sql_direction(self):
        result = self.get("/api/tracks?order=bitrate&dir=desc&limit=20")
        self.assertTrue(result["ok"])
        self.assertEqual(len(result["items"]), 20)

    def test_favorites_use_the_same_cursor_contract(self):
        db.write("INSERT INTO favorites(track_id, added_at) SELECT id, added_at FROM tracks ORDER BY id LIMIT 250")
        first = self.get("/api/favorites?limit=200")
        self.assertIn("next_cursor", first)
        cursor = urllib.parse.quote(first["next_cursor"], safe="")
        second = self.get("/api/favorites?limit=200&cursor=" + cursor)
        self.assertEqual(len(first["items"]), 200)
        self.assertEqual(len(second["items"]), 50)
        self.assertNotEqual(first["items"][-1]["id"], second["items"][0]["id"])

    def test_server_side_search_returns_only_matching_rows(self):
        result = self.get("/api/tracks?q=Song%2001199&limit=200")
        self.assertEqual(result["total"], 1)
        self.assertEqual(result["items"][0]["title"], "Song 01199")


if __name__ == "__main__":
    unittest.main()
