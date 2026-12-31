# -*- coding: utf-8 -*-
"""ReplayGain 2.0 响度/真峰扫描器（后台任务、多核并发、可取消、边扫边落库）。

口径：
  · 参考响度 -18 LUFS（ReplayGain 2.0 标准参考值），track_gain = -18.0 - integrated_lufs；
  正增益由 _replaygain 使用处的真峰上限（0.98 倍）与 [-24, +24] dB 夹取保护，不削顶。
  · 曲轨/专辑真峰来自 4× 过采样测量（线性值写入 replaygain_*_peak）。
  · 只写数据库列（replaygain_track_gain/peak、replaygain_album_gain/peak），**不改用户音频文件标签**——
    与播放器读取 tags 的同一份字段，立刻生效且零破坏风险。
"""
from __future__ import annotations

import math
import os
import threading
import time
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from typing import Any, Dict, List, Optional

import numpy as np

from . import audio_rs, db, downmix

REFERENCE_LUFS = -18.0

_LOCK = threading.RLock()
_JOB: Dict[str, Any] = {
    "running": False,
    "total": 0,
    "done": 0,
    "failed": 0,
    "skipped": 0,
    "albums_done": 0,
    "current": "",
    "started_at": 0.0,
    "finished_at": 0.0,
    "cancelled": False,
}
_CANCEL = threading.Event()
_THREAD: Optional[threading.Thread] = None


def status() -> Dict[str, Any]:
    with _LOCK:
        return {k: v for k, v in _JOB.items() if k != "cancel_event"}


def cancel_scan() -> Dict[str, Any]:
    _CANCEL.set()
    return status()


def _measure_one(row: Dict[str, Any]) -> Dict[str, Any]:
    is_cue = bool(row.get("is_cue"))
    path = str((row.get("source_path") if is_cue else row.get("path")) or "")
    tid = int(row["id"])
    if not path or not os.path.isfile(path):
        return {"id": tid, "ok": False, "skip": True}
    if is_cue:
        # CUE 虚拟分轨：只测 [start_offset, end_offset) 精确片段；专辑按 CUE 单聚合，
        # 块功率拼接后做 BS.1770 双门控得到与整轨一致的专辑响度（foobar2000 式 track+album gain）。
        s0 = max(0.0, float(row.get("start_offset") or 0.0))
        e0 = float(row.get("end_offset") or 0.0)
        dur_hint = (e0 - s0) if e0 > s0 else float(row.get("duration") or 0.0)
        info = None
        try:
            info = audio_rs.loudness_file_range(path, s0, e0, dur_hint)
        except Exception:
            info = None
        if not info or not np.isfinite(info.get("lufs", float("nan"))):
            # 原生不支持的编码绝不拿整文件响度冒充分轨响度
            return {"id": tid, "ok": False, "skip": False}
        lufs = float(info["lufs"])
        peak = float(info.get("true_peak") or 0.0)
        if lufs <= -70.0 or not math.isfinite(lufs):
            return {"id": tid, "ok": False, "skip": False}
        gain = max(-24.0, min(24.0, REFERENCE_LUFS - lufs))
        b = info.get("blocks")
        blocks = np.asarray(b, dtype=np.float64) if b is not None and len(b) else None
        ckey = str(row.get("cue_path") or path).strip().lower()
        return {
            "id": tid, "ok": True, "lufs": round(lufs, 3), "gain": round(gain, 2),
            "peak": round(max(0.0, peak), 6), "blocks": blocks,
            "album_key": ("cue", ckey),
        }
    info = None
    try:
        info = audio_rs.loudness_file(path, float(row.get("duration") or 0.0))
    except Exception:
        info = None
    blocks = None
    if info is not None and np.isfinite(info.get("lufs", float("nan"))):
        lufs = float(info["lufs"])
        peak = float(info.get("true_peak") or 0.0)
        b = info.get("blocks")
        blocks = np.asarray(b, dtype=np.float64) if b is not None and len(b) else None
    else:
        # 原生解码不支持的容器/编码（如 WMA/APE/某些 DTS）回退 ffmpeg ebur128
        try:
            m = downmix.measure(path, rate=48000)
        except Exception:
            m = None
        if not m or not np.isfinite(m.get("lufs", float("nan"))):
            return {"id": tid, "ok": False, "skip": False}
        lufs = float(m["lufs"])
        peak = float(m.get("tp") or 0.0)
    if lufs <= -70.0 or not math.isfinite(lufs):
        return {"id": tid, "ok": False, "skip": False}
    gain = max(-24.0, min(24.0, REFERENCE_LUFS - lufs))
    return {
        "id": tid,
        "ok": True,
        "lufs": round(lufs, 3),
        "gain": round(gain, 2),
        "peak": round(max(0.0, peak), 6),
        "blocks": blocks,
        "album_key": (str(row.get("album_artist") or row.get("artist") or "").strip().lower(),
                      str(row.get("album") or "").strip().lower()),
    }


