"""Update package hash and production signature policy."""
from __future__ import annotations

import base64
import hashlib
import importlib.util
import json
import os
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]

# Disposable test-only RSA key. Production pins its own public key; no private key is shipped.
_TEST_N = int(
    "9f93deec7b264c2d134db92be35b6c869fa29047ba2f2d0ed391aed6faa378e58b4a8b6bd306b3e9a92adc06c4b97"
    "2b21cbb26bdb7b26d1fa258ba01d5749ccf8d9134b10d6d5167759107ebc83da7f1eecb173525ef17d4ca37489376"
    "4c9fad7aa2a5bde37d2b0dbf27cfb62740a7183b11d019264ecf57e4a93adfe471f054f5584e1813d1095f23cc1"
    "f5abd292f2409242708f02b9234636e1dc1616256901552ad4a50618b74b586fb6fc9a8d512da36b3f343b36b013b"
    "b20a7be21f8b80dfda573f2f3c21a4b164441014e50ee799b55bb60738c21ee1cd6fd060256637c09f6526f50201e"
    "6136b9c0f0f77a9e0d5c06dae38fab5709f2a4960f1479f95", 16)
_TEST_D = int(
    "108d781c3391ff68d58dc45d6711fea9e0392e9a2217eea6910f95813b3265c1f9b6dbcb6d724e8b383ef7dfc3dc3"
    "0a7850f6caf5534aed90f3000eb5bc6e2d52cac19391c59708e38c5b87a9ea4b69d03d6112c34291ee1b5b0125929"
    "763d41f36c97a0a0ce44ff020b1122a5e3b0f1747f1e84dd5263738c867952ec115d8a687d93b85d9cf4a5caa1e0"
    "69e269ea48c2b81c9ca00163279b232c562e057d76fb75d666e3dd20a6fa613f44f9dde8d16e89deb0494c0972524"
    "b0d2cb657114e9c8404aa86f6ba343056f91192c0e0caaef561e83cf06f7bb8a9fe63e69e15cdf49e2678a02972f8"
    "e2069a0e61b5b0ed043cc27776efc48dcd91a546da800881", 16)


