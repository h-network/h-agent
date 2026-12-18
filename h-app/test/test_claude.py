# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
import json
import os
import shutil
import subprocess
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from h_agent import claude

HERE = Path(__file__).resolve().parent
FIXTURES = HERE / "fixtures" / "claude"
SHELL = HERE.parent / "h-agent-lean-claude.sh"
LAUNCHER = HERE.parent / "h-agent"


def stream(name):
    return [json.loads(line) for line in (FIXTURES / name).read_text().splitlines()]


def run(events):
    adapter = claude.Adapter()
    out = []
    for event in events:
        out.extend(adapter.feed(event))
    return adapter, out


class CommandTest(unittest.TestCase):
    def test_native_streaming_argv_without_executable(self):
        argv, stdin = claude.command("hi")
        self.assertNotIn("claude", argv)
        self.assertEqual(argv[0], "-p")
        self.assertIn("--verbose", argv)
        self.assertEqual(argv[argv.index("--output-format") + 1], "stream-json")
        self.assertIn("--include-partial-messages", argv)
        self.assertEqual(stdin, "hi")

    def test_prompt_never_in_argv(self):
        for prompt in ("--help", "-p x", "line1\nline2", "héllo ✓ 日本", "a 'b' \"c\" $(x)", ""):
            argv, stdin = claude.command(prompt)
            self.assertEqual(stdin, prompt)
            self.assertNotIn(prompt, argv if prompt else [None])

    def test_fresh_list_each_call(self):
        claude.command("a")[0].append("x")
        self.assertNotIn("x", claude.command("b")[0])

    def test_rejects_non_string(self):
        with self.assertRaises(TypeError):
            claude.command(None)

    def test_stdin_round_trip_through_fake_vendor(self):
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp)
        fake = Path(tmp) / "claude"
        fake.write_text("#!/bin/sh\ncat\n")
        fake.chmod(0o755)
        prompt = "-- --dash\nmultiline é ✓ 'q'\n"
        argv, stdin = claude.command(prompt)
        proc = subprocess.run([str(fake), *argv], input=stdin.encode(),
                              capture_output=True, check=True)
        self.assertEqual(proc.stdout.decode(), prompt)


