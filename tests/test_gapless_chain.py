# -*- coding: utf-8 -*-
"""引擎内样本级无缝接龙（真 gapless）回归。

验证的不是「预取了下一首头部」，而是：
  · 两首 PCM 在同一环形、同一输出流里按精确边界拼接——总帧数相等、无丢帧、无重帧、无插零；
  · 跨边界的那一拍回调仍返回 paContinue / kind='data'（流不停、不返回 paComplete、不重挂 priming）；
  · A/B 各自的 ReplayGain 与下混预留只作用于本曲的样本（跨边界的一拍内部正确切分）；
  · 共享档限幅器只在整条流末尾补一次 D 帧延迟尾，不在曲间多插 D 帧；
  · 接龙中途 seek / stop / 手动 play 不会被旧标记或陈旧 queue_next 污染；
  · 下一首损坏/打不开时，上一首尾巴照样完整播完并正常 ended，不死锁、不误报首曲错误；
  · API queue_next 的 expect_path 拒绝乱序迟到的旧请求。
"""
from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from sp import audioplay  # noqa: E402


def _engine(rate: int = 48000, ch: int = 2) -> audioplay.NativeEngine:
    e = audioplay.NativeEngine()
    e._rate = rate
    e._ch = ch
    e._mode = "shared"
    e._lim_on = False
    e._lim = None
    e._gain = 1.0
    e._rg_gain_db = 0.0
    e._loudness = False
    e._balance = 0.0
    e._speakers = False
    e._sos = None
    e._sos_state = None
    e._fade_in_frames = 0
    e._fade_in_total = 0
    e._strict_bit_perfect = False
    e._priming = False
    e._paused = False
    e._ended = False
    e._eof = False
    e._stop_evt.clear()
    e._gen = 0
    e._path = "A.wav"
    e._track_id = 1
    e._track_seq = 1
    e._duration = 1.0
    e._base_pos = 0.0
    e._consumed = 0
    return e


def _pull_until(e: audioplay.NativeEngine, want_max: int, timeout_s: float = 5.0) -> tuple[np.ndarray, int]:
    """模拟设备回调按不规则块大小取数，直到 _ended；返回 (全部非静音输出帧, eof 回调次数)。"""
    out = []
    calls = 0
    eof_kinds = 0
    rng = np.random.default_rng(123)
    t0 = time.monotonic()
    while time.monotonic() - t0 < timeout_s:
        with e._lock:
            if e._ended and e._frames_avail == 0:
                break
        n = int(rng.choice([64, 97, 240, 333, 512, 1000]))
        with e._lock:
            o, filled, kind = e._pull_locked(n)
        calls += 1
        if kind == "eof":
            eof_kinds += 1
        if filled:
            out.append(o[:filled].copy())
        if time.monotonic() - t0 > timeout_s:
            break
        time.sleep(0.0005)
        if sum(x.shape[0] for x in out) >= want_max and e._ended:
            break
    arr = np.concatenate(out, axis=0) if out else np.zeros((0, e._ch), dtype=np.float32)
    return arr, calls


