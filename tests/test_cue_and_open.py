# -*- coding: utf-8 -*-
"""CUE 分轨与外部文件直开（曲库外临时曲目）全链路回归。"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
import unittest
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from sp import api, audio_rs, audioplay, cue, db, scanner  # noqa: E402

FF = audioplay.NativeEngine.ffmpeg_exe()


def _build_album(dir_path: str, sr: int = 48000) -> str:
    os.makedirs(dir_path, exist_ok=True)
    flac_path = os.path.join(dir_path, "album.flac")
    # 5 段各 2 秒，频率 200/400/600/800/1000 Hz 的正弦拼接成 10 秒 FLAC
    freqs = [200, 400, 600, 800, 1000]
    chunks = []
    t = np.arange(sr * 2, dtype=np.float64) / sr
    for f in freqs:
        chunks.append((0.4 * np.sin(2 * np.pi * f * t)).astype(np.float32))
    pcm = np.concatenate(chunks)
    stereo = np.stack([pcm, pcm], axis=1)
    raw = stereo.tobytes()
    r = subprocess.run([FF, "-v", "error", "-y", "-f", "f32le", "-ar", str(sr), "-ac", "2",
                        "-i", "pipe:0", "-c:a", "flac", flac_path], input=raw, capture_output=True)
    assert r.returncode == 0, r.stderr[-300:]
    # GBK CUE：故意把 FILE 写成 album.wav 以测试同名换后缀解析
    cue_lines = [
        'REM GENRE "Test"',
        'CHARSET "GBK"',
        'PERFORMER "测试艺人"',
        'TITLE "测试整轨专辑"',
        'FILE "album.wav" WAVE',
        '  TRACK 01 AUDIO', '    TITLE "第一曲"', '    INDEX 01 00:00:00',
        '  TRACK 02 AUDIO', '    TITLE "第二曲"', '    PERFORMER "客串艺人"', '    INDEX 01 00:02:00',
        '  TRACK 03 AUDIO', '    TITLE "第三曲"', '    INDEX 01 00:04:00',
        '  TRACK 04 AUDIO', '    TITLE "第四曲"', '    INDEX 01 00:06:00',
        '  TRACK 05 AUDIO', '    TITLE "第五曲"', '    INDEX 01 00:08:00',
    ]
    cue_path = os.path.join(dir_path, "album.cue")
    Path(cue_path).write_bytes("\r\n".join(cue_lines).encode("gb18030"))
    return flac_path


def _dominant_freq(x: np.ndarray, sr: int = 48000) -> float:
    mid = x[len(x) // 4: 3 * len(x) // 4, 0].astype(np.float64)
    if mid.size < 64:
        return 0.0
    spec = np.abs(np.fft.rfft(mid * np.hanning(len(mid))))
    freqs = np.fft.rfftfreq(len(mid), 1.0 / sr)
    return float(freqs[int(np.argmax(spec))])


class TestCueParser(unittest.TestCase):
    def test_parse_gbk_wav_to_flac_fallback_and_times(self):
        with tempfile.TemporaryDirectory() as d:
            flac = _build_album(d)
            exp = cue.parse_cue(os.path.join(d, "album.cue"))
            self.assertEqual(len(exp["tracks"]), 5)
            t0, t1 = exp["tracks"][0], exp["tracks"][1]
            self.assertEqual(t0["source_path"], flac)
            self.assertEqual(t0["title"], "第一曲")
            self.assertEqual(t0["artist"], "测试艺人")
            self.assertEqual(t1["artist"], "客串艺人")   # 曲目 PERFORMER 覆盖专辑
            self.assertAlmostEqual(t1["start_offset"], 2.0, places=4)
            self.assertAlmostEqual(t0["end_offset"], 2.0, places=4)
            self.assertAlmostEqual(t0["duration"], 2.0, places=3)
            # 75fps 帧精度：37 帧 = 37/75 s
            self.assertAlmostEqual(cue.parse_cue_time("01:02:37"), 62 + 37 / 75.0, places=6)

    def test_multi_file_cue_end_offsets(self):
        with tempfile.TemporaryDirectory() as d:
            for stem in ("part1", "part2"):
                p = os.path.join(d, stem + ".flac")
                subprocess.run([FF, "-v", "error", "-y", "-f", "lavfi", "-i",
                                f"sine=frequency=500:sample_rate=44100:duration=4",
                                "-c:a", "flac", p], check=True)
            lines = [
                'PERFORMER "P"', 'FILE "part1.flac" WAVE',
                'TRACK 01 AUDIO', 'TITLE "A1"', 'INDEX 01 00:00:00',
                'TRACK 02 AUDIO', 'TITLE "A2"', 'INDEX 01 00:02:00',
                'FILE "part2.flac" WAVE',
                'TRACK 03 AUDIO', 'TITLE "B1"', 'INDEX 01 00:00:00',
                'TRACK 04 AUDIO', 'TITLE "B2"', 'INDEX 01 00:01:00',
            ]
            cp = os.path.join(d, "multi.cue")
            Path(cp).write_text("\n".join(lines), encoding="utf-8")
            exp = cue.parse_cue(cp)
            ts = exp["tracks"]
            self.assertEqual(len(ts), 4)
            self.assertAlmostEqual(ts[1]["end_offset"], 4.0, places=2)   # part1 最后一轨到文件尾（显式时长封顶）
            self.assertEqual(os.path.basename(ts[2]["source_path"]), "part2.flac")


class TestCueScanAndSegmentPlayback(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        os.environ["SALTPLAYER_DATA"] = os.path.join(self.tmp.name, "data")
        if db._CONN is not None:
            db._CONN.close()
        db._CONN = None
        db.conn()
        self.libdir = os.path.join(self.tmp.name, "music")
        self.flac = _build_album(self.libdir)
        self.lid = db.add_library(self.libdir, "cuelib")

    def tearDown(self):
        if db._CONN is not None:
            db._CONN.close()
            db._CONN = None
        self.tmp.cleanup()

    def test_scan_hides_giant_and_shows_cue_and_restores_on_cue_removal(self):
        scanner.scan_library(self.lid)
        live = [dict(r) for r in db.query("SELECT * FROM tracks WHERE COALESCE(missing,0)=0 ORDER BY track_no")]
        self.assertEqual(len(live), 5, f"expected 5 live CUE tracks, got {len(live)}: {[r['title'] for r in live]}")
        self.assertTrue(all(r["is_cue"] == 1 for r in live))
        self.assertEqual(live[1]["title"], "第二曲")
        self.assertAlmostEqual(live[1]["start_offset"], 2.0, places=4)
        self.assertEqual(db.audio_file_path(live[1]), self.flac)
        raw_rows = [r for r in db.query("SELECT * FROM tracks WHERE is_cue = 0")]
        self.assertTrue(all(r["missing"] == 1 for r in raw_rows), "raw giant should be hidden while CUE active")

        # 再次扫描（未变更 CUE）：5 首 CUE 仍然活着、id 不变
        ids1 = [r["id"] for r in live]
        scanner.scan_library(self.lid)
        live2 = [dict(r) for r in db.query("SELECT * FROM tracks WHERE COALESCE(missing,0)=0 ORDER BY track_no")]
        self.assertEqual([r["id"] for r in live2], ids1, "CUE track IDs must stay stable across rescans")

        # 删掉 CUE 再扫：大文件复活显示
        os.remove(os.path.join(self.libdir, "album.cue"))
        scanner.scan_library(self.lid)
        after = [dict(r) for r in db.query("SELECT * FROM tracks WHERE COALESCE(missing,0)=0")]
        self.assertEqual(len(after), 1)
        self.assertEqual(after[0]["path"], self.flac)

    def test_cue_tracks_play_exact_segments_and_chain_seamlessly(self):
        scanner.scan_library(self.lid)
        rows = [dict(r) for r in db.query(
            "SELECT * FROM tracks WHERE is_cue=1 AND COALESCE(missing,0)=0 ORDER BY track_no")]
        e = audioplay.NativeEngine()
        # 单轨边界：第 2 轨（2.0..4.0s）应正好是 400 Hz 信号
        e._rate, e._ch = 48000, 2
        eng_tmp = audioplay.NativeEngine()
        full = np.frombuffer(eng_tmp._decode(self.flac, ss=0.0, seconds=None, rate=48000, ch=2, speed=1.0),
                             dtype="<f4").reshape(-1, 2)
        # 驱动 _reader_loop 用 start_offset + max_frames 喂段
        e._stop_evt.clear(); e._gen = 0; e._lim_on = False
        e._reader_loop(self.flac, 2.0, 48000, 2, 1.0, 0, max_frames=2 * 48000)
        with e._lock:
            got = np.concatenate(list(e._chunks), axis=0) if e._chunks else np.zeros((0, 2))
        self.assertEqual(len(got), 2 * 48000, f"segment frame count {len(got)}")
        seg_ref = full[2 * 48000:4 * 48000]
        self.assertTrue(np.allclose(got, seg_ref, atol=1e-5), "segment 2 must match exact source slice")
        self.assertAlmostEqual(_dominant_freq(got, 48000), 400.0, delta=5.0)

        # 多跳分轨无缝：段 2 接龙段 3 → 输出应等于源文件 [2s:6s] 连续切片（零间隙！）
        e2 = audioplay.NativeEngine()
        e2._rate, e2._ch = 48000, 2
        e2._gain = 1.0
        e2._track_seq = 1
        e2._stop_evt.clear(); e2._gen = 0; e2._lim_on = False
        e2._path = self.flac; e2._duration = 2.0
        e2._paused = False; e2._ended = False; e2._eof = False
        e2._fed_total = 0; e2._pulled_total = 0
        got_parts = []

        def puller():
            import time as _t
            t0 = _t.monotonic()
            while _t.monotonic() - t0 < 8.0:
                with e2._lock:
                    o, f, _k = e2._pull_locked(1537)
                    if f:
                        got_parts.append(o[:f].copy())
                    done = e2._ended and e2._frames_avail == 0
                    seq_now = e2._track_seq
                if seq_now == 1 and f and e2._pulled_total >= 48000 and not getattr(puller, "qdone", False):
                    # 播放还在第 1 段进行中时，预挂下一分轨（第 3 曲 start_offset=4.0, end_offset=6.0）
                    pass
                if done:
                    return
                _t.sleep(0.0005)

        r = e2.queue_next(self.flac, track_id=int(rows[2]["id"]), duration=2.0, rate=48000, ch=2,
                          start_offset=4.0, end_offset=6.0, allow_no_stream=True)
        self.assertTrue(r["ok"], r)
        import threading
        t = threading.Thread(target=puller, daemon=True)
        t.start()
        e2._reader_loop(self.flac, 2.0, 48000, 2, 1.0, 0, max_frames=2 * 48000)
        t.join(8.0)
        y = np.concatenate(got_parts, axis=0) if got_parts else np.zeros((0, 2))
        ref2_6 = full[2 * 48000:6 * 48000]
        self.assertAlmostEqual(len(y), len(ref2_6), delta=4)
        self.assertEqual(e2._track_seq, 2)
        n = min(len(y), len(ref2_6))
        self.assertTrue(np.allclose(y[:n], ref2_6[:n], atol=2e-3),
                        f"CUE seamless chain waveform mismatch max_err={float(np.max(np.abs(y[:n]-ref2_6[:n])))}")


class TestOpenFilesApi(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self._old_env = os.environ.get("SALTPLAYER_DATA")
        os.environ["SALTPLAYER_DATA"] = os.path.join(self.tmp.name, "data")
        os.environ["SALTPLAYER_SILENCE"] = "1"
        if db._CONN is not None:
            db._CONN.close()
        db._CONN = None
        db.conn()

    def tearDown(self):
        if db._CONN is not None:
            db._CONN.close()
            db._CONN = None
        if self._old_env is None:
            os.environ.pop("SALTPLAYER_DATA", None)
        else:
            os.environ["SALTPLAYER_DATA"] = self._old_env
        os.environ.pop("SALTPLAYER_SILENCE", None)
        self.tmp.cleanup()

    def test_open_external_file_cue_and_play_adhoc_via_api_server(self):
        libdir = os.path.join(self.tmp.name, "outside")
        flac = _build_album(libdir)
        srv = api.Server()
        srv.start()
        base = f"http://127.0.0.1:{srv.port}"
        tok = srv.api_token

        def call(method, path, body=None, headers=None):
            h = {"X-Salt-Token": tok}
            if headers:
                h.update(headers)
            data = json.dumps(body).encode() if body is not None else None
            if data is not None:
                h["Content-Type"] = "application/json"
            rq = urllib.request.Request(base + path, data=data, headers=h, method=method)
            with urllib.request.urlopen(rq, timeout=20) as resp:
                raw = resp.read()
                ctype = resp.headers.get("Content-Type", "")
                if path.startswith("/api/stream/") and (raw[:4] == b"RIFF" or ctype.startswith("audio/")):
                    return resp.status, raw, dict(resp.headers)
                return resp.status, json.loads(raw), dict(resp.headers)

        try:
            st, r, _ = call("POST", "/api/open_files", {"paths": [flac, "C://not-exist-xyz.mp3"]})
            self.assertEqual(st, 200)
            self.assertTrue(r["ok"])
            self.assertEqual(len(r["tracks"]), 1)
            t = r["tracks"][0]
            self.assertLess(t["id"], 0)
            self.assertEqual(len(r["skipped"]), 1)
            # 同路径再开一次返回同一临时 ID（幂等）
            _, r2, _ = call("POST", "/api/open_files", {"path": flac})
            self.assertEqual(r2["tracks"][0]["id"], t["id"])
            # tracks_by_ids 混排保序
            merged = db.tracks_by_ids([t["id"]])
            self.assertEqual(merged[0]["id"], t["id"])

            # /api/track/<负ID> 能查到
            st, tr, _ = call("GET", f"/api/track/{t['id']}")
            self.assertEqual(st, 200)
            self.assertEqual(tr["track"]["id"], t["id"])

            # 原生引擎直接播放这个不在曲库里的负 ID 文件
            st, pr, _ = call("POST", "/api/native", {"action": "play", "track_id": t["id"], "pos": 0})
            self.assertTrue(pr.get("ok"), pr)
            time.sleep(0.5)
            _, stp, _ = call("GET", "/api/native/state")
            self.assertTrue(stp.get("playing"), stp)
            self.assertGreater(stp.get("position", 0), 0.1)
            call("POST", "/api/native", {"action": "stop"})

            # .cue 直接 open_files 展开 5 首分轨
            cp = os.path.join(libdir, "album.cue")
            _, rc, _ = call("POST", "/api/open_files", {"paths": [cp]})
            self.assertTrue(rc["ok"], rc)
            self.assertEqual(rc["count"], 5)
            cue_ids = [x["id"] for x in rc["tracks"]]
            cue_tid = cue_ids[1]   # 第二轨 start_offset=2.0

            # 普通整文件流对 CUE 合成 path 不再 404，且返回 WAV 分轨段流并支持 Range
            st, wav_full, hdrs = call("GET", f"/api/stream/{cue_tid}")
            self.assertEqual(st, 200)
            self.assertEqual(wav_full[:4], b"RIFF")
            self.assertAlmostEqual(len(wav_full), 44 + int(round(2.0 * 44100 * 4)), delta=8)
            # 中段 Range 请求（在 CUE 分轨段内偏 0.5 秒处取 0.5 秒）验证 206 与 Content-Range
            off = 44 + int(0.5 * 44100 * 4)
            want = int(0.5 * 44100 * 4)
            st, part, phdrs = call("GET", f"/api/stream/{cue_tid}", headers={"Range": f"bytes={off}-{off + want - 1}"})
            self.assertEqual(st, 206)
            self.assertEqual(len(part), want)
            self.assertIn(f"bytes {off}-{off + want - 1}/", phdrs.get("Content-Range", phdrs.get("content-range", "")))
            self.assertEqual(part, wav_full[off: off + want], "Range bytes must match exact PCM offset in segment")
            # 第一轨（0..2s，200Hz）与第二轨（2..4s，400Hz）PCM 频率不同 → 证明流的是对应分轨！
            x1 = np.frombuffer(wav_full[44:], dtype="<i2").reshape(-1, 2).astype(float) / 32768.0
            x2 = np.frombuffer(part, dtype="<i2").reshape(-1, 2).astype(float) / 32768.0
            sr_w = 44100
            f1 = _dominant_freq(x1, sr_w)
            f2 = _dominant_freq(x2, sr_w)
            # cue_ids[1] 是第二轨（2..4s，400Hz）；再拉第一轨 cue_ids[0]（0..2s，200Hz）对照
            self.assertAlmostEqual(f1, 400.0, delta=6.0)
            st0, wav0, _ = call("GET", f"/api/stream/{cue_ids[0]}")
            x0 = np.frombuffer(wav0[44:], dtype="<i2").reshape(-1, 2).astype(float) / 32768.0
            f0 = _dominant_freq(x0, sr_w)
            self.assertAlmostEqual(f0, 200.0, delta=6.0)
            self.assertAlmostEqual(f2, 400.0, delta=6.0)
            # 越界 Range 返回 416 而非 500
            try:
                call("GET", f"/api/stream/{cue_tid}", headers={"Range": "bytes=99999999999-"})
                self.fail("expected 416")
            except urllib.error.HTTPError as e:
                self.assertEqual(e.code, 416)
        finally:
            srv.stop()


if __name__ == "__main__":
    unittest.main()
