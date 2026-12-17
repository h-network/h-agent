# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
# Copyright 2026 h-network
"""Tests for the Grok one-shot adapter and the lean launch helper."""

import json
import os
import subprocess
import unittest
from pathlib import Path

from h_agent import grok

HERE = Path(__file__).resolve().parent
FIXTURES = HERE / "fixtures" / "grok"
HELPER = HERE.parent / "h-agent-lean-grok.sh"


def load(name):
    lines = (FIXTURES / name).read_text(encoding="utf-8").splitlines()
    return [json.loads(line) for line in lines if line.strip()]


def run(name):
    adapter = grok.Adapter()
    events = []
    for event in load(name):
        events.extend(adapter.feed(event))
    return adapter, events


class CommandTests(unittest.TestCase):
    def test_prompt_goes_to_stdin_not_argv(self):
        prompt = "--help\nline two \"quoted\" $(touch x)\né☃\U0001f600"
        argv, stdin = grok.command(prompt)
        self.assertEqual(stdin, prompt)
        self.assertEqual(
            argv,
            ["--prompt-file", "/dev/stdin", "--output-format", "streaming-json"],
        )
        self.assertNotIn(prompt, argv)

    def test_headless_flag_present(self):
        argv, _ = grok.command("hi")
        self.assertIn("--prompt-file", argv)
        self.assertNotIn("grok", argv)

    def test_rejects_bad_prompts(self):
        with self.assertRaises(ValueError):
            grok.command("  \n")
        with self.assertRaises(TypeError):
            grok.command(None)


class AdapterTests(unittest.TestCase):
    def test_result_is_none_until_terminal(self):
        adapter = grok.Adapter()
        for event in load("success.jsonl")[:-1]:
            adapter.feed(event)
            self.assertIsNone(adapter.result)

    def test_success_events_and_result(self):
        adapter, events = run("success.jsonl")
        self.assertEqual(
            events,
            [
                {"type": "assistant.delta", "text": "Let me check."},
                {"type": "tool.started", "call_id": "call_1", "tool": "run_terminal_cmd"},
                {"type": "tool.completed", "call_id": "call_1", "tool": "run_terminal_cmd"},
                {"type": "assistant.delta", "text": "The answer "},
                {"type": "assistant.delta", "text": "is 42."},
                {"type": "assistant.message", "text": "The answer is 42."},
            ],
        )
        end = load("success.jsonl")[-1]
        self.assertEqual(
            adapter.result,
            {
                "status": "completed",
                "response": "The answer is 42.",
                "vendor_session_id": "sess-1",
                "model": "grok-4.6",
                "usage": end["usage"],
            },
        )

    def test_no_secrets_or_lifecycle_in_output(self):
        adapter, events = run("success.jsonl")
        blob = json.dumps([events, adapter.result])
        for secret in ("secret-token", "sig-abc", "req-1", "rawInput", "costUSD"):
            self.assertNotIn(secret, blob)
        for event in events:
            self.assertFalse(event["type"].startswith("run."))

    def test_usage_is_a_copy(self):
        adapter, _ = run("success.jsonl")
        adapter.result["usage"]["input_tokens"] = 0
        fresh, _ = run("success.jsonl")
        self.assertEqual(fresh.result["usage"]["input_tokens"], 812)

    def test_text_before_a_tool_is_not_the_response(self):
        adapter = grok.Adapter()
        adapter.feed({"type": "text", "data": "thinking aloud"})
        adapter.feed({"type": "tool_call", "toolCallId": "a", "toolName": "t", "status": "in_progress"})
        adapter.feed({"type": "end", "stopReason": "end_turn"})
        self.assertEqual(adapter.result, {"status": "completed", "response": ""})

    def test_response_without_usage_boundaries(self):
        adapter = grok.Adapter()
        adapter.feed({"type": "text", "data": "one"})
        adapter.feed({"type": "end", "stopReason": "end_turn"})
        self.assertEqual(adapter.result["response"], "one")
        self.assertNotIn("usage", adapter.result)
        self.assertNotIn("model", adapter.result)

    def test_tool_events_once_per_call(self):
        adapter = grok.Adapter()
        out = []
        for event in (
            {"type": "tool_call", "toolCallId": "a", "toolName": "t", "status": "in_progress"},
            {"type": "tool_call", "toolCallId": "a", "toolName": "t", "status": "in_progress"},
            {"type": "tool_call_update", "toolCallId": "a", "status": "failed"},
            {"type": "tool_call_update", "toolCallId": "a", "status": "completed"},
            {"type": "tool_call_update", "toolCallId": "unknown", "status": "completed"},
            {"type": "tool_call", "toolCallId": "b", "status": "completed"},
            {"type": "tool_call", "status": "completed"},
        ):
            out.extend(adapter.feed(event))
        self.assertEqual(
            out,
            [
                {"type": "tool.started", "call_id": "a", "tool": "t"},
                {"type": "tool.completed", "call_id": "a", "tool": "t"},
                {"type": "tool.started", "call_id": "b"},
                {"type": "tool.completed", "call_id": "b"},
            ],
        )

    def test_error_event_fails_generically(self):
        adapter, events = run("failure.jsonl")
        self.assertEqual(events, [])
        self.assertEqual(
            adapter.result,
            {"status": "failed", "error": {"code": "vendor_error", "message": "Grok reported an error."}},
        )
        self.assertNotIn("xai-SECRET", json.dumps(adapter.result))

    def test_late_end_adds_usage_to_failure_only(self):
        adapter = grok.Adapter()
        adapter.feed({"type": "error", "message": "boom"})
        adapter.feed({"type": "end", "stopReason": "end_turn", "sessionId": "s", "usage": {"input_tokens": 3}})
        self.assertEqual(adapter.result["status"], "failed")
        self.assertEqual(adapter.result["usage"], {"input_tokens": 3})
        self.assertEqual(adapter.result["vendor_session_id"], "s")

    def test_cancelled_keeps_usage_without_response(self):
        adapter, events = run("cancelled.jsonl")
        self.assertEqual(
            adapter.result,
            {
                "status": "cancelled",
                "vendor_session_id": "sess-2",
                "usage": {"input_tokens": 10, "output_tokens": 2},
                "usage_is_incomplete": True,
            },
        )
        self.assertEqual(events, [{"type": "assistant.delta", "text": "Working on"}])

    def test_incomplete_usage_without_usage_object(self):
        adapter, _ = run("incomplete_usage.jsonl")
        self.assertEqual(adapter.result["usage_is_incomplete"], True)
        self.assertNotIn("usage", adapter.result)

    def test_refusal_and_limits_fail(self):
        adapter, events = run("refusal.jsonl")
        self.assertEqual(adapter.result["status"], "failed")
        self.assertEqual(adapter.result["error"]["code"], "refused")
        self.assertEqual(adapter.result["usage"], {"input_tokens": 5, "output_tokens": 4})
        self.assertNotIn("response", adapter.result)
        self.assertEqual([e["type"] for e in events], ["assistant.delta"])
        for reason in ("max_tokens", "max_turn_requests"):
            a = grok.Adapter()
            a.feed({"type": "end", "stopReason": reason})
            self.assertEqual(a.result["error"]["code"], "limit_reached")
        for event in ({"type": "end"}, {"type": "end", "stopReason": "weird"}):
            a = grok.Adapter()
            a.feed(event)
            self.assertEqual(a.result["status"], "failed")

    def test_ignores_noise_and_post_terminal_events(self):
        adapter = grok.Adapter()
        for junk in (None, "x", [], {}, {"type": "plan"}, {"type": "text"}, {"type": "text", "data": 5},
                     {"type": "available_commands", "tools": []}):
            self.assertEqual(adapter.feed(junk), [])
        self.assertIsNone(adapter.result)
        adapter.feed({"type": "end", "stopReason": "end_turn"})
        snapshot = dict(adapter.result)
        self.assertEqual(adapter.feed({"type": "text", "data": "late"}), [])
        self.assertEqual(adapter.feed({"type": "error", "message": "x"}), [])
        self.assertEqual(adapter.result, snapshot)

    def test_multiple_models_are_not_guessed(self):
        adapter = grok.Adapter()
        adapter.feed({"type": "end", "stopReason": "end_turn", "modelUsage": {"a": {}, "b": {}}})
        self.assertNotIn("model", adapter.result)


