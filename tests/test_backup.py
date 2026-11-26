"""SQLite online backup, integrity checking and isolated restore."""
from __future__ import annotations

import os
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
        from sp import backup, db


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

    def test_corrupt_backup_is_rejected(self):
        path = backup.create_backup()
        path.write_bytes(b"not a sqlite database")
        self.assertFalse(backup.integrity_check(path)["ok"])
        with self.assertRaises(ValueError):
            backup.restore_backup(path)


if __name__ == "__main__":
    unittest.main()
