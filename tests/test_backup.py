"""SQLite online backup, integrity checking and isolated restore."""
from __future__ import annotations

import os
import sqlite3
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def _isolated_env(root: Path):
    return {"SALTPLAYER_DATA": str(root / "data"), "LOCALAPPDATA": str(root),
            "XDG_DATA_HOME": str(root)}


with tempfile.TemporaryDirectory(prefix="salt-backup-import-") as folder:
    with mock.patch.dict(os.environ, _isolated_env(Path(folder))):
        from sp import backup, db, scanner


class TestBackup(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="salt-backup-test-")
        self.addCleanup(self.tmp.cleanup)
        self.env = mock.patch.dict(os.environ, _isolated_env(Path(self.tmp.name)))
        self.env.start()
        self.addCleanup(self.env.stop)
        for name, value in (("_CONN", None), ("_LOCK", threading.RLock()),
                            ("_COUNT_CACHE", {}), ("_WRITE_GEN", 0)):
            patcher = mock.patch.object(db, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        db.conn()
        db.write("INSERT INTO playlists(name, created_at, updated_at) VALUES('keep',1,1)")
        self.addCleanup(self._close_db)

    def _close_db(self):
        if db._CONN is not None:
            db._CONN.close()
            db._CONN = None

    def test_backup_contains_data_and_passes_integrity(self):
        path = backup.create_backup()
        self.assertTrue(path.is_file())
        self.assertTrue(backup.integrity_check(path)["ok"])
        self.assertEqual(len(backup.list_backups()), 1)

    def test_restore_recovers_deleted_playlist_and_keeps_corrupt_copy(self):
        path = backup.create_backup()
        db.write("DELETE FROM playlists")
        corrupt = backup.restore_backup(path)
        self.assertIsNotNone(db.query_one("SELECT id FROM playlists WHERE name='keep'"))
        self.assertTrue(corrupt.exists())

    def test_restore_waits_for_scan_data_lock(self):
        path = backup.create_backup()
        db.write("DELETE FROM playlists")
        started = threading.Event()
        finished = threading.Event()
        errors = []

        def restore():
            started.set()
            try:
                backup.restore_backup(path)
            except BaseException as exc:
                errors.append(exc)
            finally:
                finished.set()

        with scanner._SCAN_DATA_LOCK:
            worker = threading.Thread(target=restore, daemon=True)
            worker.start()
            self.assertTrue(started.wait(2))
            self.assertFalse(finished.wait(0.2), "restore overlapped an active scan")
        worker.join(5)
        self.assertFalse(worker.is_alive())
        self.assertEqual(errors, [])
        self.assertIsNotNone(db.query_one("SELECT id FROM playlists WHERE name='keep'"))

    def test_restore_replace_failure_keeps_original_database(self):
        path = backup.create_backup()
        db.write("DELETE FROM playlists")
        with mock.patch("sp.backup.os.replace", side_effect=OSError("injected replace failure")):
            with self.assertRaises(OSError):
                backup.restore_backup(path)
        self.assertIsNone(db.query_one("SELECT id FROM playlists WHERE name='keep'"))
        self.assertTrue(backup.integrity_check(db.db_path())["ok"])

    def test_failed_restore_preserves_committed_wal_and_corrupt_snapshot(self):
        path = backup.create_backup()
        db.write("INSERT INTO playlists(name, created_at, updated_at) VALUES('wal-live',2,2)")
        observer = sqlite3.connect(str(db.db_path()))
        self.addCleanup(observer.close)
        self.assertEqual(observer.execute(
            "SELECT COUNT(*) FROM playlists WHERE name='wal-live'").fetchone()[0], 1)
        with mock.patch("sp.backup.os.replace", side_effect=OSError("injected replace failure")):
            with self.assertRaises(OSError):
                backup.restore_backup(path)
        self.assertIsNotNone(db.query_one("SELECT id FROM playlists WHERE name='wal-live'"))
        corrupt = list(db.db_path().parent.glob("library.sqlite3.corrupt-*"))
        self.assertTrue(corrupt)
        saved = sqlite3.connect(str(corrupt[-1]))
        self.addCleanup(saved.close)
        self.assertEqual(saved.execute(
            "SELECT COUNT(*) FROM playlists WHERE name='wal-live'").fetchone()[0], 1)

    def test_corrupt_backup_is_rejected(self):
        path = backup.create_backup()
        path.write_bytes(b"not a sqlite database")
        self.assertFalse(backup.integrity_check(path)["ok"])
        with self.assertRaises(ValueError):
            backup.restore_backup(path)


if __name__ == "__main__":
    unittest.main()