class LeanHelperTests(unittest.TestCase):
    def flags(self, *args, mcp=0, start=("--keep",)):
        script = 'source "$1"; shift; flags=(%s); mcp_active=%d; ha_lean_grok "$@"; printf "%%s\\0" "${flags[@]}"' % (
            " ".join(start), mcp)
        proc = subprocess.run(
            ["bash", "-c", script, "bash", str(HELPER), *args],
            capture_output=True, check=True, env={"PATH": os.environ["PATH"]},
        )
        return proc.stdout.decode().split("\0")[:-1]

    HEAD = ["--keep"]
    GLOBAL = ["--no-subagents", "--no-memory", "--disable-web-search", "--no-plan"]

    def test_headless_without_mcp(self):
        want = self.HEAD + ["--tools", "run_terminal_cmd", "--disallowed-tools", "search_tool,use_tool"] + self.GLOBAL
        for args in (("-p", "hi"), ("--single", "hi"), ("--print", "hi"), ("--prompt-file", "/dev/stdin"),
                     ("--prompt-file=/dev/stdin",), ("--prompt-json", "[]"), ("-phi",),
                     ("--output-format", "streaming-json", "--prompt-file", "/dev/stdin")):
            self.assertEqual(self.flags(*args), want, args)

    def test_headless_with_mcp_keeps_meta_tools(self):
        want = self.HEAD + ["--tools", "run_terminal_cmd"] + self.GLOBAL
        self.assertEqual(self.flags("-p", "hi", mcp=1), want)

    def test_interactive_gets_no_headless_filters(self):
        self.assertEqual(self.flags(), self.HEAD + self.GLOBAL)
        self.assertEqual(self.flags("--model", "m", mcp=1), self.HEAD + self.GLOBAL)

    def test_native_tool_overrides_win(self):
        for args in (("-p", "x", "--tools", "read_file"), ("-p", "x", "--disallowed-tools=Agent"),
                     ("-p", "x", "--tools=read_file")):
            self.assertEqual(self.flags(*args), self.HEAD + self.GLOBAL, args)

    def test_native_switches_not_repeated(self):
        out = self.flags("--no-subagents", "--experimental-memory", "--disable-web-search", "--no-plan")
        self.assertEqual(out, self.HEAD)
        self.assertEqual(self.flags("--no-memory"), self.HEAD + ["--no-subagents", "--disable-web-search", "--no-plan"])

    def test_arguments_after_double_dash_are_prompt_text(self):
        out = self.flags("--", "-p", "--tools", "--no-memory")
        self.assertEqual(out, self.HEAD + self.GLOBAL)

    def test_option_values_are_not_flags(self):
        # The prompt value is skipped, so the helper still adds its own flag.
        out = self.flags("-p", "--no-memory")
        self.assertEqual(out.count("--no-memory"), 1)
        self.assertIn("--tools", out)

    def test_returns_zero_with_no_args_and_empty_flags(self):
        self.assertEqual(self.flags(start=()), self.GLOBAL)


if __name__ == "__main__":
    unittest.main()