def _write_track_result(res: Dict[str, Any]) -> None:
    db.write(
        "UPDATE tracks SET replaygain_track_gain=?, replaygain_track_peak=? WHERE id=?",
        (float(res["gain"]), float(res["peak"]), int(res["id"])),
    )


def _flush_album(acc: List[Dict], album_key) -> int:
    """对一个连续同专辑的已扫描曲目块：合并块功率算精确专辑响度并写库。返回写入曲数。"""
    if not acc:
        return 0
    ok_items = [r for r in acc if r.get("ok")]
    if not ok_items:
        return 0
    peak = max((float(r["peak"]) for r in ok_items), default=0.0)
    blocks_list = [r["blocks"] for r in ok_items if r.get("blocks") is not None]
    album_lufs: Optional[float] = None
    if blocks_list and len(blocks_list) == len(ok_items):
        all_b = np.concatenate(blocks_list) if len(blocks_list) > 1 else blocks_list[0]
        abs_lin = 10.0 ** ((-70.0 - (-0.691)) / 10.0)
        gated = all_b[all_b >= abs_lin]
        if gated.size:
            rel_lin = float(gated.mean()) * (10.0 ** (-10.0 / 10.0))
            gated2 = gated[gated >= rel_lin]
            if gated2.size:
                album_lufs = -0.691 + 10.0 * math.log10(float(gated2.mean()))
    if album_lufs is None:
        # 回退路径（个别曲目无块序列）：按曲目积分能量平均近似专辑响度
        powers = [10.0 ** ((float(r["lufs"]) + 0.691) / 10.0) for r in ok_items]
        mean_p = sum(powers) / len(powers)
        album_lufs = -0.691 + 10.0 * math.log10(max(mean_p, 1e-20))
    a_gain = round(max(-24.0, min(24.0, REFERENCE_LUFS - album_lufs)), 2)
    ids = [int(r["id"]) for r in ok_items]
    for i in range(0, len(ids), 400):
        chunk = ids[i:i + 400]
        qmarks = ",".join("?" for _ in chunk)
        db.write(
            f"UPDATE tracks SET replaygain_album_gain=?, replaygain_album_peak=? WHERE id IN ({qmarks})",
            (a_gain, round(peak, 6), *chunk),
        )
    return len(ids)


