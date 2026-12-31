# -*- coding: utf-8 -*-
"""Rust 音频核心（salt_audio.dll）的加载与 C ABI 封装。

dll 里是实时链路上最吃 CPU 的三段（源码在 `native/salt-audio/`，Rust 1.101）：
  · 单块 DSP 链：十段均衡 / 声像 / 交叉馈电 / ReplayGain / 响度 / 淡入 / 限幅；
  · 真峰值前视限幅器的完整状态机；
  · 浮点 → 设备整型容器打包（16/24-in-32）与 TPDF 抖动。

加载策略：
  · 环境变量 `SALTPLAYER_AUDIO_RS=0` 可整体关闭（退回纯 Python 参考实现）；
  · `SALTPLAYER_AUDIO_RS_DLL` 可指定 dll 绝对路径；
  · 否则依次找 `sp/bin/salt_audio.dll` 与仓库源码构建产物；
  · 找不到/加载失败时 `available()` 返回 None，调用方一律退回 Python 实现，
    不影响任何功能，只是少了 Rust 的加速与精度。

本模块不持有滤波器状态的所有权：EQ 状态、交叉馈电历史等仍由 `NativeEngine`
持有并经指针传入，`configure` 的「同曲线同率不重置状态」语义与参考实现同源。
"""
from __future__ import annotations

import ctypes
import os
import threading
from pathlib import Path
from typing import Optional

import numpy as np

_DLL_NAME = "salt_audio.dll"
_LOCK = threading.Lock()
_STATE = {"tried": False, "lib": None, "error": ""}


class LimiterStats(ctypes.Structure):
    _fields_ = [
        ("frames", ctypes.c_uint64),
        ("demand_frames", ctypes.c_uint64),
        ("limited_frames", ctypes.c_uint64),
        ("min_g", ctypes.c_double),
        ("input_peak", ctypes.c_double),
        ("output_peak", ctypes.c_double),
    ]


class DecInfo(ctypes.Structure):
    _fields_ = [
        ("sample_rate", ctypes.c_uint32),
        ("channels", ctypes.c_uint32),
        ("bits", ctypes.c_uint32),
        ("frames", ctypes.c_uint64),
        ("duration", ctypes.c_double),
    ]


class LoudnessStats(ctypes.Structure):
    _fields_ = [
        ("lufs", ctypes.c_double),
        ("true_peak", ctypes.c_double),
        ("block_ms", ctypes.c_uint32),
        ("n_blocks", ctypes.c_uint32),
        ("rate", ctypes.c_uint32),
        ("channels", ctypes.c_uint32),
    ]


class DspBlock(ctypes.Structure):
    _fields_ = [
        ("rate", ctypes.c_double),
        ("gain", ctypes.c_double),
        ("rg_gain_db", ctypes.c_double),
        ("balance", ctypes.c_double),
        ("speakers", ctypes.c_int32),
        ("speakers_amount", ctypes.c_double),
        ("loudness", ctypes.c_int32),
        ("target_peak", ctypes.c_double),
        ("downmix_trim", ctypes.c_double),
        ("lim_on", ctypes.c_int32),
        ("fade_in", ctypes.c_int64),
        ("fade_total", ctypes.c_int64),
        ("agc_peak", ctypes.c_double),
        ("fade_used", ctypes.c_int32),
        ("n_sections", ctypes.c_int32),
        ("lim", ctypes.c_void_p),
        ("sos", ctypes.POINTER(ctypes.c_double)),
        ("sos_state", ctypes.POINTER(ctypes.c_double)),
        ("cf_zi", ctypes.POINTER(ctypes.c_float)),
        ("cf_hist", ctypes.POINTER(ctypes.c_float)),
        ("cf_delay", ctypes.c_int32),
    ]


def enabled() -> bool:
    """是否允许使用 Rust 核心（默认允许；`SALTPLAYER_AUDIO_RS=0` 关闭）。"""
    return os.environ.get("SALTPLAYER_AUDIO_RS", "1").strip() not in ("0", "false", "False")


