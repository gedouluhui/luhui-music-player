# -*- coding: utf-8 -*-
"""CUE sheet 分轨解析与虚拟曲目展开（支持 GBK/CHARSET、75fps 索引、多 FILE、同名换后缀）。

安全与身份约定：
  · CUE 解析只读 .cue 文本与探测真实音频时长，绝不执行任何外部命令以外的文件操作；
  · 分轨在数据库里的 ``path`` 是合成唯一键 ``<真实音频路径>#cue=<N>``（满足 tracks.path UNIQUE），
    真实文件永远放在 ``source_path`` 列，播放/下混/探测一律经 ``db.audio_file_path(t)`` 取真实路径；
  · 时间一律用分数帧 ``ff / 75`` 换算秒（ff 为 0..74），起止帧按目标采样率 round，不丢毫秒精度。
"""
from __future__ import annotations

import os
import re
import wave
from typing import Any, Dict, List, Optional, Tuple

from .config import AUDIO_EXTS, normalize_path

# 国内无损 CUE 的 FILE 常写 xxx.wav，实际文件早已转成 flac/ape；找不到原名时按同名换后缀找
_FALLBACK_AUDIO_EXTS = (".flac", ".ape", ".wav", ".m4a", ".mp3", ".wv", ".ogg", ".opus", ".tak", ".aiff")


def decode_cue_bytes(raw: bytes) -> str:
    if raw.startswith(b"\xef\xbb\xbf"):
        return raw.decode("utf-8-sig", "replace")
    if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
        return raw.decode("utf-16", "replace")
    # CHARSET 指令优先（CUE 规范扩展）
    head = raw[:4096]
    m = re.search(rb'CHARSET\s+"?([A-Za-z0-9_\-]+)"?', head, re.I)
    if m:
        cs = m.group(1).decode("ascii", "ignore").lower()
        if cs in ("utf-8", "utf8"):
            try:
                return raw.decode("utf-8-sig")
            except UnicodeDecodeError:
                pass
        elif cs in ("gbk", "gb2312", "gb18030", "cp936"):
            try:
                return raw.decode("gb18030")
            except UnicodeDecodeError:
                pass
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        pass
    try:
        return raw.decode("gb18030")
    except UnicodeDecodeError:
        return raw.decode("cp1252", "replace")


def _unquote(s: str) -> str:
    s = s.strip()
    if len(s) >= 2 and s[0] == '"' and s[-1] == '"':
        return s[1:-1].replace('""', '"')
    return s


def _strip_quotes_inplace(rest: str) -> Tuple[str, str]:
    """把参数串拆成 (引号内或首词, 剩余串)；CUE 允许引号外有空白。"""
    rest = rest.strip()
    if not rest:
        return "", ""
    if rest[0] == '"':
        out = []
        i = 1
        while i < len(rest):
            ch = rest[i]
            if ch == '"':
                if i + 1 < len(rest) and rest[i + 1] == '"':
                    out.append('"')
                    i += 2
                    continue
                return "".join(out), rest[i + 1:].strip()
            out.append(ch)
            i += 1
        return "".join(out), ""
    parts = rest.split(None, 1)
    return parts[0], (parts[1] if len(parts) > 1 else "")


def parse_cue_time(s: str) -> float:
    """CUE 时间 `mm:ss:ff`（ff 为 1/75 秒帧，0..74）→ 秒。"""
    parts = s.strip().split(":")
    if len(parts) != 3:
        raise ValueError(f"bad cue time: {s!r}")
    mm, ss, ff = (int(x) for x in parts)
    if mm < 0 or ss < 0 or ss >= 60 or ff < 0 or ff >= 75:
        raise ValueError(f"cue time out of range: {s!r}")
    return mm * 60.0 + ss + ff / 75.0


