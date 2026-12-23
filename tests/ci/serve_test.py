# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Loopback HTTP through the real launcher, runner and session store."""
import fcntl
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import http.client
import json
import os
from pathlib import Path
import socket
import ssl
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "h-app"))
import h_agent_serve as service


TOKEN = "only-for-local-tests"
RUNS = "/api/v1/runs"
SESSIONS = "/api/v1/sessions"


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
echo invoked >>"$HOME/calls"
cat >"$HOME/input"
test -z "${H_AGENT_SERVE_TOKEN-}${BACKEND_TOKEN-}${TELEGRAM_BOT_TOKEN-}${_H_AGENT_SESSION_SCOPE-}${H_AGENT_SERVE_SESSION-}" || exit 9
if grep -q REPEAT "$HOME/input"; then
    for id in a b c; do
        printf '{"type":"assistant","message":{"content":[{"type":"tool_use","id":"%s","name":"Read","input":{"path":"SECRET"}}]}}\n' "$id"
    done
fi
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
        self.launch("demo")

    def launch(self, session):
        env = dict(PATH=str(self.home) + os.pathsep + os.defpath, HOME=str(self.home),
                   _H_AGENT_SESSION_SCOPE="unrelated", H_AGENT_SERVE_SESSION=session,
                   AGENT_CAPTURE="0", AGENT_MCP="0", H_AGENT_SERVE_TOKEN=TOKEN,
                   BACKEND_TOKEN=TOKEN, TELEGRAM_BOT_TOKEN=TOKEN)
        self.server = service.create_server(session, 0, TOKEN, env)
        self.serve(self.server)

    def serve(self, listener):
        self.addCleanup(listener.server_close)
        thread = threading.Thread(target=listener.serve_forever, args=(0.02,))
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(listener.shutdown)

    def request(self, path, body=None, status=200, token=TOKEN, live=False, method=None, last=None,
                listener=None, key=None):
        listener = listener or self.server
        if getattr(listener, "tls_context", None):
            conn = http.client.HTTPSConnection(*listener.server_address, timeout=5, context=self.trust)
        else:
            conn = http.client.HTTPConnection(*listener.server_address, timeout=5)
        self.addCleanup(conn.close)
        headers = {"Content-Type": "application/json"}
        if key is not None:
            headers["Idempotency-Key"] = key
        if last is not None:
            headers["Last-Event-ID"] = str(last)
        if token:
            headers["Authorization"] = "Bearer " + token
        if isinstance(body, dict):
            body = json.dumps(body)
        conn.request(method or ("GET" if body is None else "POST"), path, body, headers)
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

    def start(self, prompt, **options):
        data = self.request(RUNS, {"prompt": prompt, **options}, 202)
        self.assertEqual(data["status"], "running")
        return RUNS + "/" + data["run_id"]

    def start_tls(self):
        cert, key = self.home / "cert.pem", self.home / "key.pem"
        subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
                        "-subj", "/CN=localhost", "-addext", "subjectAltName=IP:127.0.0.1",
                        "-keyout", key, "-out", cert], check=True, capture_output=True, timeout=15)
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(cert, key)
        self.trust = ssl.create_default_context(cafile=str(cert))
        self.server = service.create_server("demo", 0, TOKEN, self.server.child_env, tls_context=context)
        self.serve(self.server)

    def test_require_tls_off_loopback(self):
        for bind in ("0.0.0.0", "192.0.2.1"):
            with self.assertRaisesRegex(ValueError, "TLS"):
                service.create_server("demo", 0, TOKEN, {}, bind=bind)
        with self.assertRaises(ValueError):
            self.server.loopback_listener(TOKEN)

    def test_tls_and_managed_listener_share_jobs_only(self):
        self.start_tls()
        local_token = "synthetic-managed-client"
        local = self.server.loopback_listener(local_token)
        self.serve(local)
        self.assertEqual(local.server_address[0], "127.0.0.1")
        self.assertNotEqual(local.server_port, self.server.server_port)
        for listener, wrong in ((local, TOKEN), (self.server, local_token)):
            self.assertEqual(self.request("/healthz", token=None, listener=listener), {"ok": True})
            self.request(RUNS, {"prompt": "bad"}, 401, token=wrong, listener=listener)
        path = self.start("BLOCK")
        for listener, wrong in ((local, TOKEN), (self.server, local_token)):
            for token in (None, wrong):
                self.request(path + "/events", status=401, token=token, listener=listener)
        stream = self.request(path + "/events?after=1", token=local_token, live=True, listener=local)
        self.assertEqual(stream.readline(), b"id: 2\n")
        stream.close()
        self.request(RUNS, {"prompt": "busy"}, 409, token=local_token, listener=local)
        self.request(path + "/cancel", "", 202, token=local_token, listener=local)
        self.assertEqual(self.request(path + "/events")[-1]["type"], "run.cancelled")
        job = self.request(RUNS, {"prompt": "local"}, 202, token=local_token, listener=local)
        path = RUNS + "/" + job["run_id"]
        result = self.request(path + "/events")[-1]
        self.assertEqual(result["status"], "completed")
        self.assertEqual(self.request(path, token=local_token, listener=local)["result"], result)
        self.assertEqual(json.loads(self.transcript.read_text())["run_id"], job["run_id"])

    def test_tls_plaintext_and_stalled_handshakes(self):
        self.start_tls()
        address = self.server.server_address

        def closed(client):
            try:
                self.assertEqual(client.recv(1024), b"")
            except ConnectionResetError:
                pass

        with socket.create_connection(address, timeout=2) as plain:
            plain.sendall(b"GET /healthz HTTP/1.0\r\n\r\n")
            closed(plain)
        with patch.object(service, "HANDSHAKE_TIMEOUT", 0.25), socket.create_connection(address, timeout=2) as idle:
            closed(idle)
        with patch.object(service, "HANDSHAKE_TIMEOUT", 30), socket.create_connection(address, timeout=2) as idle:
            idle.sendall(b"\x16")
            self.assertEqual(self.request("/healthz", token=None), {"ok": True})
            self.server.shutdown()
            self.server.server_close()
            closed(idle)

    def test_auth_and_fixed_inputs(self):
        self.assertEqual(self.server.server_address[0], "127.0.0.1")
        self.assertEqual(self.request("/healthz", token=None), {"ok": True})
        self.request(RUNS, {"prompt": "bad"}, 401, token="wrong")
        self.request("/api/v1/capabilities", status=401, token=None)
        caps = self.request("/api/v1/capabilities")
        self.assertEqual((caps["provider"], caps["session"]), ("claude", "demo"))
        self.assertEqual(caps["limits"]["prompt_bytes"], 65536)
        self.assertIn("claude", caps["providers"])
        for body in ({"prompt": " "}, {"prompt": 4}, {"prompt": "hi", "argv": ["--unsafe"]},
                     '{"prompt":"a","prompt":"b"}', '{'):
            self.request(RUNS, body, 400)
        self.assertEqual(self.request(RUNS, {"prompt": "abc\u0000def"}, 400)["error"]["code"], "invalid_prompt")
        self.request(RUNS, {"prompt": "x" * 65537}, 413)
        self.assertFalse((self.home / "input").exists())
        with self.assertRaises(ValueError):
            service.create_server("../demo", 0, TOKEN, {})

    def test_attachment_scope_replay_and_busy(self):
        self.start_tls()
        local_token = "synthetic-managed-client"
        local = self.server.loopback_listener(local_token)
        self.serve(local)
        other = dict(token=local_token, listener=local)
        upload = "/api/v1/attachments"
        meta = self.request(upload + "?filename=lab.txt", b"secret-file-bytes", 201, **other)
        ident = meta["attachment_id"]
        link = upload + "/" + ident
        body = {"attachment_ids": [ident], "prompt": "my caption"}
        self.request(link, status=404)
        self.request(link, method="DELETE", status=404)
        self.request(RUNS, body, 404)
        path = self.start("BLOCK")
        self.request(RUNS, body, 409, **other)
        self.assertEqual(self.request(link, live=True, **other).read(), b"secret-file-bytes")
        self.request(path + "/cancel", "", 202)
        self.request(path + "/events")
        job = self.request(RUNS, body, 202, key="file1", **other)
        events = self.request(RUNS + "/" + job["run_id"] + "/events")
        self.assertNotIn("secret-file-bytes", json.dumps(events))
        self.assertEqual(events[-1]["attachments"], [meta])
        self.assertEqual(self.request(link, live=True).read(), b"secret-file-bytes")
        self.assertEqual(self.request(RUNS, body, 202, key="file1", **other), job)
        self.request(RUNS, dict(body, prompt="changed"), 409, key="file1", **other)
        self.request(RUNS, body, 404, key="file2", **other)
        self.request(link, method="DELETE", status=409)
        self.assertEqual(len(self.transcript.read_text().splitlines()), 1)

    def test_refused_launch_preserves_upload(self):
        item = self.request("/api/v1/attachments?filename=one", b"saved", 201)
        body = {"attachment_ids": [item["attachment_id"]], "return_attachments": True}
        with patch.object(service.subprocess, "Popen", side_effect=OSError):
            self.request(RUNS, body, 503)
        self.assertFalse(self.server.uploads.pending[item["attachment_id"]].reserved)
        accepted = self.request(RUNS, body, 202)
        event = self.request(RUNS + "/" + accepted["run_id"] + "/events")[-1]
        self.assertEqual(event["attachments"], [item])

    def test_attachment_validation_expiry_and_limits(self):
        path = "/api/v1/attachments"
        caps = self.request("/api/v1/capabilities")["limits"]
        self.assertEqual(caps["attachment_bytes"], 10485760)
        self.assertEqual(caps["attachments"], 4)
        for name in ("", "..", "..%2fother", "x%5cy", "a%00b", "a%0Ab", "%E2%80%AEabc",
                     ".hidden", "-flag", "%xx", "a"*201, "a&filename=b"):
            self.request(path + "?filename=" + name, b"x", 400)
        url = path + "?filename=doc.pdf"
        self.request(url, b"", 400)
        self.request(url, b"no", 401, token=None)
        with patch.object(service, "MAX_BYTES", 1):
            self.request(url, b"xx", 413)
        self.request(RUNS, dict(prompt="test", return_attachments="yes"), 400)
        for ids in ([], ["0"*32]*2, [str(i)*32 for i in range(5)], ["../x"], [None], 0, {}):
            self.request(RUNS, dict(attachment_ids=ids), 400)
        with patch("h_agent_attachments.MAX_PENDING", 1):
            ident = self.request(url, b"x", 201)["attachment_id"]
            self.request(url, b"x", 429)
            self.request(RUNS, {"attachment_ids": [ident], "prompt": "x"*65536}, 413)
            self.assertEqual(self.request(path + "/" + ident, method="DELETE"), {"deleted": ident})
            self.request(path + "/" + ident, status=404)
            ident = self.request(url, b"again", 201)["attachment_id"]
            self.server.uploads.pending[ident].expires = 0
            self.request(path + "/" + ident, status=404)
        self.assertFalse((self.home / "calls").exists())

    def test_lost_response_replays_original_admission(self):
        body = {"history_turns": 0, "prompt": "hello"}
        conn = http.client.HTTPConnection(*self.server.server_address, timeout=5)
        conn.request("POST", RUNS, json.dumps(body), {
            "Authorization": "Bearer " + TOKEN, "Content-Type": "application/json",
            "Idempotency-Key": "msg:42"})
        conn.close()  # No 202 or run_id reaches the caller.
        with self.server.changed:
            self.assertTrue(self.server.changed.wait_for(lambda: self.server.runs, 4))
            original = next(iter(self.server.runs))
        path = RUNS + "/" + original
        self.assertEqual(self.request(path + "/events")[-1]["status"], "completed")
        # Object order, whitespace and later changes in provider availability
        # must not turn a retry into another submission.
        with patch.object(service, "selectors", side_effect=AssertionError):
            job = self.request(RUNS, '{"prompt":"hello","history_turns":0}', 202, key="msg:42")
        self.assertEqual(job, {"run_id": original, "status": "running"})
        for field in ({"history_turns": 1}, {"prompt": "other"}, {"provider": "codex"},
                      {"conversation_id": "other"}, {"history_turns": False}):
            error = self.request(RUNS, {**body, **field}, 409, key="msg:42")
            self.assertEqual(error["error"]["code"], "idempotency_conflict")
        self.assertEqual((self.home / "calls").read_text().splitlines(), ["invoked"])
        self.assertEqual(json.loads(self.transcript.read_text())["run_id"], original)
        self.assertNotIn("msg:42", self.transcript.read_text())

    def test_concurrent_retries_share_pending_worker(self):
        body = {"prompt": "BLOCK"}
        owner_ready, retry_ready, proceed = threading.Event(), threading.Event(), threading.Event()
        admission = self.server.admission
        read = service.Run.read

        def delayed(run, prompt):
            proceed.wait(4)
            read(run, prompt)

        def waiting(run, *, owner):
            (owner_ready if owner else retry_ready).set()
            return admission(run, owner=owner)

        with patch.object(service.Run, "read", delayed), patch.object(self.server, "admission", waiting), \
                ThreadPoolExecutor(max_workers=2) as pool:
            try:
                first = pool.submit(self.request, RUNS, body, 202, key="same")
                self.assertTrue(owner_ready.wait(3))
                again = pool.submit(self.request, RUNS, body, 202, key="same")
                self.assertTrue(retry_ready.wait(3))
                error = self.request(RUNS, {"prompt": "different"}, 409, key="same")
                self.assertEqual(error["error"]["code"], "idempotency_conflict")
                self.assertEqual(self.request(RUNS, body, 409, key="new")["error"]["code"], "busy")
            finally:
                proceed.set()
            self.assertEqual(first.result(), again.result())
        job = first.result()
        path = RUNS + "/" + job["run_id"]
        self.assertEqual(self.request(RUNS, body, 202, key="same"), job)
        self.request(path + "/cancel", "", 202)
        self.assertEqual(self.request(path + "/events")[-1]["status"], "cancelled")
        self.assertEqual(self.request(RUNS, body, 202, key="same"), job)
        other = self.request(RUNS, {"prompt": "FAIL"}, 202, key="new")
        self.assertEqual(self.request(RUNS + "/" + other["run_id"] + "/events")[-1]["status"], "failed")
        self.assertEqual(self.request(RUNS, {"prompt": "FAIL"}, 202, key="new"), other)

    def test_key_scope_validation_and_eviction(self):
        self.assertEqual(self.request("/api/v1/capabilities")["limits"]["idempotency_key_bytes"], 128)
        local = self.server.loopback_listener("other-bearer")
        self.serve(local)
        data = {"messages": ["one", "two"], "store": False}
        for invalid in ("", "has space", "x,y", "a" * 129):
            error = self.request(RUNS, data, 400, key=invalid)
            self.assertEqual(error["error"]["code"], "invalid_idempotency_key")
        with closing(http.client.HTTPConnection(*self.server.server_address, timeout=5)) as conn:
            conn.putrequest("POST", RUNS)
            conn.putheader("Authorization", "Bearer " + TOKEN)
            conn.putheader("Idempotency-Key", "duplicate")
            conn.putheader("Idempotency-Key", "duplicate")
            conn.putheader("Content-Type", "application/json")
            conn.putheader("Content-Length", "2")
            conn.endheaders(b"{}")
            self.assertEqual(json.load(conn.getresponse())["error"]["code"], "invalid_idempotency_key")
        self.assertFalse((self.home / "calls").exists())
        key = "a" * 128
        self.request(RUNS, {"prompt": ""}, 400, key=key)
        with patch.object(service, "MAX_RUNS", 1):
            jobs = []
            for options in ({}, {"listener": local, "token": "other-bearer"}, {}):
                job = self.request(RUNS, data, 202, key=key, **options)
                self.request(RUNS + "/" + job["run_id"] + "/events")
                jobs.append(job["run_id"])
            self.assertEqual(len(set(jobs)), 3)
            self.assertFalse(self.transcript.exists())

    def test_message_batch_is_one_turn(self):
        self.assertEqual(self.request("/api/v1/capabilities")["limits"]["messages"], 2)
        for data in ({"messages": []}, {"messages": ["x", "y", "z"]},
                     {"prompt": "x", "messages": ["y"]}, {"messages": ["x", " "]}):
            self.request(RUNS, data, 400)
        self.request(RUNS, {"messages": ["x" * 65534, "y"]}, 413)
        run_id = self.request(RUNS, {"messages": ["one", "two"]}, 202)["run_id"]
        events = self.request(RUNS + "/" + run_id + "/events")
        self.assertEqual(events[-1]["type"], "run.completed")
        self.assertEqual(json.loads(self.transcript.read_text())["prompt"], "one\n\ntwo")

    def test_replay_history_and_failure(self):
        path = self.start("first $(literal)")
        events = self.request(path + "/events")
        self.assertEqual(events[0]["type"], "run.started")
        self.assertEqual(events[-1]["type"], "run.completed", events)
        self.assertEqual(self.request(path)["result"], events[-1])
        self.assertEqual(self.request(path + "/events?after=1"), events[1:])
        self.assertEqual(self.request(path + "/events", last=1), events[1:])
        self.assertEqual(self.request(path + "/events?after=0", last=1), events)
        self.request(path + "/events", last="no", status=400)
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

    def test_repeated_tool_warning_survives_terminal_outcomes(self):
        for ending, status in (("OK", "completed"), ("FAIL", "failed"), ("BLOCK", "cancelled")):
            path = self.start("REPEAT " + ending)
            if ending == "BLOCK":
                stream = self.request(path + "/events?after=3", live=True)
                self.assertEqual(stream.readline(), b"id: 4\n")
                self.assertEqual(json.loads(stream.readline()[6:])["repeat_count"], 3)
                stream.close()
                self.request(path + "/cancel", "", 202)
            events = self.request(path + "/events")
            self.assertEqual(events[3]["repeat_count"], 3)
            self.assertEqual(events[-1]["status"], status)
            self.assertEqual(events[-1]["tool_repetition"], {"tool": "Read", "count": 3})
            self.assertEqual(self.request(path)["result"], events[-1])
            self.assertNotIn("SECRET", repr(events))
        self.assertNotIn("SECRET", self.transcript.read_text())
        self.assertNotIn("tool_repetition", self.transcript.read_text())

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

    def turn(self, prompt, **options):
        terminal = self.request(self.start(prompt, **options) + "/events")[-1]
        self.assertEqual(terminal["status"], "completed", terminal)
        return terminal

    def test_provider_change_is_one_turn_only(self):
        codex = self.home / "codex"
        codex.write_text("""#!/bin/sh
cat >"$HOME/input"
echo '{"type":"item.completed","item":{"type":"agent_message","text":"codex answer"}}'
echo '{"type":"turn.completed"}'
""")
        codex.chmod(0o700)
        path = self.start("alternate", provider="codex")
        events = self.request(path + "/events")
        self.assertTrue(all(event["provider"] == "codex" for event in events))
        self.assertEqual(self.request(path)["result"]["response"], "codex answer")
        self.assertEqual(self.turn("back")["provider"], "claude")
        self.assertIn("codex answer", (self.home / "input").read_text())

    def test_independent_agents_and_restart(self):
        name = "hui-" + "7" * 32
        self.turn("shared with CLI")
        self.assertEqual(json.loads(self.transcript.read_text())["prompt"], "shared with CLI")
        self.turn("first agent", conversation_id=name)
        self.server.shutdown()
        self.server.server_close()
        self.launch("other")
        self.assertEqual(self.request(SESSIONS)["sessions"], [])
        self.request(SESSIONS + "/demo/history", status=404)
        self.request(SESSIONS + "/demo", method="DELETE", status=404)
        self.turn("second agent", conversation_id=name)
        self.assertEqual((self.home / "input").read_text(), "second agent")
        self.turn("private demo", conversation_id="demo")
        self.launch("demo")
        self.assertEqual(self.request(SESSIONS)["sessions"], ["demo", name])
        self.turn("again", conversation_id=name)
        text = (self.home / "input").read_text()
        self.assertIn("first agent", text)
        self.assertNotIn("second agent", text)
        self.assertEqual(json.loads(self.transcript.read_text())["prompt"], "shared with CLI")

    def test_fork_through_selected_exchange(self):
        source = SESSIONS + "/demo"
        self.turn("first")
        second = self.turn("second", history_turns=0)
        self.turn("exclude from branch")
        rows = self.request(source + "/history")["exchanges"]
        for target, point in (("by-turn", {"turn": 2}), ("by-id", {"run_id": second["run_id"]})):
            data = {"conversation_id": target, **point}
            result = self.request(source + "/fork", data)
            self.assertEqual(result, {"conversation_id": target})
            history = SESSIONS + "/" + target + "/history"
            self.assertEqual(self.request(history)["exchanges"], rows[:2])
            self.turn("continue", conversation_id=target)
            self.assertNotIn("exclude from branch", (self.home / "input").read_text())
            error = self.request(source + "/fork", data, 409)
            self.assertEqual(error["error"]["code"], "session_exists")
        self.assertEqual(self.request(source + "/history")["exchanges"], rows)
        self.request(SESSIONS + "/by-id/fork", {"conversation_id": "private", "turn": 1})
        self.assertEqual(self.request(SESSIONS + "/private/history")["exchanges"], rows[:1])
        self.assertFalse(self.transcript.with_name("private.jsonl").exists())

    def test_invalid_fork_points_do_not_publish(self):
        self.turn("first")
        source = SESSIONS + "/demo"
        data = {"conversation_id": "target"}
        for opts in ({"turn": None}, {"turn": 0}, {"turn": -1}, {"turn": True}, {"turn": "1"},
                     {"turn": 1.5}, {"turn": 1, "run_id": "a" * 32}, {"run_id": None},
                     {"run_id": ""}, {"run_id": "X" * 32}, {"run_id": []}, {"offset": 1}):
            self.request(source + "/fork", {**data, **opts}, 400)
        self.request(source + "/rename", dict(data, turn=1), 400)
        for opts in ({"turn": 2}, {"run_id": "0" * 32}):
            error = self.request(source + "/fork", {**data, **opts}, 404)
            self.assertEqual(error["error"]["code"], "turn_not_found")
        self.assertEqual(self.request(SESSIONS)["sessions"], ["demo"])

    def test_pages_copy_move_and_busy(self):
        self.turn("one")
        self.assertEqual(self.turn("two", history_turns=0)["history_turns_included"], 0)
        self.assertEqual(self.turn("three", history_age="0")["history_turns_included"], 0)
        source = SESSIONS + "/demo"
        page = self.request(source + "/history?limit=2")
        self.assertEqual([r["prompt"] for r in page["exchanges"]], ["two", "three"])
        self.assertTrue(page["has_more"])
        before = "?before=" + page["next_cursor"]
        self.turn("four", history_budget_bytes=0)
        older = self.request(source + "/history" + before)
        self.assertEqual([r["prompt"] for r in older["exchanges"]], ["one"])
        self.assertFalse(older["has_more"])
        self.assertIsNone(older["next_cursor"])
        self.request(source + "/fork", {"conversation_id": "copy"})
        self.request(source + "/rename", {"conversation_id": "copy"}, 409)
        self.request(SESSIONS + "/copy/history" + before, status=400)
        self.request(SESSIONS + "/copy/rename", {"conversation_id": "moved"})
        self.request(SESSIONS + "/copy/history", status=404)
        self.assertEqual(self.request(SESSIONS + "/moved/history")["exchanges"],
                         self.request(source + "/history")["exchanges"])
        with self.server.sessions.lock("moved"):
            self.request(source + "/fork", {"conversation_id": "moved"}, 409)
            self.request(SESSIONS + "/moved", method="DELETE", status=409)
        self.assertEqual(self.request(source, method="DELETE"), {"forgotten": "demo"})
        self.assertFalse(self.transcript.exists())
        self.request(SESSIONS + "/moved/rename", {"conversation_id": "demo"})
        self.assertTrue(self.transcript.is_file())

    def test_no_store_and_external_pairs(self):
        self.turn("one shot", store=False)
        history = [{"role": "user", "content": "earliest"},
                   {"role": "assistant", "content": "a" * 8000}] * 4
        self.assertEqual(self.turn("external", history=history)["history_turns_included"], 4)
        self.assertIn("earliest", (self.home / "input").read_text())
        self.assertEqual(self.turn("zero", history=history, history_age=0)["history_turns_included"], 0)
        self.assertFalse(self.transcript.parent.exists())

    def test_reject_invalid_limits_conflicts_and_links(self):
        for options in ({"history_turns": True}, {"history_turns": 65}, {"history_budget_bytes": -1},
                        {"history_age": "1y"}, {"history_age": False}, {"store": None},
                        {"conversation_id": "../bad"}, {"store": False, "conversation_id": "x"},
                        {"history": [], "conversation_id": "x"}, {"history": [], "store": True},
                        {"history": [{"role": "user", "content": "incomplete"}]},
                        {"store": False, "history_turns": 2}):
            self.request(RUNS, {"prompt": "bad", **options}, 400)
        self.assertFalse((self.home / "input").exists())
        self.turn("safe")
        other = self.transcript.parent / ".served"
        other.symlink_to(self.transcript.parent)
        self.request(SESSIONS + "/x/history", status=503)
        self.request(SESSIONS + "/demo/fork", {"conversation_id": "x"}, 503)
        self.assertFalse((self.transcript.parent / "x.jsonl").exists())
        self.request(SESSIONS + "/%2E%2E/history", status=400)

    def test_pending_host_action_shares_job_slot_and_cancels(self):
        folder = self.home / "requests"
        folder.mkdir(mode=0o700)
        self.server.child_env.update(H_AGENT_SERVE_MANAGE="host", H_AGENT_SERVE_HOST_DIR=str(folder))
        job = self.request("/api/v1/host-requests", {"action": "tui", "provider": "claude"}, 202)
        path = RUNS + "/" + job["run_id"]
        stream = self.request(path + "/events?after=1", live=True)
        self.assertEqual(stream.readline(), b"id: 2\n")
        pending = json.loads(stream.readline()[6:])
        self.assertEqual(pending["state"], "pending_consent")
        self.assertEqual(pending["provider"], "h-agent")
        stream.close()
        self.request(RUNS, {"prompt": "busy"}, 409)
        self.request(path + "/cancel", "", 202)
        terminal = self.request(path + "/events")[-1]
        self.assertEqual(terminal["type"], "run.cancelled")
        self.assertEqual(self.request(path)["result"], terminal)
        self.assertEqual(list(folder.iterdir()), [])
        self.assertFalse((self.home / "input").exists())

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
