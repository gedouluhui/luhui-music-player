"""Mandatory local API token and same-origin browser session."""
from __future__ import annotations

import http.client
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def _isolated_env(root: Path):
    return {"SALTPLAYER_DATA": str(root / "data"), "LOCALAPPDATA": str(root),
            "XDG_DATA_HOME": str(root), "SALTPLAYER_API_TOKEN": ""}


with tempfile.TemporaryDirectory(prefix="salt-security-import-") as folder:
    with mock.patch.dict(os.environ, _isolated_env(Path(folder))):
        from sp import api, db


class TestApiSecurity(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="salt-security-test-")
        self.addCleanup(self.tmp.cleanup)
        self.env = mock.patch.dict(os.environ, _isolated_env(Path(self.tmp.name)))
        self.env.start()
        self.addCleanup(self.env.stop)
        for name, value in (("_CONN", None), ("_LOCK", __import__("threading").RLock()),
                            ("_COUNT_CACHE", {}), ("_WRITE_GEN", 0)):
            self.stack = mock.patch.object(db, name, value)
            self.stack.start()
            self.addCleanup(self.stack.stop)
        db.conn()
        self.server = api.Server(0)
        self.url = self.server.start()
        self.addCleanup(self._close_db)
        self.addCleanup(self.server.stop)

    def _close_db(self):
        if db._CONN is not None:
            db._CONN.close()
            db._CONN = None

    def request(self, path, headers=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.server.port, timeout=5)
        conn.request("GET", path, headers=headers or {})
        response = conn.getresponse()
        body = response.read()
        result = response.status, dict(response.getheaders()), body
        conn.close()
        return result

    def test_api_rejects_missing_token_even_in_standalone_mode(self):
        status, _, _ = self.request("/api/bootstrap")
        self.assertEqual(status, 403)

    def test_health_is_public_but_host_guarded(self):
        status, _, _ = self.request("/api/health")
        self.assertEqual(status, 200)

    def test_index_sets_cookie_that_authorizes_same_origin_api(self):
        status, headers, _ = self.request("/")
        self.assertEqual(status, 200)
        cookie = headers.get("Set-Cookie", "")
        self.assertIn("Salt-Token=", cookie)
        self.assertIn("HttpOnly", cookie)
        status, _, _ = self.request("/api/bootstrap", {"Cookie": cookie.split(";", 1)[0]})
        self.assertEqual(status, 200)


if __name__ == "__main__":
    unittest.main()