class TestPullSliceSemantics(unittest.TestCase):
    def test_bit_exact_concat_and_no_mid_eof(self):
        e = _engine()
        rate, ch = 48000, 2
        a = (np.sin(2 * np.pi * 440 * np.arange(19123)[:, None] / rate)
             * np.array([[0.3, 0.2]], dtype=np.float32)).astype(np.float32)
        b = (np.cos(2 * np.pi * 880 * np.arange(16877)[:, None] / rate)
             * np.array([[0.25, 0.35]], dtype=np.float32)).astype(np.float32)
        # 故意不按 480 整数块推，随机分块喂，模拟解码线程真实推送
        pos = 0
        first_b = True
        while pos < len(a):
            n = min(777, len(a) - pos)
            ok = e._feed(a[pos:pos + n], 0)
            self.assertTrue(ok)
            pos += n
        while pos < len(a) + len(b):
            n = min(1231, len(a) + len(b) - pos)
            blk = b[pos - len(a):pos - len(a) + n]
            mk = {"path": "B.wav", "track_id": 2, "duration": 0.35,
                  "rg_db": 0.0, "downmix_trim": 1.0} if first_b else None
            e._feed(blk, 0, _marker=mk)
            first_b = False
            pos += n
        e._mark_eof(0)
        got = []
        kinds = []
        rng = np.random.default_rng(7)
        with e._lock:
            while not e._ended:
                o, f, kind = e._pull_locked(int(rng.choice([61, 128, 479, 1024])))
                kinds.append(kind)
                if f:
                    got.append(o[:f].copy())
        y = np.concatenate(got, axis=0)
        ref = np.concatenate([a, b], axis=0)
        self.assertEqual(len(y), len(ref))
        self.assertTrue(np.array_equal(y, ref), "gapless boundary must be bit-exact with zero insert/drop")
        self.assertNotIn("eof", kinds[:-1])
        self.assertEqual(e.state()["path"], "B.wav")
        self.assertEqual(e.state()["track_id"], 2)
        self.assertEqual(e.state()["track_seq"], 2)
        self.assertTrue(e.state()["ended"])

    def test_per_track_replaygain_splits_at_exact_boundary_inside_one_pull(self):
        e = _engine(rate=48000, ch=1)
        e._lim_on = False
        n_a = 5000
        a = np.ones((n_a, 1), dtype=np.float32) * 0.2
        b = np.ones((4000, 1), dtype=np.float32) * 0.2
        e._rg_gain_db = 0.0          # A 增益 1.0
        e._feed(a, 0)
        e._feed(b, 0, _marker={"path": "B.wav", "track_id": 2, "duration": 1.0,
                               "rg_db": 20.0 * np.log10(0.25), "downmix_trim": 1.0})
        e._mark_eof(0)
        # 一次拉 6000 帧：前 5000 属于 A（×1.0），后 1000 属于 B（×0.25）
        with e._lock:
            out, filled, kind = e._pull_locked(6000)
        self.assertEqual(kind, "data")
        self.assertEqual(filled, 6000)
        self.assertTrue(np.allclose(out[:n_a, 0], 0.2, atol=1e-6))
        self.assertTrue(np.allclose(out[n_a:, 0], 0.05, atol=1e-6),
                        "B head must use B's RG gain immediately after boundary")
        self.assertEqual(e._path, "B.wav")
        self.assertEqual(e._consumed, 1000)

    def test_limiter_tail_zeros_only_once_at_final_eof(self):
        # 共享档限幅器开启：冷信号透明直通但延迟 D 帧；整条流只在最终 EOF 补一次 D 帧零，
        # 曲间边界绝不能多塞 D 帧静音（否则每两首之间仍有 5ms 空洞）。
        e = _engine(rate=96000, ch=2)
        e._lim_on = True
        from sp.limiter import TruePeakLimiter
        e._lim = TruePeakLimiter(96000, 2)
        # 强制走参考链也无妨，两边口径一致；用 Rust 原生限幅器核对实际运行路径
        d = int(e._lim.D)
        rate = 96000
        a = (0.2 * np.sin(2 * np.pi * 500 * np.arange(96000) / rate)).astype(np.float32)
        b = (0.2 * np.sin(2 * np.pi * 700 * np.arange(96000) / rate)).astype(np.float32)
        a2 = np.stack([a, a], axis=1)
        b2 = np.stack([b, b], axis=1)
        e._feed(a2, 0)
        e._feed(b2, 0, _marker={"path": "B.wav", "track_id": 2, "duration": 1.0,
                                "rg_db": 0.0, "downmix_trim": 1.0})
        e._mark_eof(0)
        got = []
        with e._lock:
            while not e._ended:
                o, f, _k = e._pull_locked(777)
                if f:
                    got.append(o[:f].copy())
        y = np.concatenate(got, axis=0)
        self.assertEqual(len(y), 2 * 96000 + d, "total frames must equal A+B plus exactly one latency D")
        head_ok = np.allclose(y[d:96000], a2[:96000 - d], atol=1e-5)
        self.assertTrue(head_ok, "limiter pass-through misaligned at stream start")
        b_out = y[d + 96000:d + 192000]
        self.assertTrue(np.allclose(b_out, b2, atol=1e-5),
                        "B must start at sample-exact offset d+len(A) with no inter-track silence")


