# -*- coding: utf-8 -*-
"""API 边界类型收敛：非对象 JSON、错误字段类型与越界数值不得变成 500。"""
from __future__ import annotations

import io
import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from sp import api, playback  # noqa: E402


class _Collector:
    def __init__(self):
        self.calls = []

    def _json(self, obj, code=200):
        self.calls.append((code, obj))


def _handler() -> api.Handler:
    h = api.Handler.__new__(api.Handler)
    h.calls = []
    h._json = lambda obj, code=200: h.calls.append((code, obj))
    return h


class TestBodyDecoding(unittest.TestCase):
    def _body(self, raw: bytes):
        h = _handler()
        h.headers = {"Content-Length": str(len(raw))}
        h.rfile = io.BytesIO(raw)
        return h._body()

    def test_non_object_json_roots_become_empty_dicts(self):
        for raw in (b"null", b"[]", b"123", b'"str"', b"true", b"{"):
            with self.subTest(raw=raw):
                self.assertEqual(self._body(raw), {})
        self.assertEqual(self._body(b'{"a": 1}'), {"a": 1})


class TestPostValidation(unittest.TestCase):
    def test_playback_rejects_non_object_payload(self):
        h = _handler()
        api.Handler._post_api(h, "/api/playback", {"playback": "bogus"})
        self.assertEqual(h.calls[-1][0], 400)

    def test_settings_rejects_non_object_settings(self):
        h = _handler()
        api.Handler._post_api(h, "/api/settings", {"settings": "loud"})
        self.assertEqual(h.calls[-1][0], 400)

    def test_playlist_names_must_be_strings(self):
        h = _handler()
        for path in ("/api/playlists", "/api/playlists/rename", "/api/smart_playlists",
                     "/api/smart_playlists/save"):
            for bad in (123, True, ["a"], {"a": 1}, None):
                with self.subTest(path=path, bad=bad):
                    api.Handler._post_api(h, path, {"id": 1, "name": bad, "rule": {}})
                    self.assertEqual(h.calls[-1][0], 400, h.calls[-1])

    def test_lyrics_attach_rejects_non_string_path(self):
        h = _handler()
        for bad in (123, -1, True, 1.5, {"a": 1}):
            api.Handler._post_api(h, "/api/lyrics/attach", {"track_id": 1, "path": bad})
            self.assertEqual(h.calls[-1][0], 400, h.calls[-1])

    def test_library_add_rejects_non_string_path(self):
        h = _handler()
        for bad in (123, True, ["a"], {"a": 1}, None, "   "):
            api.Handler._post_api(h, "/api/library/add", {"path": bad})
            self.assertEqual(h.calls[-1][0], 400, h.calls[-1])

    def test_playback_report_ignores_out_of_range_track_ids(self):
        playback.reset()
        snap = playback.report({"track_id": 10 ** 40, "position": 1.0, "playing": True})
        self.assertIsNone(snap.get("track_id"))
        snap2 = playback.report({"track_id": "99999999999999999999999999999", "playing": True})
        self.assertIsNone(snap2.get("track_id"))
        playback.reset()


class TestOversizeBodyHttp(unittest.TestCase):
    """超 4MB 的请求体必须拿到干净的 413 HTTP 响应，而不是被 TCP RST 打断（10053）。"""

    def test_oversize_bodies_receive_413_not_connection_reset(self):
        import json
        import os
        import tempfile
        import urllib.error
        import urllib.request
        from unittest import mock
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.dict(os.environ, {"SALTPLAYER_DATA": tmp}):
                srv = api.Server()
                srv.start()
                base = f"http://127.0.0.1:{srv.port}"
                tok = srv.api_token
                try:
                    for size in (api.MAX_BODY_BYTES + 128, 9 * 1024 * 1024):
                        payload = b'{"settings":{"volume":0.5},"pad":"' + b"a" * size + b'"}'
                        rq = urllib.request.Request(
                            base + "/api/settings", data=payload,
                            headers={"X-Salt-Token": tok, "Content-Type": "application/json"},
                            method="POST")
                        try:
                            with urllib.request.urlopen(rq, timeout=10) as resp:
                                code = resp.status
                        except urllib.error.HTTPError as e:
                            code = e.code
                            e.read()
                        self.assertEqual(code, 413, f"size={size} got status {code}")
                finally:
                    srv.stop()


if __name__ == "__main__":
    unittest.main()