class AdapterTest(unittest.TestCase):
    def test_text_stream(self):
        adapter, out = run(stream("text_stream.jsonl"))
        deltas = [e["text"] for e in out if e["type"] == "assistant.delta"]
        self.assertEqual("".join(deltas), "Hello there")
        self.assertEqual([e for e in out if e["type"] == "assistant.message"],
                         [{"type": "assistant.message", "text": "Hello there"}])
        r = adapter.result
        self.assertEqual(r["status"], "completed")
        self.assertEqual(r["response"], "Hello there")
        self.assertEqual(r["vendor_session_id"], "11111111-2222-3333-4444-555555555555")
        self.assertEqual(r["model"], "claude-sonnet-5-5")
        self.assertNotIn("error", r)
        self.assertNotIn("usage_is_incomplete", r)

    def test_usage_preserved_raw(self):
        terminal = [e for e in stream("text_stream.jsonl") if e["type"] == "result"][0]
        adapter, _ = run(stream("text_stream.jsonl"))
        self.assertEqual(adapter.result["usage"], terminal["usage"])
        self.assertIn("output_tokens_details", adapter.result["usage"])
        self.assertIsNot(adapter.result["usage"], terminal["usage"])

    def test_result_none_until_terminal(self):
        events = stream("text_stream.jsonl")
        adapter = claude.Adapter()
        for event in events[:-1]:
            adapter.feed(event)
            self.assertIsNone(adapter.result)
        adapter.feed(events[-1])
        self.assertIsNotNone(adapter.result)

    def test_tool_stream(self):
        adapter, out = run(stream("tool_stream.jsonl"))
        tools = [e for e in out if e["type"].startswith("tool.")]
        self.assertEqual(tools, [
            {"type": "tool.started", "tool": "Bash", "call_id": "toolu_01"},
            {"type": "tool.completed", "tool": "Bash", "call_id": "toolu_01"},
        ])
        self.assertNotIn("echo hi", json.dumps(out))
        self.assertEqual(adapter.result["status"], "completed")
        self.assertEqual(adapter.result["usage"]["input_tokens"], 20)

    def test_event_keys_are_minimal(self):
        _, out = run(stream("tool_stream.jsonl") + stream("text_stream.jsonl"))
        for e in out:
            allowed = {"type", "text"} if e["type"].startswith("assistant") \
                else {"type", "tool", "call_id"}
            self.assertLessEqual(set(e), allowed)

    def test_api_error_is_generic(self):
        adapter, out = run(stream("api_error_stream.jsonl"))
        self.assertEqual(out, [])
        r = adapter.result
        self.assertEqual(r["status"], "failed")
        self.assertNotIn("response", r)
        self.assertEqual(r["error"]["code"], "provider_error")
        self.assertNotIn("SECRET-DIAG", json.dumps(r))
        self.assertIn("usage", r)
        self.assertEqual(r["model"], "claude-sonnet-5-5")  # from init, not the synthetic message

    def test_max_turns_and_unknown_failures(self):
        base = {"type": "result", "session_id": "s", "usage": {"input_tokens": 3}}
        cases = [
            ({"subtype": "error_max_turns", "is_error": True}, "max_turns"),
            ({"subtype": "error_during_execution", "is_error": True}, "execution_error"),
            ({"subtype": "error_something_new", "is_error": True}, "vendor_error"),
            ({"subtype": "success", "is_error": True}, "vendor_error"),
        ]
        for extra, code in cases:
            adapter, _ = run([{**base, **extra, "result": "leak sk-secret"}])
            self.assertEqual(adapter.result["status"], "failed", extra)
            self.assertEqual(adapter.result["error"]["code"], code)
            self.assertEqual(set(adapter.result["error"]), {"code", "message"})
            self.assertNotIn("sk-secret", json.dumps(adapter.result))
            self.assertEqual(adapter.result["usage"], {"input_tokens": 3})

    def test_cancelled(self):
        adapter, _ = run([{"type": "result", "subtype": "success", "is_error": True,
                           "terminal_reason": "aborted_streaming", "session_id": "s"}])
        self.assertEqual(adapter.result["status"], "cancelled")
        self.assertNotIn("usage", adapter.result)

    def test_malformed_terminal_fails(self):
        for event in ({"type": "result", "subtype": "success", "is_error": False},
                      {"type": "result", "subtype": "success"},
                      {"type": "result"}):
            adapter, _ = run([event])
            self.assertEqual(adapter.result["status"], "failed")
            self.assertEqual(adapter.result["error"]["code"], "malformed_result"
                             if event.get("is_error") is False else "vendor_error")

    def test_missing_fields_omitted(self):
        adapter, _ = run([{"type": "result", "subtype": "success",
                           "is_error": False, "result": "ok"}])
        self.assertEqual(adapter.result, {"status": "completed", "response": "ok"})

    def test_usage_is_incomplete_passthrough(self):
        adapter, _ = run([{"type": "result", "subtype": "success", "is_error": False,
                           "result": "ok", "usage_is_incomplete": True}])
        self.assertIs(adapter.result["usage_is_incomplete"], True)

    def test_events_after_terminal_ignored(self):
        adapter, out = run(stream("text_stream.jsonl"))
        first = dict(adapter.result)
        self.assertEqual(adapter.feed({"type": "result", "subtype": "error_max_turns",
                                       "is_error": True}), [])
        self.assertEqual(adapter.feed({"type": "assistant", "message": {
            "content": [{"type": "text", "text": "late"}]}}), [])
        self.assertEqual(adapter.result, first)

    def test_garbage_ignored(self):
        adapter = claude.Adapter()
        for junk in (None, 1, "x", [], {}, {"type": 5}, {"type": "assistant"},
                     {"type": "assistant", "message": {"content": "x"}},
                     {"type": "stream_event", "event": "x"},
                     {"type": "user", "message": {"content": [None, {"type": "tool_result"}]}},
                     {"type": "system", "subtype": "notification", "text": "hi"}):
            self.assertEqual(adapter.feed(junk), [])
        self.assertIsNone(adapter.result)

    def test_subagent_traffic_ignored(self):
        event = {"type": "assistant", "parent_tool_use_id": "toolu_9",
                 "message": {"content": [{"type": "text", "text": "inner"}]}}
        self.assertEqual(claude.Adapter().feed(event), [])

    def test_thinking_and_tool_input_deltas_not_emitted(self):
        adapter = claude.Adapter()
        for delta in ({"type": "thinking_delta", "thinking": "hmm"},
                      {"type": "input_json_delta", "partial_json": "{}"}):
            event = {"type": "stream_event", "event": {
                "type": "content_block_delta", "index": 0, "delta": delta}}
            self.assertEqual(adapter.feed(event), [])

    def test_adapters_are_independent(self):
        a, b = claude.Adapter(), claude.Adapter()
        run_events = stream("text_stream.jsonl")
        for event in run_events:
            a.feed(event)
        self.assertIsNone(b.result)

    def test_late_notification_after_result_is_harmless(self):
        adapter, _ = run(stream("text_stream.jsonl") +
                         [{"type": "system", "subtype": "notification"}])
        self.assertEqual(adapter.result["status"], "completed")


