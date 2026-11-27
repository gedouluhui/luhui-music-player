"""Smart-playlist persistence, live rules, cursor stability and API validation."""
from __future__ import annotations

import json
import os
import sqlite3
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


def isolated_env(root):
    return {"SALTPLAYER_DATA": str(root / "data"), "LOCALAPPDATA": str(root),
            "XDG_DATA_HOME": str(root), "SALTPLAYER_API_TOKEN": ""}


with tempfile.TemporaryDirectory(prefix="salt-smart-import-") as folder:
    with mock.patch.dict(os.environ, isolated_env(Path(folder))):
        from sp import api, db
        from sp.rules import RuleError


class TestSmartPlaylists(unittest.TestCase):
    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.root = Path(self.stack.enter_context(
            tempfile.TemporaryDirectory(prefix="salt-smart-test-")))
        self.stack.enter_context(mock.patch.dict(os.environ, isolated_env(self.root)))
        for name, value in (("_CONN", None), ("_LOCK", threading.RLock()),
                            ("_COUNT_CACHE", {}), ("_SMART_COUNT_CACHE", {}),
                            ("_WRITE_GEN", 0), ("_CATALOG_GEN", 0)):
            self.stack.enter_context(mock.patch.object(db, name, value))
        db.conn()
        lid = db.add_library(r"C:\smart-fixture", "smart fixture")
        statements = []
        for i in range(12):
            statements.extend(db.upsert_statements({
                "path": rf"C:\smart-fixture\song-{i:02d}.flac",
                "title": f"Song {i:02d}",
                "artist": "A" if i % 2 == 0 else "B",
                "album": f"Album {i // 2:02d}",
                "year": 1999 + (i // 2) % 3,
                "duration": 60.0 + i,
                "library_id": lid, "playable": 1, "missing": 0,
            }, now=1.0 + i))
        db.batch(statements)
        self.server = api.Server(0)
        self.url = self.server.start()
        self.addCleanup(self._close_db)
        self.addCleanup(self.server.stop)

    def _close_db(self):
        if db._CONN is not None:
            db._CONN.close()
            db._CONN = None

    def get(self, path):
        request = urllib.request.Request(self.url + path,
            headers={"X-Salt-Token": self.server.api_token})
        with urllib.request.urlopen(request, timeout=10) as response:
            return json.loads(response.read())

    def post(self, path, body):
        request = urllib.request.Request(
            self.url + path, data=json.dumps(body).encode("utf-8"),
            headers={"X-Salt-Token": self.server.api_token,
                     "Content-Type": "application/json"}, method="POST")
        with urllib.request.urlopen(request, timeout=10) as response:
            return json.loads(response.read())

    def get_status(self, path):
        request = urllib.request.Request(self.url + path,
            headers={"X-Salt-Token": self.server.api_token})
        try:
            with urllib.request.urlopen(request, timeout=10) as response:
                return response.status, json.loads(response.read())
        except urllib.error.HTTPError as exc:
            return exc.code, json.loads(exc.read())

    def test_rule_query_returns_live_matches_and_cursor(self):
        sid = db.create_smart_playlist("2000+ A", {
            "op": "and", "rules": [
                {"field": "artist", "op": "eq", "value": "A"},
                {"field": "year", "op": "gte", "value": 2000},
            ]})
        first = self.get(f"/api/smart_playlist/{sid}?limit=2")
        self.assertEqual(first["total"], 4)
        self.assertEqual(len(first["items"]), 2)
        self.assertTrue(first["next_cursor"])
        cursor = urllib.parse.quote(first["next_cursor"], safe="")
        second = self.get(f"/api/smart_playlist/{sid}?limit=2&cursor={cursor}")
        self.assertEqual(len(second["items"]), 2)
        self.assertFalse({int(x["id"]) for x in first["items"]}
                         & {int(x["id"]) for x in second["items"]})

    def test_invalid_rule_and_duplicate_name_are_rejected(self):
        with self.assertRaises(RuleError):
            db.create_smart_playlist("bad", {"field": "nope", "op": "eq", "value": 1})
        db.create_smart_playlist("dup", {"field": "year", "op": "gt", "value": 0})
        with self.assertRaises(ValueError):
            db.create_smart_playlist("dup", {"field": "year", "op": "gt", "value": 0})

    def test_api_rejects_invalid_rule_with_400(self):
        request = urllib.request.Request(
            self.url + "/api/smart_playlists",
            data=json.dumps({"name": "bad", "rule": {
                "field": "title", "op": "eq", "value": "x", "sql": "OR 1=1"}}).encode("utf-8"),
            headers={"X-Salt-Token": self.server.api_token,
                     "Content-Type": "application/json"}, method="POST")
        with self.assertRaises(urllib.error.HTTPError) as caught:
            urllib.request.urlopen(request, timeout=10)
        self.assertEqual(caught.exception.code, 400)
        self.assertIn("error", json.loads(caught.exception.read()))

    def test_smart_playlist_count_is_cached_until_catalog_write(self):
        sid = db.create_smart_playlist("cached", {"field": "year", "op": "gt", "value": 0})
        with mock.patch.object(db, "query_one", wraps=db.query_one) as queried:
            self.assertEqual(db.smart_playlist_count(sid), 12)
            self.assertEqual(db.smart_playlist_count(sid), 12)
            self.assertEqual(queried.call_count, 2)
            db.write("UPDATE tracks SET missing = 1 WHERE id = (SELECT MIN(id) FROM tracks)")
            self.assertEqual(db.smart_playlist_count(sid), 11)
            self.assertEqual(queried.call_count, 4)

    def test_smart_playlist_search_is_applied_before_pagination(self):
        sid = db.create_smart_playlist("searchable", {"field": "year", "op": "gt", "value": 0})
        result = self.get(f"/api/smart_playlist/{sid}?limit=2&q=Song%2011")
        self.assertEqual(result["total"], 1)
        self.assertEqual([row["title"] for row in result["items"]], ["Song 11"])

    def test_smart_playlist_api_honors_sort_and_direction(self):
        sid = db.create_smart_playlist("sorted", {"field": "year", "op": "gt", "value": 0})
        result = self.get(f"/api/smart_playlist/{sid}?limit=20&order=title&dir=desc")
        titles = [row["title"] for row in result["items"]]
        self.assertEqual(titles, sorted(titles, key=str.casefold, reverse=True))

    def test_rule_save_invalidates_existing_cursor(self):
        sid = db.create_smart_playlist("old", {"field": "year", "op": "gt", "value": 0})
        first = self.get(f"/api/smart_playlist/{sid}?limit=2")
        cursor = urllib.parse.quote(first["next_cursor"], safe="")
        db.update_smart_playlist(sid, "new", {"field": "year", "op": "lt", "value": 0})
        status, payload = self.get_status(f"/api/smart_playlist/{sid}?limit=2&cursor={cursor}")
        self.assertEqual(status, 409)
        self.assertEqual(payload["error"], "cursor_stale")

    def test_cursor_is_bound_to_smart_playlist_and_endpoint(self):
        first_id = db.create_smart_playlist("A", {"field": "artist", "op": "eq", "value": "A"})
        second_id = db.create_smart_playlist("B", {"field": "artist", "op": "eq", "value": "B"})
        first = self.get(f"/api/smart_playlist/{first_id}?limit=2")
        cursor = urllib.parse.quote(first["next_cursor"], safe="")
        status, payload = self.get_status(f"/api/smart_playlist/{second_id}?limit=2&cursor={cursor}")
        self.assertEqual(status, 409)
        self.assertEqual(payload["error"], "cursor_stale")
        regular_id = db.create_playlist("regular")
        db.add_to_playlist(regular_id, [int(r["id"]) for r in db.query("SELECT id FROM tracks LIMIT 3")])
        status, payload = self.get_status(f"/api/playlist/{regular_id}?limit=2&cursor={cursor}")
        self.assertEqual(status, 409)
        self.assertEqual(payload["error"], "cursor_stale")

    def test_preview_is_read_only_and_bounded(self):
        body = {"rule": {"field": "year", "op": "gt", "value": 0}}
        before = db.write_gen()
        result = self.post("/api/smart_playlists/preview", body)
        self.assertEqual(result["total"], 12)
        self.assertEqual(len(result["items"]), 12)
        self.assertEqual(db.write_gen(), before)

    def test_smart_playlist_crud_roundtrip(self):
        rule = {"field": "artist", "op": "eq", "value": "A"}
        created = self.post("/api/smart_playlists", {"name": "A only", "rule": rule})
        sid = int(created["id"])
        listed = self.get("/api/smart_playlists")["items"]
        self.assertEqual([int(x["id"]) for x in listed], [sid])
        self.post("/api/smart_playlists/save", {
            "id": sid, "name": "A renamed", "rule": {"field": "artist", "op": "eq", "value": "B"}})
        self.assertEqual(db.get_smart_playlist(sid)["name"], "A renamed")
        self.assertEqual(db.smart_playlist_count(sid), 6)
        self.post("/api/smart_playlists/delete", {"id": sid})
        self.assertIsNone(db.get_smart_playlist(sid))


class TestSmartMigration(unittest.TestCase):
    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.root = Path(self.stack.enter_context(
            tempfile.TemporaryDirectory(prefix="salt-smart-migration-")))
        self.stack.enter_context(mock.patch.dict(os.environ, isolated_env(self.root)))
        for name, value in (("_CONN", None), ("_LOCK", threading.RLock()),
                            ("_COUNT_CACHE", {}), ("_SMART_COUNT_CACHE", {}),
                            ("_WRITE_GEN", 0), ("_CATALOG_GEN", 0)):
            self.stack.enter_context(mock.patch.object(db, name, value))
        self.addCleanup(self._close_db)

    def _close_db(self):
        if db._CONN is not None:
            db._CONN.close()
            db._CONN = None

    def _make_v1(self):
        path = Path(db.db_path())
        path.parent.mkdir(parents=True, exist_ok=True)
        connection = sqlite3.connect(str(path))
        connection.executescript(db.SCHEMA)
        connection.execute("DROP TABLE smart_playlists")
        connection.execute("PRAGMA user_version=1")
        connection.execute("INSERT INTO playlists(name, created_at, updated_at) VALUES('legacy',1,1)")
        connection.commit()
        connection.close()

    def test_v1_database_upgrades_with_backup_and_keeps_playlists(self):
        self._make_v1()
        connection = db.conn()
        self.assertEqual(connection.execute("PRAGMA user_version").fetchone()[0], 2)
        self.assertIsNotNone(connection.execute(
            "SELECT id FROM playlists WHERE name='legacy'").fetchone())
        backups = list((self.root / "data" / "backups").glob("pre-v2-*.sqlite3"))
        self.assertEqual(len(backups), 1)
        saved = sqlite3.connect(str(backups[0]))
        try:
            self.assertIsNotNone(saved.execute(
                "SELECT id FROM playlists WHERE name='legacy'").fetchone())
        finally:
            saved.close()

    def test_failed_pre_migration_backup_does_not_advance_version(self):
        self._make_v1()
        real_connect = sqlite3.connect

        def fail_backup(path, *args, **kwargs):
            if "pre-v2-" in str(path):
                raise OSError("injected backup failure")
            return real_connect(path, *args, **kwargs)

        with mock.patch.object(db.sqlite3, "connect", side_effect=fail_backup):
            with self.assertRaisesRegex(OSError, "injected backup failure"):
                db.conn()
        self.assertIsNone(db._CONN, "failed migration retained a poisoned connection")
        self._close_db()
        connection = sqlite3.connect(str(db.db_path()))
        try:
            self.assertEqual(connection.execute("PRAGMA user_version").fetchone()[0], 1)
            self.assertIsNotNone(connection.execute(
                "SELECT id FROM playlists WHERE name='legacy'").fetchone())
        finally:
            connection.close()

    def test_retry_after_failed_backup_completes_migration(self):
        self._make_v1()
        real_connect = sqlite3.connect
        attempts = 0

        def fail_once(path, *args, **kwargs):
            nonlocal attempts
            if "pre-v2-" in str(path):
                attempts += 1
                if attempts == 1:
                    raise OSError("injected first backup failure")
            return real_connect(path, *args, **kwargs)

        with mock.patch.object(db.sqlite3, "connect", side_effect=fail_once):
            with self.assertRaisesRegex(OSError, "injected first backup failure"):
                db.conn()
            self.assertIsNone(db._CONN)
            connection = db.conn()
        self.assertEqual(connection.execute("PRAGMA user_version").fetchone()[0], 2)
        self.assertIsNotNone(connection.execute(
            "SELECT id FROM playlists WHERE name='legacy'").fetchone())


if __name__ == "__main__":
    unittest.main(verbosity=2)