def _candidates():
    env = os.environ.get("SALTPLAYER_AUDIO_RS_DLL")
    if env:
        yield Path(env)
    here = Path(__file__).resolve().parent
    yield here / "bin" / _DLL_NAME
    # 源码树直接运行（未打包）：cargo 的默认产物目录
    yield here.parent / "native" / "salt-audio" / "target" / "release" / _DLL_NAME


def _bind(lib: ctypes.CDLL) -> None:
    lib.salt_audio_version.restype = ctypes.c_char_p
    lib.salt_audio_version.argtypes = []

    lib.salt_limiter_new.restype = ctypes.c_void_p
    lib.salt_limiter_new.argtypes = [ctypes.c_uint32, ctypes.c_uint32, ctypes.c_double, ctypes.c_double]
    lib.salt_limiter_free.restype = None
    lib.salt_limiter_free.argtypes = [ctypes.c_void_p]
    lib.salt_limiter_process.restype = ctypes.c_int
    lib.salt_limiter_process.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_float),
                                          ctypes.POINTER(ctypes.c_float), ctypes.c_uint32]
    lib.salt_limiter_stats.restype = ctypes.c_int
    lib.salt_limiter_stats.argtypes = [ctypes.c_void_p, ctypes.POINTER(LimiterStats)]
    lib.salt_limiter_latency.restype = ctypes.c_uint32
    lib.salt_limiter_latency.argtypes = [ctypes.c_void_p]

    lib.salt_dsp_process_block.restype = ctypes.c_int
    lib.salt_dsp_process_block.argtypes = [ctypes.POINTER(DspBlock),
                                            ctypes.POINTER(ctypes.c_float),
                                            ctypes.POINTER(ctypes.c_float),
                                            ctypes.c_uint32, ctypes.c_uint32]

    lib.salt_pack_pcm_f64.restype = ctypes.c_int64
    lib.salt_pack_pcm_f64.argtypes = [ctypes.POINTER(ctypes.c_double), ctypes.c_uint64,
                                       ctypes.c_uint32, ctypes.c_uint32, ctypes.c_int,
                                       ctypes.POINTER(ctypes.c_uint8), ctypes.c_size_t]

    lib.salt_dec_open.restype = ctypes.c_void_p
    lib.salt_dec_open.argtypes = [ctypes.c_char_p, ctypes.c_double,
                                  ctypes.c_uint32, ctypes.c_uint32]
    lib.salt_dec_read.restype = ctypes.c_int
    lib.salt_dec_read.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_float),
                                  ctypes.c_uint32]
    lib.salt_dec_info.restype = ctypes.c_int
    lib.salt_dec_info.argtypes = [ctypes.c_void_p, ctypes.POINTER(DecInfo)]
    lib.salt_dec_last_error.restype = ctypes.c_char_p
    lib.salt_dec_last_error.argtypes = [ctypes.c_void_p]
    lib.salt_dec_free.restype = None
    lib.salt_dec_free.argtypes = [ctypes.c_void_p]

    lib.salt_probe_file.restype = ctypes.c_int
    lib.salt_probe_file.argtypes = [ctypes.c_char_p, ctypes.POINTER(DecInfo)]
    lib.salt_loudness_scan.restype = ctypes.c_int64
    lib.salt_loudness_scan.argtypes = [ctypes.c_char_p, ctypes.POINTER(LoudnessStats),
                                      ctypes.POINTER(ctypes.c_double), ctypes.c_size_t]
    try:
        lib.salt_loudness_scan_range.restype = ctypes.c_int64
        lib.salt_loudness_scan_range.argtypes = [
            ctypes.c_char_p, ctypes.c_double, ctypes.c_double,
            ctypes.POINTER(LoudnessStats),
            ctypes.POINTER(ctypes.c_double), ctypes.c_size_t]
    except AttributeError:
        pass  # 旧版 DLL 无区间接口时 CUE 分轨响度回退跳过（不报错）


