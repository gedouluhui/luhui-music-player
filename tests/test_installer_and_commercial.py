# -*- coding: utf-8 -*-
"""安装脚本（Inno Setup）、一键安装构建脚本与商用许可审计工具回归。"""
from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from sp import __version__, api, db  # noqa: E402
import importlib.util  # noqa: E402


def _load_audit_module():
    spec = importlib.util.spec_from_file_location("audit_commercial_licenses",
                                                  ROOT / "tools/audit_commercial_licenses.py")
    mod = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(mod)
    return mod


class TestInstallerScript(unittest.TestCase):
    def setUp(self):
        self.iss = (ROOT / "packaging/installer.iss").read_text(encoding="utf-8")

    def test_version_matches_package_version(self):
        self.assertIn(f'#define AppVersion "{__version__}"', self.iss)

    def test_corresponding_source_offer_and_license_texts_shipped(self):
        for name in ("MPL-2.0.txt", "GPL-2.0.txt", "GPL-3.0.txt", "MIT.txt", "BSD-3-Clause.txt",
                     "Apache-2.0.txt", "Zlib.txt", "PSF-Python.txt"):
            f = ROOT / "licenses" / name
            self.assertTrue(f.is_file() and f.stat().st_size > 500, name)
        src = (ROOT / "SOURCE.txt").read_text(encoding="utf-8")
        self.assertIn("symphonia/0.5.5/download", src)
        self.assertIn("ffmpeg-7.1.tar.xz", src)
        self.assertIn("GyanD/codexffmpeg", src)
        ps1 = (ROOT / "packaging/build_portable.ps1").read_text(encoding="utf-8")
        self.assertIn('"SOURCE.txt"', ps1)
        self.assertIn('"licenses"', ps1)
        cargo = (ROOT / "native/salt-audio/Cargo.toml").read_text(encoding="utf-8")
        self.assertIn('panic = "unwind"', cargo)
        self.assertNotIn('panic = "abort"', cargo)

    def test_inno6_standard_syntax_and_bundled_chinese_language(self):
        # StrSplit 不是 ISPP 内建函数（ISCC 6.7.4 实测报 Undeclared identifier: StrSplit）
        self.assertNotIn("StrSplit", self.iss)
        self.assertIn("packaging\\lang\\ChineseSimplified.isl", self.iss)
        self.assertIn("compiler:Default.isl", self.iss)
        isl = ROOT / "packaging/lang/ChineseSimplified.isl"
        self.assertTrue(isl.is_file())
        raw = isl.read_bytes()
        self.assertTrue(raw.startswith(b"\xef\xbb\xbf"), "Inno UTF-8 .isl 必须带 BOM")
        text = raw.decode("utf-8-sig")
        self.assertIn("[LangOptions]", text)
        self.assertIn("LanguageID=$0804", text)
        # 每个音频/播放列表扩展名都在 Capabilities\FileAssociations 里显式登记
        for ext in (".flac", ".mp3", ".wav", ".m4a", ".aac", ".ogg", ".opus", ".ape", ".cue", ".m3u", ".m3u8"):
            self.assertIn(f'ValueName: "{ext}"; ValueData:', self.iss)

    def test_files_section_has_no_duplicate_targets(self):
        # 便携目录内已含 LICENSE/SOURCE.txt/licenses/，再单独从 RepoRoot 声明同目标会让 ISCC 报重复目标
        files_block = self.iss.split("[Files]")[1].split("[Icons]")[0]
        src_lines = [ln for ln in files_block.splitlines() if ln.strip().startswith("Source:")]
        self.assertEqual(len(src_lines), 1, src_lines)
        self.assertIn('"{#SourceDir}\*"', src_lines[0])

    def test_per_user_install_and_modern_associations_no_userchoice_hack(self):
        self.assertIn("PrivilegesRequired=lowest", self.iss)
        self.assertIn("DefaultDirName={localappdata}\\Programs\\LuHuiMusic", self.iss)
        self.assertIn("ChangesAssociations=yes", self.iss)
        self.assertIn("RegisteredApplications", self.iss)
        self.assertIn("OpenWithProgids", self.iss)
        self.assertIn("Capabilities\\FileAssociations", self.iss)
        # 去掉注释行再检查指令本身（注释里说明“不写 UserChoice”不应误判）
        code_lines = [ln for ln in self.iss.splitlines() if not ln.strip().startswith((";", "#"))]
        code = "\n".join(code_lines)
        # 不得篡改 Windows UserChoice 哈希
        self.assertNotIn("UserChoice", code)
        # 卸载绝不删除用户曲库数据目录（卸载删除段无自定义指令）
        self.assertNotIn("UninstallDelete", code)
        self.assertNotIn("SaltPlayerPro", code)

    def test_license_files_icon_and_extensions_wired(self):
        self.assertIn("LICENSE", self.iss)
        self.assertIn("THIRD_PARTY_NOTICES.md", self.iss)
        self.assertIn("app.ico", self.iss)
        self.assertTrue((ROOT / "app.ico").is_file())
        for ext in (".flac", ".mp3", ".m4a", ".ape", ".cue", ".m3u", ".m3u8"):
            self.assertIn(ext, self.iss, ext)
        self.assertIn("LuHuiMusic.Audio", self.iss)
        self.assertIn("LuHuiMusic.Playlist", self.iss)

    def test_build_installer_ps1_param_contracts_match_callee_scripts(self):
        bi = "\n".join(ln for ln in (ROOT / "packaging/build_installer.ps1").read_text(encoding="utf-8").splitlines()
                       if not ln.strip().startswith("#"))
        self.assertIn("CertificatePath", bi)
        self.assertIn("sign_package.ps1", bi)
        self.assertNotIn("Thumbprint", bi)
        self.assertNotIn("PackagePath", bi)
        # build_portable.ps1 参数核对
        bp = (ROOT / "packaging/build_portable.ps1").read_text(encoding="utf-8")
        for p in ("Version", "PythonDir", "OutputRoot", "Dotnet"):
            self.assertIn(f"${p}", bp)


