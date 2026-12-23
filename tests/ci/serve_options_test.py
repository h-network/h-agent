# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Serve selectors, discovery and management actions with offline fixtures."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import pty
import signal
import stat
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

APP = Path(__file__).resolve().parents[2] / "h-app"
sys.path.insert(0, str(APP))
import h_agent_manage as manage_mod  # noqa: E402
import h_agent_serve_options as opts  # noqa: E402
from h_agent_serve_options import Launch, RequestError, capabilities, manage, selectors  # noqa: E402

# A vendor CLI that records its arguments and exits with FAKE_EXIT.
FAKE = """#!/bin/sh
if [ "$1 $2 $3" = "mcp list --json" ]; then printf '%s\\n' "${FAKE_MCP:-[]}"; exit 0; fi
printf '%s\\n' "$0" "$@" >>"$HOME/calls"
exit "${FAKE_EXIT:-0}"
"""


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        os.chmod(self.home, 0o700)
        self.bin = self.home / "bin"
        self.bin.mkdir()
        for cli in ("claude", "codex", "grok"):
            (self.bin / cli).write_text(FAKE)
            (self.bin / cli).chmod(0o700)
        self.env = {"HOME": str(self.home), "PATH": f"{self.bin}:{os.path.dirname(sys.executable)}:/usr/bin:/bin", "LANG": "C.UTF-8",
                    "AGENT_CAPTURE": "0", "TMPDIR": str(self.home)}
        # Private like an installed configuration, whatever the umask.
        for part in (".config", ".config/h-agent"):
            (self.home / part).mkdir(mode=0o700)
            os.chmod(self.home / part, 0o700)
        self.profiles = self.home / ".config" / "h-agent" / "profiles"

    def profile(self, name, data):
        self.profiles.mkdir(exist_ok=True, mode=0o700)
        (self.profiles / f"{name}.json").write_text(json.dumps(data))

    def account(self, cli, name):
        path = self.home / ".config/h-agent"
        for part in ("accounts", cli, name):
            path = path / part
            path.mkdir(mode=0o700, exist_ok=True)
            os.chmod(path, 0o700)

    def raises(self, status, code, fn, *args):
        with self.assertRaises(RequestError) as ctx:
            fn(*args)
        self.assertEqual((ctx.exception.status, ctx.exception.code), (status, code))


class Selectors(Base):
    def test_defaults_and_selector_mapping(self):
        provider, argv, env = selectors({}, dict(self.env, AGENT_CLI="codex", H_AGENT_SERVE_MANAGE="read"))
        self.assertEqual((provider, argv), ("codex", []))
        self.assertNotIn("H_AGENT_SERVE_MANAGE", env)
        _, argv, _ = selectors({"provider": "claude", "model": "m-1", "effort": "low"}, self.env)
        self.assertEqual(argv, ["--effort=low", "--model", "m-1"])
        self.assertEqual(selectors({"provider": "grok", "model": "x"}, self.env)[1], ["-m", "x"])
        self.assertEqual(selectors({"effort": ""}, self.env)[1], ["--effort="])

    def test_invalid_selectors(self):
        for data in ({"prompt": "x"}, {"provider": "bash"}, {"provider": ""}, {"model": "-rf"}, {"model": 5},
                     {"account": "../x"}, {"profile": ".hidden"}, {"model": "a b"}):
            self.raises(400, "invalid_request", selectors, data, self.env)
        self.raises(400, "invalid_effort", selectors, {"effort": "turbo"}, self.env)
        self.raises(409, "provider_unavailable", selectors, {"provider": "agy"}, self.env)

    def test_accounts(self):
        self.assertEqual(selectors({"account": "default"}, self.env)[1], ["--account=default"])
        self.raises(409, "account_missing", selectors, {"account": "work"}, self.env)
        self.account("claude", "work")
        self.assertEqual(selectors({"account": "work"}, self.env)[1], ["--account=work"])
        os.chmod(self.home / ".config/h-agent/accounts/claude/work", 0o755)
        self.raises(409, "account_missing", selectors, {"account": "work"}, self.env)

    def test_profiles_and_fixed_local_model(self):
        self.raises(404, "profile_not_found", selectors, {"profile": "lab"}, self.env)
        self.profile("bad", {"model": 3})
        self.raises(422, "invalid_profile", selectors, {"profile": "bad"}, self.env)
        self.profile("lab", {"provider_url": "http://127.0.0.1:9/v1", "model": "local-m"})
        _, argv, env = selectors({"profile": "lab", "model": "local-m"}, self.env)
        self.assertEqual((argv, env["AGENT_LAUNCH_PROFILE"]), ([], "lab"))
        self.raises(409, "model_fixed", selectors, {"profile": "lab", "model": "other"}, self.env)
        self.account("claude", "work")
        self.raises(409, "account_conflict", selectors, {"profile": "lab", "account": "work"}, self.env)
        local = dict(self.env, AGENT_PROVIDER_URL="http://127.0.0.1:9", AGENT_PROVIDER_MODEL="m")
        self.raises(409, "provider_unavailable", selectors, {"provider": "agy"}, local)
        self.raises(409, "provider_unavailable", selectors, {"provider": "grok"},
                    dict(local, AGENT_PROVIDER_TOKEN="t", H_AGENT_SERVE_TOKEN_ENDPOINT="http://127.0.0.1:9"))

    def test_token_stays_with_its_startup_endpoint(self):
        self.profile("a", {"provider_url": "http://127.0.0.1:9/v1", "model": "m"})
        self.profile("b", {"provider_url": "http://127.0.0.1:8", "model": "m"})
        env = dict(self.env, AGENT_LAUNCH_PROFILE="a", AGENT_PROVIDER_TOKEN="secret-x")
        env["H_AGENT_SERVE_TOKEN_ENDPOINT"] = opts.token_endpoint(env)
        self.assertEqual(env["H_AGENT_SERVE_TOKEN_ENDPOINT"], "http://127.0.0.1:9")
        self.assertIn("AGENT_PROVIDER_TOKEN", selectors({}, env)[2])
        self.assertIn("AGENT_PROVIDER_TOKEN", selectors({"profile": "a"}, env)[2])
        self.assertNotIn("AGENT_PROVIDER_TOKEN", selectors({"profile": "b"}, env)[2])
        # Grok refuses a token, but this run would carry none.
        self.assertEqual(selectors({"profile": "b", "provider": "grok"}, env)[0], "grok")
        self.raises(409, "provider_unavailable", selectors, {"provider": "grok"}, env)
        self.assertEqual(capabilities(env)["providers"]["grok"]["reason"], "local_endpoint_token")
        # A later edit of the startup profile does not move the token.
        self.profile("a", {"provider_url": "http://127.0.0.1:7", "model": "m"})
        self.assertNotIn("AGENT_PROVIDER_TOKEN", selectors({}, env)[2])
        self.assertTrue(capabilities(env)["providers"]["grok"]["available"])


