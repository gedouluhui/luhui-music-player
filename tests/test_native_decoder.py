# -*- coding: utf-8 -*-
"""原生解码器（Rust/Symphonia + 多相重采样）对照 FFmpeg 的回归。

覆盖：
  · 常见格式（WAV/FLAC/MP3/AAC-M4A/ALAC/OGG）在原生率与重采样率下的帧数、对齐与
    波形一致性（FFmpeg 作参考；AAC 编辑列表多出的尾垫在窗口外不参与比较）；
  · 中途定位（seek）样本级对齐，Vorbis 中途定位明确回退 FFmpeg；
  · 引擎读线程在原生路径下完全不调用 ffmpeg.exe（进程内解码），坏文件回退 FFmpeg
    并如实报 decode_failed；变速仍走 FFmpeg 滤镜链。
"""
from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from sp import audio_rs, audioplay  # noqa: E402

FF = audioplay.NativeEngine.ffmpeg_exe()
DLL_OK = audio_rs.available() is not None


def _ff_decode(path: str, rate: int, ss: float = 0.0) -> np.ndarray:
    cmd = [FF, "-v", "error"]
    if ss:
        cmd += ["-ss", f"{ss:.6f}"]
    cmd += ["-i", path, "-f", "f32le", "-acodec", "pcm_f32le",
            "-ac", "2", "-ar", str(rate), "pipe:1"]
    r = subprocess.run(cmd, capture_output=True)
    if r.returncode != 0:
        raise RuntimeError(r.stderr.decode("utf-8", "replace")[-300:])
    return np.frombuffer(r.stdout, dtype="<f4").reshape(-1, 2).astype(np.float64)


def _native_decode(path: str, rate: int, ss: float = 0.0):
    dec = audio_rs.open_decoder(path, ss, rate, 2)
    if dec is None:
        return None
    chunks = []
    try:
        while True:
            x = dec.read(8192)
            if x is None or len(x) == 0:
                break
            chunks.append(x.astype(np.float64))
        info = dec.info()
    finally:
        dec.close()
    arr = np.concatenate(chunks, axis=0) if chunks else np.zeros((0, 2))
    return arr, info


def _snr_db(ref: np.ndarray, got: np.ndarray, margin: int) -> float:
    n = min(len(ref), len(got))
    if n <= 2 * margin:
        return float("-inf")
    a = ref[margin:n - margin]
    b = got[margin:n - margin]
    err = a - b
    sig = float(np.mean(a * a))
    e = float(np.mean(err * err))
    if e <= 0:
        return 200.0
    return 10.0 * float(np.log10(sig / e))


