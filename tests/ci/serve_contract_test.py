# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Check the documented wire contract through an installed h-agent.

Use only loopback, a temporary HOME and synthetic CLI executables. The
vendor boundary is recorded because the real binaries require accounts.
"""
import http.client
import json
import os
from pathlib import Path
import re
import secrets
import select
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]
SPEC = json.loads((ROOT / "api/v1/openapi.yaml").read_text(encoding="utf-8"))
GUIDE = (ROOT / "docs/serve.md").read_text(encoding="utf-8")
PROVIDERS = ("claude", "codex", "grok", "agy")

# Each response uses the native schema so that a wrong provider adapter,
# a broken prompt handoff or a leaked service variable fails the round trip.
RECORDER = r'''#!/usr/bin/env python3
import json, os, sys
from pathlib import Path
cli = Path(sys.argv[0]).name
assert not any(k.startswith("H_AGENT_SERVE_") for k in os.environ)
assert not {"BACKEND_TOKEN", "TELEGRAM_BOT_TOKEN", "_H_AGENT_SESSION_SCOPE"} & os.environ.keys()
if os.environ.get("CHECK_LOCAL_CLAUDE"):
    assert os.environ["ANTHROPIC_BASE_URL"] == "http://127.0.0.1:9"
    assert os.environ["ANTHROPIC_DEFAULT_SONNET_MODEL"] == "lab-local"
    assert "--dangerously-skip-permissions" not in sys.argv
if os.environ.get("CHECK_ACCOUNT"):
    root = Path(os.environ["CLAUDE_CONFIG_DIR" if cli == "claude" else "GROK_HOME"])
    expected = "fixture-secret-" + cli if root.name == "work" else None
    assert os.environ.get("CLAUDE_CODE_OAUTH_TOKEN") == (expected if cli == "claude" else None)
    assert os.environ.get("XAI_API_KEY") == (expected if cli == "grok" else None)
prompt = sys.stdin.read()
if cli == "agy":
    prompt = json.loads(prompt)["message"]["content"]
with (Path.home() / "calls").open("a") as out:
    print(json.dumps([cli, sys.argv[1:], prompt]), file=out)
if "H_AGENT_OUTBOX" in os.environ:
    outbox = Path(os.environ["H_AGENT_OUTBOX"])
    target = outbox / "response.txt"
    action = prompt.splitlines()[-1]
    if action == "return a file":
        line = next(line for line in prompt.splitlines() if line.startswith("[attachment] "))
        path, _ = json.JSONDecoder().raw_decode(line[len("[attachment] "):])
        assert Path(path).read_bytes() == b"\x00binary-content-only\xff"
        target.write_bytes(b"reply-content-only")
    elif action == "link":
        target.symlink_to(Path.home() / "calls")
    elif action == "hardlink":
        os.link(Path.home() / "calls", target)
    elif action == "fifo":
        os.mkfifo(target)
    elif action == "directory":
        target.mkdir()
    elif action == "too-big":
        with target.open("wb") as f:
            f.truncate(10485761)
    elif action == "excess":
        for i in range(5):
            (outbox / str(i)).write_text("reply")
reply = "answer-" + cli
events = {
    "claude": [{"type":"assistant","message":{"content":[],"usage":{"input_tokens":75}}},
               {"type":"result", "subtype":"success", "is_error":False, "result":reply}],
    "codex": [{"type":"item.completed", "item":{"type":"agent_message", "text":reply}},
              {"type":"turn.completed", "usage":{"input_tokens":11,"output_tokens":2}}],
    "grok": [{"type":"text", "data":reply}, {"type":"end", "stopReason":"end_turn"}],
    "agy": [{"event":"result", "result":{"status":"SUCCESS", "response":reply}}],
}
if cli == "claude" and prompt == "check the build":
    for i in range(3):
        print(json.dumps({"type": "assistant", "message": {"content": [{
            "type": "tool_use", "name": "Read", "id": str(i),
            "input": {"file_path": "fixture-secret-tool-argument"}}]}}))
for event in events[cli]:
    print(json.dumps(event))
'''


class Contract(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        cls.root = Path(tmp.name)
        cls.bin = cls.root / "install/bin"
        env = dict(HOME=tmp.name, PATH=os.environ["PATH"])
        subprocess.run(["make", "-s", "install", "PREFIX=" + str(cls.bin.parent)],
                       cwd=ROOT, env=env, check=True, timeout=30)
        for provider in PROVIDERS:
            exe = cls.bin / provider
            exe.write_text(RECORDER)
            exe.chmod(0o700)
        (cls.bin / "python3").symlink_to(sys.executable)

    def setUp(self):
        self.home = Path(tempfile.mkdtemp(dir=self.root))
        self.token = secrets.token_urlsafe(24)
        self.start(AGENT_SKIP_PERMISSIONS="0")
        self.addCleanup(self.stop)

    def start(self, *args, **settings):
        if hasattr(self, "process"):
            self.stop()
        env = dict(HOME=str(self.home), TMPDIR=str(self.home), LANG="C.UTF-8",
                   PATH=str(self.bin) + os.pathsep + os.defpath, AGENT_MCP="0",
                   AGENT_CAPTURE="0", **settings,
                   BACKEND_TOKEN=self.token, TELEGRAM_BOT_TOKEN=self.token,
                   H_AGENT_SERVE_TOKEN=self.token)
        self.process = subprocess.Popen(
            [self.bin / "h-agent", "serve", *args, "research"], cwd=self.home, env=env,
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
        self.assertTrue(select.select([self.process.stderr], [], [], 10)[0], "no startup line")
        line = self.process.stderr.readline()
        self.assertFalse(self.token.encode() in line)
        match = re.search(rb"http://127\.0\.0\.1:(\d+)", line)
        self.assertIsNotNone(match, "serve did not print its loopback port")
        self.port = int(match[1])

    def stop(self):
        if self.process.poll() is None:
            self.process.terminate()
        try:
            self.process.wait(timeout=10)
        finally:
            if self.process.poll() is None:
                self.process.kill()
                self.process.wait()
            self.process.stderr.close()

    def request(self, method, path, body=None, status=200, auth=True, key=None):
        headers = {"Content-Type": "application/json"}
        if key is not None:
            headers["Idempotency-Key"] = key
        if auth:
            headers["Authorization"] = "Bearer " + self.token
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=12)
        try:
            if isinstance(body, bytes):
                payload = body
                headers["Content-Type"] = "application/octet-stream"
            else:
                payload = None if body is None else json.dumps(body, ensure_ascii=False).encode()
            conn.request(method, path, payload, headers)
            reply = conn.getresponse()
            raw = reply.read()
            self.assertFalse(self.token.encode() in raw)
            self.assertNotIn(b"fixture-secret-", raw)
            self.assertEqual(reply.status, status, (method, path))
            if reply.getheader("Content-Disposition"):
                self.assertEqual(reply.getheader("X-Content-Type-Options"), "nosniff")
                self.assertEqual(reply.getheader("Cache-Control"), "no-store")
                self.assertTrue(reply.getheader("Content-Disposition").startswith("attachment;"))
                return raw
            if reply.getheader("Content-Type") == "text/event-stream":
                events = []
                for frame in raw.decode().split("\n\n"):
                    if not frame or frame.startswith(":"):
                        continue
                    cursor, data = frame.splitlines()
                    self.assertTrue(data.startswith("data: "))
                    event = json.loads(data[6:])
                    self.assertEqual(cursor, "id: " + str(event["sequence"]))
                    events.append(event)
                return events
            self.assertEqual(reply.headers.get_content_type(), "application/json")
            result = json.loads(raw)
            if status >= 400:
                self.assertIsInstance(result["error"]["code"], str)
            return result
        finally:
            conn.close()

    def turn(self, body, provider):
        accepted = self.request("POST", "/api/v1/runs", body, 202)
        self.assertEqual(accepted["status"], "running")
        ident = accepted["run_id"]
        self.assertRegex(ident, "^[a-f0-9]{32}$")
        path = "/api/v1/runs/" + ident
        events = self.request("GET", path + "/events")
        self.assertEqual(events[0]["type"], "run.started")
        self.assertEqual(events[-1]["type"], "run.completed")
        for index, event in enumerate(events, 1):
            self.assertEqual((event["run_id"], event["provider"], event["sequence"]),
                             (ident, provider, index))
        self.assertEqual(self.request("GET", path + "/events?after=1"), events[1:])
        self.assertEqual(self.request("GET", path)["result"], events[-1])
        self.assertEqual(events[-1]["response"], "answer-" + provider)
        return events[-1]

    def test_attachment_roundtrip_all_providers(self):
        import base64
        raw = b"\x00binary-content-only\xff"
        path = "/api/v1/attachments"
        for cli in PROVIDERS:
            with self.subTest(cli=cli):
                item = self.request("POST", path + "?filename=test%20file.bin", raw, 201)
                self.assertEqual(item["size_bytes"], len(raw))
                self.assertEqual(item["filename"], "test file.bin")
                self.assertEqual(item["direction"], "in")
                result = self.turn(dict(provider=cli, prompt="return a file",
                                        attachment_ids=[item["attachment_id"]], return_attachments=True), cli)
                source, reply = result["attachments"]
                self.assertEqual(source, item)
                self.assertEqual(reply["direction"], "out")
                self.assertEqual(reply["filename"], "response.txt")
                for meta, content in ((source, raw), (reply, b"reply-content-only")):
                    link = path + "/" + meta["attachment_id"]
                    self.assertEqual(self.request("GET", link), content)
                history = self.request("GET", "/api/v1/sessions/research/history")["exchanges"]
                self.assertEqual(history[-1]["attachments"], result["attachments"])
                self.assertIn("test file.bin", history[-1]["prompt"])
                self.assertIn("return a file", history[-1]["prompt"])
                blobs = ((self.home / "calls").read_bytes()
                         + (self.home / ".h-agent/sessions/research.jsonl").read_bytes()
                         + json.dumps([history, result]).encode())
                for marker in (b"binary-content-only", b"reply-content-only", base64.b64encode(raw)):
                    self.assertNotIn(marker, blobs)
        self.assertEqual(len(list(self.home.glob(".h-agent-files-*"))), 4)
        self.stop()
        self.assertFalse(list(self.home.glob(".h-agent-files-*")))

    def test_no_attachment_fallback_to_arbitrary_paths(self):
        item = self.request("POST", "/api/v1/attachments?filename=safe", b"safe", 201)
        first = self.turn({"attachment_ids": [item["attachment_id"]]}, "claude")
        self.assertEqual(first["attachments"], [item])
        for bad in ("link", "fifo", "hardlink", "too-big", "directory"):
            result = self.turn(dict(prompt=bad, return_attachments=True, store=False), "claude")
            self.assertEqual(result["attachment_error"], "invalid_reply_file")
            self.assertNotIn("attachments", result)
        self.request("GET", "/api/v1/attachments/" + item["attachment_id"], status=404)
        self.assertNotIn("attachments", self.request(
            "GET", "/api/v1/sessions/research/history")["exchanges"][0])
        result = self.turn(dict(provider="codex", prompt="excess", return_attachments=True, history=[]), "codex")
        self.assertEqual(len(result["attachments"]), 4)
        self.assertEqual(result["attachment_error"], "too_many_files")

    def test_fixed_then_rich_then_fixed(self):
        caps = self.request("GET", "/api/v1/capabilities")
        self.assertEqual((caps["session"], caps["provider"]), ("research", "claude"))
        for key in ("turns", "age_seconds", "budget_bytes"):
            self.assertTrue({"default", "max"} <= caps["limits"]["history"][key].keys())
        self.turn({"prompt": "fixed first"}, "claude")
        name = "hui-" + "a" * 32
        for index, provider in enumerate(PROVIDERS):
            info = caps["providers"][provider]
            self.assertTrue(info["installed"] and info["available"])
            self.assertIn(info["streaming"], ("delta", "message", "delta+message"))
            self.assertTrue({"allowed", "preferences"} <= info["model"].keys())
            for key in ("efforts", "profiles", "accounts"):
                self.assertIsInstance(info[key], list)
            self.assertEqual(info["efforts"][0], "")
            response = self.turn({"prompt": "question " + provider, "provider": provider,
                                  "effort": info["efforts"][0],
                                  "conversation_id": name, "history_turns": 1}, provider)
            self.assertEqual(response["history_turns_included"], min(index, 1))
            sent = json.loads((self.home / "calls").read_text().splitlines()[-1])[2]
            self.assertEqual(response["rendered_prompt_bytes"], len(sent.encode()))
            self.assertEqual(response["history_bytes_included"], len(sent.encode()) - len("question " + provider))
            if provider == "claude":
                self.assertEqual(response["context_tokens"], 75)
            if provider == "codex":
                self.assertNotIn("context_tokens", response)
                self.assertEqual(response["usage"]["input_tokens"], 11)
        self.turn({"prompt": "fixed again"}, "claude")
        calls = [json.loads(row) for row in (self.home / "calls").read_text().splitlines()]
        self.assertEqual([row[0] for row in calls], ["claude", *PROVIDERS, "claude"])
        for previous, (_, _, text) in zip(PROVIDERS, calls[2:-1]):
            self.assertIn("answer-" + previous, text)
            self.assertNotIn("fixed first", text)
        self.assertIn("fixed first", calls[-1][2])
        self.assertNotIn("question agy", calls[-1][2])
        self.assertEqual(self.request("DELETE", "/api/v1/sessions/" + name), {"forgotten": name})

    def test_retry_repetition_and_fork(self):
        runs = "/api/v1/runs"
        source = "/api/v1/sessions/research"
        body = {"prompt": "check the build", "provider": "claude"}
        first = self.request("POST", runs, body, 202, key="client-1")
        path = runs + "/" + first["run_id"]
        events = self.request("GET", path + "/events")
        self.assertEqual([e["repeat_count"] for e in events if "repeat_count" in e], [3])
        self.assertEqual(events[-1]["tool_repetition"], {"tool": "Read", "count": 3})
        self.assertEqual(self.request("GET", path)["result"], events[-1])
        self.assertEqual(self.request("POST", runs, body, 202, key="client-1"), first)
        self.turn({"prompt": "original only", "provider": "codex"}, "codex")
        self.request("POST", source + "/fork", {"conversation_id": "draft", "run_id": first["run_id"]})
        self.turn({"prompt": "branch only", "provider": "grok", "conversation_id": "draft"}, "grok")
        calls = [json.loads(row) for row in (self.home / "calls").read_text().splitlines()]
        self.assertEqual([c[0] for c in calls], ["claude", "codex", "grok"])
        self.assertIn("answer-claude", calls[-1][2])
        self.assertNotIn("original only", calls[-1][2])
        for name, last in (("research", "original only"), ("draft", "branch only")):
            history = self.request("GET", "/api/v1/sessions/" + name + "/history")
            self.assertEqual([r["prompt"] for r in history["exchanges"]], [body["prompt"], last])

    def test_documented_examples(self):
        examples = re.findall(r"^```json\n(.+?)\n```", GUIDE, re.M | re.S)
        turns = [body for body in map(json.loads, examples) if "prompt" in body]
        self.assertTrue(turns)
        for body in turns:
            self.turn(body, body.get("provider", "claude"))
        self.assertEqual(self.request("GET", "/api/v1/sessions")["sessions"], ["routing"])
        self.assertEqual(SPEC["openapi"], "3.1.0")
        for ref in re.findall(r'"\$ref": "([^"]+)"', json.dumps(SPEC)):
            node = SPEC
            for key in ref.split("/")[1:]:
                node = node[key]
        for path, methods in SPEC["paths"].items():
            if path == "/healthz":
                self.assertEqual(self.request("GET", path, auth=False), {"ok": True})
                continue
            if path == "/api/v1/pair":
                self.request("POST", path, status=404, auth=False)
                continue
            for method in methods:
                concrete = re.sub(r"\{[^}]+\}", "a" * 32, path)
                with self.subTest(path=path, method=method):
                    self.request(method.upper(), concrete, status=401, auth=False)

    def test_management_discovery_matches_the_spec(self):
        management = self.request("GET", "/api/v1/capabilities")["management"]
        self.assertEqual(management["enabled"], [])
        advertised = set()
        for op in management["operations"]:
            verb, path = op["method"].lower(), op["path"]
            self.assertIn(verb, SPEC["paths"][path])
            self.assertEqual(op["state"], "enabled" if op["group"] is None else "disabled")
            advertised.add((verb, path))
        documented = {(verb, path) for path, methods in SPEC["paths"].items()
                      if path.startswith("/api/v1/") and
                      path.split("/")[3] not in ("capabilities", "runs", "sessions", "pair", "attachments")
                      for verb in methods}
        self.assertEqual(advertised, documented)

        ids = {op["id"] for op in management["host_only"]}
        self.assertTrue({"setup.provider", "setup.telegram", "setup.serve", "setup.voice", "client.telegram", "client.web",
                         "host.consent", "install", "native.options", "native.mcp", "mcp.add.custom"} <= ids)
        operations = [op for methods in SPEC["paths"].values() for op in methods.values()]
        self.assertEqual(len({op["operationId"] for op in operations}), len(operations))
        self.assertTrue(all(op["tags"] for op in operations))

    def test_profile_checks_are_read_only(self):
        path = "/api/v1/profiles/check"
        self.request("GET", path, status=403)
        self.start("--manage", "read")
        self.assertEqual(self.request("GET", path)["profiles"], [])
        profiles = self.home / ".config/h-agent/profiles"
        for folder in (profiles.parent.parent, profiles.parent, profiles):
            folder.mkdir(mode=0o700, exist_ok=True)
        (profiles / "ok.json").write_text('{"providers":{"claude":{"tools":["Read"]}}}')
        (profiles / "bad.json").write_text('{"token":"private"}')
        rows = self.request("GET", path)["profiles"]
        self.assertEqual(rows, [{"name":"bad", "valid":False}, {"name":"ok", "valid":True}])
        self.assertEqual(self.request("GET", path + "?name=ok")["profiles"], rows[1:])
        self.assertFalse(self.request("GET", path + "?name=missing")["profiles"][0]["valid"])
        self.assertTrue(self.request("GET", path + "?name=default")["profiles"][0]["valid"])
        for query in ("?name=", "?name=../x", "?name=a&name=b", "?unknown=1"):
            self.request("GET", path + query, status=400)
        self.assertEqual(self.request("GET", "/api/v1/profiles")["profiles"][0]["providers"],
                         {"claude": {"tools": ["Read"]}})
        self.assertFalse((self.home / "calls").exists())

    def test_run_options_reach_the_selected_executable_only(self):
        profiles = self.home / ".config/h-agent/profiles"
        for folder in (profiles.parent.parent, profiles.parent, profiles):
            folder.mkdir(mode=0o700, exist_ok=True)
        (profiles / "review.json").write_text('{"effort":"high"}')
        for provider in PROVIDERS:
            self.turn({"provider": provider, "model": "qa-model", "profile": "review",
                       "effort": "low", "account": "default", "prompt": "literal -m",
                       "store": False}, provider)
        rows = [json.loads(row) for row in (self.home / "calls").read_text().splitlines()]
        self.assertEqual(len(rows), len(PROVIDERS))
        for provider, (cli, argv, prompt) in zip(PROVIDERS, rows):
            self.assertEqual((cli, prompt), (provider, "literal -m"))
            self.assertIn("qa-model", argv)
            self.assertIn("low", " ".join(argv))
        self.assertEqual(self.request("GET", "/api/v1/sessions")["sessions"], [])

    def test_saved_account_is_selected_for_one_turn_only(self):
        self.start(CHECK_ACCOUNT="1")
        for cli in ("claude", "grok"):
            env = dict(HOME=str(self.home), PATH=str(self.bin) + os.pathsep + os.defpath)
            subprocess.run([self.bin / "h-agent", "account", "prepare", cli, "work"],
                           env=env, stdout=subprocess.DEVNULL, check=True, timeout=5)
            key = self.home / ".config/h-agent/accounts" / cli / "work/.h-agent-token"
            key.write_text("fixture-secret-" + cli)
            key.chmod(0o600)
            self.assertIn({"provider": cli, "name": "work", "state": "prepared"},
                          self.request("GET", "/api/v1/accounts")["accounts"])
            self.request("GET", "/api/v1/capabilities")
            body = {"provider": cli, "prompt": "hello", "store": False}
            self.turn(dict(body, account="work"), cli)
            self.turn(body, cli)

    def test_profile_per_provider(self):
        profiles = self.home / ".config/h-agent/profiles"
        for folder in (profiles.parent.parent, profiles.parent, profiles):
            folder.mkdir(mode=0o700, exist_ok=True)
        choices = {cli: {"model": "qa-" + cli, "effort": "low"} for cli in PROVIDERS}
        choices["claude"]["tools"] = ["Read"]
        choices["grok"]["tools"] = ["read_file", "grep"]
        (profiles / "mixed.json").write_text(json.dumps({"providers": choices}))
        self.start(AGENT_LAUNCH_PROFILE="mixed")
        caps = self.request("GET", "/api/v1/capabilities")
        self.assertEqual(caps["settings"]["claude_tools"], ["Read"])
        for cli in PROVIDERS:
            self.assertEqual(caps["providers"][cli]["model"]["preferences"], [{"model": "qa-" + cli}])
            self.turn({"provider": cli, "messages": ["one", "two"], "store": False}, cli)
        for cli, argv, text in map(json.loads, (self.home / "calls").read_text().splitlines()):
            self.assertIn("qa-" + cli, argv)
            self.assertIn("low", " ".join(argv))
            self.assertEqual(text, "one\n\ntwo")
            if cli == "claude":
                self.assertIn("Read", argv)
                self.assertNotIn("Bash", argv)
            if cli == "grok":
                self.assertIn("read_file,grep", argv)

    def test_cloud_mcp_profiles_reach_codex(self):
        profiles = self.home / ".config/h-agent/profiles"
        for folder in (profiles.parent.parent, profiles.parent, profiles):
            folder.mkdir(mode=0o700)
        (profiles / "default.json").write_text('{"cloud_mcp":false}')
        (profiles / "native.json").write_text('{"cloud_mcp":true}')
        (profiles / "bad.json").write_text('{"cloud_mcp":"false"}')
        caps = self.request("GET", "/api/v1/capabilities")
        self.assertTrue(caps["providers"]["codex"]["available"])
        self.assertFalse(caps["settings"]["mcp_injection"])
        body = {"provider": "codex", "prompt": "test", "store": False}
        error = self.request("POST", "/api/v1/runs", dict(body, profile="bad"), 422)
        self.assertEqual(error["error"]["code"], "invalid_profile")
        self.turn(body, "codex")
        self.turn(dict(body, profile="native"), "codex")
        self.turn(body, "codex")
        calls = [json.loads(row) for row in (self.home / "calls").read_text().splitlines()]
        self.assertEqual(["features.apps=false" in argv for _, argv, _ in calls], [True, False, True])

    def test_refusals_do_not_start_vendor(self):
        for key in ("argv", "env", "cwd", "token", "provider_url", "skip_permissions"):
            self.request("POST", "/api/v1/runs", {"prompt": "x", key: "blocked"}, 400)
        for path, body in (("/probe", {"profile": "lab"}), ("/mcp", {"template": "docs"}),
                           ("/host-requests", {"action": "tui", "provider": "claude"}),
                           ("/accounts/codex/work/prepare", {})):
            self.assertEqual(self.request("POST", "/api/v1" + path, body, 403)["error"]["code"],
                             "management_disabled")
        self.assertFalse((self.home / "calls").exists())

    def test_profile_settings_match_the_launched_child(self):
        config = self.home / ".config"
        for folder in (config, config / "h-agent", config / "h-agent/profiles"):
            folder.mkdir(mode=0o700)
        (config / "h-agent/profiles/lab.json").write_text(json.dumps({
            "provider_url": "http://127.0.0.1:9/v1", "model": "lab-local", "skip_permissions": False}))
        self.start(AGENT_LAUNCH_PROFILE="lab", CHECK_LOCAL_CLAUDE="1")
        caps = self.request("GET", "/api/v1/capabilities")
        self.assertTrue(caps["settings"]["local_endpoint"])
        self.assertFalse(caps["settings"]["skip_permissions"])
        self.assertNotIn("127.0.0.1", json.dumps(caps))
        self.turn({"prompt": "profile only"}, "claude")

    def test_startup_refusals_precede_admission_and_allow_recovery(self):
        def rejected(status, code):
            caps = self.request("GET", "/api/v1/capabilities")
            info = caps["providers"]["claude"]
            self.assertTrue(info["installed"])
            self.assertFalse(info["available"])
            self.assertEqual(info["reason"], code)
            for options in ({}, {"account": "work"}):
                reply = self.request("POST", "/api/v1/runs", {"prompt": "x", **options}, status)
                self.assertEqual(reply, {"error": {"code": code}})
            self.assertFalse((self.home / "calls").exists())
            self.assertFalse((self.home / ".h-agent/sessions").exists())

        self.start(AGENT_ACCOUNT="work", AGENT_LAUNCH_PROFILE="lab")
        rejected(404, "profile_not_found")
        path = self.home / ".config"
        for folder in (path, path / "h-agent", path / "h-agent/profiles"):
            folder.mkdir(mode=0o700)
        lab = path / "h-agent/profiles/lab.json"
        lab.write_text('{"skip_permissions": 0}')
        rejected(422, "invalid_profile")
        lab.write_text('{}')
        rejected(409, "account_missing")
        root = path / "h-agent/accounts"
        for folder in (root, root / "claude", root / "claude/work"):
            folder.mkdir(mode=0o700)
        self.assertTrue(self.request("GET", "/api/v1/capabilities")["providers"]["claude"]["available"])
        lab.write_text('{"provider_url":"http://127.0.0.1:9","model":"lab-local"}')
        rejected(409, "account_conflict")
        self.start(AGENT_ACCOUNT="work", ANTHROPIC_API_KEY=self.token)
        rejected(409, "account_conflict")
        self.turn({"prompt": "valid override", "account": "default"}, "claude")
        self.assertEqual(len((self.home / "calls").read_text().splitlines()), 1)
        self.assertEqual(self.request("GET", "/api/v1/capabilities")["providers"]["claude"]["reason"],
                         "account_conflict")


if __name__ == "__main__":
    unittest.main()
