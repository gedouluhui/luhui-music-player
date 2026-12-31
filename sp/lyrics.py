"""LRC lyric parsing: multi-timestamp lines, [offset:], bilingual pairing.

Output is a normalised structure the UI can render directly:
    {"lines": [{"t": 12.34, "text": "...", "trans": "..."}], "meta": {...}, "plain": bool}
"""
from __future__ import annotations

import re
from typing import Any, Dict, List, Optional

TIME_TAG = re.compile(r"\[(\d{1,3}):(\d{1,2})(?:[.:](\d{1,3}))?\]")
META_TAG = re.compile(r"^\[([a-zA-Z#][a-zA-Z0-9_#@]{0,7}):(.*)\]\s*$")
CRLF = re.compile(r"\r\n?")
WORD_TS = re.compile(r"<\d{1,3}:\d{1,2}(?:\.\d{1,3})?>")  # per-word karaoke tags

ENCODINGS = ("utf-8-sig", "utf-8", "gb18030", "big5", "shift_jis", "utf-16", "latin-1")

# gb18030 几乎能「成功」解码任意双字节文本（Big5/Shift_JIS 也是），而 Python 不会报错，
# 于是传统中文歌词会被当成简体乱码、日文会被当成古怪汉字——旧实现按固定顺序先试
# gb18030，所有 Big5 歌词都中招。这里对每个严格解码成功的候选做可读性打分：
# 常用汉字/假名/ASCII 加分，私用区/兼容区/控制符/替换符扣分，高分者胜。
_COMMON_CJK = set(
    "的一是不了在人有我他這这个們中來来上大為为和國国地到以說说時时要就出會会可也你對对"
    "生能而子那得於于著着下自之年過过發发後后作裡里用道行所然家種种事成方多經经麼么去法"
    "學学如都同現现當当沒没動动面起看定天分還还進进好小部其些主樣样理心她本前開开但因只"
    "從从想實实日軍军者意無无力與与長长把機机十民第公此已工使情明性知全三又關关點点正業"
    "业外將将兩两高間间由問问很最重並并物手應应戰战向頭头文體体政美相見见被利什二等產产"
    "或新己制身果加西斯月話话合回特代內内信表化老給给世位次度門门任常先海通教兒儿原東东"
    "聲声提立及比員员解水名真論论處处走義义各入几口認认條条平系氣气題题活爾尔更別别打女"
    "變变四神總总何電电數数安少報报才結结反受目太量再感建務务做接必場场件計计管期市直德"
    "資资命山金指克許许統统區区保至隊队形社便空決决治展馬马科司五基眼書书非則则聽听白卻"
    "界達达光放強强即像難难且權权思王象完設设式色路記记南品住告類类求據据程北邊边死張张"
    "該该交規规萬万取拉格望覺觉術术領领共確确傳传師师觀观清今切院讓让識识候帶带導导爭争"
    "運运笑飛飞風风步改收根幹干造言聯联持組组每濟济車车親亲極极林服快辦办議议往元英士證"
    "证近失轉转夫令準准布始怎呢存未遠远叫台單单影具羅罗字愛爱擊击流備备兵連连調调深商算"
    "質质團团集百需價价花黨党華华城石級级整府離离況况請请網网常夢梦君名気氣声歌詞词曲樂"
    "乐夜晚星雲云雨雪風花火月日春秋冬夏山水海天心情戀恋愛爱"
)
_PUNCT = set("，。！？、；：\"'“”‘’（）《》〈〉【】「」『』—…·～")

CJK = re.compile(r"[\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uac00-\ud7af]")


def _plausibility(text: str) -> float:
    if not text:
        return -1e9
    score = 0.0
    for ch in text:
        o = ord(ch)
        if ch in "\r\n\t":
            continue
        if o < 0x20 or o == 0x7F:
            score -= 4.0
        elif o < 0x80:
            score += 1.0
        elif ch in _COMMON_CJK:
            score += 3.0
        elif ch in _PUNCT:
            score += 1.5
        elif 0x4E00 <= o <= 0x9FFF:
            score += 0.8
        elif 0x3040 <= o <= 0x30FF:
            score += 2.0
        elif 0xAC00 <= o <= 0xD7AF:
            score -= 1.0
        else:
            score -= 2.5
    score -= text.count("\ufffd") * 20.0
    return score / max(1, len(text))


