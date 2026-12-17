# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from h_agent import claude

HERE = Path(__file__).resolve().parent
FIXTURES = HERE / "fixtures" / "claude"
SHELL = HERE.parent / "h-agent-lean-claude.sh"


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


class ShellTest(unittest.TestCase):
    def call(self, args="", flags="", active="0"):
        script = (f'source "{SHELL}"; flags=({flags}); mcp_active={active}; '
                  f'ha_lean_claude {args}; rc=$?; '
                  'printf "%s\\n" "$rc"; printf "%s\\n" "${flags[@]}"')
        proc = subprocess.run(["bash", "-c", script], capture_output=True, text=True,
                              env={"PATH": os.environ["PATH"]})
        self.assertEqual(proc.returncode, 0, proc.stderr)
        rc, *out = proc.stdout.splitlines()
        self.assertEqual(rc, "0")
        return out

    def test_default_without_mcp(self):
        self.assertEqual(self.call(), ["--disable-slash-commands", "--strict-mcp-config"])

    def test_with_mcp_is_strict(self):
        self.assertEqual(self.call(active="1"),
                         ["--disable-slash-commands", "--strict-mcp-config"])

    def test_appends_after_existing_flags(self):
        out = self.call(flags="--model m --tools Bash", active="1")
        self.assertEqual(out[:3], ["--model", "m", "--tools"])
        self.assertEqual(out[-2:], ["--disable-slash-commands", "--strict-mcp-config"])
        self.assertEqual(out.count("--tools"), 1)

    def test_no_duplicates(self):
        out = self.call(flags="--strict-mcp-config", active="1")
        self.assertEqual(out.count("--strict-mcp-config"), 1)
        out = self.call(args="--disable-slash-commands --strict-mcp-config", active="1")
        self.assertEqual(out, [""])  # empty flags; native copies are not duplicated

    def test_native_after_double_dash_is_prompt_text(self):
        out = self.call(args="-- --disable-slash-commands")
        self.assertEqual(out, ["--disable-slash-commands", "--strict-mcp-config"])

    def test_empty_and_unset_state(self):
        script = f'source "{SHELL}"; unset flags mcp_active; flags=(); ha_lean_claude; echo "${{flags[@]}}"'
        proc = subprocess.run(["bash", "-euc", script], capture_output=True, text=True,
                              env={"PATH": os.environ["PATH"]})
        self.assertEqual(proc.stdout.strip(), "--disable-slash-commands --strict-mcp-config", proc.stderr)

    def test_does_not_touch_other_controls(self):
        out = self.call(active="1")
        for banned in ("--bare", "--tools", "--model", "--effort", "--resume",
                       "--dangerously-skip-permissions", "--settings"):
            self.assertNotIn(banned, out)

    def test_arguments_with_spaces_and_quotes(self):
        out = self.call(args="'a b' \"it's\" ''", flags="--x 'y z'")
        self.assertEqual(out, ["--x", "y z", "--disable-slash-commands", "--strict-mcp-config"])


if __name__ == "__main__":
    unittest.main()