class TestCommercialLicenseAudit(unittest.TestCase):
    def setUp(self):
        self.mod = _load_audit_module()
        self.tmp = tempfile.TemporaryDirectory()
        stage = Path(self.tmp.name)
        md = stage / "backend/python/Lib/site-packages"
        (md / "mutagen-1.48.1.dist-info").mkdir(parents=True)
        (md / "mutagen-1.48.1.dist-info/METADATA").write_text(
            "Metadata-Version: 2.1\nName: mutagen\nVersion: 1.48.1\nLicense: GPL-2.0-or-later\n", encoding="utf-8")
        (md / "numpy-2.0.0.dist-info").mkdir(parents=True)
        (md / "numpy-2.0.0.dist-info/METADATA").write_text(
            "Metadata-Version: 2.1\nName: numpy\nVersion: 2.0.0\nLicense-Expression: BSD-3-Clause\n", encoding="utf-8")
        self.stage = stage

    def tearDown(self):
        self.tmp.cleanup()

    def _fake_run(self, cfg_text):
        def run(cmd, **kw):
            m = mock.Mock()
            m.stdout = cfg_text
            return m
        return run

    def test_detects_mutagen_gpl_and_ffmpeg_gpl_blocking_closed_source(self):
        ff_dir = self.stage / "backend/python/Lib/site-packages/imageio_ffmpeg/binaries"
        ff_dir.mkdir(parents=True)
        (ff_dir / "ffmpeg-win-x86_64-v7.1.exe").write_bytes(b"dummy")
        with mock.patch.object(self.mod.subprocess, "run",
                               side_effect=self._fake_run(
                                   "ffmpeg version 7.1\nconfiguration: --enable-gpl --enable-version3 --enable-libx264\n")):
            rep = self.mod.audit(self.stage)
        self.assertTrue(rep["gpl_ffmpeg"])
        self.assertTrue(any("mutagen" in x for x in rep["gpl_python_deps"]))
        self.assertFalse(rep["closed_source_ready"])
        self.assertTrue(rep["gplv3_commercial_sale_ok"])
        md = self.mod.to_markdown(rep)
        self.assertIn("mutagen", md)
        self.assertIn("GPLv3", md)

    def test_lgpl_ffmpeg_without_gpl_flag_and_permissive_deps_allow_clean_report(self):
        ff_dir = self.stage / "backend/python/Lib/site-packages/imageio_ffmpeg/binaries"
        ff_dir.mkdir(parents=True)
        (ff_dir / "ffmpeg-win-x86_64-v7.1.exe").write_bytes(b"dummy")
        # 去掉 mutagen，只留 BSD numpy + --disable-gpl 的 ffmpeg
        import shutil
        shutil.rmtree(self.stage / "backend/python/Lib/site-packages/mutagen-1.48.1.dist-info")
        with mock.patch.object(self.mod.subprocess, "run",
                               side_effect=self._fake_run(
                                   "ffmpeg version 7.1\nconfiguration: --disable-gpl --enable-libmp3lame\n")):
            rep = self.mod.audit(self.stage)
        self.assertFalse(rep["gpl_ffmpeg"])
        self.assertEqual(rep["gpl_python_deps"], [])
        # 只剩项目自身授权决策一项
        self.assertEqual(len(rep["closed_source_blockers"]), 1)

    def test_scipy_style_multiline_body_with_bundled_gpl_note_not_misclassified(self):
        # SciPy 的 License 字段含 libgfortran「GPL-3.0 WITH GCC-exception」合集正文，但分类器是 BSD
        spdir = self.stage / "backend/python/Lib/site-packages/scipy-1.17.0.dist-info"
        spdir.mkdir(parents=True)
        body = ("Copyright (c) 2001-2002 Enthought, Inc. ...\n"
                "License: BSD-3-Clause\n"
                " bundled libgfortran License: GPL-3.0-or-later WITH GCC-exception-3.1 ...\n")
        (spdir / "METADATA").write_text(
            "Metadata-Version: 2.1\nName: scipy\nVersion: 1.17.0\nLicense: " + body +
            "Classifier: License :: OSI Approved :: BSD License\n", encoding="utf-8")
        rows = self.mod.scan_python_packages(self.stage / "backend/python/Lib/site-packages")
        sc = [r for r in rows if r["name"] == "scipy"][0]
        self.assertEqual(sc["category"], "permissive_or_notice", sc)
        self.assertEqual(sc["license"], "OSI Approved :: BSD License")
        self.assertEqual(self.mod._classify_lic("GPL-2.0-or-later"), "gpl")
        self.assertEqual(self.mod._classify_lic("Apache-2.0 OR MIT"), "permissive_or_notice")

    def test_strict_cli_exit_code_2_on_blockers_and_0_when_clear(self):
        fake_blocked = {
            "stage": "x", "project_license": "GPL-3.0-only", "python_packages": [], "rust_crates": [],
            "ffmpeg": {}, "gpl_ffmpeg": False, "gpl_python_deps": [], "gplv3_commercial_sale_ok": True,
            "closed_source_ready": False, "closed_source_blockers": ["b"],
        }
        with mock.patch.object(self.mod, "audit", return_value=fake_blocked), \
             mock.patch.object(sys, "argv", ["audit", str(self.stage), "--strict-closed-source"]), \
             mock.patch("builtins.print"):
            self.assertEqual(self.mod.main(), 2)
        fake_blocked["closed_source_ready"] = True
        fake_blocked["closed_source_blockers"] = []
        with mock.patch.object(self.mod, "audit", return_value=fake_blocked), \
             mock.patch.object(sys, "argv", ["audit", str(self.stage), "--strict-closed-source"]), \
             mock.patch("builtins.print"):
            self.assertEqual(self.mod.main(), 0)