def _probe_audio_duration(path: str) -> float:
    try:
        from . import audio_rs
        info = audio_rs.probe_file(path)
        if info and float(info.get("duration") or 0.0) > 0:
            return float(info["duration"])
    except Exception:
        pass
    try:
        from . import metadata
        m = metadata.read_track_metadata(path)
        if float(m.get("duration") or 0.0) > 0:
            return float(m["duration"])
    except Exception:
        pass
    if path.lower().endswith(".wav"):
        try:
            with wave.open(path, "rb") as w:
                return w.getnframes() / float(max(1, w.getframerate()))
        except Exception:
            pass
    return 0.0


def _resolve_cue_audio(cue_dir: str, ref_name: str) -> Optional[str]:
    cand = ref_name
    if not os.path.isabs(cand):
        cand = os.path.join(cue_dir, cand)
    cand = os.path.normpath(cand)
    if os.path.isfile(cand):
        return cand
    # 同名换后缀（如 CUE 写 album.wav，磁盘上是 album.flac / album.ape）
    base_dir = os.path.dirname(cand)
    stem = os.path.splitext(os.path.basename(cand))[0]
    if os.path.isdir(base_dir):
        try:
            by_stem = {}
            for fn in os.listdir(base_dir):
                fp = os.path.join(base_dir, fn)
                if os.path.isfile(fp) and os.path.splitext(fn)[1].lower() in AUDIO_EXTS:
                    by_stem.setdefault(os.path.splitext(fn)[0].lower(), []).append(fp)
            hits = by_stem.get(stem.lower())
            if hits:
                hits.sort(key=lambda p: (_FALLBACK_AUDIO_EXTS.index(os.path.splitext(p)[1].lower())
                                         if os.path.splitext(p)[1].lower() in _FALLBACK_AUDIO_EXTS else 99))
                return hits[0]
        except OSError:
            pass
    return None