def _load() -> Optional[ctypes.CDLL]:
    if not enabled():
        _STATE["error"] = "disabled by SALTPLAYER_AUDIO_RS=0"
        return None
    last = ""
    for path in _candidates():
        try:
            if not path.is_file():
                last = "not found: %s" % path
                continue
            lib = ctypes.CDLL(str(path))
            _bind(lib)
            ver = lib.salt_audio_version()
            _STATE["version"] = (ver or b"").decode("ascii", "replace")
            return lib
        except Exception as exc:  # 损坏的 dll / 架构不符：继续找下一个候选
            last = "%s: %s: %s" % (path, type(exc).__name__, exc)
    _STATE["error"] = last or "no candidate"
    return None


def available() -> Optional[ctypes.CDLL]:
    """加载并缓存 salt_audio.dll；不可用时返回 None（原因见 `load_error()`）。"""
    if _STATE["tried"]:
        return _STATE["lib"]
    with _LOCK:
        if not _STATE["tried"]:
            _STATE["lib"] = _load()
            _STATE["tried"] = True
    return _STATE["lib"]


def load_error() -> str:
    available()
    return _STATE["error"]


def version() -> str:
    available()
    return _STATE.get("version", "") if _STATE["lib"] is not None else ""


class RustLimiter:
    """`TruePeakLimiter` 的 Rust 后端句柄（状态机全在 Rust 侧）。"""

    def __init__(self, rate: int, ch: int, ceiling: float, look_ms: float) -> None:
        lib = available()
        if lib is None:
            raise RuntimeError("salt_audio.dll unavailable: " + (_STATE["error"] or "unknown"))
        h = lib.salt_limiter_new(int(rate), int(ch), float(ceiling), float(look_ms))
        if not h:
            raise RuntimeError("salt_limiter_new failed (rate=%s ch=%s)" % (rate, ch))
        self._lib = lib
        self._h = h
        self.rate = int(rate)
        self.ch = int(ch)

    def __del__(self):  # pragma: no cover - 解释器退出时的顺序不可控，吞掉即可
        try:
            self.close()
        except Exception:
            pass

    def close(self) -> None:
        h, self._h = getattr(self, "_h", None), None
        if h:
            try:
                self._lib.salt_limiter_free(h)
            except Exception:
                pass

    def handle(self) -> Optional[int]:
        return self._h

    def latency(self) -> int:
        return int(self._lib.salt_limiter_latency(self._h))

    def stats(self) -> LimiterStats:
        st = LimiterStats()
        rc = self._lib.salt_limiter_stats(self._h, ctypes.byref(st))
        if rc != 0:
            raise RuntimeError("salt_limiter_stats failed: %d" % rc)
        return st

    def process(self, src: np.ndarray, dst: np.ndarray, frames: int) -> None:
        rc = self._lib.salt_limiter_process(
            self._h,
            src.ctypes.data_as(ctypes.POINTER(ctypes.c_float)),
            dst.ctypes.data_as(ctypes.POINTER(ctypes.c_float)),
            int(frames),
        )
        if rc != 0:
            raise RuntimeError("salt_limiter_process failed: %d" % rc)


def new_limiter(rate: int, ch: int, ceiling: float, look_ms: float) -> Optional[RustLimiter]:
    """构造 Rust 限幅器；dll 不可用或参数非法返回 None。"""
    if available() is None:
        return None
    try:
        return RustLimiter(rate, ch, ceiling, look_ms)
    except Exception:
        return None


def _ptr_f64(arr: np.ndarray):
    return arr.ctypes.data_as(ctypes.POINTER(ctypes.c_double))


def _ptr_f32(arr: np.ndarray):
    return arr.ctypes.data_as(ctypes.POINTER(ctypes.c_float))


