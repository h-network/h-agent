# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Opt-in test. Use a disposable Redis with JSON and Search. See docs/middleware.md."""

from contextlib import contextmanager
import http.client
from itertools import product
import json
import os
from pathlib import Path
import secrets
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

APP = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(APP))
from h_agent.runner import PROVIDERS
from h_agent import sessions


class RedisHandoff(unittest.TestCase):
    def setUp(self):
        redis_url = os.environ.get("H_AGENT_TEST_REDIS_URL")
        if not redis_url:
            self.fail("Set H_AGENT_TEST_REDIS_URL to a disposable Redis with JSON and Search")
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.work = Path(tmp.name)
        for vendor in PROVIDERS:
            (self.work / vendor).symlink_to(Path(__file__).with_name("handoff_vendor.py").resolve())
        self.scope = "test_" + secrets.token_hex(10)
        self.token, self.other = secrets.token_hex(24), secrets.token_hex(24)
        self.env = {
            "PATH": f"{self.work}:{Path(sys.executable).parent}:/usr/bin:/bin",
            "HOME": str(self.work), "AGENT_CAPTURE": "0", "AGENT_RESUME": "1",
            "H_AGENT_REDIS_URL": redis_url,
            "H_AGENT_SERVE_TOKENS": json.dumps({self.token: self.scope, self.other: self.scope + "_2"}),
        }
        os.environ["H_AGENT_REDIS_URL"] = redis_url
        sessions.check_ready()
        self.client = sessions.connection()
        self.addCleanup(self.client.close)

    @contextmanager
    def server(self):
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        args = [APP / "h-agent", "serve", "--allow-launch", "--workspace", self.work,
                "--port", str(port)]
        with subprocess.Popen(args, env=self.env, cwd=self.work) as proc:
            try:
                for _ in range(100):
                    self.assertIsNone(proc.poll(), "server did not start")
                    try:
                        self.request(port, "/healthz")
                        break
                    except ConnectionRefusedError:
                        time.sleep(0.05)
                else:
                    self.fail("timeout starting server")
                yield port
            finally:
                proc.terminate()
                try:
                    proc.wait(10)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    self.fail("server did not stop")

    def request(self, port, path, body=None, token=None, key=None):
        headers = {"Authorization": "Bearer " + (token or self.token), "Content-Type": "application/json"}
        if key:
            headers["Idempotency-Key"] = key
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=15)
        try:
            conn.request("GET" if body is None else "POST", path,
                         None if body is None else json.dumps(body), headers)
            reply = conn.getresponse()
            data = reply.read()
            self.assertIn(reply.status, (200, 202), data)
            if "/events" in path:
                return [json.loads(v[6:]) for v in data.splitlines() if v.startswith(b"data: ")]
            return json.loads(data)
        finally:
            conn.close()

    def submit(self, port, vendor, chat, prompt, **options):
        body = {"provider": vendor, "chat_id": chat, "prompt": prompt}
        return "/api/runs/" + self.request(port, "/api/runs", body, **options)["run_id"]

    def result(self, port, path, token=None):
        events = self.request(port, path + "/events", token=token)
        self.assertEqual([e["sequence"] for e in events], list(range(1, len(events) + 1)))
        self.assertEqual([e["type"] for e in events if e["type"].startswith("run.")],
                         ["run.started", "run.completed"], events[-1])
        self.assertEqual(self.request(port, path + "/events?after=1", token=token), events[1:])
        self.assertEqual(self.request(port, path, token=token)["result"], events[-1])
        self.assertEqual(events[-1]["usage"], {"output_tokens": 0, "nested": {"test": 7}})
        return events[-1]["response"]

    def test_restart_all_pairs(self):
        cases = [(index, source, target, secrets.token_hex(12))
                 for index, (source, target) in enumerate(product(PROVIDERS, repeat=2), 1)]
        with self.server() as port:
            for chat, source, _, word in cases:
                path = self.submit(port, source, chat, "Remember " + word, key=word)
                self.assertEqual(self.result(port, path), "ack")
                self.assertEqual(path, self.submit(port, source, chat, "Remember " + word, key=word))
        with self.server() as port:
            for chat, source, target, word in cases:
                with self.subTest(source=source, target=target):
                    path = self.submit(port, target, chat, "Recall")
                    self.assertEqual(self.result(port, path), word)
                    store = sessions.Conversation(self.client, self.scope, chat, "inspect")
                    turns = store.store.recent_for_chat(chat)
                    self.assertEqual([(t["role"], t["content"]) for t in turns], [
                        ("user", "Remember " + word), ("assistant", "ack"),
                        ("user", "Recall"), ("assistant", word)])
            for chat, token in ((1, self.other), (-1, self.token)):
                path = self.submit(port, "agy", chat, "Recall", token=token)
                self.assertEqual(self.result(port, path, token), "unknown")
        records = [json.loads(v["record"]) for _, v in self.client.xrange(store.prefix + ":completions")]
        self.assertEqual(len({record["run_id"] for record in records}), 33)
        self.assertEqual(len(records), 33)
        self.assertFalse(any({"prompt", "response"} & r.keys() for r in records))

    def test_concurrent_services(self):
        with self.server() as first, self.server() as second:
            word = secrets.token_hex(16)
            write = self.submit(first, "codex", 1, "Wait " + word)
            for _ in range(200):
                if (self.work / "waiting").exists():
                    break
                time.sleep(0.02)
            else:
                self.fail("writer never started")
            read = self.submit(second, "claude", 1, "Recall")
            other = self.submit(second, "grok", 2, "Recall")
            self.assertEqual(self.result(second, other), "unknown")
            self.assertNotIn("result", self.request(second, read))
            (self.work / "release").touch()
            self.assertEqual(self.result(first, write), "ack")
            self.assertEqual(self.result(second, read), word)

    def test_retry_and_lost_lease(self):
        chat = sessions.Conversation(self.client, self.scope, 2, "retry")
        with chat.lease(threading.Event()):
            chat.recall("prompt")
            # The server performed the atomic write but its first reply was
            # lost. The worker must retry the commit without a second pair.
            redis_eval = self.client.eval
            attempts = []

            def lost_reply(*args):
                result = redis_eval(*args)
                attempts.append(result)
                if len(attempts) == 1:
                    raise TimeoutError
                return result

            with patch.object(self.client, "eval", side_effect=lost_reply):
                chat.commit("prompt", "answer")
            self.assertEqual(attempts, [1, 0])
            chat.commit("prompt", "answer")
        self.assertEqual(len(chat.store.recent_for_chat(2)), 2)
        stale = sessions.Conversation(self.client, self.scope, 2, "lost")
        with stale.lease(threading.Event()):
            stale.recall("next")
            self.client.delete(stale.lock.name)
            with self.assertRaises(RuntimeError):
                stale.commit("next", "never stored")
        self.assertEqual(len(chat.store.recent_for_chat(2)), 2)

    def test_running_and_queued_cancel(self):
        with self.server() as port:
            path = self.submit(port, "claude", 1, "Wait face")
            for _ in range(200):
                if (self.work / "waiting").exists():
                    break
                time.sleep(0.02)
            else:
                self.fail("writer never started")
            queued = self.submit(port, "codex", 1, "Remember abcd")
            for job in (queued, path):
                self.request(port, job + "/cancel", {})
                events = self.request(port, job + "/events")
                self.assertEqual([e["type"] for e in events if e["type"] != "run.started"],
                                 ["run.cancelled"])
                self.assertEqual(self.request(port, job + "/cancel", {})["status"], "cancelled")
            chat = sessions.Conversation(self.client, self.scope, 1, "inspect")
            self.assertEqual(chat.store.recent_for_chat(1), [])


if __name__ == "__main__":
    unittest.main(verbosity=2)