def _run_scan(rows: List[Dict[str, Any]], workers: int) -> None:
    global _THREAD
    try:
        executor = ThreadPoolExecutor(max_workers=workers, thread_name_prefix="rg-worker")
        pending: Dict[Any, Dict[str, Any]] = {}
        it = iter(rows)
        cur_album = None
        album_acc: List[Dict] = []
        albums_done = 0

        def submit_more() -> None:
            while len(pending) < workers * 3 and not _CANCEL.is_set():
                nxt = next(it, None)
                if nxt is None:
                    break
                fut = executor.submit(_measure_one, nxt)
                pending[fut] = nxt

        submit_more()
        while pending:
            if _CANCEL.is_set():
                for fut in pending:
                    fut.cancel()
                break
            done_set, _ = wait(list(pending.keys()), timeout=0.2,
                               return_when=FIRST_COMPLETED)
            for fut in done_set:
                row = pending.pop(fut, None)
                try:
                    res = fut.result()
                except Exception:
                    res = {"id": int(row["id"]) if row else 0, "ok": False, "skip": False}
                ak = res.get("album_key")
                # 同专辑连续段结束或换专辑时结算上一个专辑（行已按专辑排序，内存只留一张专辑）
                if album_acc and ak != cur_album:
                    _flush_album(album_acc, cur_album)
                    album_acc = []
                    albums_done += 1
                    with _LOCK:
                        _JOB["albums_done"] = albums_done
                cur_album = ak
                with _LOCK:
                    if res.get("ok"):
                        _JOB["done"] += 1
                    elif res.get("skip"):
                        _JOB["skipped"] += 1
                    else:
                        _JOB["failed"] += 1
                    _JOB["current"] = str(row.get("title") or row.get("path") or "") if row else ""
                if res.get("ok"):
                    try:
                        _write_track_result(res)
                        album_acc.append(res)
                    except Exception:
                        pass
            submit_more()
        # 收尾在飞任务（取消时这些任务已经读了大半，把结果照样落库不浪费）
        if pending and not _CANCEL.is_set():
            for fut in list(pending.keys()):
                try:
                    res = fut.result(timeout=30)
                    if res.get("ok"):
                        _write_track_result(res)
                        album_acc.append(res)
                        with _LOCK:
                            _JOB["done"] += 1
                except Exception:
                    pass
        if album_acc:
            _flush_album(album_acc, cur_album)
            with _LOCK:
                _JOB["albums_done"] = int(_JOB.get("albums_done") or 0) + 1
        executor.shutdown(wait=False, cancel_futures=True)
    finally:
        with _LOCK:
            _JOB["running"] = False
            _JOB["finished_at"] = time.time()
            _JOB["cancelled"] = bool(_CANCEL.is_set())
            _JOB["current"] = ""


def start_scan(ids: Optional[List[int]] = None, force: bool = False,
               workers: int = 4) -> Dict[str, Any]:
    global _THREAD
    try:
        w = int(workers)
    except (TypeError, ValueError):
        w = 4
    workers = max(1, min(8, w))
    with _LOCK:
        if _JOB.get("running"):
            return {"ok": False, "error": "响度扫描正在进行中", **status()}
        all_rows = [dict(r) for r in db.query(
            "SELECT id, path, source_path, cue_path, start_offset, end_offset, is_cue, "
            "title, artist, album, album_artist, duration, "
            "replaygain_track_gain FROM tracks WHERE COALESCE(missing,0)=0 "
            "ORDER BY lower(COALESCE(album_artist, artist, '')), "
            "lower(COALESCE(album, '')), COALESCE(disc_no,0), COALESCE(track_no,0), id"
        )]
        if ids is not None:
            wanted = {int(x) for x in ids if str(x).lstrip("-").isdigit()}
            targets = [r for r in all_rows if int(r["id"]) in wanted]
        elif force:
            targets = all_rows
        else:
            targets = [r for r in all_rows if r.get("replaygain_track_gain") is None]
        # 按专辑连续性重排（保持原专辑排序键），确保连续分段 flush 把同专辑聚在一起
        _JOB.update({
            "running": True, "total": len(targets), "done": 0, "failed": 0,
            "skipped": 0, "albums_done": 0, "current": "", "started_at": time.time(),
            "finished_at": 0.0, "cancelled": False,
        })
        _CANCEL.clear()
        _THREAD = threading.Thread(target=_run_scan, args=(targets, workers),
                                   daemon=True, name="rg-scan")
        _THREAD.start()
        return {"ok": True, **status()}
