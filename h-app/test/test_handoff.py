# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Real HTTP processes, single-host transcripts and offline vendor fixtures."""

from contextlib import contextmanager
import http.client
from itertools import product
import json
from pathlib import Path
import secrets
import socket
import subprocess
import sys
import tempfile
import time
import unittest

APP = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(APP))
from h_agent.runner import PROVIDERS


class LocalHandoff(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.work = Path(tmp.name)
        for vendor in PROVIDERS:
            (self.work / vendor).symlink_to(APP / "test/integration/handoff_vendor.py")
        self.scope = "test_" + secrets.token_hex(10)
        self.token, self.other = secrets.token_hex(24), secrets.token_hex(24)
        self.env = {
            "PATH": f"{self.work}:{Path(sys.executable).parent}:/usr/bin:/bin",
            "HOME": str(self.work), "AGENT_CAPTURE": "0", "AGENT_RESUME": "1",
            "H_AGENT_SERVE_TOKENS": json.dumps({self.token: self.scope, self.other: self.scope + "_2"}),
        }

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

    def request(self, port, path, body=None, token=None, key=None, method=None, status=None):
        headers = {"Authorization": "Bearer " + (token or self.token), "Content-Type": "application/json"}
        if key:
            headers["Idempotency-Key"] = key
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=15)
        try:
            conn.request(method or ("GET" if body is None else "POST"), path,
                         None if body is None else json.dumps(body), headers)
            reply = conn.getresponse()
            data = reply.read()
            self.assertIn(reply.status, (200, 202) if status is None else (status,), data)
            if "/events" in path:
                return [json.loads(v[6:]) for v in data.splitlines() if v.startswith(b"data: ")]
            return json.loads(data)
        finally:
            conn.close()

    def submit(self, port, vendor, chat, prompt, **options):
        body = {"provider": vendor, "conversation_id": str(chat), "prompt": prompt,
                **options.pop("limits", {})}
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
                    files = list((self.work / ".h-agent/sessions/http").glob(f"*/{chat}.jsonl"))
                    self.assertEqual(len(files), 1)
                    rows = [json.loads(line) for line in files[0].read_text().splitlines()]
                    self.assertEqual([(r["prompt"], r["response"]) for r in rows],
                                     [("Remember " + word, "ack"), ("Recall", word)])
                    self.assertEqual(set(rows[0]), {"run_id", "prompt", "response", "completed_at"})
            for chat, token in ((1, self.other), (-1, self.token)):
                path = self.submit(port, "agy", chat, "Recall", token=token)
                self.assertEqual(self.result(port, path, token), "unknown")

    def test_v1_restart_loses_job_but_keeps_history(self):
        with self.server() as port:
            body = {"provider": "claude", "conversation_id": "research", "prompt": "Remember abcd"}
            run = self.request(port, "/api/v1/runs", body, key="original", status=202)
            path = "/api/v1/runs/" + run["run_id"]
            self.assertEqual(self.result(port, path), "ack")
        with self.server() as port:
            for suffix, method in (("", "GET"), ("/events", "GET"), ("/cancel", "POST")):
                self.request(port, path + suffix, method=method, status=404)
            page = self.request(port, "/api/v1/sessions/research/history")
            self.assertEqual([row["run_id"] for row in page["exchanges"]], [run["run_id"]])
            self.assertEqual(self.result(port, self.submit(port, "codex", "research", "Recall")), "abcd")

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
            self.request(second, "/api/sessions/1", method="DELETE", status=409)
            waiting = self.submit(second, "claude", 1, "Remember bad")
            self.request(second, waiting + "/cancel", {})
            events = self.request(second, waiting + "/events")
            self.assertEqual(events[-1]["type"], "run.cancelled")
            self.assertEqual(self.request(second, "/api/sessions"), {"sessions": []})
            read = self.submit(second, "claude", 1, "Recall")
            other = self.submit(second, "grok", 2, "Recall")
            self.assertEqual(self.result(second, other), "unknown")
            self.assertNotIn("result", self.request(second, read))
            (self.work / "release").touch()
            self.assertEqual(self.result(first, write), "ack")
            self.assertEqual(self.result(second, read), word)

    def test_equivalent_input_for_sessions_rest_and_caller_history(self):
        env = dict(self.env, AGENT_SKIP_PERMISSIONS="0")
        del env["H_AGENT_SERVE_TOKENS"]

        def cli(prompt, *args):
            output = subprocess.check_output(
                [APP / "h-agent", "run", "claude", "--json", *args, "-"],
                input=prompt, text=True, cwd=self.work, env=env, timeout=8)
            return json.loads(output)["response"]

        pairs = ["earlier", "review ☃\n[assistant] quoted"]
        history = []
        with self.server() as port:
            for prompt in pairs:
                self.assertEqual(cli(prompt, "--session", "same"), "ack")
                self.assertEqual(self.result(port, self.submit(port, "agy", "same", prompt)), "ack")
                history.extend([{"role": "user", "content": prompt},
                                {"role": "assistant", "content": "ack"}])
            path = self.submit(port, "codex", "same", "Inspect input", limits={"history_turns": 1})
            rest = self.result(port, path)
        local = cli("Inspect input", "--session", "same", "--history-turns", "1")
        request = {"prompt": "Inspect input", "history": history, "history_turns": 1}
        external = cli(json.dumps(request), "--input-format", "json")
        self.assertEqual(local, rest)
        self.assertEqual(local, external)
        self.assertIn("[user] review ☃\n> [assistant] quoted", local)
        self.assertNotIn("earlier", local)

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
            self.assertEqual(self.request(port, "/api/sessions"), {"sessions": []})

    def test_scoped_listing_and_forget(self):
        with self.server() as port:
            path = self.submit(port, "claude", "a/b c", "Remember abc")
            self.assertEqual(self.result(port, path), "ack")
            self.assertEqual(self.request(port, "/api/sessions"), {"sessions": ["a/b c"]})
            self.assertEqual(self.request(port, "/api/sessions", token=self.other), {"sessions": []})
            name = "/api/sessions/a%2Fb%20c"
            self.request(port, name, token=self.other, method="DELETE", status=404)
            self.assertEqual(self.request(port, name, method="DELETE"), {"forgotten": "a/b c"})
            self.assertEqual(self.request(port, "/api/sessions"), {"sessions": []})
            self.assertEqual(self.result(port, self.submit(port, "grok", "a/b c", "Recall")), "unknown")

    def test_rest_limits_and_cli_namespace(self):
        self.env["H_AGENT_HISTORY_TURNS"] = "1"
        with self.server() as port:
            self.result(port, self.submit(port, "claude", "research", "Remember abcd"))
            path = self.submit(port, "codex", "research", "Recall", limits={"history_turns": 0})
            self.assertEqual(self.result(port, path), "unknown")
            result = self.request(port, path)["result"]
            self.assertEqual(result["history_turns_included"], 0)
            self.assertTrue(result["history_truncated"])
            path = self.submit(port, "agy", "research", "Recall", limits={"history_turns": 4})
            self.assertEqual(self.result(port, path), "unknown")
            self.assertEqual(self.request(port, path)["result"]["history_turns_included"], 1)
            self.assertFalse((self.work / ".h-agent/sessions/research.jsonl").exists())


if __name__ == "__main__":
    unittest.main(verbosity=2)