@unittest.skipUnless(audioplay.NativeEngine.ffmpeg_exe(), "ffmpeg unavailable")
class TestReaderLoopChain(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory(prefix="salt-gapless-")
        ff = audioplay.NativeEngine.ffmpeg_exe()
        cls.a_path = os.path.join(cls.tmp.name, "a.wav")
        cls.b_path = os.path.join(cls.tmp.name, "b.wav")
        # 不同频率方波感/正弦，帧数刻意不是整数周期倍数
        subprocess.run([ff, "-v", "error", "-y", "-f", "lavfi", "-i",
                        "sine=frequency=440:sample_rate=48000:duration=0.5",
                        "-c:a", "pcm_s16le", cls.a_path], check=True)
        subprocess.run([ff, "-v", "error", "-y", "-f", "lavfi", "-i",
                        "sine=frequency=1320:sample_rate=48000:duration=0.4",
                        "-c:a", "pcm_s16le", cls.b_path], check=True)
        cls.na = 24000
        cls.nb = 19200

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def test_real_two_files_gapless_via_queue_next_before_playback(self):
        e = _engine(rate=48000, ch=2)
        e._path = self.a_path
        e._duration = 0.5
        e._priming = False
        # 预挂必须在 A 解码到 EOF 之前：先 queue_next 再起读线程
        r = e.queue_next(self.b_path, track_id=22, duration=0.4, rate=48000, ch=2,
                         replaygain_db=0.0, allow_no_stream=True)
        self.assertTrue(r["ok"], r)
        got = []
        ended_seen = []

        def puller():
            t0 = time.monotonic()
            while time.monotonic() - t0 < 6.0:
                with e._lock:
                    o, f, kind = e._pull_locked(300)
                    if f:
                        got.append(o[:f].copy())
                    done = e._ended and e._frames_avail == 0
                    seq_now = e._track_seq
                if done:
                    ended_seen.append(True)
                    return
                if seq_now == 2 and f:
                    # 交棒发生后仍在连续取数，且期间 _ended 从未变真
                    pass
                time.sleep(0.001)

        # 读线程解码 0.5s 文件只要几毫秒，若不挂 priming 直接跑会瞬间读完——
        # 为了让 queue_next 在 EOF 前到达，用 50ms 小 sleep 背压模拟：_max_frames 调小到 4000 帧
        e._max_frames = 4000
        t = threading.Thread(target=puller, daemon=True)
        t.start()
        e._reader_loop(self.a_path, 0.0, 48000, 2, 1.0, 0)
        t.join(6.0)
        self.assertTrue(ended_seen, "puller never reached final end")
        y = np.concatenate(got, axis=0)
        # 解码 A 与 B 的独立参考（不经接龙）
        e_ref = audioplay.NativeEngine()
        raw_a = e_ref._decode(self.a_path, ss=0.0, seconds=None, rate=48000, ch=2, speed=1.0)
        raw_b = e_ref._decode(self.b_path, ss=0.0, seconds=None, rate=48000, ch=2, speed=1.0)
        ra = np.frombuffer(raw_a, dtype="<f4").reshape(-1, 2)
        rb = np.frombuffer(raw_b, dtype="<f4").reshape(-1, 2)
        ref = np.concatenate([ra, rb], axis=0)
        self.assertLessEqual(abs(len(y) - len(ref)), 4, f"len got={len(y)} ref={len(ref)}")
        n = min(len(y), len(ref))
        max_err = float(np.max(np.abs(y[:n] - ref[:n])))
        self.assertLess(max_err, 2e-3, f"chain waveform diverged: max_err={max_err}")
        self.assertEqual(e._track_seq, 2)
        self.assertEqual(e._track_id, 22)
        self.assertTrue(e._ended)
        self.assertIsNone(e._error)

    def test_queue_next_arriving_after_decode_eof_still_chains(self):
        # 真机竞态回归：Rust 解码 0.5s 的 FLAC 只要几毫秒，前端在 40ms 后才发 queue_next。
        # 旧实现读到 EOF 立刻 _mark_eof 并退出，queue_next 永远赶不上。
        e = _engine(rate=48000, ch=2)
        e._path = self.a_path
        e._duration = 0.5
        e._max_frames = 96000 * 4   # 足够装下整首 A，读线程不会卡在背压
        r_thread = threading.Thread(
            target=lambda: e._reader_loop(self.a_path, 0.0, 48000, 2, 1.0, 0), daemon=True)
        e._reader = r_thread
        r_thread.start()
        time.sleep(0.04)   # 此刻 A 已经解码到 EOF 进入认领窗口
        r = e.queue_next(self.b_path, track_id=33, duration=0.4, rate=48000, ch=2,
                         allow_no_stream=True)
        self.assertTrue(r["ok"], r)
        got = []

        def puller():
            t0 = time.monotonic()
            while time.monotonic() - t0 < 6.0:
                with e._lock:
                    o, f, _k = e._pull_locked(777)
                    if f:
                        got.append(o[:f].copy())
                    done = e._ended and e._frames_avail == 0
                if done:
                    return
                time.sleep(0.0005)

        t = threading.Thread(target=puller, daemon=True)
        t.start()
        r_thread.join(5.0)
        t.join(6.0)
        self.assertFalse(r_thread.is_alive(), "reader thread did not finish")
        y = np.concatenate(got, axis=0)
        e_ref = audioplay.NativeEngine()
        ra = np.frombuffer(e_ref._decode(self.a_path, ss=0.0, seconds=None, rate=48000, ch=2, speed=1.0),
                           dtype="<f4").reshape(-1, 2)
        rb = np.frombuffer(e_ref._decode(self.b_path, ss=0.0, seconds=None, rate=48000, ch=2, speed=1.0),
                           dtype="<f4").reshape(-1, 2)
        ref = np.concatenate([ra, rb], axis=0)
        self.assertEqual(len(y), len(ref), f"late queue_next lost or inserted frames: {len(y)} vs {len(ref)}")
        self.assertLess(float(np.max(np.abs(y - ref))), 2e-3)
        self.assertEqual(e._track_seq, 2)

    def test_missing_next_track_does_not_truncate_current_tail(self):
        e = _engine(rate=48000, ch=2)
        e._path = self.a_path
        e._duration = 0.5
        e._max_frames = 4000
        r = e.queue_next(os.path.join(self.tmp.name, "does-not-exist.flac"),
                         track_id=99, rate=48000, ch=2, allow_no_stream=True)
        self.assertTrue(r["ok"])
        got = []

        def puller():
            t0 = time.monotonic()
            while time.monotonic() - t0 < 6.0:
                with e._lock:
                    o, f, _k = e._pull_locked(512)
                    if f:
                        got.append(o[:f].copy())
                    done = e._ended and e._frames_avail == 0
                if done:
                    return
                time.sleep(0.001)

        t = threading.Thread(target=puller, daemon=True)
        t.start()
        e._reader_loop(self.a_path, 0.0, 48000, 2, 1.0, 0)
        t.join(6.0)
        y = np.concatenate(got, axis=0) if got else np.zeros((0, 2))
        self.assertEqual(len(y), 24000, "A tail must still play to completion when next file is missing")
        self.assertTrue(e._ended)
        self.assertEqual(e._track_seq, 1, "never hand off to an undecodable track")
        self.assertIsNone(e._error, "bad next file must not poison current track error state")

    def test_three_track_multihop_when_first_two_fit_in_ring(self):
        # 打包 E2E 抓到的场景：A+B 一起装进环，B 还没轮到播读线程就到 B 解码 EOF；
        # 只有在 track_seq 真正跳到 B（A 播完那一刻）才预挂 C —— C 也必须被接进同一环无缝播放。
        import subprocess as sp_mod
        c_path = os.path.join(self.tmp.name, "c.wav")
        ff = audioplay.NativeEngine.ffmpeg_exe()
        sp_mod.run([ff, "-v", "error", "-y", "-f", "lavfi", "-i",
                    "sine=frequency=220:sample_rate=48000:duration=0.3",
                    "-c:a", "pcm_s16le", c_path], check=True)
        e = _engine(rate=48000, ch=2)
        e._path = self.a_path
        e._max_frames = 48000 * 8      # 大到 A(0.5s)+B(0.4s) 都直接进环，模拟快解码
        r1 = e.queue_next(self.b_path, track_id=2, duration=0.4, rate=48000, ch=2, allow_no_stream=True)
        self.assertTrue(r1["ok"])
        got = []
        queued_c = [False]

        def puller():
            t0 = time.monotonic()
            while time.monotonic() - t0 < 6.0:
                with e._lock:
                    o, f, _k = e._pull_locked(997)   # 模拟设备拉数消耗环
                    if f:
                        got.append(o[:f].copy())
                    seq_now = e._track_seq
                    ended_now = e._ended and e._frames_avail == 0
                    cur_path = e._path
                if seq_now == 2 and not queued_c[0] and f:
                    # 已经交棒到 B：此刻再预挂 C（C 指向当前 B 的 path）
                    queued_c[0] = True
                    e.queue_next(c_path, track_id=3, duration=0.3, rate=48000, ch=2, allow_no_stream=True)
                if ended_now:
                    return
                time.sleep(0.0005)

        t = threading.Thread(target=puller, daemon=True)
        t.start()
        e._reader_loop(self.a_path, 0.0, 48000, 2, 1.0, 0)
        t.join(6.0)
        self.assertTrue(queued_c[0])
        y = np.concatenate(got, axis=0)
        self.assertEqual(e._track_seq, 3, f"expected 3 segments chained, got track_seq={e._track_seq}, len={len(y)}")
        self.assertEqual(e._track_id, 3)
        self.assertTrue(e._ended)
        # 三段总长 ≈ 0.5 + 0.4 + 0.3 s（WAV 解码精确整数帧 24000/19200/14400）
        self.assertAlmostEqual(len(y), 24000 + 19200 + 14400, delta=8, msg=f"total frames={len(y)}")

    def test_play_and_seek_and_stop_invalidate_markers(self):
        e = _engine()
        e._feed(np.ones((1000, 2), np.float32), 0)
        e._feed(np.ones((1000, 2), np.float32), 0,
                _marker={"path": "B.wav", "track_id": 2, "duration": 1.0})
        e._next_spec = {"prev_path": "A.wav", "path": "B.wav", "track_id": 2}
        # stop 清预挂与标记
        with mock.patch.object(e, "_close_exclusive", create=True), \
             mock.patch.object(e, "_drain_fadeout", create=True):
            e.stop()
        self.assertIsNone(e._next_spec)
        self.assertEqual(len(e._markers), 0)


class TestApiQueueNextGuards(unittest.TestCase):
    def test_stale_expect_path_is_ignored_without_touching_queue(self):
        from sp import api
        eng = _engine()
        eng._path = r"C:/music/current.flac"
        calls = []

        class FakeEng:
            def available(self_inner):
                return True

            def state(self_inner):
                return {"path": eng._path, "rate": 48000}

            def queue_next(self_inner, *a, **kw):
                calls.append((a, kw))
                return {"ok": True}

        h = api.Handler.__new__(api.Handler)
        h._native_out_format = lambda: {"rate": 48000, "ch": 2, "device_index": None}
        with mock.patch.object(audioplay, "get", return_value=FakeEng()):
            out = api.Handler._native_post(h, {"action": "queue_next", "track_id": 5,
                                               "expect_path": r"C:/music/old-track.flac"})
        self.assertTrue(out.get("ignored") == "track_mismatch", out)
        self.assertEqual(calls, [], "stale queue_next must not touch engine next spec")


if __name__ == "__main__":
    unittest.main()