class Discovery(Base):
    def test_auto_compaction_discovery_and_selection(self):
        self.profile("default", {"auto_compact": False})
        self.profile("mixed", {"providers": {"claude": {"auto_compact": False}}})
        settings = capabilities(dict(self.env, AGENT_IDLE_COMPACTION="1"))
        self.assertFalse(settings["settings"]["idle_compaction"])
        self.assertTrue(settings["providers"]["claude"]["available"])
        for cli in ("codex", "grok"):
            self.assertEqual(settings["providers"][cli]["reason"], "auto_compact_off_unsupported")
            self.raises(409, "provider_unavailable", selectors, {"provider": cli}, self.env)
            self.assertEqual(selectors({"provider": cli, "profile": "mixed"}, self.env)[0], cli)
            self.assertTrue(capabilities(dict(self.env, AGENT_AUTO_COMPACT="1"))["providers"][cli]["available"])
        self.raises(409, "provider_unavailable", selectors, {}, dict(self.env, DISABLE_AUTO_COMPACT="0"))
        self.raises(409, "provider_unavailable", selectors, {}, dict(self.env, AGENT_AUTO_COMPACT="bad"))


    def test_effective_profile_settings_and_precedence(self):
        self.profile("default", {"skip_permissions": False, "model": "m", "provider_url": "http://localhost:9"})
        self.profile("hosted", {"model": "other"})
        for overrides, local, skip in (
                ({}, True, False),
                ({"AGENT_SKIP_PERMISSIONS": "1"}, True, True),
                ({"AGENT_SKIP_PERMISSIONS": ""}, True, True),
                ({"AGENT_LAUNCH_PROFILE": "hosted"}, False, True),
                ({"AGENT_LAUNCH_PROFILE": "hosted", "AGENT_SKIP_PERMISSIONS": "0",
                  "AGENT_PROVIDER_URL": "http://localhost:8", "AGENT_PROVIDER_MODEL": "env"}, True, False)):
            with self.subTest(overrides=overrides):
                settings = capabilities(dict(self.env, **overrides))["settings"]
                self.assertEqual((settings["local_endpoint"], settings["skip_permissions"]), (local, skip))

    def test_inherited_and_explicit_accounts_agree(self):
        for cli, root, credential in (("claude", "CLAUDE_CONFIG_DIR", "ANTHROPIC_API_KEY"),
                                      ("codex", "CODEX_HOME", "OPENAI_BASE_URL"),
                                      ("grok", "GROK_HOME", "GROK_AUTH_PROVIDER_COMMAND")):
            env = dict(self.env, AGENT_CLI=cli, AGENT_ACCOUNT="work")
            with self.subTest(cli=cli):
                self.raises(409, "account_missing", selectors, {}, env)
                self.assertEqual(capabilities(env)["providers"][cli]["reason"], "account_missing")
                self.account(cli, "work")
                expected = str(self.home / ".config/h-agent/accounts" / cli / "work")
                matching = dict(env, **{root: expected, credential: ""})
                self.assertTrue(capabilities(matching)["providers"][cli]["available"])
                self.assertEqual(selectors({}, matching)[2]["AGENT_ACCOUNT"], "work")
                for conflict in ({credential: "synthetic-override"}, {root: "/another-root"},
                                 {"AGENT_PROVIDER_URL": "http://localhost:9", "AGENT_PROVIDER_MODEL": "m"}):
                    selected = dict(env, **conflict)
                    self.assertEqual(capabilities(selected)["providers"][cli]["reason"], "account_conflict")
                    self.assertNotIn("synthetic-override", json.dumps(capabilities(selected)))
                    for data in ({}, {"account": "work"}):
                        self.raises(409, "account_conflict", selectors, data, selected)
                inherited = dict(self.env, AGENT_CLI=cli, **{root: "/another-root"})
                self.assertTrue(capabilities(inherited)["providers"][cli]["available"])
                self.assertEqual(selectors({}, inherited)[2][root], "/another-root")
                self.raises(409, "account_conflict", selectors, {"account": "default"}, inherited)
                self.assertFalse((Path(expected).parent / "default").exists())

    def test_per_turn_selection_overrides_startup_without_mutating_it(self):
        self.account("claude", "work")
        self.profile("lab", {"provider_url": "http://localhost:9", "model": "m"})
        env = dict(self.env, AGENT_LAUNCH_PROFILE="lab", AGENT_ACCOUNT="work")
        self.raises(409, "account_conflict", selectors, {}, env)
        self.assertEqual(selectors({"profile": "default"}, env)[2]["AGENT_ACCOUNT"], "work")
        self.assertEqual(selectors({"account": "default"}, env)[1], ["--account=default"])
        self.assertEqual(capabilities(env)["providers"]["claude"]["reason"], "account_conflict")
        self.raises(409, "account_missing", selectors, {"provider": "codex", "profile": "default"}, env)

    def test_invalid_startup_names_and_unsafe_roots(self):
        env = dict(self.env, AGENT_LAUNCH_PROFILE="../bad")
        self.assertEqual(capabilities(env)["providers"]["claude"]["reason"], "invalid_profile")
        self.raises(422, "invalid_profile", selectors, {}, env)
        self.assertEqual(selectors({"profile": "default"}, env)[0], "claude")
        self.account("claude", "work")
        parent = self.home / ".config/h-agent/accounts/claude"
        (parent / "default").symlink_to(parent / "work")
        for account in ("", "default", "../work", "missing"):
            env = dict(self.env, AGENT_ACCOUNT=account)
            self.assertEqual(capabilities(env)["providers"]["claude"]["reason"], "account_missing")
            self.raises(409, "account_missing", selectors, {}, env)
        self.assertEqual(selectors({"account": "work"}, env)[0], "claude")

    def test_agy_only_supports_default(self):
        (self.bin / "agy").write_text(FAKE)
        (self.bin / "agy").chmod(0o700)
        env = dict(self.env, AGENT_CLI="agy", AGENT_ACCOUNT="work")
        self.assertEqual(capabilities(env)["providers"]["agy"]["reason"], "account_missing")
        self.raises(409, "account_missing", selectors, {}, env)
        self.assertEqual(selectors({"account": "default"}, env)[0], "agy")

    def test_providers_and_management(self):
        self.profile("lab", {"provider_url": "http://127.0.0.1:9", "model": "m"})
        self.profile("hosted", {"model": "big"})
        self.profile("broken", [])
        os.mkfifo(self.profiles / "fifo.json")
        caps = capabilities(dict(self.env, H_AGENT_SERVE_MANAGE="read,probe"))
        providers = caps["providers"]
        self.assertEqual(set(providers), {"claude", "codex", "grok", "agy"})
        self.assertEqual(providers["agy"]["reason"], "not_installed")
        self.assertEqual(providers["claude"]["streaming"], "delta+message")
        self.assertEqual(providers["claude"]["efforts"], ["", "low", "medium", "high", "xhigh", "max"])
        self.assertEqual(providers["codex"]["model"], {"allowed": None, "preferences": []})
        self.assertEqual(providers["claude"]["accounts"], [{"name": "default", "state": "prepared"}])
        self.assertEqual([p["name"] for p in providers["claude"]["profiles"]], ["hosted", "lab"])
        self.assertEqual(providers["claude"]["profiles"][0]["history"], {"turns": 3})
        ops = {o["id"]: o["state"] for o in caps["management"]["operations"]}
        self.assertEqual((ops["probe"], ops["mcp.add"], ops["profiles.list"]), ("enabled", "disabled", "enabled"))
        self.assertEqual(ops["host.request"], "disabled")
        self.assertIn("native.mcp", [h["id"] for h in caps["management"]["host_only"]])
        local = capabilities(dict(self.env, AGENT_LAUNCH_PROFILE="lab"))["providers"]
        self.assertEqual(local["codex"]["model"], {"fixed": "m"})


    def test_discovery_and_selection_agree_on_efforts(self):
        (self.bin / "agy").write_text(FAKE)
        (self.bin / "agy").chmod(0o700)
        for cli, entry in capabilities(self.env)["providers"].items():
            self.assertEqual(entry["efforts"][0], "", cli)
            for effort in entry["efforts"]:
                self.assertEqual(selectors({"provider": cli, "effort": effort}, self.env)[1],
                                 ["--effort=" + effort])


