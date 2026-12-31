# -*- coding: utf-8 -*-
"""ReplayGain 2.0 响度/真峰扫描：Rust 测量对表 ebur128 + 扫描任务写库与 _replaygain_db 生效。"""
from __future__ import annotations

import math
import os
import re
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from sp import api, audio_rs, audioplay, db, loudness  # noqa: E402

FF = audioplay.NativeEngine.ffmpeg_exe()


def _ff_ebur(path: str):
    r = subprocess.run([FF, "-nostats", "-hide_banner", "-i", path,
                        "-af", "ebur128=peak=true", "-f", "null", "-"],
                       capture_output=True, text=True, timeout=60)
    summ = r.stderr.split("Summary:")[-1]
    m = re.findall(r"I:[ ]+([-0-9.]+)[ ]+LUFS", summ)
    t = re.findall(r"Peak:[ ]+([-0-9.]+)[ ]+dBFS", summ)
    assert m, r.stderr[-400:]
    return float(m[-1]), float(t[-1]) if t else 0.0


@unittest.skipUnless(audio_rs.available() is not None and FF, "rust dll or ffmpeg missing")
class TestLoudnessParity(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory(prefix="salt-lufs-")
        cls.files = []
        for name, expr, extra in [
            ("st997.wav", "sine=frequency=997:sample_rate=48000:duration=4",
             ["-af", "volume=-20dB", "-ac", "2", "-c:a", "pcm_f32le"]),
            ("mono997.flac", "sine=frequency=997:sample_rate=44100:duration=4",
             ["-af", "volume=-16dB", "-ac", "1", "-c:a", "flac", "-sample_fmt", "s16"]),
            ("pink.m4a", "anoisesrc=d=4:c=pink:r=48000:a=0.2",
             ["-ac", "2", "-c:a", "aac", "-b:a", "192k"]),
        ]:
            p = os.path.join(cls.tmp.name, name)
            subprocess.run([FF, "-v", "error", "-y", "-f", "lavfi", "-i", expr] + extra + [p], check=True)
            cls.files.append(p)

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def test_rust_loudness_matches_ffmpeg_ebur128(self):
        for p in self.files:
            with self.subTest(file=os.path.basename(p)):
                fl, ftp = _ff_ebur(p)
                r = audio_rs.loudness_file(p, 4.0)
                self.assertIsNotNone(r, "native loudness returned None")
                self.assertAlmostEqual(r["lufs"], fl, delta=0.15)
                self.assertAlmostEqual(r["true_peak_db"], ftp, delta=0.8)  # 有损噪声的两种 TP FIR 滤波器滚降差异（实测 ~0.5dB，无损 <0.05dB）
                self.assertGreater(len(r["blocks"]), 10)


class TestLoudnessScanEndToEnd(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.env = mock.patch.dict(os.environ, {"SALTPLAYER_DATA": self.tmp.name})
        self.env.start()
        if db._CONN is not None:
            db._CONN.close()
        db._CONN = None
        db.conn()

    def tearDown(self):
        # 等后台任务完全停，避免跨测试写库
        for _ in range(50):
            if not loudness.status().get("running"):
                break
            time.sleep(0.1)
        if db._CONN is not None:
            db._CONN.close()
            db._CONN = None
        self.env.stop()
        self.tmp.cleanup()

    def test_scan_writes_ordered_track_and_album_gains_and_applies(self):
        # 三首同专辑、不同音量（-30 / -20 / -10 dB 衰减）的 FLAC
        levels = [("-16dB", "quiet"), ("-6dB", "mid"), ("+4dB", "loud")]
        ids = {}
        for vol, key in levels:
            p = os.path.join(self.tmp.name, f"{key}.flac")
            subprocess.run([FF, "-v", "error", "-y", "-f", "lavfi", "-i",
                            "sine=frequency=997:sample_rate=48000:duration=3",
                            "-af", f"volume={vol}", "-ac", "2", "-c:a", "flac", p], check=True)
            tid = db.upsert_track({
                "path": p, "title": key, "artist": "Artist", "album": "SameAlbum",
                "album_artist": "Artist", "duration": 3.0, "fmt": "flac", "size": os.path.getsize(p),
            })
            ids[key] = tid

        r = loudness.start_scan(workers=2)
        self.assertTrue(r.get("ok"), r)
        t0 = time.time()
        while loudness.status()["running"] and time.time() - t0 < 60:
            time.sleep(0.2)
        st = loudness.status()
        self.assertFalse(st["running"])
        self.assertEqual(st["done"], 3, st)
        self.assertEqual(st["failed"], 0, st)
        self.assertEqual(st["albums_done"], 1, st)

        rows = {k: db.get_track(v) for k, v in ids.items()}
        gq = rows["quiet"]["replaygain_track_gain"]
        gm = rows["mid"]["replaygain_track_gain"]
        gl = rows["loud"]["replaygain_track_gain"]
        self.assertIsNotNone(gq)
        self.assertTrue(gq > gm > gl, f"gains not monotonic: {gq}, {gm}, {gl}")
        self.assertAlmostEqual(gq - gm, 10.0, delta=0.5)   # 音量差 10 dB → 增益差 ≈10 dB
        self.assertAlmostEqual(gm - gl, 10.0, delta=0.5)
        # 专辑增益三张相同
        ags = {round(float(rows[k]["replaygain_album_gain"]), 1) for k in rows}
        self.assertEqual(len(ags), 1, f"album gains differ: {ags}")

        # 验证 _replaygain_db 真的把这些增益给到播放链
        h = api.Handler.__new__(api.Handler)
        s_off = {"replaygain_mode": "off", "replaygain_preamp": 0.0}
        s_trk = {"replaygain_mode": "track", "replaygain_preamp": 0.0}
        self.assertEqual(h._replaygain_db(s_off, rows["loud"]), 0.0)
        got_loud = h._replaygain_db(s_trk, rows["loud"])
        self.assertAlmostEqual(got_loud, round(gl, 2), delta=0.05)
        self.assertLess(got_loud, h._replaygain_db(s_trk, rows["quiet"]))
        # 一首远高于 -18 LUFS 的热歌应得到负增益（往下压）
        hot_p = os.path.join(self.tmp.name, "hot.flac")
        subprocess.run([FF, "-v", "error", "-y", "-f", "lavfi", "-i",
                        "sine=frequency=997:sample_rate=48000:duration=2",
                        "-af", "volume=+14dB", "-ac", "2", "-c:a", "flac", hot_p], check=True)
        rh = audio_rs.loudness_file(hot_p, 2.0)
        hot_row = {"replaygain_track_gain": -18.0 - rh["lufs"], "replaygain_track_peak": rh["true_peak"]}
        self.assertLess(h._replaygain_db(s_trk, hot_row), -5.0)

        # 非强制二次扫描：已有增益全部跳过，total=0
        r2 = loudness.start_scan(force=False)
        self.assertTrue(r2["ok"])
        self.assertEqual(r2["total"], 0)
        t0 = time.time()
        while loudness.status()["running"] and time.time() - t0 < 10:
            time.sleep(0.05)


    @unittest.skipUnless(audio_rs.available() is not None and FF, "rust dll or ffmpeg missing")
    def test_cue_tracks_get_exact_segment_track_gain_and_album_gain(self):
        import time as _time
        sr = 48000
        segs = [(-26, 0.0, 4.0), (-16, 4.0, 8.0), (-6, 8.0, 12.0)]
        flac = os.path.join(self.tmp.name, "cue_album.flac")
        # 用 Python 直接生成三段不同电平的 997Hz 正弦拼接，避免滤镜误差
        import numpy as _np
        t = _np.arange(sr * 12, dtype=_np.float64) / sr
        env = _np.zeros_like(t)
        for db_att, a, b in segs:
            env[(t >= a) & (t < b)] = 0.5 * (10.0 ** (db_att / 20.0)) / 0.5
        pcm = (env * _np.sin(2 * _np.pi * 997.0 * t)).astype(_np.float32)
        stereo = _np.stack([pcm, pcm], axis=1)
        r = subprocess.run([FF, "-v", "error", "-y", "-f", "f32le", "-ar", str(sr), "-ac", "2",
                            "-i", "pipe:0", "-c:a", "flac", flac],
                           input=stereo.tobytes(), capture_output=True)
        self.assertEqual(r.returncode, 0, r.stderr[-300:])

        # 区间接口精度对照 ffmpeg 精确输出侧 -ss/-to
        r_mid = audio_rs.loudness_file_range(flac, 4.0, 8.0, 4.0)
        self.assertIsNotNone(r_mid)
        # atrim 按精确采样帧裁剪（避免 ffmpeg -ss 输出丢弃语义把前段算进滤波器），用 [ ] 兼容 shell 转义
        af = "atrim=start_sample=192000:end_sample=384000,asetpts=PTS-STARTPTS,ebur128=peak=true"
        ff_mid = subprocess.run(
            [FF, "-nostats", "-hide_banner", "-i", flac, "-af", af, "-f", "null", "-"],
            capture_output=True, text=True, timeout=60).stderr.split("Summary:")[-1]
        fl_mid = float(re.findall(r"I:[ ]+([-0-9.]+)[ ]+LUFS", ff_mid)[-1])
        self.assertAlmostEqual(r_mid["lufs"], fl_mid, delta=0.2)

        now = _time.time()
        ids = []
        for i, (db_att, a, b) in enumerate(segs, 1):
            vp = "%s#cue=%d" % (flac, i)
            db.write(
                "INSERT INTO tracks (path, source_path, cue_path, is_cue, start_offset, end_offset, "
                "duration, title, artist, album, album_artist, track_no, disc_no, size, mtime, ctime, "
                "added_at, updated_at, missing) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,0)",
                (vp, flac, flac.replace(".flac", ".cue"), 1, a, b, b - a, "T%d" % i,
                 "Artist", "CueAlbum", "Artist", i, 1, 100, 1.0, 1.0, now, now))
            row = db.query("SELECT id FROM tracks WHERE path=?", (vp,))[0]
            ids.append(int(row["id"]))

        st = loudness.start_scan(ids=ids, force=True)
        self.assertTrue(st.get("ok"), st)
        for _ in range(100):
            if not loudness.status().get("running"):
                break
            _time.sleep(0.1)
        self.assertFalse(loudness.status().get("running"))
        rows = db.query(
            "SELECT id, replaygain_track_gain, replaygain_album_gain FROM tracks WHERE id IN (%s) ORDER BY track_no"
            % ",".join(str(i) for i in ids))
        self.assertTrue(all(r["replaygain_track_gain"] is not None for r in rows), rows)
        gains = [float(r["replaygain_track_gain"]) for r in rows]
        # 三个分轨响度递增约 10dB/10dB ⇒ track gain 递减，且中间轨 gain ≈ -18 - (-16 - 0.691) ≈ +1.31
        self.assertGreater(gains[0], gains[1] + 5.0, gains)
        self.assertGreater(gains[1], gains[2] + 5.0, gains)
        self.assertAlmostEqual(gains[1], -18.0 - r_mid["lufs"], delta=0.3)
        # 同一张 CUE 的所有分轨共享同一个精确专辑增益（来自拼接块功率门控）
        agains = {round(float(r["replaygain_album_gain"]), 2) for r in rows}
        self.assertEqual(len(agains), 1, rows)



class TestReplayGainHttpRoutes(unittest.TestCase):
    """真实 HTTP 层路由验证：GET/POST /api/replaygain/scan 与 POST /cancel 都不能 404 或串进 GET。"""

    def test_http_scan_and_cancel_routes(self):
        import json
        import urllib.request
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.dict(os.environ, {"SALTPLAYER_DATA": tmp}):
                if db._CONN is not None:
                    db._CONN.close()
                    db._CONN = None
                srv = api.Server()
                srv.start()
                base = f"http://127.0.0.1:{srv.port}"
                tok = srv.api_token

                def call(method, path, body=None):
                    headers = {"X-Salt-Token": tok}
                    data = None
                    if body is not None:
                        data = json.dumps(body).encode()
                        headers["Content-Type"] = "application/json"
                    rq = urllib.request.Request(base + path, data=data, headers=headers, method=method)
                    with urllib.request.urlopen(rq, timeout=10) as resp:
                        return resp.status, json.loads(resp.read())

                try:
                    code, st = call("GET", "/api/replaygain/scan")
                    self.assertEqual(code, 200)
                    self.assertIn("running", st)
                    self.assertFalse(st["running"])

                    code, st2 = call("POST", "/api/replaygain/scan", {"force": False, "workers": 1})
                    self.assertEqual(code, 200, st2)
                    self.assertTrue(st2.get("ok"), st2)
                    # 空库立即扫完（total=0）；再调 cancel 仍 200
                    code, c = call("POST", "/api/replaygain/cancel", {})
                    self.assertEqual(code, 200)
                    # 连续 start/cancel 不污染路由
                    for _ in range(5):
                        if not call("GET", "/api/replaygain/scan")[1].get("running"):
                            break
                        time.sleep(0.05)
                finally:
                    srv.stop()
                if db._CONN is not None:
                    db._CONN.close()
                    db._CONN = None


if __name__ == "__main__":
    unittest.main()