def process_block(engine, x: np.ndarray) -> np.ndarray:
    """对 `NativeEngine` 的一块 (frames, ch) 数据执行完整 DSP 链（原地/新缓冲皆可）。

    调用方（`NativeEngine._process_block`）负责在 `_lim_on` 时先把 `_lim` 建好。
    状态数组（`_sos_state` / `_cf_zi` / `_cf_hist`）与参考实现同构：形状/类型不符时
    在这里按参考实现的口径补建，并把更新后的数组挂回引擎。
    """
    lib = available()
    if lib is None:
        raise RuntimeError("salt_audio.dll unavailable")
    if x.ndim != 2:
        raise ValueError("x must be 2-D (frames, ch)")
    frames = int(x.shape[0])
    ch = int(x.shape[1])
    if frames == 0:
        return x

    lim_handle = None
    lim_on = bool(engine._lim_on)
    if lim_on:
        lim = engine._lim
        if lim is None or lim.rate != engine._rate or lim.ch != ch:
            raise RuntimeError("limiter is not prepared for this block")
        lim_handle = lim.rust_handle()

    ns = 0
    sos_ptr = None
    state_ptr = None
    if engine._sos is not None:
        sos = np.ascontiguousarray(engine._sos, dtype=np.float64)
        ns = int(sos.shape[0])
        st = engine._sos_state
        if st is None or st.shape != (ns, 2, ch):
            st = np.zeros((ns, 2, ch), dtype=np.float64)
        elif not (st.flags.c_contiguous and st.dtype == np.float64):
            st = np.ascontiguousarray(st, dtype=np.float64)
        engine._sos_state = st
        sos_ptr = _ptr_f64(sos)
        state_ptr = _ptr_f64(st)

    cf_zi_ptr = None
    cf_hist_ptr = None
    cf_delay = 0
    if engine._speakers and ch >= 2 and engine._speakers_amount > 1e-4:
        rate = max(1.0, float(engine._rate))
        zi = engine._cf_zi
        if zi is None or zi.shape != (1, ch):
            zi = np.zeros((1, ch), dtype=np.float32)
        elif not (zi.flags.c_contiguous and zi.dtype == np.float32):
            zi = np.ascontiguousarray(zi, dtype=np.float32)
        engine._cf_zi = zi
        cf_delay = max(1, int(round(0.0003 * rate)))
        hist = engine._cf_hist
        if hist is None or hist.shape != (cf_delay, ch):
            hist = np.zeros((cf_delay, ch), dtype=np.float32)
        elif not (hist.flags.c_contiguous and hist.dtype == np.float32):
            hist = np.ascontiguousarray(hist, dtype=np.float32)
        engine._cf_hist = hist
        cf_zi_ptr = _ptr_f32(zi)
        cf_hist_ptr = _ptr_f32(hist)

    # 参考实现从不改调用方传入的数组（sosfilt/clip 都返回新数组）：这里同样先复制，
    # 否则调用方（如 `_run_blocks` 对原始信号做对照断言）会看到自己的缓冲被就地改写。
    buf = np.array(x, dtype=np.float32, order="C", copy=True)
    cfg = DspBlock()
    cfg.rate = float(engine._rate)
    cfg.gain = float(engine._gain)
    cfg.rg_gain_db = float(engine._rg_gain_db)
    cfg.balance = float(engine._balance)
    cfg.speakers = 1 if engine._speakers else 0
    cfg.speakers_amount = float(engine._speakers_amount)
    cfg.loudness = 1 if engine._loudness else 0
    cfg.target_peak = float(getattr(engine, "_target_peak", 0.95))
    cfg.downmix_trim = float(engine._downmix_trim)
    cfg.lim_on = 1 if lim_on else 0
    cfg.fade_in = int(engine._fade_in_frames)
    cfg.fade_total = int(engine._fade_in_total)
    cfg.agc_peak = float(getattr(engine, "_agc_peak", 0.0))
    cfg.fade_used = 0
    cfg.n_sections = ns
    cfg.lim = ctypes.c_void_p(lim_handle) if lim_handle else None
    cfg.sos = sos_ptr if sos_ptr is not None else ctypes.POINTER(ctypes.c_double)()
    cfg.sos_state = state_ptr if state_ptr is not None else ctypes.POINTER(ctypes.c_double)()
    cfg.cf_zi = cf_zi_ptr if cf_zi_ptr is not None else ctypes.POINTER(ctypes.c_float)()
    cfg.cf_hist = cf_hist_ptr if cf_hist_ptr is not None else ctypes.POINTER(ctypes.c_float)()
    cfg.cf_delay = cf_delay

    p = _ptr_f32(buf)
    rc = lib.salt_dsp_process_block(ctypes.byref(cfg), p, p, frames, ch)
    if rc != 0:
        raise RuntimeError("salt_dsp_process_block failed: %d" % rc)

    engine._fade_in_frames = int(cfg.fade_in)
    engine._fade_in_total = int(cfg.fade_total)
    engine._agc_peak = float(cfg.agc_peak)
    if cfg.fade_used:
        engine._internal_fade_used = True
    return buf


