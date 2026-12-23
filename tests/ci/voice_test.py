# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Test both voice engines without contacting a speech service or installing packages."""
import asyncio
from hashlib import sha256
from io import BytesIO
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "h-app"))
import h_agent_voice as voice


class VoiceTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        env = patch.dict(os.environ, {"XDG_DATA_HOME": tmp.name})
        env.start()
        self.addCleanup(env.stop)
        self.target = voice.directory()

    def test_excerpt_only_affects_audio(self):
        self.assertEqual(voice.spoken_text("R1\n   area  10"), "R1 area 10")
        for length in (600, 601, 2999, 3000):
            self.assertEqual(voice.spoken_text("ç" * length), "ç" * length)
        self.assertEqual(voice.spoken_text("水\n\t" * 1500), ("水 " * 1500).strip())

    def test_excerpt_stops_at_the_last_complete_word(self):
        reminder = ". The rest is in the text reply."
        exact = "hello " * 499 + "router"
        self.assertEqual(len(exact), 3000)
        self.assertEqual(voice.spoken_text(exact + " more"), exact + reminder)
        self.assertEqual(voice.spoken_text(exact + "s"), "hello " * 498 + "hello" + reminder)
        self.assertEqual(voice.spoken_text("🌊" * 3001), "🌊" * 3000 + reminder)

    @staticmethod
    def fake_run(args, **kwargs):
        if "pip" in args:
            Path(args[args.index("--target") + 1]).mkdir()
        return subprocess.CompletedProcess(args, 0, stdout=b"OggS---OpusHead")

    def test_only_publish_validated_bundle_and_reuse_offline(self):
        files = {name: sha256(b"model").hexdigest() for name in voice.FILES}
        with patch.object(voice, "FILES", files), \
                patch.object(voice, "urlopen", side_effect=lambda *a, **k: BytesIO(b"model")) as download, \
                patch.object(voice.subprocess, "run", side_effect=self.fake_run) as run:
            voice.install()
            self.assertTrue(voice.ready(self.target))
            self.assertEqual(self.target.stat().st_mode & 0o777, 0o700)
            voice.install()
            self.assertEqual(download.call_count, 2)
            self.assertEqual(run.call_count, 3)  # one install and two local smoke checks
            self.assertEqual(set(run.call_args.kwargs["env"]), {"TELEGRAM_VOICE_DIR"})

    def test_bad_checksum_or_failed_render_leaves_no_bundle(self):
        with patch.object(voice.subprocess, "run", side_effect=self.fake_run), \
                patch.object(voice, "urlopen", side_effect=lambda *a, **k: BytesIO(b"broken")):
            with self.assertRaises(ValueError):
                voice.install()
            self.assertFalse(self.target.exists())
            with patch.object(voice, "FILES", {}), patch.object(voice, "check", side_effect=ValueError):
                with self.assertRaises(ValueError):
                    voice.install()
                self.assertFalse(self.target.exists())

    def test_refuse_symlink(self):
        self.target.parent.mkdir(parents=True)
        self.target.symlink_to(self.target.parent)
        with self.assertRaises(ValueError):
            voice.install()
        self.assertFalse(voice.ready(self.target))

    def test_edge_has_its_own_install_and_never_fetches_piper(self):
        target = voice.directory(edge=True)
        with patch.object(voice, "urlopen") as download, \
                patch.object(voice.subprocess, "run", side_effect=self.fake_run) as run:
            voice.install(edge=True)
            packages = run.call_args_list[0].args[0]
            self.assertIn("edge-tts==7.4.2", packages)
            self.assertNotIn("piper-tts", " ".join(packages))
            self.assertEqual(run.call_args.kwargs["input"], b"Voice replies are ready.")
            self.assertEqual(Path(run.call_args.kwargs["env"]["TELEGRAM_VOICE_DIR"]).name, target.name)
            download.assert_not_called()
        self.assertFalse(self.target.exists())
        self.assertFalse(voice.ready(target))
        (target / "lib/edge_tts").mkdir()
        (target / "lib/edge_tts/__init__.py").touch()
        self.assertTrue(voice.ready(target))
        with patch.object(voice, "check") as check, patch.object(voice.subprocess, "run") as run:
            voice.install(edge=True)
            check.assert_called_once_with(target)
            run.assert_not_called()

    def test_failed_edge_smoke_check_does_not_change_bryce(self):
        self.target.mkdir(mode=0o700, parents=True)
        (self.target / "lib").mkdir()
        for name in voice.FILES:
            (self.target / name).write_bytes(b"local")
        with patch.object(voice.subprocess, "run", side_effect=[
                subprocess.CompletedProcess([], 0), subprocess.TimeoutExpired("speech", 40)]):
            with self.assertRaisesRegex(ValueError, "Edge voice test failed"):
                voice.install(edge=True)
        self.assertFalse(voice.directory(edge=True).exists())
        self.assertTrue(voice.ready(self.target))
        self.assertEqual((self.target / voice.MODEL).read_bytes(), b"local")

    def test_edge_render_uses_ryan_and_the_spoken_excerpt_only(self):
        target = voice.directory(edge=True)
        target.mkdir(mode=0o700, parents=True)
        client = target / "lib/edge_tts"
        client.mkdir(parents=True)
        (client / "__init__.py").write_text("""
class Communicate:
    def __init__(self, text, voice, **opts):
        assert voice == "en-GB-RyanNeural"
        assert text == "hello " * 499 + "router. The rest is in the text reply."
    async def stream(self):
        yield {"type": "SentenceBoundary"}
        yield {"type": "audio", "data": b"part1"}
        yield {"type": "audio", "data": b"part2"}
""")
        encoder = target / "lib/imageio_ffmpeg/binaries/ffmpeg-fake"
        encoder.parent.mkdir(parents=True)
        encoder.write_text("""#!/bin/sh
case "$*" in *"-f mp3 -i pipe:0"*"-c:a libopus"*"-f ogg pipe:1") ;; *) exit 2 ;; esac
IFS= read -r audio || :
test "$audio" = part1part2 || exit 3
printf 'OggS---OpusHead'
""")
        encoder.chmod(0o700)
        result = subprocess.run([sys.executable, "-I", "-B", "-S", voice.__file__],
                                env={"TELEGRAM_VOICE_DIR": str(target)}, timeout=5,
                                input=b"hello " * 499 + b"router SECRET_TAIL", capture_output=True, check=True)
        self.assertEqual(result.stdout, b"OggS---OpusHead")

    def test_edge_deadline_also_bounds_stalled_setup(self):
        script = """
import sys, time
sys.path.insert(0, sys.argv[1])
import h_agent_voice as voice
async def stalled(text):
    time.sleep(30)
voice._edge_mp3 = stalled
voice._edge_audio("hello", timeout=1)
"""
        result = subprocess.run([sys.executable, "-I", "-B", "-S", "-c", script,
                                 str(Path(voice.__file__).parent)], timeout=5, capture_output=True)
        self.assertEqual(result.returncode, -signal.SIGALRM, result.stderr)
        self.assertEqual(result.stdout, b"")

    def test_edge_rejects_empty_or_oversize_audio(self):
        async def chunks():
            yield {"type": "audio", "data": payload}

        client = SimpleNamespace(Communicate=lambda *a, **k: SimpleNamespace(stream=chunks))
        with patch.dict(sys.modules, edge_tts=client):
            for payload in (b"", bytes(4 * 1024 * 1024 + 1)):
                with self.assertRaises(ValueError):
                    asyncio.run(voice._edge_mp3("hello"))


if __name__ == "__main__":
    unittest.main()
