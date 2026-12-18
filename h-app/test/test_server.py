"""Loopback-only tests. No vendor binaries, service credentials or external storage."""

import contextlib
import http.client
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import threading
import types
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from h_agent import jobs, server, sessions

FIRST = "a" * 32
SECOND = "b" * 32
THIRD = "c" * 32
TOKENS = json.dumps({FIRST: "shared", SECOND: "shared", THIRD: "other"})
BODY = {"provider": "codex", "conversation_id": "research", "prompt": "-hello\n世界"}
BASE = "/api/runs"


class ServerTests(unittest.TestCase):
    base = BASE

    def setUp(self):
        home = tempfile.TemporaryDirectory()
        self.addCleanup(home.cleanup)
        self.home = home.name
        self.use(patch.dict(os.environ, {"HOME": self.home}, clear=True))
        self.release = threading.Event()
        self.started = threading.Event()
        self.worker = types.ModuleType("h_agent.worker")
        self.worker.execute = Mock(side_effect=self.execute)
        self.use(patch.dict(sys.modules, {"h_agent.worker": self.worker}))
        self.policy = Mock()
        self.http = server.Server(0, server.credentials(TOKENS), self.home, self.policy)
        thread = threading.Thread(target=self.http.serve_forever, args=(0.01,))
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(self.http.server_close)
        self.addCleanup(self.http.shutdown)
        self.addCleanup(self.release.set)

    def use(self, p):
        p.start()
        self.addCleanup(p.stop)

    def execute(self, *, run_id, emit, cancel, **kw):
        emit(dict(type="run.started", sequence=1, run_id=run_id, provider=kw["provider"]))
        self.started.set()
        if not self.release.wait(5):
            raise TimeoutError
        status = "cancelled" if cancel.is_set() else "completed"
        event = dict(type="run." + status, run_id=run_id, sequence=2,
                     status=status, provider=kw["provider"], usage={"raw": 7})
        emit(event)
        return event

    def request(self, path=None, body=None, token=FIRST, key=None, method=None, **headers):
        conn = http.client.HTTPConnection(*self.http.server_address, timeout=3)
        self.addCleanup(conn.close)
        headers["Content-Type"] = "application/json"
        if token:
            headers["Authorization"] = "Bearer " + token
        if key:
            headers["Idempotency-Key"] = key
        payload = body if isinstance(body, bytes) or body is None else json.dumps(body)
        conn.request(method or ("GET" if body is None else "POST"), path or self.base, payload, headers)
        response = conn.getresponse()
        self.addCleanup(response.close)
        return response

    def submit(self, body=BODY, **kw):
        response = self.request(body=body, **kw)
        self.assertEqual(response.status, 202)
        return self.base + "/" + json.load(response)["run_id"]

    def events(self, path):
        response = self.request(path + "/events")
        self.assertEqual(response.status, 200)
        return [json.loads(line[6:]) for line in response if line.startswith(b"data: ")]

    def test_auth_and_scope(self):
        self.assertEqual(self.request("/healthz", token=None).status, 200)
        for token in (None, "x" * 32):
            self.assertEqual(self.request(body=BODY, token=token).status, 401)
        path = self.submit(key="k")
        self.assertTrue(self.started.wait(2))
        args = self.worker.execute.call_args.kwargs
        self.assertEqual(args["scope"], "shared")
        self.assertEqual(args["cwd"], self.home)
        self.assertEqual(args["prompt"], BODY["prompt"])
        for suffix, body in [("", None), ("/events", None), ("/cancel", {})]:
            self.assertEqual(self.request(path + suffix, body, SECOND).status, 404)
        self.assertFalse(args["cancel"].is_set())
        self.assertNotEqual(path, self.submit(token=SECOND, key="k"))

    def test_invalid_requests_never_launch(self):
        for change in ({"cwd": "/"}, {"flags": []}, {"endpoint": "secret"},
                       {"credentials": {}}, {"mcp": {}}, {"scope": "other"},
                       {"model": "--help"}, {"provider": []}, {"chat_id": 42},
                       {"conversation_id": True}, {"conversation_id": ""}, {"history": []},
                       {"history_turns": True}, {"history_age": "soon"}, {"history_budget_bytes": -1},
                       {"prompt": " "}, {"prompt": "\ud800"}, {"effort": "unknown"},
                       {"provider": "claude", "effort": "none"}):
            response = self.request(body=BODY | change)
            self.assertEqual(response.status, 400, change)
            self.assertNotIn(b"secret", response.read())
        for size in (65537, 140000):
            self.assertEqual(self.request(body=BODY | {"prompt": "x"*size}).status, 413)
        self.worker.execute.assert_not_called()

    def test_retry_and_failure(self):
        self.worker.execute.side_effect = RuntimeError("secret")
        path = self.submit(key="key")
        result, = self.events(path)
        self.assertEqual(result["type"], "run.failed")
        self.assertNotIn("secret", str(result))
        self.assertEqual(result["error"]["code"], "internal_error")
        self.assertEqual(self.submit(key="key"), path)
        self.assertEqual(self.request(body=BODY | {"prompt": "other"}, key="key").status, 409)
        self.assertEqual(self.request(body=BODY | {"history_turns": 1}, key="key").status, 409)
        self.http.jobs.close()
        unavailable = self.request(body=BODY)
        self.assertEqual(unavailable.status, 503)
        self.assertNotIn(b"secret", unavailable.read())
        self.worker.execute.assert_called_once()

    def test_live_viewers_and_reconnect(self):
        path = self.submit()
        a, b = [self.request(path + "/events") for _ in range(2)]
        self.assertEqual(a.readline(), b"id: 1\n")
        self.assertEqual(b.readline(), b"id: 1\n")
        a.close()
        self.release.set()
        live = b.read()
        self.assertEqual(live.count(b"id: 2\n"), 1)
        replay = self.request(path + "/events?after=1").read()
        self.assertEqual(replay, live[live.index(b"id: 2\n"):])
        self.assertEqual(self.request(path + "/events", **{"Last-Event-ID": "1"}).read(), replay)
        self.assertEqual(self.request(path + "/events?after=2").read(), b"")
        self.assertEqual(self.request(path + "/events?after=3").status, 400)
        state = json.load(self.request(path + "/cancel", {}))
        self.assertEqual(state["status"], "completed")
        self.assertEqual(state["result"]["usage"], {"raw": 7})
        self.worker.execute.assert_called_once()

    def test_queued_and_running_cancel(self):
        path = self.submit()
        self.assertTrue(self.started.wait(2))
        queued = self.submit()
        self.assertEqual(json.load(self.request(queued))["status"], "queued")
        for _ in range(2):
            self.assertEqual(json.load(self.request(queued + "/cancel", {}))["status"], "cancelled")
        self.assertEqual(len(self.events(queued)), 1)
        self.assertEqual(self.request(path + "/cancel", {}).status, 202)
        self.release.set()
        self.assertEqual([e["type"] for e in self.events(path)], ["run.started", "run.cancelled"])
        self.assertEqual(json.load(self.request(path + "/cancel", {}))["status"], "cancelled")
        self.worker.execute.assert_called_once()

    def test_limits_and_eviction(self):
        with patch.object(jobs, "MAX_ACTIVE", 1), patch.object(jobs, "MAX_RUNS", 1):
            path = self.submit()
            self.assertEqual(self.request(body=BODY).status, 429)
            with patch.object(jobs, "MAX_BYTES", 1):
                self.release.set()
                with self.http.jobs.changed:
                    self.assertTrue(self.http.jobs.changed.wait_for(lambda: not self.http.jobs.busy, 2))
                self.assertEqual(self.request(path + "/events?after=1").status, 410)
                self.assertEqual(json.load(self.request(path))["result"]["status"], "completed")
            self.submit()
            self.assertEqual(self.request(path).status, 404)

    def test_parallel_chats_and_count_gap(self):
        path = self.submit()
        self.assertTrue(self.started.wait(2))
        other = self.submit(BODY | {"conversation_id": "other"})
        self.assertEqual(json.load(self.request(other))["status"], "running")
        with patch.object(jobs, "MAX_EVENTS", 1):
            self.release.set()
            with self.http.jobs.changed:
                self.assertTrue(self.http.jobs.changed.wait_for(lambda: not self.http.jobs.busy, 2))
            self.assertEqual(self.request(path + "/events").status, 410)
            self.assertIn(b"id: 2", self.request(path + "/events?after=1").read())

    def test_startup_policy(self):
        for invalid in ("{}", "[]", "bad", '{"short":"scope"}', json.dumps({FIRST: "a:b"})):
            with self.assertRaises(ValueError):
                server.credentials(invalid)
        with contextlib.redirect_stderr(io.StringIO()), contextlib.redirect_stdout(io.StringIO()), \
                patch.object(server, "Server") as constructor:
            self.assertEqual(server.main(["--help"]), 0)
            args = ["--workspace", self.home]
            self.assertEqual(server.main(args + ["--allow-launch"]), 2)
            os.environ[server.TOKEN_ENV] = TOKENS
            self.assertEqual(server.main(args), 2)
            constructor.assert_not_called()
            os.environ["AGENT_SKIP_PERMISSIONS"] = ""
            self.assertEqual(server.main(args + ["--allow-launch"]), 0)
            self.assertNotIn(server.TOKEN_ENV, os.environ)
            self.assertEqual(os.environ["AGENT_SKIP_PERMISSIONS"], "0")