def pack_pcm(out, bits: int, container: int, dither: bool) -> Optional[bytes]:
    """整型容器打包路径；dll 不可用或参数不受支持时返回 None（调用方退回 numpy）。"""
    lib = available()
    if lib is None:
        return None
    bits = int(bits)
    container = int(container)
    if container not in (16, 32) or bits < 1 or bits > container:
        return None
    if container == 32 and bits == 32:
        return None  # float32 直通由 numpy 做，语义特殊（连抖动都不加）
    arr = np.ascontiguousarray(out, dtype=np.float64).ravel()
    samples = int(arr.size)
    bpc = container // 8
    dst = np.empty(samples * bpc, dtype=np.uint8)
    rc = lib.salt_pack_pcm_f64(
        arr.ctypes.data_as(ctypes.POINTER(ctypes.c_double)),
        samples, bits, container, 1 if dither else 0,
        dst.ctypes.data_as(ctypes.POINTER(ctypes.c_uint8)), int(dst.size),
    )
    if rc != dst.size:
        return None
    return dst.tobytes()


class NativeDecoder:
    """进程内原生解码器（Symphonia）流式输出：目标采样率/声道、float32 交织。

    与 FFmpeg 子进程路径的输出语义一致：`read(n)` 返回 (<=n, ch) float32 或 None（EOF）；
    不支持的格式/容器/多声道/损坏文件在 open 时返回 None，调用方自动回退 FFmpeg。
    """

    def __init__(self, lib: ctypes.CDLL, handle: int, rate: int, ch: int) -> None:
        self._lib = lib
        self._h = handle
        self.rate = int(rate)
        self.ch = int(ch)
        self._closed = False

    def __del__(self):  # pragma: no cover
        try:
            self.close()
        except Exception:
            pass

    def close(self) -> None:
        if not self._closed:
            self._closed = True
            h, self._h = getattr(self, "_h", None), None
            if h:
                try:
                    self._lib.salt_dec_free(h)
                except Exception:
                    pass

    def info(self) -> dict:
        st = DecInfo()
        rc = self._lib.salt_dec_info(self._h, ctypes.byref(st))
        if rc != 0:
            raise RuntimeError("salt_dec_info failed: %d" % rc)
        return {
            "sample_rate": int(st.sample_rate),
            "channels": int(st.channels),
            "bits": int(st.bits),
            "frames": int(st.frames),
            "duration": float(st.duration),
        }

    def last_error(self) -> str:
        try:
            return (self._lib.salt_dec_last_error(self._h) or b"").decode("utf-8", "replace")
        except Exception:
            return ""

    def read(self, frames: int) -> Optional[np.ndarray]:
        if self._closed or not self._h:
            return None
        frames = int(frames)
        if frames <= 0:
            return np.empty((0, self.ch), dtype=np.float32)
        buf = np.empty((frames, self.ch), dtype=np.float32)
        rc = self._lib.salt_dec_read(
            self._h, buf.ctypes.data_as(ctypes.POINTER(ctypes.c_float)), frames)
        if rc < 0:
            raise RuntimeError("salt_dec_read failed (%d): %s" % (rc, self.last_error()))
        if rc == 0:
            return None
        return buf[:rc]


