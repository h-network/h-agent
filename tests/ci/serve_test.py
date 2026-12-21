# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Loopback HTTP through the real launcher, runner and session store."""
import fcntl
import http.client
import json
import os
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "h-app"))
import h_agent_serve as service


TOKEN = "only-for-local-tests"
RUNS = "/api/v1/runs"


class ServeTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.transcript = self.home / ".h-agent/sessions/demo.jsonl"
        # The fake is the only vendor executable on PATH. It can hold a turn
        # open after emitting a delta so cancellation needs no timing guesses.
        cli = self.home / "claude"
        cli.write_text(r"""#!/bin/sh
set -eu
cat >"$HOME/input"
test -z "${H_AGENT_SERVE_TOKEN-}${BACKEND_TOKEN-}${TELEGRAM_BOT_TOKEN-}" || exit 9
case "$(cat "$HOME/input")" in
    *BLOCK)
        echo '{"type":"stream_event","event":{"type":"content_block_delta","delta":{"type":"text_delta","text":"waiting"}}}'
        exec sleep 30 ;;
    *FAIL) echo private-diagnostic >&2; exit 7 ;;
esac
echo '{"type":"result","subtype":"success","is_error":false,"result":"synthetic answer"}'
""")
        cli.chmod(0o700)
        (self.home / "python3").symlink_to(sys.executable)
        env = dict(PATH=tmp.name + os.pathsep + os.defpath, HOME=tmp.name,
                   AGENT_CAPTURE="0", AGENT_MCP="0", H_AGENT_SERVE_TOKEN=TOKEN,
                   BACKEND_TOKEN=TOKEN, TELEGRAM_BOT_TOKEN=TOKEN)
        self.server = service.create_server("demo", 0, TOKEN, env)
        self.addCleanup(self.server.server_close)
        thread = threading.Thread(target=self.server.serve_forever, args=(0.02,))
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(self.server.shutdown)

    def request(self, path, body=None, status=200, token=TOKEN, live=False):
        conn = http.client.HTTPConnection(*self.server.server_address, timeout=5)
        self.addCleanup(conn.close)
        headers = {"Content-Type": "application/json"}
        if token:
            headers["Authorization"] = "Bearer " + token
        if isinstance(body, dict):
            body = json.dumps(body)
        conn.request("GET" if body is None else "POST", path, body, headers)
        response = conn.getresponse()
        self.assertEqual(response.status, status)
        self.assertIsNone(response.getheader("Access-Control-Allow-Origin"))
        if live:
            return response
        data = response.read()
        if response.getheader("Content-Type") == "text/event-stream":
            frames = [f.splitlines() for f in data.split(b"\n\n") if f.startswith(b"id:")]
            events = [json.loads(frame[1][6:]) for frame in frames]
            self.assertEqual([int(f[0][4:]) for f in frames], [e["sequence"] for e in events])
            return events
        return json.loads(data)

    def start(self, prompt):
        data = self.request(RUNS, {"prompt": prompt}, 202)
        self.assertEqual(data["status"], "running")
        return RUNS + "/" + data["run_id"]

    def test_auth_and_fixed_inputs(self):
        self.assertEqual(self.server.server_address[0], "127.0.0.1")
        self.assertEqual(self.request("/healthz", token=None), {"ok": True})
        self.request(RUNS, {"prompt": "bad"}, 401, token="wrong")
        self.request("/api/v1/capabilities", status=401, token=None)
        self.assertEqual(self.request("/api/v1/capabilities"), {"provider": "claude", "session": "demo"})
        for body in ({"prompt": " "}, {"prompt": 4}, {"prompt": "hi", "account": "other"},
                     '{"prompt":"a","prompt":"b"}', '{'):
            self.request(RUNS, body, 400)
        self.assertEqual(self.request(RUNS, {"prompt": "abc\u0000def"}, 400)["error"]["code"], "invalid_prompt")
        self.request(RUNS, {"prompt": "x" * 65536}, 413)
        self.assertFalse((self.home / "input").exists())
        with self.assertRaises(ValueError):
            service.create_server("../demo", 0, TOKEN, {})

    def test_replay_history_and_failure(self):
        path = self.start("first $(literal)")
        events = self.request(path + "/events")
        self.assertEqual(events[0]["type"], "run.started")
        self.assertEqual(events[-1]["type"], "run.completed", events)
        self.assertEqual(self.request(path)["result"], events[-1])
        self.assertEqual(self.request(path + "/events?after=1"), events[1:])
        self.assertTrue(all(path == RUNS + "/" + e["run_id"] for e in events))
        self.request(path + "/cancel", "", 409)
        row = json.loads(self.transcript.read_text())
        self.assertEqual(row["run_id"], events[-1]["run_id"])
        self.assertEqual(row["prompt"], "first $(literal)")
        failed = self.start("FAIL")
        terminal = self.request(failed + "/events")[-1]
        self.assertEqual(terminal["status"], "failed")
        self.assertEqual(terminal["error"]["exit_code"], 7)
        self.assertNotIn("private-diagnostic", str(terminal))
        self.assertIn("synthetic answer", (self.home / "input").read_text())
        self.assertEqual(json.loads(self.transcript.read_text()), row)

    def test_busy_disconnect_and_cancel(self):
        path = self.start("BLOCK")
        stream = self.request(path + "/events?after=1", live=True)
        self.assertEqual(stream.readline(), b"id: 2\n")
        stream.close()
        self.request(RUNS, {"prompt": "no"}, 409)
        self.assertEqual(self.request(path)["status"], "running")
        self.request(path + "/cancel", "", 202)
        self.assertEqual(self.request(path + "/events")[-1]["type"], "run.cancelled")
        self.assertFalse(self.transcript.exists())

    def test_replay_and_run_eviction(self):
        with patch.object(service, "MAX_EVENTS", 1), patch.object(service, "MAX_RUNS", 1):
            path = self.start("first")
            self.assertEqual(self.request(path + "/events?after=1")[-1]["status"], "completed")
            self.request(path + "/events", status=410)
            self.request(path + "/events?after=-1", status=400)
            other = self.start("second")
            self.request(path, status=404)
            self.assertEqual(self.request(other + "/events?after=1")[-1]["status"], "completed")

    def test_shutdown_cancels_active_turn(self):
        path = self.start("BLOCK")
        stream = self.request(path + "/events?after=1", live=True)
        self.assertEqual(stream.readline(), b"id: 2\n")
        self.server.shutdown()
        self.server.server_close()
        self.assertIn(b"run.cancelled", stream.read())
        self.assertFalse(self.transcript.exists())

    def test_locked_session_timeout(self):
        # Each level private, whatever the umask, as the session store requires.
        self.transcript.parent.parent.mkdir(mode=0o700)
        self.transcript.parent.mkdir(mode=0o700)
        lock = self.transcript.with_name(".demo.lock")
        lock.touch(mode=0o600)
        with lock.open() as fd, patch.object(service, "START_TIMEOUT", 0.5):
            fcntl.flock(fd, fcntl.LOCK_EX)
            data = self.request(RUNS, {"prompt": "blocked"}, 503)
            self.assertEqual(data["error"]["code"], "startup_timeout")
            with self.server.changed:
                self.assertTrue(self.server.changed.wait_for(lambda: not self.server.active, 5))
        self.assertFalse((self.home / "input").exists())
        self.assertFalse(self.transcript.exists())


if __name__ == "__main__":
    unittest.main()