class V1Tests(ServerTests):
    """Run the same job lifecycle tests against both route families."""

    base = "/api/v1/runs"

    def problem(self, response, status, code):
        self.assertEqual(response.status, status)
        self.assertEqual(json.load(response), {"error": code})

    def test_strict_submission_and_legacy_compatibility(self):
        for key in ("account", "profile", "model", "effort", "history_turns"):
            self.problem(self.request(body=BODY | {key: None}), 400, "invalid_request")
        for value in (True, ".", "a..b", "abc/def", ""):
            self.problem(self.request(body=BODY | {"account": value}), 400, "invalid_request")
        duplicate = json.dumps(BODY)[:-1] + ', "provider":"claude"}'
        self.problem(self.request(body=duplicate.encode()), 400, "invalid_request")
        self.problem(self.request(BASE, BODY | {"profile": "dev"}), 400, "invalid_request")
        self.worker.execute.assert_not_called()
        self.policy.authorize.assert_not_called()
        legacy = self.request(BASE, BODY | {"model": None, "effort": None}, key="same")
        self.assertEqual(legacy.status, 202)
        self.assertTrue(self.policy.authorize.call_args.kwargs["legacy"])
        path = self.submit(key="same")
        self.assertEqual(json.load(legacy)["run_id"], path.split("/")[-1])
        self.assertFalse(self.policy.authorize.call_args.kwargs["legacy"])
        self.release.set()
        self.events(path)
        self.worker.execute.assert_called_once()

    def test_discovery_and_denial_before_launch(self):
        path = "/api/v1/capabilities"
        self.policy.capabilities.return_value = {"mode": "hosted"}
        self.problem(self.request(path, token=None), 401, "unauthorized")
        self.problem(self.request("/api/capabilities"), 404, "not_found")
        self.assertEqual(json.load(self.request(path, token=THIRD)), {"mode": "hosted"})
        self.policy.capabilities.assert_called_once_with("other")
        self.policy.authorize.side_effect = jobs.Problem(403, "selector_not_granted")
        for route in (BASE, self.base):
            self.problem(self.request(route, BODY | {"model": "forbidden"}), 403, "selector_not_granted")
        self.worker.execute.assert_not_called()
        self.assertFalse(self.http.jobs.runs)

    def test_selector_conflicts(self):
        body = BODY | {"profile": "dev", "account": "work", "effort": ""}
        path = self.submit(body, key="select")
        self.assertEqual(self.submit(body, key="select"), path)
        for key in ("profile", "account", "model", "effort"):
            change = "high" if key == "effort" else "other"
            self.problem(self.request(body=body | {key: change}, key="select"), 409, "key_conflict")
        self.assertTrue(self.started.wait(2))
        args = self.worker.execute.call_args.kwargs
        self.assertIs(args["policy"], self.policy)
        self.assertEqual((args["account"], args["profile"], args["effort"]), ("work", "dev", ""))
        self.worker.execute.assert_called_once()

    def test_oversized_terminal_gap_and_status(self):
        text = "x" * (jobs.MAX_BYTES + 1)

        def large(run_id, emit, provider, **kw):
            emit(dict(type="run.started", sequence=1, run_id=run_id, provider=provider))
            self.release.wait(3)
            emit(dict(type="run.completed", status="completed", sequence=2, run_id=run_id,
                      provider=provider, response=text, usage={"nested": {"raw": 7}}))

        self.worker.execute.side_effect = large
        path = self.submit()
        stream = self.request(path + "/events")
        self.assertEqual(stream.readline(), b"id: 1\n")
        self.release.set()
        self.assertTrue(stream.read().endswith(b'event: gap\ndata: {"error":"replay_gap"}\n\n'))
        self.problem(self.request(path + "/events?after=1"), 410, "replay_gap")
        result = json.load(self.request(path))["result"]
        self.assertEqual(result["response"], text)
        self.assertEqual(result["usage"], {"nested": {"raw": 7}})
        self.worker.execute.assert_called_once()

    def test_stream_cursors(self):
        path = self.submit()
        self.release.set()
        self.events(path)
        for query in ("after=-1", "after=", "after=1&after=2", "after=3"):
            self.problem(self.request(path + "/events?" + query), 400, "invalid_cursor")
        replay = self.request(path + "/events?after=1", **{"Last-Event-ID": "2"})
        self.assertEqual(replay.readline(), b"id: 2\n")

    def test_scoped_history_and_forget(self):
        with sessions.locked("a/b ☃", "shared") as chat:
            chat.commit("a", "first", "one")
            chat.commit("b", "second", "two")
        path = "/api/v1/sessions/a%2Fb%20%E2%98%83"
        history = path + "/history"
        self.assertEqual(json.load(self.request("/api/v1/sessions")), {"sessions": ["a/b ☃"]})
        self.problem(self.request(history, token=THIRD), 404, "not_found")
        self.problem(self.request(path, token=THIRD, method="DELETE"), 404, "not_found")
        newest = json.load(self.request(history + "?limit=1", token=SECOND))
        self.assertEqual(newest["exchanges"][0]["prompt"], "second")
        older = json.load(self.request(history + "?before=" + newest["next_cursor"]))
        self.assertEqual(older["exchanges"][0]["response"], "one")
        self.assertFalse(older["has_more"])
        for query in ("limit=0", "limit=101", "limit=1&limit=2", "scope=other", "max_bytes=999"):
            self.problem(self.request(history + "?" + query), 400, "invalid_request")
        self.problem(self.request(history + "?before=bad"), 400, "invalid_cursor")
        self.assertEqual(json.load(self.request(path, token=SECOND, method="DELETE")), {"forgotten": "a/b ☃"})
        self.problem(self.request(history), 404, "not_found")
        self.worker.execute.assert_not_called()

    def test_forget_blocks_queued_and_running_in_same_scope(self):
        with sessions.locked("research", "shared") as chat:
            chat.commit("a", "first", "one")
        path = "/api/v1/sessions/research"
        run = self.submit()
        queued = self.submit()
        self.problem(self.request(path, method="DELETE", token=SECOND), 409, "session_busy")
        self.problem(self.request(path, method="DELETE", token=THIRD), 404, "not_found")
        self.request(queued + "/cancel", {})
        self.problem(self.request(path, method="DELETE"), 409, "session_busy")
        self.release.set()
        self.events(run)
        self.assertEqual(self.request(path, method="DELETE").status, 200)

    def test_wire_examples(self):
        fixtures = Path(__file__).resolve().parents[2] / "api/v1/fixtures"
        examples = json.loads((fixtures / "examples.json").read_text())

        def replay(run_id, emit, **kw):
            for event in events:
                emit(event | {"run_id": run_id})

        self.worker.execute.side_effect = replay
        for name in ("claude", "codex", "storage-failed", "cancelled"):
            with self.subTest(name=name):
                events = [json.loads(line[6:]) for line in (fixtures / f"{name}.sse").read_text().splitlines()
                          if line.startswith("data: ")]
                body = examples["RunRequest"] | {"provider": events[0]["provider"]}
                path = self.submit(body)
                rid = path.split("/")[-1]
                expected = [event | {"run_id": rid} for event in events]
                self.assertEqual(self.events(path), expected)
                state = json.load(self.request(path))
                self.assertEqual(state, {"run_id": rid, "status": expected[-1]["status"], "result": expected[-1]})
                if name == "claude":
                    self.assertEqual(state["result"], examples["Job"]["result"] | {"run_id": rid})
                    resumed = self.request(path + "/events?after=3")
                    self.assertEqual([json.loads(line[6:]) for line in resumed if line.startswith(b"data: ")],
                                     expected[3:])