def _der_length(length: int) -> bytes:
    if length < 128:
        return bytes([length])
    raw = length.to_bytes((length.bit_length() + 7) // 8, "big")
    return bytes([0x80 | len(raw)]) + raw


def _der(tag: int, value: bytes) -> bytes:
    return bytes([tag]) + _der_length(len(value)) + value


def _test_public_pem() -> str:
    number = _TEST_N.to_bytes((_TEST_N.bit_length() + 7) // 8, "big")
    rsa = _der(0x30, _der(0x02, number) + _der(0x02, (65537).to_bytes(3, "big")))
    algorithm = bytes.fromhex("300d06092a864886f70d0101010500")
    spki = _der(0x30, algorithm + _der(0x03, b"\x00" + rsa))
    encoded = base64.b64encode(spki).decode("ascii")
    return "-----BEGIN PUBLIC KEY-----\n" + "\n".join(
        encoded[i:i + 64] for i in range(0, len(encoded), 64)) + "\n-----END PUBLIC KEY-----\n"


def _test_release_signature(payload: bytes) -> bytes:
    digest_info = bytes.fromhex("3031300d060960864801650304020105000420") + hashlib.sha256(payload).digest()
    size = (_TEST_N.bit_length() + 7) // 8
    encoded = b"\x00\x01" + b"\xff" * (size - len(digest_info) - 3) + b"\x00" + digest_info
    return pow(int.from_bytes(encoded, "big"), _TEST_D, _TEST_N).to_bytes(size, "big")

sys.path.insert(0, str(ROOT))
with tempfile.TemporaryDirectory(prefix="salt-update-import-") as folder:
    with mock.patch.dict(os.environ, {"SALTPLAYER_DATA": folder}):
        from sp import release, update


PORTABLE_SPEC = importlib.util.spec_from_file_location(
    "verify_portable", ROOT / "packaging" / "verify_portable.py")
PORTABLE = importlib.util.module_from_spec(PORTABLE_SPEC)
PORTABLE_SPEC.loader.exec_module(PORTABLE)


def _portable_zip(folder: Path, marker: bytes = b"new") -> Path:
    stage = folder / "stage"
    stage.mkdir()
    files = {
        "LuHuiMusic.exe": marker, "LuHuiMusic.dll": b"dll",
        "LuHuiMusic.deps.json": b"{}", "LuHuiMusic.runtimeconfig.json": b"{}",
        "LICENSE": b"license", "THIRD_PARTY_NOTICES.md": b"notices",
        "backend/salt_player.py": b"pass", "backend/sp/api.py": b"pass",
        "backend/sp/audioplay.py": b"pass", "backend/sp/bin/salt_audio.dll": b"rust",
        "backend/web/index.html": b"html",
        "backend/python/python.exe": b"python", "backend/python/python312._pth": b"import site",
        "backend/requirements.lock": b"numpy==1",
    }
    for name, data in files.items():
        path = stage / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
    PORTABLE.create_manifest(stage)
    package = folder / "portable.zip"
    PORTABLE.create_zip(stage, package)
    return package


class TestUpdate(unittest.TestCase):
    def test_tampered_package_is_rejected(self):
        with tempfile.TemporaryDirectory(prefix="salt-update-") as folder:
            package = Path(folder) / "app.zip"
            package.write_bytes(b"good")
            expected = hashlib.sha256(b"good").hexdigest()
            self.assertTrue(update.verify_package(package, expected, allow_unsigned=True))
            package.write_bytes(b"evil")
            self.assertFalse(update.verify_package(package, expected, allow_unsigned=True))

    def test_unsigned_zip_is_rejected_for_production(self):
        with tempfile.TemporaryDirectory(prefix="salt-update-") as folder:
            package = Path(folder) / "app.zip"
            package.write_bytes(b"good")
            expected = hashlib.sha256(b"good").hexdigest()
            self.assertFalse(update.verify_package(package, expected, allow_unsigned=False))

    def test_update_manifest_requires_matching_hash_and_pinned_publisher(self):
        with tempfile.TemporaryDirectory(prefix="salt-update-manifest-") as folder:
            package = Path(folder) / "app.exe"
            package.write_bytes(b"good")
            digest = hashlib.sha256(b"good").hexdigest()
            manifest = {"schema": "luhui-update-1", "version": "1.1.1",
                        "package": package.name, "sha256": digest,
                        "publisher_thumbprint": "ABC"}
            with mock.patch.object(update, "_authenticode_info", return_value=(True, "abc")):
                self.assertTrue(update.verify_package(
                    package, digest, publisher_thumbprint="ABC", manifest=manifest))
                self.assertFalse(update.verify_package(
                    package, digest, publisher_thumbprint="DEF", manifest=manifest))
            bad = dict(manifest, sha256="0" * 64)
            self.assertFalse(update.verify_package(
                package, digest, publisher_thumbprint="ABC", manifest=bad))

    def test_signed_release_manifest_authenticates_portable_zip(self):
        with tempfile.TemporaryDirectory(prefix="salt-update-release-") as folder:
            package = Path(folder) / "app.zip"
            package.write_bytes(b"portable package")
            digest = hashlib.sha256(package.read_bytes()).hexdigest()
            manifest = {"schema": "luhui-release-1", "version": "1.1.1",
                        "package": package.name, "sha256": digest,
                        "publisher": "LuHui Release", "key_id": release.key_id(_TEST_N, 65537)}
            manifest["signature"] = base64.b64encode(
                _test_release_signature(release.canonical_manifest(manifest))).decode("ascii")
            with mock.patch.dict(os.environ, {"SALTPLAYER_RELEASE_PUBLIC_KEY": _test_public_pem()}):
                self.assertTrue(update.verify_package(package, digest, manifest=manifest))
                tampered = dict(manifest, version="1.1.2")
                self.assertFalse(update.verify_package(package, digest, manifest=tampered))
            with mock.patch.dict(os.environ, {"SALTPLAYER_RELEASE_PUBLIC_KEY": "1:3"}):
                self.assertFalse(update.verify_package(package, digest, manifest=manifest))

    def test_portable_apply_swaps_directory_and_keeps_rollback(self):
        with tempfile.TemporaryDirectory(prefix="salt-update-apply-") as folder:
            root = Path(folder)
            package = _portable_zip(root)
            install = root / "install"
            install.mkdir()
            (install / "old.txt").write_bytes(b"old")
            digest = hashlib.sha256(package.read_bytes()).hexdigest()
            result = update.apply_portable_update(
                package, install, digest, allow_unsigned=True)
            self.assertTrue(result["ok"])
            self.assertEqual((install / "LuHuiMusic.exe").read_bytes(), b"new")
            self.assertFalse((install / "old.txt").exists())
            backups = list(root.glob("install.rollback-*"))
            self.assertEqual(len(backups), 1)
            self.assertEqual((backups[0] / "old.txt").read_bytes(), b"old")

    def test_prepare_update_writes_helper_job_without_touching_running_install(self):
        with tempfile.TemporaryDirectory(prefix="salt-update-prepare-") as folder:
            root = Path(folder)
            package = _portable_zip(root)
            install = root / "install"
            install.mkdir()
            (install / "old.txt").write_bytes(b"old")
            digest = hashlib.sha256(package.read_bytes()).hexdigest()
            with mock.patch.dict(os.environ, {"SALTPLAYER_DATA": str(root / "data")}):
                result = update.prepare_update(package, install, digest, parent_pid=1234,
                                               allow_unsigned=True)
            self.assertTrue(result["ok"])
            job = json.loads(Path(result["job_path"]).read_text(encoding="utf-8"))
            self.assertEqual(job["parent_pid"], 1234)
            self.assertEqual(job["install_dir"], str(install.resolve()))
            self.assertEqual((install / "old.txt").read_bytes(), b"old")
            self.assertFalse((install / "LuHuiMusic.exe").exists())

    def test_portable_apply_failure_restores_original_directory(self):
        with tempfile.TemporaryDirectory(prefix="salt-update-rollback-") as folder:
            root = Path(folder)
            package = _portable_zip(root)
            install = root / "install"
            install.mkdir()
            (install / "old.txt").write_bytes(b"old")
            digest = hashlib.sha256(package.read_bytes()).hexdigest()
            real_replace = update.os.replace
            calls = 0

            def fail_second(src, dst):
                nonlocal calls
                calls += 1
                if calls == 2:
                    raise OSError("injected swap failure")
                return real_replace(src, dst)

            with mock.patch.object(update.os, "replace", side_effect=fail_second):
                result = update.apply_portable_update(
                    package, install, digest, allow_unsigned=True)
            self.assertFalse(result["ok"])
            self.assertEqual((install / "old.txt").read_bytes(), b"old")
            self.assertFalse((install / "LuHuiMusic.exe").exists())


if __name__ == "__main__":
    unittest.main()