class TestOpenLocalPlaylistFile(unittest.TestCase):
    def test_m3u_open_plays_matched_without_creating_saved_playlist(self):
        with tempfile.TemporaryDirectory() as tmp:
            env = mock.patch.dict(os.environ, {"SALTPLAYER_DATA": os.path.join(tmp, "data")})
            env.start()
            try:
                if db._CONN is not None:
                    db._CONN.close()
                db._CONN = None
                db.conn()
                p = os.path.join(tmp, "a.flac")
                Path(p).write_bytes(b"x")
                tid = db.upsert_track({"path": p, "title": "A", "artist": "X", "duration": 10.0, "fmt": "flac"})
                pl_before = len(db.list_playlists())
                m3u = os.path.join(tmp, "play.m3u8")
                Path(m3u).write_text(f"#EXTM3U\n#EXTINF:10,X - A\n{p}\n", encoding="utf-8-sig")
                h = api.Handler.__new__(api.Handler)
                r = h._open_files({"paths": [m3u]})
                self.assertTrue(r["ok"], r)
                self.assertEqual(r["count"], 1)
                self.assertEqual(r["tracks"][0]["id"], tid)
                self.assertEqual(len(db.list_playlists()), pl_before, "open_files must not create saved playlists")
            finally:
                if db._CONN is not None:
                    db._CONN.close()
                    db._CONN = None
                env.stop()


if __name__ == "__main__":
    unittest.main()