class Management(Base):
    def test_unknown_and_disabled(self):
        self.assertIsNone(manage("GET", "/api/v1/nothing", {}, self.env))
        self.assertIsNone(manage("GET", "/other", {}, self.env))
        self.raises(403, "management_disabled", manage, "GET", "/api/v1/mcp", {}, self.env)
        self.raises(403, "management_disabled", manage, "POST", "/api/v1/accounts/codex/w/prepare", {}, self.env)

    def test_profiles_and_accounts(self):
        self.profile("lab", {"provider_url": "http://127.0.0.1:9", "model": "m", "effort": "low", "cloud_mcp": False})
        self.assertEqual(manage("GET", "/api/v1/profiles", {}, self.env)[1]["profiles"],
                         [{"name": "lab", "local": True, "history": {"turns": 3}}])
        detail = manage("GET", "/api/v1/profiles", {}, dict(self.env, H_AGENT_SERVE_MANAGE="read"))[1]
        self.assertEqual(detail["profiles"][0]["effort"], "low")
        self.assertIs(detail["profiles"][0]["cloud_mcp"], False)
        self.assertNotIn("provider_url", json.dumps(detail))
        env = dict(self.env, H_AGENT_SERVE_MANAGE="accounts")
        self.assertEqual(manage("POST", "/api/v1/accounts/codex/work/prepare", {}, env),
                         (200, {"provider": "codex", "name": "work", "state": "prepared"}))
        root = self.home / ".config/h-agent/accounts/codex/work"
        self.assertEqual(stat.S_IMODE(root.stat().st_mode), 0o700)
        self.assertIn({"provider": "codex", "name": "work", "state": "prepared"},
                      manage("GET", "/api/v1/accounts", {}, self.env)[1]["accounts"])
        self.raises(409, "native_only", manage, "POST", "/api/v1/accounts/agy/x/prepare", {}, env)
        self.raises(400, "invalid_request", manage, "POST", "/api/v1/accounts/codex/..x/prepare", {}, env)
        self.raises(400, "invalid_request", manage, "POST", "/api/v1/accounts/codex/work/prepare",
                    {"mode": "777"}, env)

    def test_native_status_reports_exit_status_only(self):
        env = dict(self.env, H_AGENT_SERVE_MANAGE="accounts")
        manage("POST", "/api/v1/accounts/codex/work/prepare", {}, env)
        for code, status in (("0", "signed_in"), ("1", "signed_out"), ("7", "unknown")):
            reply = manage("GET", "/api/v1/accounts/codex/work/status", {}, dict(env, FAKE_EXIT=code))
            self.assertEqual(reply[1]["status"], status)
        self.assertIn("codex\nlogin\nstatus", (self.home / "calls").read_text())
        manage("POST", "/api/v1/accounts/grok/work/prepare", {}, env)
        self.assertEqual(manage("GET", "/api/v1/accounts/grok/work/status", {}, env)[1]["status"], "unknown")
        self.raises(404, "account_missing", manage, "GET", "/api/v1/accounts/claude/none/status", {}, env)

    def test_mcp_templates_registry_and_native(self):
        env = dict(self.env, H_AGENT_SERVE_MANAGE="read,mcp", AGENT_MCP_FILE=str(self.home / "mcp.json"))
        self.raises(404, "template_not_found", manage, "POST", "/api/v1/mcp", {"template": "docs"}, env)
        folder = self.home / ".config" / "h-agent"
        folder.mkdir(parents=True, exist_ok=True, mode=0o700)
        templates = folder / "serve-mcp-templates.json"
        templates.write_text(json.dumps({
            "docs": {"url": "https://mcp.example/mcp", "token_env": "DOCS_TOKEN"},
            "fs": {"command": "/usr/bin/true", "args": ["--ro"], "env": {"A": "1"}},
            "bad": {"url": "https://x", "command": "sh"}}))
        templates.chmod(0o644)
        self.raises(503, "templates_unsafe", manage, "GET", "/api/v1/mcp/templates", {}, env)
        templates.chmod(0o600)
        listed = manage("GET", "/api/v1/mcp/templates", {}, env)[1]["templates"]
        self.assertEqual([t["name"] for t in listed], ["docs", "fs"])
        self.assertNotIn("DOCS_TOKEN", json.dumps(listed))
        for body in ({"template": "docs", "url": "https://evil"}, {"name": "x", "url": "https://y"},
                     {"command": "sh"}):
            self.raises(400, "invalid_request", manage, "POST", "/api/v1/mcp", body, env)
        self.assertEqual(manage("POST", "/api/v1/mcp", {"template": "docs"}, env)[1], {"name": "docs", "registered": True})
        self.assertEqual(manage("POST", "/api/v1/mcp", {"template": "fs"}, env)[0], 200)
        self.raises(409, "exists", manage, "POST", "/api/v1/mcp", {"template": "docs"}, env)
        registry = json.loads((self.home / "mcp.json").read_text())
        self.assertEqual(registry["fs"], {"command": "/usr/bin/true", "args": ["--ro"], "env": {"A": "1"}})
        servers = manage("GET", "/api/v1/mcp", {}, env)[1]["servers"]
        self.assertEqual(servers[0], {"name": "docs", "transport": "http", "origin": "https://mcp.example",
                                      "auth": "token", "template": "docs"})
        self.assertNotIn("/usr/bin/true", json.dumps(servers))
        self.assertEqual(manage("DELETE", "/api/v1/mcp/docs", {}, env)[1]["removed"], True)
        self.raises(404, "not_found", manage, "DELETE", "/api/v1/mcp/docs", {}, env)
        self.raises(400, "invalid_request", manage, "DELETE", "/api/v1/mcp/fs", {"x": 1}, env)
        # Linked templates are refused.
        templates.rename(folder / "real.json")
        templates.symlink_to(folder / "real.json")
        self.raises(503, "templates_unsafe", manage, "GET", "/api/v1/mcp/templates", {}, env)
        native = dict(env, FAKE_MCP='[{"name":"n1","url":"https://a","scope":"user","headers":{"A":"s"}}]')
        self.assertEqual(manage("GET", "/api/v1/mcp/native/grok", {}, native)[1],
                         {"servers": [{"name": "n1", "transport": "http", "scope": "user"}]})
        self.assertEqual(manage("DELETE", "/api/v1/mcp/native/grok/n1", {}, native)[0], 200)
        self.assertIn("grok\nmcp\nremove\nn1", (self.home / "calls").read_text())

    def test_log_is_scoped_paged_and_command_opt_in(self):
        log = self.home / "log.jsonl"
        rows = [{"ts": str(i), "agent": "claude" if i % 2 else "codex", "name": "serve-s" if i < 8 else "other",
                 "event": "PreToolUse", "tool_name": "Bash", "command": f"echo {i}", "session_id": f"abcdef{i}0"}
                for i in range(10)]
        log.write_text("".join(json.dumps(r) + "\n" for r in rows) + "not json\n")
        env = dict(self.env, H_AGENT_SERVE_MANAGE="read", H_AGENT_SERVE_SESSION="s", AGENT_CAPTURE_FILE=str(log))
        page = manage("GET", "/api/v1/log", {"limit": "3"}, env)[1]
        self.assertEqual([e["ts"] for e in page["entries"]], ["5", "6", "7"])
        self.assertTrue(page["has_more"])
        self.assertNotIn("command", page["entries"][0])
        self.assertEqual(page["entries"][0]["tool"], "Bash")
        older = manage("GET", "/api/v1/log", {"limit": "3", "before": page["next_cursor"]}, env)[1]
        self.assertEqual([e["ts"] for e in older["entries"]], ["2", "3", "4"])
        self.assertEqual(manage("GET", "/api/v1/log", {"cli": "codex"}, env)[1]["entries"][0]["ts"], "0")
        self.assertEqual(len(manage("GET", "/api/v1/log", {"session": "abcdef3"}, env)[1]["entries"]), 1)
        self.assertEqual(manage("GET", "/api/v1/log", {"name": "other"}, env)[1]["entries"], [])
        with_commands = dict(env, H_AGENT_SERVE_MANAGE="read,log")
        self.assertEqual(manage("GET", "/api/v1/log", {"limit": "1"}, with_commands)[1]["entries"][0]["command"],
                         "echo 7")
        for query in ({"limit": "0"}, {"limit": "x"}, {"cli": "bash"}, {"extra": "1"}):
            with self.assertRaises(RequestError):
                manage("GET", "/api/v1/log", query, env)