def open_decoder(path: str, start_sec: float, rate: int, ch: int) -> Optional[NativeDecoder]:
    """打开原生解码器；dll 不可用或格式不支持时返回 None（调用方回退 FFmpeg）。"""
    lib = available()
    if lib is None:
        return None
    try:
        handle = lib.salt_dec_open(
            str(path).encode("utf-8"), float(start_sec or 0.0), int(rate), int(ch))
    except Exception:
        return None
    if not handle:
        return None
    return NativeDecoder(lib, handle, int(rate), int(ch))


def probe_file(path: str) -> Optional[dict]:
    """读文件头/首包的真实流事实（采样率/声道/位深/时长）；不支持时返回 None。"""
    lib = available()
    if lib is None:
        return None
    try:
        st = DecInfo()
        rc = lib.salt_probe_file(str(path).encode("utf-8"), ctypes.byref(st))
        if rc != 0:
            return None
        return {
            "sample_rate": int(st.sample_rate),
            "channels": int(st.channels),
            "bits": int(st.bits),
            "frames": int(st.frames),
            "duration": float(st.duration),
        }
    except Exception:
        return None


def loudness_file(path: str, duration_hint: float = 0.0):
    """EBU R128 响度 + 4× 真峰 + 100ms 块功率序列（进程内 Rust，ctypes 调用期间释放 GIL）。

    返回 {"lufs", "true_peak", "true_peak_db", "rate", "channels", "blocks"(np.ndarray 或 None)}；
    失败返回 None（调用方回退 ffmpeg ebur128）。
    """
    lib = available()
    if lib is None:
        return None
    try:
        cap = int(max(4000, min(200000, (float(duration_hint or 0.0) + 30.0) * 10.0 + 500.0)))
        for _ in range(2):
            st = LoudnessStats()
            arr = np.empty(cap, dtype=np.float64)
            rc = int(lib.salt_loudness_scan(
                str(path).encode("utf-8"), ctypes.byref(st),
                arr.ctypes.data_as(ctypes.POINTER(ctypes.c_double)), cap))
            if rc < 0:
                return None
            if rc > cap:
                cap = rc + 64
                continue
            import math as _m
            tp_lin = float(st.true_peak)
            return {
                "lufs": float(st.lufs),
                "true_peak": tp_lin,
                "true_peak_db": 20.0 * _m.log10(max(tp_lin, 1e-12)),
                "rate": int(st.rate),
                "channels": int(st.channels),
                "blocks": arr[:rc].copy(),
            }
        return None
    except Exception:
        return None


def loudness_file_range(path: str, start_sec: float = 0.0, end_sec: float = 0.0,
                        duration_hint: float = 0.0):
    """源文件内 [start_sec, end_sec) 区间的 EBU R128 响度 + 4× 真峰（CUE 分轨用，250ms 预滚收敛滤波器）。

    返回结构与 `loudness_file` 相同；DLL 不支持区间接口或解码失败时返回 None。
    """
    lib = available()
    if lib is None or not hasattr(lib, "salt_loudness_scan_range"):
        return None
    try:
        s0 = max(0.0, float(start_sec or 0.0))
        e0 = float(end_sec or 0.0)
        dur = (e0 - s0) if e0 > s0 else max(0.0, float(duration_hint or 0.0))
        cap = int(max(4000, min(200000, (dur + 30.0) * 10.0 + 500.0)))
        for _ in range(2):
            st = LoudnessStats()
            arr = np.empty(cap, dtype=np.float64)
            rc = int(lib.salt_loudness_scan_range(
                str(path).encode("utf-8"), s0, e0, ctypes.byref(st),
                arr.ctypes.data_as(ctypes.POINTER(ctypes.c_double)), cap))
            if rc < 0:
                return None
            if rc > cap:
                cap = rc + 64
                continue
            import math as _m
            tp_lin = float(st.true_peak)
            return {
                "lufs": float(st.lufs),
                "true_peak": tp_lin,
                "true_peak_db": 20.0 * _m.log10(max(tp_lin, 1e-12)),
                "rate": int(st.rate),
                "channels": int(st.channels),
                "blocks": arr[:rc].copy(),
            }
        return None
    except Exception:
        return None
