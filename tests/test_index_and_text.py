"""Regression tests for pinyin indexing and legacy lyric decoding."""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from sp import lyrics, textidx  # noqa: E402


class TestPinyinInitial(unittest.TestCase):
    def test_chinese_and_ascii_initial(self):
        self.assertEqual(textidx.pinyin_initial("晴天"), "Q")
        self.assertEqual(textidx.pinyin_initial("告白气球"), "G")
        self.assertEqual(textidx.pinyin_initial("  江南"), "J")
        self.assertEqual(textidx.pinyin_initial("hello"), "H")

    def test_leading_punctuation_is_ignored_but_digits_stay_in_hash(self):
        self.assertEqual(textidx.pinyin_initial("《晴天》"), "Q")
        self.assertEqual(textidx.pinyin_initial("（伴奏）晴天"), "B")
        self.assertEqual(textidx.pinyin_initial("  “稻香”"), "D")
        self.assertEqual(textidx.pinyin_initial("1989"), "#")
        self.assertEqual(textidx.pinyin_initial("★星"), "#")
        self.assertEqual(textidx.pinyin_initial("《》"), "#")


class TestLyricByteDecoding(unittest.TestCase):
    def test_utf8_and_utf16_bom(self):
        text = "[00:01.00]你好\n"
        self.assertEqual(lyrics.decode_bytes(text.encode("utf-8")), text)
        self.assertEqual(lyrics.decode_bytes(text.encode("utf-16")), text)

    def test_traditional_chinese_big5_is_not_misread_as_gb18030(self):
        text = "告白氣球 周杰倫 這是一首好聽的歌"
        self.assertEqual(lyrics.decode_bytes(text.encode("big5")), text)

    def test_simplified_chinese_gbk_stays_gb18030(self):
        text = "告白气球 周杰伦 这是一首好听的歌"
        self.assertEqual(lyrics.decode_bytes(text.encode("gbk")), text)

    def test_japanese_shift_jis_is_not_misread_as_gb18030(self):
        text = "君の名は 夢灯籠 前前前世 君の名前は"
        self.assertEqual(lyrics.decode_bytes(text.encode("shift_jis")), text)

    def test_plain_latin_western_text(self):
        self.assertEqual(lyrics.decode_bytes("hello café".encode("utf-8")), "hello café")


if __name__ == "__main__":
    unittest.main()