class Probe(Base):
    def setUp(self):
        super().setUp()
        seen = self.seen = []

        class Provider(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def reply(self, body):
                data = json.dumps(body).encode()
                self.send_response(200)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_GET(self):
                seen.append((self.path, self.headers.get("Authorization")))
                self.reply({"data": [{"id": "m1", "max_model_len": 32768}, {"id": "m2"}]})

            def do_POST(self):
                seen.append((self.path, self.headers.get("Authorization")))
                self.rfile.read(int(self.headers["Content-Length"]))
                if self.path.endswith("/messages"):
                    return self.reply({"type": "message"})
                if self.path.endswith("/responses"):
                    return self.reply({"object": "response", "status": "completed", "error": None})
                return self.reply({"choices": [{"message": {"role": "assistant", "content": "hi"}}]})

        server = ThreadingHTTPServer(("127.0.0.1", 0), Provider)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.url = f"http://127.0.0.1:{server.server_port}"

    def launch(self, body, env):
        job = manage("POST", "/api/v1/probe", body, env)
        self.assertIsInstance(job, Launch)
        out = subprocess.run(job.argv, env=job.env, input=job.stdin_bytes, capture_output=True, timeout=60)
        return [json.loads(line) for line in out.stdout.splitlines()]

    def test_allowed_urls_and_token_scope(self):
        env = dict(self.env, H_AGENT_SERVE_MANAGE="probe")
        self.raises(403, "url_not_allowed", manage, "POST", "/api/v1/probe", {"url": self.url}, env)
        env = dict(env, H_AGENT_SERVE_PROBE_ORIGINS=self.url, AGENT_PROVIDER_TOKEN="tok-1")
        job = manage("POST", "/api/v1/probe", {"url": self.url + "/v1"}, env)
        self.assertNotIn("AGENT_PROVIDER_TOKEN", job.env)
        env["H_AGENT_SERVE_TOKEN_ENDPOINT"] = self.url
        job = manage("POST", "/api/v1/probe", {"url": self.url + "/v1/"}, env)
        self.assertEqual(job.env["AGENT_PROVIDER_TOKEN"], "tok-1")
        self.assertNotIn(b"tok-1", job.stdin_bytes)
        self.assertNotIn("tok-1", " ".join(job.argv))
        for body in ({}, {"url": self.url, "profile": "x"}, {"url": "ftp://x"},
                     {"url": self.url, "save_profile": {"name": "p"}}, {"url": self.url, "cli": "agy"},
                     {"url": self.url, "model": "m1", "save_profile": None}):
            self.raises(400, "invalid_request", manage, "POST", "/api/v1/probe", body, env)

    def test_probe_events_and_saving(self):
        env = dict(self.env, H_AGENT_SERVE_MANAGE="probe", H_AGENT_SERVE_PROBE_ORIGINS=self.url)
        events = self.launch({"url": self.url, "model": "m1", "cli": "codex"}, env)
        self.assertEqual([e["type"] for e in events],
                         ["run.started", "action.progress", "action.progress", "run.completed"])
        self.assertEqual(events[1]["models"], ["m1", "m2"])
        self.assertEqual(events[2]["outcome"], "OK")
        self.assertEqual(len({e["run_id"] for e in events}), 1)
        self.assertEqual([e["sequence"] for e in events], [1, 2, 3, 4])
        self.assertEqual(events[-1]["result"], {"model": "m1", "routes": {"codex": "OK"}, "saved": None})
        missing = self.launch({"url": self.url, "model": "zz"}, env)
        self.assertEqual(missing[-1]["error"]["code"], "model_not_served")
        self.assertEqual(missing[1]["models"], ["m1", "m2"])
        # Without a model the first listed one is checked, as on the CLI.
        self.assertEqual(self.launch({"url": self.url, "cli": "codex"}, env)[-1]["result"]["model"], "m1")
        save = {"url": self.url + "/v1", "model": "m1", "cli": "grok",
                "save_profile": {"name": "lab", "accept_window": True}}
        done = self.launch(save, env)[-1]
        self.assertEqual(done["result"]["saved"], {"profile": "lab", "context_window": 32768})
        path = self.profiles / "lab.json"
        self.assertEqual(json.loads(path.read_text()),
                         {"provider_url": self.url, "model": "m1", "context_window": 32768})
        self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
        save["save_profile"] = {"name": "lab"}
        self.assertEqual(self.launch(save, env)[-1]["error"]["code"], "profile_exists")
        save["save_profile"] = {"name": "lab", "replace": True}
        self.assertEqual(self.launch(save, env)[-1]["status"], "completed")
        self.assertNotIn("context_window", json.loads(path.read_text()))
        path.unlink()
        path.symlink_to(self.home / "elsewhere")
        save["save_profile"] = {"name": "lab", "replace": True}
        self.assertEqual(self.launch(save, env)[-1]["error"]["code"], "save_failed")
        self.assertFalse((self.home / "elsewhere").exists())
        # A saved profile can be checked again by name.
        path.unlink()
        self.profile("lab", {"provider_url": self.url, "model": "m2"})
        job = manage("POST", "/api/v1/probe", {"profile": "lab", "cli": "codex"},
                     dict(self.env, H_AGENT_SERVE_MANAGE="probe"))
        self.assertEqual(json.loads(job.stdin_bytes), {"cli": "codex", "url": self.url, "model": "m2"})
        events = self.launch({"profile": "lab", "cli": "codex"}, dict(self.env, H_AGENT_SERVE_MANAGE="probe"))
        self.assertEqual(events[-1]["result"]["model"], "m2")

    def test_cancel(self):
        env = dict(self.env, H_AGENT_SERVE_MANAGE="probe", H_AGENT_SERVE_PROBE_ORIGINS="http://10.255.255.1",
                   PROBE_TIMEOUT="30")
        job = manage("POST", "/api/v1/probe", {"url": "http://10.255.255.1"}, env)
        proc = subprocess.Popen(job.argv, env=job.env, stdin=subprocess.PIPE, stdout=subprocess.PIPE)
        proc.stdin.write(job.stdin_bytes)
        proc.stdin.close()
        self.assertEqual(json.loads(proc.stdout.readline())["type"], "run.started")
        proc.send_signal(signal.SIGTERM)
        last = json.loads(proc.stdout.read().splitlines()[-1])
        proc.wait(10)
        proc.stdout.close()
        self.assertEqual(last["type"], "run.cancelled")


class HostRequests(Base):
    def setUp(self):
        super().setUp()
        self.env["XDG_STATE_HOME"] = str(self.home / "state")
        base = manage_mod.host_base(self.env)
        base.mkdir(parents=True, mode=0o700)
        os.chmod(base.parent, 0o700)
        self.dir = base / "1.test"
        self.dir.mkdir(mode=0o700)
        self.env.update(H_AGENT_SERVE_MANAGE="host", H_AGENT_SERVE_HOST_DIR=str(self.dir))

    def start(self, body, consent_seconds=None):
        job = manage("POST", "/api/v1/host-requests", body, self.env)
        argv = job.argv
        if consent_seconds is not None:
            argv = [sys.executable, "-I", "-B", "-c",
                    "import sys; sys.path.insert(0, sys.argv[1]); import h_agent_manage as m; "
                    f"m.CONSENT_SECONDS = {consent_seconds}; sys.exit(m.main(['host']))", str(APP)]
        proc = subprocess.Popen(argv, env=job.env, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
        self.addCleanup(lambda: proc.poll() is None and proc.kill())
        proc.stdin.write(job.stdin_bytes.decode())
        proc.stdin.close()
        events = [json.loads(proc.stdout.readline()) for _ in range(2)]
        self.assertEqual(events[1]["state"], "pending_consent")
        return proc, events[1]["request_id"]

    def finish(self, proc):
        lines = [json.loads(line) for line in proc.stdout.read().splitlines()]
        proc.wait(10)
        proc.stdout.close()
        return lines[-1]

    def cli(self, *args, tty_input=None):
        env = {k: v for k, v in self.env.items() if not k.startswith("H_AGENT_SERVE_")}
        argv = [str(APP / "h-agent"), "serve", *args]
        if tty_input is None:
            return subprocess.run(argv, env=env, capture_output=True, text=True, timeout=30,
                                  stdin=subprocess.DEVNULL)
        pid, fd = pty.fork()
        if pid == 0:
            os.chdir(self.home)
            os.execve(argv[0], argv, env)
        time.sleep(1)
        os.write(fd, tty_input.encode())
        chunks = []
        while True:
            try:
                data = os.read(fd, 4096)
            except OSError:
                break
            if not data:
                break
            chunks.append(data)
        os.waitpid(pid, 0)
        return b"".join(chunks).decode()

    def test_validation(self):
        for body in ({"action": "shell", "provider": "claude"}, {"action": "tui", "provider": "claude", "argv": []},
                     {"action": ["tui"], "provider": "claude"}, {"action": {"a": 1}}, [],
                     {"action": "tui", "provider": ["claude"]},
                     {"action": "native.resume", "provider": "agy", "session_id": "x"},
                     {"action": "account.login", "provider": "codex"},
                     {"action": "tui", "provider": "claude", "profile": "../x"}):
            self.raises(400, "invalid_request", manage, "POST", "/api/v1/host-requests", body, self.env)
        self.raises(403, "management_disabled", manage, "POST", "/api/v1/host-requests",
                    {"action": "tui", "provider": "claude"}, dict(self.env, H_AGENT_SERVE_MANAGE="read"))

    def test_consent_runs_the_sealed_command_locally(self):
        proc, ident = self.start({"action": "native.resume", "provider": "grok", "session_id": "s-1"})
        listing = self.cli("--requests").stdout
        self.assertIn(ident, listing)
        self.assertIn("grok resume of session s-1", listing)
        self.assertEqual(self.cli("--consent", ident).returncode, 2)  # no terminal
        out = self.cli("--consent", ident, tty_input="y\n")
        self.assertIn(f"in {self.home}", out)
        last = self.finish(proc)
        self.assertEqual((last["type"], last["result"]["handed_off"]), ("run.completed", True))
        calls = (self.home / "calls").read_text().splitlines()
        self.assertIn("--resume", calls)
        self.assertEqual(calls[calls.index("--resume") + 1], "s-1")
        self.assertEqual(self.cli("--consent", ident, tty_input="y\n").count("no pending request"), 1)
        self.assertEqual(list(self.dir.iterdir()), [])

    def test_codex_login_uses_device_auth_after_consent(self):
        proc, ident = self.start({"action": "account.login", "provider": "codex", "account": "work"})
        self.assertFalse((self.home / "calls").exists())
        self.cli("--consent", ident, tty_input="y\n")
        self.assertTrue(self.finish(proc)["result"]["handed_off"])
        self.assertEqual((self.home / "calls").read_text().splitlines(),
                         [str(self.bin / "codex"), "login", "--device-auth"])

    def test_cancel_during_lock_setup_removes_request_files(self):
        with mock.patch.dict(os.environ, self.env), \
                mock.patch.object(manage_mod.fcntl, "flock", side_effect=manage_mod.Cancel):
            with self.assertRaises(manage_mod.Cancel):
                manage_mod.host(mock.Mock(), {"action": "native.fork", "provider": "codex"})
        self.assertEqual(list(self.dir.iterdir()), [])

    def test_cancel_as_soon_as_consent_is_pending(self):
        # Race the worker's first poll, before it normally goes to sleep.
        for _ in range(10):
            proc, ident = self.start({"action": "native.fork", "provider": "codex"})
            proc.terminate()
            self.assertEqual(self.finish(proc)["type"], "run.cancelled")
            self.assertEqual(list(self.dir.iterdir()), [])
        self.assertEqual(self.cli("--deny", ident).returncode, 1)
        self.assertFalse((self.home / "calls").exists())

    def test_deny_decline_and_expiry_never_launch(self):
        proc, ident = self.start({"action": "account.login", "provider": "codex", "account": "work"})
        self.assertIn("Not run", self.cli("--consent", ident, tty_input="n\n"))
        self.assertIn("Not run", self.cli("--consent", ident, tty_input="\x04"))
        self.assertEqual(self.cli("--deny", ident).returncode, 0)
        self.assertEqual(self.finish(proc)["error"]["code"], "consent_denied")
        proc, ident = self.start({"action": "tui", "provider": "claude"}, consent_seconds=1)
        self.assertEqual(self.finish(proc)["error"]["code"], "consent_expired")
        self.assertNotIn(ident, self.cli("--requests").stdout)
        self.assertFalse((self.home / "calls").exists())
        self.assertEqual(list(self.dir.iterdir()), [])


class ServeCli(Base):
    def test_manage_flag_and_service_environment(self):
        launcher = str(APP / "h-agent")
        bad = subprocess.run([launcher, "serve", "--manage", "read,shell", "s"], env=self.env,
                             capture_output=True, text=True, timeout=30)
        self.assertEqual(bad.returncode, 2)
        sys.path.insert(0, str(APP))
        import h_agent_serve_cli as cli
        saved = dict(os.environ)
        try:
            os.environ.clear()
            os.environ.update(self.env, H_AGENT_SERVE_MANAGE="mcp,host", H_AGENT_SERVE_HOST_DIR="/tmp",
                              TELEGRAM_BOT_TOKEN="t", H_AGENT_SERVE_PROBE_ORIGINS="http://10.0.0.5:8000")
            env = cli.service_env("demo", ["read"])
            self.assertEqual(env["H_AGENT_SERVE_PROBE_ORIGINS"], "http://10.0.0.5:8000")
            self.assertEqual((env["AGENT_NAME"], env["H_AGENT_SERVE_MANAGE"]), ("serve-demo", "read"))
            self.assertNotIn("H_AGENT_SERVE_HOST_DIR", env)
            self.assertNotIn("TELEGRAM_BOT_TOKEN", env)
            os.environ["AGENT_NAME"] = "researcher"
            self.assertEqual(cli.service_env("demo", [])["AGENT_NAME"], "researcher")
        finally:
            os.environ.clear()
            os.environ.update(saved)


if __name__ == "__main__":
    unittest.main()
