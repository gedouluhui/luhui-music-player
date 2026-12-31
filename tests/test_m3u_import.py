# -*- coding: utf-8 -*-
"""M3U / M3U8 导入：编码识别、相对路径、file://、#EXTINF 匹配、去重与防任意文件读取。"""
from __future__ import annotations

import base64
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from sp import api, db  # noqa: E402


class TestM3uParsing(unittest.TestCase):
    def test_encodings_utf8_gb18030_utf16(self):
        txt = "#EXTM3U\n#EXTINF:120,周杰伦 - 晴天\nD://音乐//晴天.flac/n"
        for raw in (txt.encode("utf-8-sig"), txt.encode("gb18030"), txt.encode("utf-16")):
            self.assertEqual(api.decode_m3u_bytes(raw).strip(), txt.strip())

    def test_parse_extinf_relative_quotes_fileurl_and_directives(self):
        base = r"C:/Lists"
        text = (
            "\ufeff#EXTM3U\r\n"
            "#EXTINF:180,周杰伦 - 晴天\r\n"
            '"..\\music\\sunny.flac"\r\n'
            "#EXT-X-STREAM-INF:BANDWIDTH=128000\r\n"
            "https://example.com/live.m3u8\r\n"
            "file:///D:/Music/alice.mp3\r\n"
            "plain.mp3\r\n"
        )
        ents = api.parse_m3u_text(text, base_dir=base)
        self.assertEqual(len(ents), 3, ents)
        self.assertEqual(ents[0]["artist"], "周杰伦")
        self.assertEqual(ents[0]["title"], "晴天")
        self.assertAlmostEqual(ents[0]["dur"], 180.0)
        self.assertEqual(ents[0]["path"], os.path.normpath(r"C:/music/sunny.flac"))
        self.assertEqual(os.path.basename(ents[1]["path"]), "alice.mp3")
        self.assertEqual(os.path.basename(ents[2]["path"]), "plain.mp3")


class TestM3uImportApi(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.env = mock.patch.dict(os.environ, {"SALTPLAYER_DATA": self.tmp.name})
        self.env.start()
        if db._CONN is not None:
            db._CONN.close()
        db._CONN = None
        db.conn()
        self.tids = []
        for i, (title, artist) in enumerate([("晴天", "周杰伦"), ("夜曲", "周杰伦"), ("海阔天空", "Beyond")]):
            p = os.path.join(self.tmp.name, f"song{i}.flac")
            Path(p).write_bytes(b"fake-not-read")
            tid = db.upsert_track({
                "path": p, "title": title, "artist": artist, "album": "专辑",
                "duration": 100.0 + i, "size": 10, "fmt": "flac",
            })
            self.tids.append((tid, p))

    def tearDown(self):
        if db._CONN is not None:
            db._CONN.close()
            db._CONN = None
        self.env.stop()
        self.tmp.cleanup()

    def _call(self, body):
        h = api.Handler.__new__(api.Handler)
        return h._import_m3u(body)

    def test_import_matches_paths_and_titles_and_dedupes(self):
        _, p0 = self.tids[0]
        body = (
            "#EXTM3U\n"
            f"#EXTINF:100,周杰伦 - 晴天\n{p0}\n"
            "#EXTINF:101,周杰伦 - 夜曲\n夜曲.flac\n"   # 按 EXTINF 艺人+标题+时长兜底
            "D://not-in-lib//海阔天空.flac/n"             # basename 不同 → EXTINF 缺失
            f"#EXTINF:100,周杰伦 - 晴天\n{p0}\n"          # 重复条目合并
            "C://Windows//win.ini/n"                       # 绝不打开的文件（不在曲库 → 未匹配）
        )
        r = self._call({"content": body, "name": "导入测试.m3u"})
        self.assertTrue(r["ok"], r)
        self.assertEqual(r["name"], "导入测试")
        self.assertEqual(r["matched"], 2)
        self.assertEqual(r["duplicates"], 1)
        self.assertEqual(r["unmatched"], 2)
        rows = db.playlist_items(r["id"])
        got_titles = [db.get_track(int(x["track_id"]))["title"] for x in rows]
        self.assertEqual(got_titles, ["晴天", "夜曲"])

    def test_duplicate_names_get_unique_suffix_and_input_validation(self):
        _, p0 = self.tids[0]
        b64 = base64.b64encode(f"{p0}\n".encode("utf-8")).decode("ascii")
        r1 = self._call({"data_b64": b64, "name": "A.m3u"})
        r2 = self._call({"data_b64": b64, "name": "A.m3u"})
        self.assertTrue(r1["ok"] and r2["ok"])
        self.assertNotEqual(r1["name"], r2["name"])
        self.assertEqual(r1["id"] != r2["id"], True)

        for bad in ({"content": 123}, {"content": "   "}, {"data_b64": "!!!not-base64"},
                    {}, {"name": 123, "content": str(p0)}, {"content": None}):
            with self.subTest(bad=bad):
                out = self._call(bad)
                self.assertFalse(out["ok"], out)

    def test_nothing_in_library_returns_ok_false_without_creating_playlist(self):
        before = len(db.list_playlists())
        r = self._call({"content": "C://nope//missing-song-xyz.flac/n", "name": "空"})
        self.assertFalse(r["ok"])
        self.assertEqual(len(db.list_playlists()), before)


if __name__ == "__main__":
    unittest.main()