@unittest.skipUnless(DLL_OK and FF, "salt_audio.dll or ffmpeg missing")
class TestNativeDecoder(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory(prefix="salt-dec-")
        d = Path(cls.tmp.name)
        src = ("aevalsrc=0.35*sin(2*PI*440*t)+0.25*sin(2*PI*1234.5*t)"
               "+0.15*sin(2*PI*5000*t):s={sr}:d=0.6:c=stereo")
        specs = {
            "wav": (44100, ["-c:a", "pcm_s16le"]),
            "flac": (96000, ["-c:a", "flac", "-sample_fmt", "s32"]),
            "mp3": (44100, ["-c:a", "libmp3lame", "-b:a", "192k"]),
            "m4a": (48000, ["-c:a", "aac", "-b:a", "192k"]),
            "ogg": (48000, ["-c:a", "libvorbis", "-q:a", "5"]),
        }
        cls.files = {}
        cls.meta = {}
        for ext, (sr, extra) in specs.items():
            out = str(d / f"song.{ext}")
            cmd = [FF, "-v", "error", "-y", "-f", "lavfi", "-i", src.format(sr=sr)] + extra + [out]
            r = subprocess.run(cmd, capture_output=True)
            if r.returncode != 0:
                continue
            cls.files[ext] = out
            cls.meta[ext] = sr
        alac = str(d / "song_alac.m4a")
        r = subprocess.run([FF, "-v", "error", "-y", "-f", "lavfi",
                            "-i", src.format(sr=48000), "-c:a", "alac", alac], capture_output=True)
        if r.returncode == 0:
            cls.files["alac"] = alac
            cls.meta["alac"] = 48000

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def test_formats_and_resampling_match_ffmpeg(self):
        for ext, path in self.files.items():
            sr = self.meta[ext]
            for rate in sorted({sr, 48000 if sr != 48000 else 44100}):
                with self.subTest(ext=ext, rate=rate):
                    res = _native_decode(path, rate)
                    self.assertIsNotNone(res, "native open failed for %s" % ext)
                    got, info = res
                    ref = _ff_decode(path, rate)
                    # 帧数：精确按呈现时长 0.6s 对齐（AAC 的编辑列表延迟/尾垫都已裁掉）
                    expected = round(0.6 * rate)
                    self.assertLessEqual(abs(len(got) - expected), 2,
                                         "%s@%d len=%d expect=%d" % (ext, rate, len(got), expected))
                    # FFmpeg 对 AAC 会多带尾垫帧；只比共同前缀（两端留过渡余量）
                    snr = _snr_db(ref, got, margin=int(rate * 0.04))
                    floor = 100.0 if rate == sr else 60.0
                    self.assertGreater(snr, floor, "%s@%d SNR=%.1f" % (ext, rate, snr))

    def test_seek_is_sample_accurate(self):
        for ext in ("wav", "flac", "mp3", "m4a", "alac"):
            path = self.files.get(ext)
            if not path:
                continue
            with self.subTest(ext=ext):
                res = _native_decode(path, 48000, ss=0.234)
                self.assertIsNotNone(res, "native seek failed for %s" % ext)
                got, _ = res
                ref = _ff_decode(path, 48000, ss=0.234)
                # 目标位置之后剩余的呈现时长：0.6 - 0.234 = 0.366s
                expected = round((0.6 - 0.234) * 48000)
                self.assertLessEqual(abs(len(got) - expected), 2,
                                     "%s seek len got=%d expect=%d" % (ext, len(got), expected))
                # 对齐验证：共同前缀误差（两端各留 0.05s 余量，AAC 参照会多带尾垫）
                n = min(len(got), len(ref))
                snr = _snr_db(ref[:n], got[:n], margin=2400)
                self.assertGreater(snr, 60.0, "%s seek SNR=%.1f" % (ext, snr))

    def test_vorbis_midstream_seek_falls_back(self):
        path = self.files.get("ogg")
        if not path:
            self.skipTest("libvorbis unavailable")
        # 从头解码走原生
        self.assertIsNotNone(audio_rs.open_decoder(path, 0.0, 48000, 2))
        # 中途定位明确拒绝（Symphonia 0.5 Vorbis 无预滚状态）→ 引擎回退 FFmpeg
        self.assertIsNone(audio_rs.open_decoder(path, 1.0, 48000, 2))

    def test_corrupt_and_missing_files_fall_back(self):
        bad = Path(self.tmp.name) / "bad.flac"
        bad.write_bytes(b"not audio" * 64)
        self.assertIsNone(audio_rs.open_decoder(str(bad), 0.0, 48000, 2))
        self.assertIsNone(audio_rs.open_decoder(str(Path(self.tmp.name) / "nope.mp3"), 0.0, 48000, 2))

    def test_engine_reader_decodes_without_ffmpeg(self):
        path = self.files.get("flac")
        if not path:
            self.skipTest("flac unavailable")
        eng = audioplay.NativeEngine()
        eng._gen = 0
        eng._stop_evt.clear()
        eng._eof = False
        eng._ended = False
        eng._paused = False
        eng._rate = 96000
        eng._ch = 2
        eng._path = path
        eng._duration = 0.6
        eng._consumed = 0

        def boom(*_a, **_k):
            raise AssertionError("native path must not invoke ffmpeg.exe")

        eng.ffmpeg_exe = boom
        eng._reader_loop(path, 0.0, 96000, 2, 1.0, 0)
        with eng._lock:
            total = sum(c.shape[0] for c in eng._chunks)
        self.assertEqual(total, 57600)  # 0.6s × 96k
        self.assertTrue(eng._eof)
        self.assertIsNone(eng._error)

    def test_engine_decode_prefers_native_and_falls_back(self):
        path = self.files.get("flac")
        if not path:
            self.skipTest("flac unavailable")
        eng = audioplay.NativeEngine()
        native = eng._decode(path, ss=0.0, seconds=0.2, rate=48000, ch=2, speed=1.0)
        self.assertEqual(len(native), 9600 * 2 * 4)
        # 原生解码器返回 None（如格式不支持）→ 自动回退 FFmpeg，结果一致
        with mock.patch.object(audio_rs, "open_decoder", return_value=None):
            fb = eng._decode(path, ss=0.0, seconds=0.2, rate=48000, ch=2, speed=1.0)
        self.assertEqual(len(fb), len(native))
        a = np.frombuffer(native, dtype="<f4").reshape(-1, 2)
        b = np.frombuffer(fb, dtype="<f4").reshape(-1, 2)
        self.assertGreater(_snr_db(b.astype(np.float64), a.astype(np.float64), 2400), 60.0)

    def test_probe_file_reports_container_facts(self):
        expect = {
            "wav": (44100, 2, 16),
            "flac": (96000, 2, 24),
            "mp3": (44100, 2, None),
            "m4a": (48000, 2, None),
            "ogg": (48000, 2, None),
            "alac": (48000, 2, None),
        }
        for ext, (sr, ch, bits) in expect.items():
            path = self.files.get(ext)
            if not path:
                continue
            with self.subTest(ext=ext):
                info = audio_rs.probe_file(path)
                self.assertIsNotNone(info, "probe failed for %s" % ext)
                self.assertEqual(info["sample_rate"], sr)
                self.assertEqual(info["channels"], ch)
                self.assertGreater(info["duration"], 0.5)
                if bits is not None:
                    self.assertEqual(info["bits"], bits)

    def test_probe_file_returns_none_for_corrupt_or_missing(self):
        bad = Path(self.tmp.name) / "probe_bad.mp3"
        bad.write_bytes(b"garbage" * 20)
        self.assertIsNone(audio_rs.probe_file(str(bad)))
        self.assertIsNone(audio_rs.probe_file(str(Path(self.tmp.name) / "missing.flac")))

    def test_stream_facts_uses_native_probe_before_ffmpeg(self):
        from sp import metadata
        path = self.files.get("m4a")
        if not path:
            self.skipTest("m4a unavailable")
        # 原生探测可达时不应启动 ffmpeg（把 subprocess.run 换成会报错的哨兵）
        with mock.patch.object(metadata.subprocess, "run",
                               side_effect=AssertionError("ffmpeg probe should not run")):
            facts = metadata.probe_stream_facts(path)
        self.assertEqual(facts.get("channels"), 2, facts)
        self.assertEqual(facts.get("sample_rate"), 48000, facts)

    def test_speed_change_keeps_ffmpeg_filter_chain(self):
        path = self.files.get("flac")
        if not path:
            self.skipTest("flac unavailable")
        eng = audioplay.NativeEngine()
        with mock.patch.object(audio_rs, "open_decoder",
                               side_effect=AssertionError("speed != 1 must use ffmpeg")):
            raw = eng._decode(path, ss=0.0, seconds=0.3, rate=48000, ch=2, speed=2.0)
        frames = len(raw) // (2 * 4)
        self.assertGreater(frames, 0)
        self.assertLessEqual(frames, int(0.3 * 48000) + 64)


if __name__ == "__main__":
    unittest.main()
