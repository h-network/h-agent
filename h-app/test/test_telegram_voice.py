# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Offline checks for the optional, separately installed speech runtime."""

import hashlib
import io
from pathlib import Path
import subprocess
import tempfile
import threading
import unittest
from unittest.mock import patch

from h_agent import telegram_voice as voice


class VoiceTests(unittest.TestCase):
    def test_install_checks_model_and_audio_before_publishing_and_reuses_bundle(self):
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "bundle"
            with patch.object(voice, "directory", return_value=target), \
                    patch.object(voice, "FILES", {"voice": hashlib.sha256(b"ok").hexdigest()}), \
                    patch.object(voice, "urlopen", side_effect=[io.BytesIO(b"bad"), io.BytesIO(b"ok")]), \
                    patch.object(voice.subprocess, "run") as pip, patch.object(voice, "render") as test:
                with self.assertRaisesRegex(ValueError, "setup failed"):
                    voice.install()
                self.assertEqual(list(Path(tmp).iterdir()), [])
                test.assert_not_called()
                voice.install()
                self.assertEqual((target / "voice").read_bytes(), b"ok")
                voice.install()
                test.assert_called_once()
                self.assertEqual(pip.call_count, 2)

    def test_text_is_bounded_and_sent_only_over_stdin(self):
        with patch.object(voice.subprocess, "Popen") as popen:
            proc = popen.return_value.__enter__.return_value
            proc.returncode = 0
            audio = b"OggS...OpusHead"
            proc.communicate.side_effect = [subprocess.TimeoutExpired("voice", .2), (audio, None)]
            text = "Private\nanswer " + "word " * 300 + "omitted"
            self.assertEqual(voice.render(text, threading.Event()), audio)
            self.assertNotIn("Private", str(popen.call_args))
            payload = proc.communicate.call_args_list[0].args[0].decode()
            self.assertTrue(payload.startswith("Private answer"))
            self.assertNotIn("omitted", payload)
            self.assertLessEqual(len(payload), voice.MAX_CHARS + 40)
            self.assertTrue(payload.endswith("The rest is in the text reply."))
            self.assertIsNone(proc.communicate.call_args.args[0])

    def test_cancel_before_and_during_render(self):
        stop = threading.Event()
        with patch.object(voice.subprocess, "Popen") as popen, patch.object(voice.os, "killpg") as kill:
            stop.set()
            self.assertIsNone(voice.render("hello", stop))
            popen.assert_not_called()
            stop.clear()
            proc = popen.return_value.__enter__.return_value

            def interrupt(*args, **kwargs):
                if not stop.is_set():
                    stop.set()
                    raise subprocess.TimeoutExpired("voice", .2)
                return b"", None

            proc.communicate.side_effect = interrupt
            self.assertIsNone(voice.render("hello", stop))
            kill.assert_called_once_with(proc.pid, voice.signal.SIGKILL)
