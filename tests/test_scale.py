"""Cursor pagination and product-level page size regressions."""
from __future__ import annotations

import json
import os
import sys
import tempfile
import threading
import unittest
import urllib.error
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

    def post(self, path: str, body):
        request = urllib.request.Request(
            self.url + path,
            data=json.dumps(body).encode("utf-8"),
            headers={"X-Salt-Token": self.server.api_token,
                     "Content-Type": "application/json"},
            method="POST",
        )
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

    def test_favorites_filter_missing_tracks_before_pagination(self):
        db.write("INSERT INTO favorites(track_id, added_at) SELECT id, added_at FROM tracks ORDER BY id LIMIT 250")
        db.write("UPDATE tracks SET missing = 1 WHERE id IN "
                 "(SELECT id FROM tracks ORDER BY id LIMIT 150)")
        first = self.get("/api/favorites?limit=200")
        self.assertEqual(first["total"], 100)
        self.assertEqual(len(first["items"]), 100)
        self.assertIsNone(first["next_cursor"])

    def test_cursor_is_bound_to_database_write_generation(self):
        first = self.get("/api/tracks?limit=200")
        cursor = urllib.parse.quote(first["next_cursor"], safe="")
        db.write("UPDATE tracks SET title = title WHERE id = 1")
        request = urllib.request.Request(
            self.url + "/api/tracks?limit=200&cursor=" + cursor,
            headers={"X-Salt-Token": self.server.api_token})
        with self.assertRaises(urllib.error.HTTPError) as caught:
            urllib.request.urlopen(request, timeout=10)
        self.assertEqual(caught.exception.code, 409)
        self.assertEqual(json.loads(caught.exception.read())["error"], "cursor_stale")

    def test_playlist_move_invalidates_existing_playlist_cursor(self):
        pid = db.create_playlist("move fixture")
        ids = [int(r["id"]) for r in db.query("SELECT id FROM tracks ORDER BY id LIMIT 3")]
        db.add_to_playlist(pid, ids)
        first = self.get(f"/api/playlist/{pid}?limit=1")
        cursor = urllib.parse.quote(first["next_cursor"], safe="")
        self.post(f"/api/playlists/{pid}/move", {"track_id": ids[2], "position": 0})
        request = urllib.request.Request(
            self.url + f"/api/playlist/{pid}?limit=1&cursor=" + cursor,
            headers={"X-Salt-Token": self.server.api_token})
        with self.assertRaises(urllib.error.HTTPError) as caught:
            urllib.request.urlopen(request, timeout=10)
        self.assertEqual(caught.exception.code, 409)

    def test_queue_and_history_writes_do_not_invalidate_catalog_cursor(self):
        first = self.get("/api/tracks?limit=200")
        cursor = urllib.parse.quote(first["next_cursor"], safe="")
        self.post("/api/queue", {"items": [1, 2, 3], "index": 0})
        db.record_play(1, 1000)
        second = self.get("/api/tracks?limit=200&cursor=" + cursor)
        self.assertEqual(len(second["items"]), 200)

    def test_random_cursor_keeps_one_seed_across_pages(self):
        first = self.get("/api/tracks?order=random&limit=200")
        cursor = urllib.parse.quote(first["next_cursor"], safe="")
        second = self.get("/api/tracks?order=random&limit=200&cursor=" + cursor)
        repeated = self.get("/api/tracks?order=random&limit=200&cursor=" + cursor)
        self.assertEqual(second["items"], repeated["items"])
        self.assertFalse({int(x["id"]) for x in first["items"]}
                         & {int(x["id"]) for x in second["items"]})

    def test_default_descending_order_reverses_the_full_stable_key(self):
        result = self.get("/api/tracks?order=default&dir=desc&limit=1000")
        artists = [str(row["artist"]).casefold() for row in result["items"]]
        self.assertEqual(artists, sorted(artists, reverse=True))

    def test_server_side_search_returns_only_matching_rows(self):
        result = self.get("/api/tracks?q=Song%2001199&limit=200")
        self.assertEqual(result["total"], 1)
        self.assertEqual(result["items"][0]["title"], "Song 01199")

    def test_queue_save_never_silently_truncates_long_queues(self):
        ids = list(range(1, 6002))
        saved = self.post("/api/queue", {"items": ids, "index": 0})
        self.assertEqual(saved["saved"], len(ids))
        self.assertEqual(db.get_meta("queue")["items"], ids)
        restored = self.get("/api/queue")
        self.assertEqual([row["id"] for row in restored["queue"]], list(range(1, 1201)))

    def test_queue_index_tracks_current_id_after_missing_rows_are_filtered(self):
        ids = [int(r["id"]) for r in db.query("SELECT id FROM tracks ORDER BY id LIMIT 3")]
        self.post("/api/queue", {"items": ids, "index": 2, "track_id": ids[2]})
        db.write("UPDATE tracks SET missing = 1 WHERE id = ?", (ids[1],))

        restored = self.get("/api/queue")
        self.assertEqual([row["id"] for row in restored["queue"]], [ids[0], ids[2]])
        self.assertEqual(restored["index"], 1)
        self.assertEqual(restored["track_id"], ids[2])


if __name__ == "__main__":
    unittest.main()