def decode_bytes(raw: bytes) -> str:
    # BOM 清晰的先按 BOM 走，避免把 UTF-16 的字节喂给 CJK 启发式。
    if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
        try:
            return raw.decode("utf-16")
        except UnicodeDecodeError:
            pass
    for enc in ("utf-8-sig", "utf-8"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    # 无 BOM 的 UTF-16：ASCII 字符多时每字节夹一个 NUL，按 NUL 密度识别。
    if len(raw) >= 4 and len(raw) % 2 == 0 and raw.count(b"\x00") * 5 >= len(raw):
        for enc in ("utf-16-le", "utf-16-be"):
            try:
                txt = raw.decode(enc)
            except UnicodeDecodeError:
                continue
            if _plausibility(txt) > 0.5:
                return txt
    best: Optional[tuple[float, str]] = None
    for enc in ("gb18030", "big5", "shift_jis"):
        try:
            txt = raw.decode(enc)
        except UnicodeDecodeError:
            continue
        score = _plausibility(txt)
        if best is None or score > best[0]:
            best = (score, txt)
    if best is not None:
        return best[1]
    return raw.decode("latin-1")


def read_text(path: str) -> str:
    with open(path, "rb") as f:
        raw = f.read(2_000_000)
    # decode first: CRLF is a *str* pattern, so it must never touch bytes
    txt = decode_bytes(raw)
    return CRLF.sub("\n", txt).replace("\x00", "")


def parse(text: str) -> Dict[str, Any]:
    """Parse an LRC (or plain-text) blob."""
    if not text or not text.strip():
        return {"lines": [], "meta": {}, "plain": False}

    meta: Dict[str, str] = {}
    offset_ms = 0.0
    entries: List[tuple[float, str]] = []
    saw_time = False

    for raw_line in text.split("\n"):
        line = raw_line.strip()
        if not line:
            continue
        times = TIME_TAG.findall(line)
        stripped_tags = TIME_TAG.sub("", line)
        if not times:
            m = META_TAG.match(line)
            if m:
                key, val = m.group(1).lower(), m.group(2).strip()
                if key == "offset":
                    try:
                        offset_ms = float(re.sub(r"[^\d.\-+]", "", val) or 0)
                    except Exception:
                        offset_ms = 0.0
                else:
                    meta.setdefault(key, val)
                continue
            if WORD_TS.search(line):
                continue
            # Untimed line: keep as a static block only if nothing timed was found
            if not saw_time:
                entries.append((-1.0, line))
            continue
        saw_time = True
        body = WORD_TS.sub("", stripped_tags).strip()
        if not body:
            continue
        for mm, ss, frac in times:
            s_int = int(ss)
            if int(mm) < 0 or s_int > 59:  # '[99:99]' style garbage: skip rather than land at 6039s
                continue
            t = int(mm) * 60 + s_int + (int((frac or "0").ljust(3, "0")[:3]) / 1000.0)
            entries.append((t, body))

    if not saw_time:
        return {"lines": [], "meta": meta, "plain": True, "text": "\n".join(t for _, t in entries)}

    offset = -offset_ms / 1000.0  # LRC offset shifts lyrics *earlier* when positive
    entries.sort(key=lambda e: e[0])

    # merge duplicate timestamps into primary + translation
    buckets: Dict[float, List[str]] = {}
    order: List[float] = []
    for t, body in entries:
        key = round(t + offset, 3)
        if key not in buckets:
            buckets[key] = []
            order.append(key)
        if body not in buckets[key]:
            buckets[key].append(body)

    lines: List[Dict[str, Any]] = []
    for key in sorted(order):
        texts = [b for b in buckets[key] if b]
        if not texts:
            continue
        primary = texts[0]
        trans = texts[1] if len(texts) > 1 else ""
        lines.append({"t": key, "text": primary, "trans": trans})

    # Pair "A" then near-in-time "B" written in a different script as bilingual.
    i = 0
    while i < len(lines) - 1:
        cur, nxt = lines[i], lines[i + 1]
        if (
            not cur["trans"]
            and 0.05 <= nxt["t"] - cur["t"] <= 1.2
            and bool(CJK.search(cur["text"])) != bool(CJK.search(nxt["text"]))
        ):
            cur["trans"] = nxt["text"]
            lines.pop(i + 1)
        else:
            i += 1

    return {"lines": lines, "meta": meta, "plain": False}


def find_line(lines: List[Dict[str, Any]], t: float) -> int:
    """Index of the active lyric line at time *t* (bisect)."""
    if not lines:
        return -1
    lo, hi = 0, len(lines)
    while lo < hi:
        mid = (lo + hi) // 2
        if lines[mid]["t"] <= t:
            lo = mid + 1
        else:
            hi = mid
    return lo - 1


def to_lrc(lines: List[Dict[str, Any]], meta: Optional[Dict[str, str]] = None) -> str:
    out = []
    for k, v in (meta or {}).items():
        if v:
            out.append(f"[{k}:{v}]")
    for ln in lines:
        t = max(0.0, ln["t"])
        stamp = f"[{int(t // 60):02d}:{t % 60:05.2f}]"
        out.append(f"{stamp}{ln['text']}")
        if ln.get("trans"):
            out.append(f"{stamp}{ln['trans']}")
    return "\n".join(out) + "\n"


def strip_lrc(text: str) -> str:
    """Plain display text from an LRC/USLT blob (for the 'no timing' panel)."""
    parsed = parse(text)
    if parsed.get("plain"):
        return parsed.get("text", "")
    return "\n".join(ln["text"] for ln in parsed["lines"])
