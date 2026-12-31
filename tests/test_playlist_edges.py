"""Playlist rename validation and request error status hygiene."""
from __future__ import annotations

import os
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from sp import api, db  # noqa: E402


class TestPlaylistRename(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.env = mock.patch.dict(os.environ, {"SALTPLAYER_DATA": self.tmp.name})
        self.env.start()
        if db._CONN is not None:
            db._CONN.close()
        db._CONN = None
        db._COUNT_CACHE.clear()
        db._SMART_COUNT_CACHE.clear()
        db._WRITE_GEN = 0
        db._CATALOG_GEN = 0
        db.conn()

    def tearDown(self):
        if db._CONN is not None:
            db._CONN.close()
            db._CONN = None
        self.env.stop()
        self.tmp.cleanup()

    def test_duplicate_and_empty_names_are_rejected_not_500(self):
        first = db.create_playlist("通勤")
        second = db.create_playlist("夜跑")
        with self.assertRaisesRegex(ValueError, "已存在"):
            db.rename_playlist(second, "通勤")
        with self.assertRaisesRegex(ValueError, "不能为空"):
            db.rename_playlist(second, "   ")
        db.rename_playlist(second, "夜间跑步")
        names = [p["name"] for p in db.list_playlists()]
        self.assertIn("夜间跑步", names)
        self.assertIn("通勤", names)
        self.assertEqual(len([p for p in db.list_playlists() if p["id"] == first]), 1)

    def test_rename_api_maps_conflict_to_409_and_missing_to_400(self):
        handler = api.Handler.__new__(api.Handler)
        results = []
        handler._json = lambda obj, code=200: results.append((obj, code))
        p1 = api.db.create_playlist("A")
        p2 = api.db.create_playlist("B")
        api.Handler._post_api(handler, "/api/playlists/rename", {"id": p2, "name": "A"})
        self.assertEqual(results[-1][1], 409)
        api.Handler._post_api(handler, "/api/playlists/rename", {"id": p2, "name": "  "})
        self.assertEqual(results[-1][1], 400)
        api.Handler._post_api(handler, "/api/playlists/rename", {"name": "x"})
        self.assertEqual(results[-1][1], 400)
        api.Handler._post_api(handler, "/api/playlists/rename", {"id": p1, "name": "C"})
        self.assertEqual(results[-1][1], 200)


if __name__ == "__main__":
    unittest.main()