def parse_cue(path: str) -> Dict[str, Any]:
    """解析 .cue 文本，返回原始结构（audio_files 列表 + tracks 列表）。"""
    with open(path, "rb") as _f:
        raw = _f.read(4 * 1024 * 1024 + 1)
    if len(raw) > 4 * 1024 * 1024:
        raise ValueError("CUE 文件过大")
    text = decode_cue_bytes(raw)
    album_title = ""
    album_performer = ""
    genre = ""
    date = ""
    disc_no = 1
    files: List[Dict[str, Any]] = []   # {"ref": str, "type": str}
    tracks: List[Dict[str, Any]] = []
    cur_file_idx = -1
    cur_track: Optional[Dict[str, Any]] = None
    cue_dir = os.path.dirname(os.path.abspath(path))

    for raw_ln in text.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        line = raw_ln.strip()
        if not line:
            continue
        cmd, rest = _strip_quotes_inplace(line)
        u = cmd.upper()
        if u == "REM":
            sub, rem = _strip_quotes_inplace(rest)
            su = sub.upper()
            if su == "GENRE" and not genre:
                genre = rem.strip()
            elif su == "DATE" and not date:
                date = rem.strip()
            elif su == "DISCNUMBER":
                try:
                    disc_no = max(1, int(rem.strip()))
                except ValueError:
                    pass
            continue
        if u == "FILE":
            fname, typ = _strip_quotes_inplace(rest)
            files.append({"ref": fname, "type": typ.strip().upper() or "WAVE"})
            cur_file_idx = len(files) - 1
            cur_track = None
        elif u == "TRACK":
            num_s, mode = _strip_quotes_inplace(rest)
            mode_u = mode.strip().upper()
            try:
                tno = int(num_s)
            except ValueError:
                cur_track = None
                continue
            if mode_u and mode_u != "AUDIO":
                # CD-DA 分轨里的数据轨跳过；cur_track=None 时后续 TITLE/INDEX 忽略
                cur_track = None
                continue
            cur_track = {
                "number": tno, "file_index": max(0, cur_file_idx),
                "title": "", "performer": "", "index01": None, "index00": None,
            }
            tracks.append(cur_track)
        elif u == "INDEX" and cur_track is not None:
            idx_s, ts = _strip_quotes_inplace(rest)
            try:
                ino = int(idx_s)
                sec = parse_cue_time(ts.split()[0] if ts else "")
            except (ValueError, IndexError):
                continue
            if ino == 0:
                cur_track["index00"] = sec
            elif ino == 1 and cur_track["index01"] is None:
                cur_track["index01"] = sec
        elif u == "TITLE":
            val, _ = _strip_quotes_inplace(rest)
            if cur_track is not None:
                cur_track["title"] = val
            else:
                album_title = val
        elif u == "PERFORMER":
            val, _ = _strip_quotes_inplace(rest)
            if cur_track is not None:
                cur_track["performer"] = val
            else:
                album_performer = val
        elif u == "SONGWRITER":
            continue

    out_tracks = [t for t in tracks if t.get("index01") is not None and t["file_index"] < len(files)]
    if not out_tracks:
        raise ValueError("CUE 中没有带 INDEX 01 的有效音轨")

    # 把 FILE 索引映射到磁盘真实音频路径（缺文件的音轨剔除，但同文件其余轨照常）
    resolved_files: Dict[int, Optional[str]] = {}
    for i, f in enumerate(files):
        resolved_files[i] = _resolve_cue_audio(cue_dir, f["ref"])
    usable: List[Dict[str, Any]] = []
    for t in out_tracks:
        rp = resolved_files.get(t["file_index"])
        if rp and os.path.isfile(rp):
            t2 = dict(t)
            t2["source_path"] = os.path.abspath(rp)
            usable.append(t2)
    if not usable:
        raise ValueError("CUE 引用的音频文件不在同一目录（或同名音频未找到）")

    # 按文件分组计算每轨结束点：同文件下一轨的 INDEX 01 就是本轨结束
    by_src: Dict[str, List[Dict[str, Any]]] = {}
    for t in usable:
        by_src.setdefault(t["source_path"], []).append(t)
    for sp_, grp in by_src.items():
        grp.sort(key=lambda x: (float(x["index01"]), int(x["number"])))
        for i, t in enumerate(grp):
            nxt = grp[i + 1] if i + 1 < len(grp) else None
            t["_end_sec"] = float(nxt["index01"]) if nxt else None

    dur_cache: Dict[str, float] = {}
    for sp_ in by_src:
        dur_cache[sp_] = _probe_audio_duration(sp_)

    tracks_out: List[Dict[str, Any]] = []
    base_cue = os.path.splitext(os.path.basename(path))[0]
    for t in sorted(usable, key=lambda x: (int(x["number"]), float(x["index01"]))):
        s0 = float(t["index01"])
        e0 = t["_end_sec"]
        file_dur = dur_cache.get(t["source_path"], 0.0)
        if e0 is None:
            e0 = file_dur if file_dur > s0 else 0.0
        seg_dur = (e0 - s0) if e0 > s0 else max(1.0, file_dur - s0)
        title = t["title"] or f"Track {int(t['number']):02d}"
        artist = t["performer"] or album_performer or "未知艺人"
        alb = album_title or base_cue
        tracks_out.append({
            "number": int(t["number"]),
            "disc_no": disc_no,
            "source_path": t["source_path"],
            "start_offset": round(s0, 6),
            "end_offset": round(float(e0), 6) if e0 > s0 else 0.0,
            "duration": round(seg_dur, 4),
            "title": title,
            "artist": artist,
            "album": alb,
            "album_artist": album_performer or artist,
            "genre": genre,
            "year": int(date[:4]) if date[:4].isdigit() else None,
        })
    return {
        "ok": True,
        "cue_path": os.path.abspath(path),
        "album": album_title or base_cue,
        "artist": album_performer,
        "tracks": tracks_out,
    }


def virtual_track_path(source_path: str, number: int) -> str:
    return f"{normalize_path(source_path)}#cue={int(number)}"
