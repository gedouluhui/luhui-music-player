"""Cold-start boundary: opening the native shell must not load the audio stack."""
from __future__ import annotations

import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
HEAVY_MODULES = (
    "numpy",
    "scipy",
    "PIL",
    "mutagen",
    "pyaudiowpatch",
    "imageio_ffmpeg",
)
AUDIO_MODULES = ("numpy", "scipy", "pyaudiowpatch", "imageio_ffmpeg")


class TestStartupImports(unittest.TestCase):
    def test_native_launcher_import_does_not_load_audio_or_scanning_stack(self):
        script = """
import sys
sys.path.insert(0, sys.argv[1])
import sp.app
heavy = {name for name in sys.modules if name.split('.')[0] in %r}
if heavy:
    raise SystemExit('eager heavy imports: ' + ', '.join(sorted(heavy)))
""" % (HEAVY_MODULES,)
        with tempfile.TemporaryDirectory(prefix="salt-startup-import-") as data:
            env = os.environ.copy()
            env["SALTPLAYER_DATA"] = data
            env["PYTHONIOENCODING"] = "utf-8"
            result = subprocess.run(
                [sys.executable, "-c", script, str(ROOT)],
                cwd=ROOT,
                env=env,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=30,
            )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_bootstrap_health_check_does_not_load_audio_or_scanning_stack(self):
        script = """
import json
import sys
import urllib.request
sys.path.insert(0, sys.argv[1])
from sp import api, db

db.conn()
server = api.Server(0)
url = server.start()
try:
    request = urllib.request.Request(
        url + '/api/bootstrap',
        headers={'X-Salt-Token': server.api_token},
    )
    with urllib.request.urlopen(request, timeout=5) as response:
        payload = json.load(response)
    if not payload.get('ok'):
        raise SystemExit('bootstrap failed: ' + repr(payload))
finally:
    server.stop()

heavy = {name for name in sys.modules if name.split('.')[0] in %r}
if heavy:
    raise SystemExit('bootstrap loaded heavy imports: ' + ', '.join(sorted(heavy)))
""" % (HEAVY_MODULES,)
        with tempfile.TemporaryDirectory(prefix="salt-startup-health-") as data:
            env = os.environ.copy()
            env["SALTPLAYER_DATA"] = data
            env["PYTHONIOENCODING"] = "utf-8"
            result = subprocess.run(
                [sys.executable, "-c", script, str(ROOT)],
                cwd=ROOT,
                env=env,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=30,
            )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_audio_warmup_loads_audio_stack_only_when_called(self):
        script = """
import sys
sys.path.insert(0, sys.argv[1])
import sp.app
heavy = {name for name in sys.modules if name.split('.')[0] in %r}
if heavy:
    raise SystemExit('startup loaded heavy imports: ' + ', '.join(sorted(heavy)))
if not sp.app.warm_audio_stack():
    raise SystemExit('audio warmup failed')
missing = [name for name in %r if name not in sys.modules]
if missing:
    raise SystemExit('audio warmup missing: ' + ', '.join(missing))
""" % (HEAVY_MODULES, AUDIO_MODULES)
        with tempfile.TemporaryDirectory(prefix="salt-audio-warm-") as data:
            env = os.environ.copy()
            env["SALTPLAYER_DATA"] = data
            env["PYTHONIOENCODING"] = "utf-8"
            result = subprocess.run(
                [sys.executable, "-c", script, str(ROOT)],
                cwd=ROOT,
                env=env,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=30,
            )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_native_server_starts_background_audio_warmup(self):
        from sp import app

        server = mock.Mock(port=12345)
        server.start.return_value = "http://127.0.0.1:12345/"
        with mock.patch.dict(os.environ, {"SALTPLAYER_NATIVE_SHELL": "1"}), \
             mock.patch.object(app.db, "conn"), \
             mock.patch.object(app.api, "Server", return_value=server), \
             mock.patch.object(app.threading, "Thread") as thread, \
             mock.patch.object(app.time, "sleep", side_effect=KeyboardInterrupt), \
             mock.patch("builtins.print"):
            self.assertEqual(app.run_server_only(print_url=False, port=0), 0)
        thread.assert_called_once_with(
            target=app.warm_audio_stack, name="audio-warm", daemon=True)
        thread.return_value.start.assert_called_once_with()
        server.stop.assert_called_once_with()

    def test_scanner_cover_trim_wrapper_preserves_signature_and_result(self):
        from sp import metadata, scanner

        expected = {"files": 3, "bytes": 10, "removed": 1, "freed": 4}
        with mock.patch.object(metadata, "cover_cache_trim", return_value=expected) as trim:
            self.assertIs(scanner.cover_cache_trim(123), expected)
        trim.assert_called_once_with(123)

    def test_lazy_proxy_forwards_attribute_patches_to_real_module(self):
        from sp import playback
        from sp.lazy_module import LazyModule

        proxy = LazyModule("sp.playback")
        with mock.patch.object(proxy, "RATE_MIN", 0.75):
            self.assertEqual(playback.RATE_MIN, 0.75)
        self.assertEqual(playback.RATE_MIN, 0.5)


if __name__ == "__main__":
    unittest.main()