LEAN = ["--disable-slash-commands", "--strict-mcp-config", "--disallowed-tools=Agent"]


class ShellTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp)
        self.home = Path(tmp, "home")
        self.work = Path(tmp, "work")
        (self.home / ".claude").mkdir(parents=True)
        (self.work / ".claude").mkdir(parents=True)

    def settings(self, where, data):
        base = {"user": self.home / ".claude", "project": self.work / ".claude"}[where.split(":")[0]]
        name = "settings.local.json" if where.endswith(":local") else "settings.json"
        (base / name).write_text(data if isinstance(data, str) else json.dumps(data))

    def call(self, args="", flags="", env=None, cwd=None):
        script = (f'source "{SHELL}"; flags=({flags}); ha_lean_claude {args}; rc=$?; '
                  'printf "%s\\0" "$rc" "${flags[@]}"')
        proc = subprocess.run(["bash", "-c", script], capture_output=True, text=True,
                              cwd=cwd or self.work, env={"PATH": os.environ["PATH"],
                                                         "HOME": str(self.home), **(env or {})})
        self.assertEqual(proc.returncode, 0, proc.stderr)
        rc, *out = proc.stdout.split("\0")[:-1]
        self.assertEqual(rc, "0")
        return out

    def merged(self, out):
        return json.loads(out[out.index("--settings") + 1])

    def test_default_flags(self):
        # call() captures stdout, so Claude would enter print mode.
        self.assertEqual(self.call(), LEAN)

    def terminal_args(self, *args, **extra):
        """Run the actual launcher with terminal stdout, recording native argv."""
        vendor = self.home / "claude"
        vendor.write_text('#!/bin/bash\nprintf "%s\\0" "$@" >"$HOME/argv"\n')
        vendor.chmod(0o700)
        env = dict(PATH=f"{self.home}:{os.environ['PATH']}", HOME=str(self.home),
                   AGENT_CAPTURE="0", AGENT_SKIP_PERMISSIONS="0", **extra)
        master, slave = os.openpty()
        try:
            subprocess.run([LAUNCHER, *args], env=env, cwd=self.work, stdout=slave,
                           stdin=subprocess.DEVNULL, check=True, timeout=10)
        finally:
            os.close(slave)
            os.close(master)
        return (self.home / "argv").read_text().split("\0")[:-1]

    def test_interactive_commands_keep_lean_controls(self):
        self.settings("user", {"enabledPlugins": {"demo@local": True}})
        for args in ((), ("claude",), ("claude", "--resume", "id"), ("fork", "claude"),
                     ("claude", "--", "-p", "--print")):
            with self.subTest(args=args):
                out = self.terminal_args(*args)
                self.assertNotIn("--disable-slash-commands", out)
                self.assertEqual(out.count("--strict-mcp-config"), 1)
                self.assertEqual(out[out.index("--tools") + 1], "Bash")
                self.assertIn("--disallowed-tools=Agent,Skill", out)
                self.assertEqual(self.merged(out)["enabledPlugins"], {"demo@local": False})

    def test_terminal_print_mode_and_explicit_disable(self):
        for args in (("-p", "hi"), ("--print", "hi"), ("--disable-slash-commands",),
                     ("-p", "--disable-slash-commands", "hi")):
            with self.subTest(args=args):
                out = self.terminal_args("claude", *args)
                self.assertEqual(out.count("--disable-slash-commands"), 1)
                self.assertIn("--disallowed-tools=Agent", out)

    def test_interactive_native_toolset_cannot_reintroduce_skill_or_agent(self):
        out = self.terminal_args("claude", AGENT_CLAUDE_TOOLS="")
        self.assertNotIn("--tools", out)
        self.assertIn("--disallowed-tools=Agent,Skill", out)
        self.assertNotIn("--disable-slash-commands", out)

    def test_appends_after_existing_flags(self):
        out = self.call(flags="--model m --tools Bash")
        self.assertEqual(out[:3], ["--model", "m", "--tools"])
        self.assertEqual(out[-3:-1], LEAN[:2])
        self.assertEqual(out.count("--tools"), 1)

    def test_no_duplicates(self):
        out = self.call(flags="--strict-mcp-config --disallowed-tools=Edit")
        self.assertEqual(out, ["--strict-mcp-config", "--disallowed-tools=Edit",
                               "--disable-slash-commands"])
        self.assertEqual(self.call(args="--disable-slash-commands --strict-mcp-config "
                                        "--disallowedTools Bash"), [])

    def test_native_after_double_dash_is_prompt_text(self):
        self.assertEqual(self.call(args="-- --disable-slash-commands --tools Agent"), LEAN)

    def test_agent_tool_is_allowed_only_when_named(self):
        for flags in ("--tools Bash Agent", "--tools Bash,Task", "--tools default",
                      "--tools=Agent,Bash"):
            self.assertNotIn("--disallowed-tools=Agent", self.call(flags=flags), flags)
        self.assertNotIn("--disallowed-tools=Agent", self.call(args="--tools Agent"))
        for flags in ("--tools Bash Read", "--tools ''", ""):
            self.assertIn("--disallowed-tools=Agent", self.call(flags=flags), flags)

    def test_disallow_uses_the_equals_form(self):
        # A separate value would swallow the prompt argument that follows.
        self.assertNotIn("--disallowed-tools", self.call())

    def test_empty_and_unset_state(self):
        script = f'source "{SHELL}"; unset flags mcp_active; flags=(); ha_lean_claude; echo "${{flags[@]}}"'
        proc = subprocess.run(["bash", "-euc", script], capture_output=True, text=True,
                              cwd=self.work, env={"PATH": os.environ["PATH"], "HOME": str(self.home)})
        self.assertEqual(proc.stdout.strip(), " ".join(LEAN), proc.stderr)

    def test_does_not_touch_other_controls(self):
        self.settings("user", {"enabledPlugins": {"p@m": True}})
        out = self.call(flags="--settings '{}'")
        for banned in ("--bare", "--safe-mode", "--restricted", "--setting-sources", "--tools", "--model",
                       "--effort", "--resume", "--dangerously-skip-permissions", "--plugin-dir"):
            self.assertNotIn(banned, out)

    def test_arguments_with_spaces_and_quotes(self):
        out = self.call(args="'a b' \"it's\" ''", flags="--x 'y z'")
        self.assertEqual(out, ["--x", "y z", *LEAN])

    def test_plugins_are_disabled_inside_the_launcher_settings(self):
        self.settings("user", {"enabledPlugins": {"a@m": True, "b@m": False, "c@m": ["1.0"]},
                               "model": "ignored"})
        self.settings("project", {"enabledPlugins": {"d@m": True}})
        self.settings("project:local", {"enabledPlugins": {"e@m": True}})
        capture = {"hooks": {"PreToolUse": [{"matcher": "Bash"}]}, "idleCompaction": False}
        out = self.call(flags=f"--settings '{json.dumps(capture)}' --effort high")
        self.assertEqual(out.count("--settings"), 1)
        settings = self.merged(out)
        self.assertEqual(settings["enabledPlugins"], {n + "@m": False for n in "ace d".replace(" ", "")})
        self.assertEqual(settings["hooks"], capture["hooks"])  # capture survives
        self.assertFalse(settings["idleCompaction"])
        self.assertEqual(out[out.index("--effort") + 1], "high")

    def test_plugins_get_their_own_settings_when_launcher_has_none(self):
        self.settings("user", {"enabledPlugins": {"a@m": True}})
        out = self.call()
        self.assertEqual(self.merged(out), {"enabledPlugins": {"a@m": False}})

    def test_existing_plugin_entries_are_kept_or_overridden_to_off(self):
        self.settings("user", {"enabledPlugins": {"a@m": True}})
        out = self.call(flags="--settings '{\"enabledPlugins\":{\"z@m\":true}}'")
        self.assertEqual(self.merged(out)["enabledPlugins"], {"z@m": True, "a@m": False})

    def test_plugins_untouched_without_enabled_plugins(self):
        self.settings("user", {"enabledPlugins": {"a@m": False}})
        self.assertEqual(self.call(), LEAN)
        self.assertEqual(self.call(flags="--settings '{}'"), ["--settings", "{}", *LEAN])

    def test_native_settings_are_the_callers_choice(self):
        self.settings("user", {"enabledPlugins": {"a@m": True}})
        self.assertEqual(self.call(args="--settings x.json"), LEAN)
        self.assertEqual(self.call(args="--settings=x.json"), LEAN)
        self.assertIn("--settings", self.call(args="-- --settings x.json"))

    def test_bad_settings_files_never_break_the_launch(self):
        self.settings("user", "{not json")
        self.settings("project", {"enabledPlugins": "oops"})
        self.settings("project:local", {"enabledPlugins": {"e@m": True}})
        self.assertEqual(self.merged(self.call())["enabledPlugins"], {"e@m": False})
        self.assertEqual(self.call(flags="--settings notjson"),
                         ["--settings", "notjson", *LEAN])

    def enable(self, directory, name="p@m", local=False):
        (directory / ".claude").mkdir(parents=True, exist_ok=True)
        file = directory / ".claude" / ("settings.local.json" if local else "settings.json")
        file.write_text(json.dumps({"enabledPlugins": {name: True}}))

    def test_repository_root_settings_apply_in_a_subdirectory(self):
        repo = self.work / "repo"
        deep = repo / "mid" / "deep"
        deep.mkdir(parents=True)
        (repo / ".git").mkdir()
        self.enable(repo, "root@m")  # Claude ignores the root's shared file from a subdirectory
        self.enable(repo, "rootlocal@m", local=True)
        self.enable(deep, "cwd@m")
        self.enable(deep, "cwdlocal@m", local=True)
        self.enable(repo / "mid", "between@m")  # nor does it read directories between
        self.enable(repo / "mid", "betweenlocal@m", local=True)
        out = self.call(cwd=deep)
        self.assertEqual(self.merged(out)["enabledPlugins"],
                         {"cwd@m": False, "cwdlocal@m": False, "rootlocal@m": False})

    def test_git_file_marks_a_worktree_root(self):
        repo = self.work / "wt"
        (repo / "sub").mkdir(parents=True)
        (repo / ".git").write_text("gitdir: elsewhere\n")
        self.enable(repo, "root@m", local=True)
        self.assertEqual(self.merged(self.call(cwd=repo / "sub"))["enabledPlugins"],
                         {"root@m": False})

    def test_nothing_above_the_repository_boundary_is_read(self):
        outer = self.work / "outer"
        src = outer / "inner" / "src"
        src.mkdir(parents=True)
        (outer / ".git").mkdir()
        (outer / "inner" / ".git").mkdir()
        self.enable(outer, "outer@m", local=True)
        self.enable(self.work, "above@m", local=True)
        self.assertEqual(self.call(cwd=src), LEAN)

    def test_outside_a_repository_only_the_working_directory_counts(self):
        parent = self.work / "plain"
        child = parent / "child"
        child.mkdir(parents=True)
        self.enable(parent, "parent@m")
        self.assertEqual(self.call(cwd=child), LEAN)
        self.enable(child, "child@m")
        self.assertEqual(self.merged(self.call(cwd=child))["enabledPlugins"], {"child@m": False})

    def test_sessions_without_plugin_settings_start_no_process(self):
        bin_dir = self.home / "bin"
        bin_dir.mkdir()
        log = self.home / "jq.log"
        (bin_dir / "jq").write_text(f'#!/bin/sh\necho jq >> "{log}"\nexec {shutil.which("jq")} "$@"\n')
        (bin_dir / "jq").chmod(0o755)
        (self.work / ".git").mkdir()
        (self.home / ".claude" / "settings.json").write_text('{"model": "x"}')
        (self.work / ".claude" / "settings.local.json").write_text('{"permissions": {}}')
        env = {"PATH": f"{bin_dir}:{os.environ['PATH']}"}
        self.assertEqual(self.call(env=env), LEAN)
        self.assertFalse(log.exists(), "jq ran although no file mentions enabledPlugins")
        self.enable(self.work, "p@m")
        self.call(env=env)
        self.assertTrue(log.exists())

    def test_config_dir_override_and_no_jq(self):
        other = self.home / "other"
        other.mkdir()
        (other / "settings.json").write_text('{"enabledPlugins":{"o@m":true}}')
        self.settings("user", {"enabledPlugins": {"a@m": True}})
        out = self.call(env={"CLAUDE_CONFIG_DIR": str(other)})
        self.assertEqual(self.merged(out)["enabledPlugins"], {"o@m": False})
        bare = Path(self.home, "bin")
        bare.mkdir()
        for tool in ("bash", "dirname"):
            found = shutil.which(tool)
            if found:
                (bare / tool).symlink_to(found)
        script = f'source "{SHELL}"; flags=(); ha_lean_claude || exit $?; printf "%s\\n" "${{flags[@]}}"'
        proc = subprocess.run([str(bare / "bash"), "-c", script], capture_output=True, text=True,
                              cwd=self.work, env={"PATH": str(bare), "HOME": str(self.home)})
        self.assertEqual(proc.returncode, 2)
        self.assertIn("install jq", proc.stderr)
        self.settings("user", {"theme": "dark"})
        proc = subprocess.run([str(bare / "bash"), "-c", script], capture_output=True, text=True,
                              cwd=self.work, env={"PATH": str(bare), "HOME": str(self.home)})
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(proc.stdout.split(), LEAN, proc.stderr)


