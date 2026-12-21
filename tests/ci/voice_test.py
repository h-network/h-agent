# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Exercise offline voice setup without downloading or installing anything."""
from hashlib import sha256
from io import BytesIO
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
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
        self.assertEqual(voice.spoken_text("R" * 600), "R" * 600)
        excerpt = voice.spoken_text("hello " * 120 + "END")
        self.assertLessEqual(len(excerpt), 640)
        self.assertTrue(excerpt.endswith("hello. The rest is in the text reply."))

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


if __name__ == "__main__":
    unittest.main()