class Loopback:
    """A fake messages endpoint that records each request body and answers "ok"."""

    def __init__(self):
        self.requests = []
        owner = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
                if "messages" not in self.path:
                    reply, kind = b"{}", "application/json"
                else:
                    owner.requests.append(body)
                    kind = "text/event-stream"
                    frames = [
                        ("message_start", {"type": "message_start", "message": {
                            "id": "m", "type": "message", "role": "assistant", "model": body["model"],
                            "content": [], "stop_reason": None, "usage": {"input_tokens": 1, "output_tokens": 1}}}),
                        ("content_block_start", {"type": "content_block_start", "index": 0,
                                                 "content_block": {"type": "text", "text": ""}}),
                        ("content_block_delta", {"type": "content_block_delta", "index": 0,
                                                 "delta": {"type": "text_delta", "text": "ok"}}),
                        ("content_block_stop", {"type": "content_block_stop", "index": 0}),
                        ("message_delta", {"type": "message_delta", "delta": {"stop_reason": "end_turn"},
                                           "usage": {"output_tokens": 2}}),
                        ("message_stop", {"type": "message_stop"}),
                    ]
                    reply = b"".join(f"event: {n}\ndata: {json.dumps(d)}\n\n".encode() for n, d in frames)
                self.send_response(200)
                self.send_header("Content-Type", kind)
                self.send_header("Content-Length", str(len(reply)))
                self.end_headers()
                self.wfile.write(reply)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_port}"
        threading.Thread(target=self.server.serve_forever, args=(.05,), daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()


@unittest.skipUnless(shutil.which("claude") and shutil.which("jq"),
                     "needs the real claude CLI and jq; no account or model is used")
class RealCliTest(unittest.TestCase):
    """The real launcher and CLI against a loopback endpoint, in a private HOME."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp())
        cls.home, cls.work = cls.tmp / "home", cls.tmp / "work"
        market = cls.tmp / "market"
        plugin = market / "demo"
        for path in (cls.home, cls.work / ".claude" / "skills" / "projskill",
                     cls.work / ".claude" / "agents", market / ".claude-plugin",
                     plugin / ".claude-plugin", plugin / "skills" / "demoskill",
                     plugin / "agents", plugin / "hooks"):
            path.mkdir(parents=True)
        (market / ".claude-plugin" / "marketplace.json").write_text(json.dumps(
            {"name": "local", "owner": {"name": "t"}, "plugins": [{"name": "demo", "source": "./demo"}]}))
        (plugin / ".claude-plugin" / "plugin.json").write_text('{"name":"demo","version":"1.0.0"}')
        (plugin / "skills" / "demoskill" / "SKILL.md").write_text(
            "---\nname: demoskill\ndescription: plugin skill\n---\nbody\n")
        (plugin / "agents" / "demoagent.md").write_text(
            "---\nname: demoagent\ndescription: plugin agent\n---\nx\n")
        cls.pluginlog = cls.tmp / "plugin-hook.log"
        (plugin / "hooks" / "hooks.json").write_text(json.dumps({"hooks": {"SessionStart": [
            {"hooks": [{"type": "command", "command": f"echo ran >> {cls.pluginlog}"}]}]}}))
        (plugin / ".mcp.json").write_text('{"mcpServers":{"plugsrv":{"command":"/bin/true"}}}')
        (cls.work / ".claude" / "skills" / "projskill" / "SKILL.md").write_text(
            "---\nname: projskill\ndescription: project skill\n---\nbody\n")
        (cls.work / ".claude" / "agents" / "projagent.md").write_text(
            "---\nname: projagent\ndescription: project agent\n---\nx\n")
        (cls.work / "CLAUDE.md").write_text("PROJECT-INSTRUCTIONS-MARKER\n")
        (cls.home / ".claude").mkdir()
        (cls.home / ".claude" / "CLAUDE.md").write_text("USER-INSTRUCTIONS-MARKER\n")
        cls.profiles = cls.tmp / "profiles.json"
        cls.profiles.write_text('{"profiles":{"wide":{"toolset":"full"}}}')
        env = cls.env()
        for command in (["plugin", "marketplace", "add", str(market)],
                        ["plugin", "install", "demo@local"]):
            subprocess.run(["claude", *command], env=env, capture_output=True, check=True, timeout=120)
        cls.capture = cls.tmp / "capture.jsonl"

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    @classmethod
    def env(cls, **extra):
        return {"PATH": os.environ["PATH"], "HOME": str(cls.home), "TMPDIR": str(cls.tmp),
                "AGENT_SKIP_PERMISSIONS": "1", **extra}

    def launch(self, *args, **extra):
        server = Loopback()
        self.addCleanup(server.close)
        self.pluginlog.write_text("")
        self.capture.write_text("")
        env = self.env(ANTHROPIC_BASE_URL=server.url, ANTHROPIC_API_KEY="sk-loopback-only",
                       AGENT_CAPTURE_FILE=str(self.capture), **extra)
        proc = subprocess.run([str(LAUNCHER), "claude", "-p", "--output-format", "stream-json",
                               "--verbose", "--no-session-persistence", *args],
                              input=b"hello", env=env, cwd=self.work, capture_output=True, timeout=120)
        self.assertEqual(proc.returncode, 0, proc.stderr.decode()[:300])
        events = [json.loads(line) for line in proc.stdout.decode().splitlines() if line.startswith("{")]
        init = next(e for e in events if e.get("subtype") == "init")
        self.assertTrue(server.requests, "no request reached the loopback endpoint")
        request = server.requests[0]
        prompt = json.dumps([request.get("system"), request.get("messages")])
        return init, request, prompt

    @staticmethod
    def names(items):
        return sorted(i if isinstance(i, str) else i.get("name", "") for i in items or [])

    def test_lean_default_turns_off_skills_plugins_and_delegation(self):
        init, request, prompt = self.launch()
        self.assertNotIn("demo", self.names(init["plugins"]))
        self.assertEqual(init["skills"], [])
        self.assertEqual(init["mcp_servers"], [])
        self.assertNotIn("Agent", [t["name"] for t in request["tools"]])
        self.assertEqual(init["tools"], ["Bash"])
        self.assertEqual(self.pluginlog.read_text(), "", "a plugin hook ran")
        for hidden in ("demoskill", "projskill", "demoagent", "plugsrv"):
            self.assertNotIn(hidden, prompt)

    def test_lean_default_keeps_instructions_login_and_capture(self):
        _, _, prompt = self.launch()
        self.assertIn("PROJECT-INSTRUCTIONS-MARKER", prompt)
        self.assertIn("USER-INSTRUCTIONS-MARKER", prompt)
        capture = self.capture.read_text()
        self.assertIn("SessionStart", capture, "the launcher's capture hook did not run")

    def test_cli_default_tools_still_exclude_delegation(self):
        _, request, prompt = self.launch(AGENT_CLAUDE_TOOLS="")
        tools = [t["name"] for t in request["tools"]]
        self.assertNotIn("Agent", tools)
        self.assertNotIn("Skill", tools)
        self.assertGreater(len(tools), 3)
        for hidden in ("projagent", "demoagent", "Explore"):
            self.assertNotIn(hidden, prompt)

    def test_explicit_agent_tool_is_preserved(self):
        _, request, _ = self.launch(AGENT_CLAUDE_TOOLS="Bash Agent")
        self.assertIn("Agent", [t["name"] for t in request["tools"]])

    def test_prompt_argument_is_not_swallowed_by_lean_flags(self):
        server = Loopback()
        self.addCleanup(server.close)
        env = self.env(ANTHROPIC_BASE_URL=server.url, ANTHROPIC_API_KEY="sk-loopback-only",
                       AGENT_CAPTURE="0")
        proc = subprocess.run([str(LAUNCHER), "claude", "-p", "--no-session-persistence",
                               "ARGUMENT-PROMPT"], env=env, cwd=self.work,
                              capture_output=True, timeout=120, stdin=subprocess.DEVNULL)
        self.assertEqual(proc.returncode, 0, proc.stderr.decode()[:300])
        self.assertIn("ARGUMENT-PROMPT", json.dumps(server.requests[0]["messages"]))

    def test_full_profile_opts_out_of_every_lean_control(self):
        init, request, _ = self.launch(AGENT_PROFILE="wide", AGENT_PROFILE_FILE=str(self.profiles),
                                       AGENT_CLAUDE_TOOLS="Bash Agent")
        self.assertIn("demo", self.names(init["plugins"]))
        self.assertIn("demoskill", " ".join(self.names(init["skills"])))
        self.assertIn("ran", self.pluginlog.read_text())
        self.assertIn("Agent", [t["name"] for t in request["tools"]])

    def repo_with_root_plugins(self, name="settings.local.json"):
        repo = self.tmp / f"repo{len(list(self.tmp.glob('repo*')))}"
        deep = repo / "sub" / "deeper"
        deep.mkdir(parents=True)
        subprocess.run(["git", "init", "-q", str(repo)], check=True, capture_output=True)
        (repo / ".claude").mkdir()
        (repo / ".claude" / name).write_text('{"enabledPlugins":{"demo@local":true}}')
        return deep

    def launch_in(self, cwd, *args, **extra):
        user = self.home / ".claude" / "settings.json"
        saved = user.read_text()
        # The plugin must come from the repository root alone; keep the marketplace.
        data = json.loads(saved)
        data.pop("enabledPlugins", None)
        user.write_text(json.dumps(data))
        try:
            old = self.work
            type(self).work = cwd
            try:
                return self.launch(*args, **extra)
            finally:
                type(self).work = old
        finally:
            user.write_text(saved)

    @unittest.skipUnless(shutil.which("git"), "needs git")
    def test_repository_root_local_plugins_are_off_from_a_subdirectory(self):
        deep = self.repo_with_root_plugins()
        wide = self.launch_in(deep, AGENT_PROFILE="wide", AGENT_PROFILE_FILE=str(self.profiles))[0]
        self.assertIn("demo", self.names(wide["plugins"]), "the fixture must make Claude load it")
        init, _, _ = self.launch_in(deep)
        self.assertNotIn("demo", self.names(init["plugins"]))
        self.assertEqual(self.pluginlog.read_text(), "", "a plugin hook ran")

    @unittest.skipUnless(shutil.which("git"), "needs git")
    def test_vendor_canary_root_shared_settings_are_not_read_from_a_subdirectory(self):
        # The launcher skips the repository root's settings.json because Claude
        # does. If this fails, Claude changed and the launcher must read it too.
        deep = self.repo_with_root_plugins("settings.json")
        init = self.launch_in(deep, AGENT_PROFILE="wide", AGENT_PROFILE_FILE=str(self.profiles))[0]
        self.assertNotIn("demo", self.names(init["plugins"]))

    def test_native_settings_keep_plugins_as_the_caller_chose(self):
        init, _, _ = self.launch("--settings", json.dumps({"enabledPlugins": {"demo@local": True}}))
        self.assertIn("demo", self.names(init["plugins"]))


if __name__ == "__main__":
    unittest.main()
