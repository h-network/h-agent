# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Feed sanitized native terminal lines to the adapters and check error codes."""
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "h-app"))
from h_agent_adapters import Agy, Claude, Codex, Grok


def run(adapter, *events, flush=False):
    for event in events:
        adapter.feed(event)
    if flush:
        adapter.flush()
    return adapter.result


def claude_api_error(category, status, result_status=None, *, is_error=True):
    """Claude 2.1.311's API-error line and result, with no provider text."""
    line = {"type": "assistant", "error": category, "is_api_error_message": True,
            "parent_tool_use_id": None, "message": {"model": "<synthetic>", "content": []}}
    if status is not None:
        line["api_error_status"] = status
    result = {"type": "result", "subtype": "success", "is_error": is_error, "terminal_reason": "api_error",
              "session_id": "s1", "usage": {"input_tokens": 0, "output_tokens": 0}}
    if result_status is not None:
        result["api_error_status"] = result_status
    return run(Claude(), line, result)


class ToolRepetition(unittest.TestCase):
    def test_inputs_consecutive_and_private(self):
        samples = {
            Claude: lambda i, args: {"type": "assistant", "message": {"content": [
                {"type": "tool_use", "name": "Read", "id": i, "input": args}]}},
            Grok: lambda i, args: {"type": "tool_call", "toolCallId": i, "toolName": "read",
                                  "rawInput": args},
            Agy: lambda i, args: {"event": "step_update", "step_update": {
                "step_type": "tool", "step_index": i, "state": "DONE", "tool_name": "read",
                "tool_info": {"parameters": args}}},
            Codex: lambda i, args: {"type": "item.started", "item": {
                "id": i, "type": "mcp_tool_call", "server": "lab", "tool": "read",
                "arguments": args}},
        }
        for cls, event in samples.items():
            with self.subTest(adapter=cls):
                adapter = cls()
                a = {"path": "SECRET", "range": [1, 2]}
                b = {"range": [2, 1], "path": "SECRET"}
                reordered = dict(reversed(list(a.items())))
                repeats = []
                for i, args in enumerate([a, b, a, None, a, reordered, a, a, b, b, b]):
                    line = event(str(i), args)
                    result = adapter.feed(line)
                    self.assertNotIn("SECRET", repr(result))
                    self.assertEqual(adapter.feed(line), [], "replayed tool ID")
                    repeats.extend(e["repeat_count"] for e in result if "repeat_count" in e)
                self.assertEqual(repeats, [3, 4, 3])

    def test_codex_distinguishes_targets_and_incomplete_inputs(self):
        adapter = Codex()
        def start(i, **item):
            return adapter.feed({"type": "item.started", "item": {"id": str(i), **item}})[0]
        mcp = dict(type="mcp_tool_call", server="a", tool="read", arguments={})
        for i, overrides in enumerate([{}, {}, {"tool": "write"}, {}, {}, {"server": "b"}]):
            self.assertNotIn("repeat_count", start(i, **{**mcp, **overrides}))
        for i in range(6, 9):
            self.assertNotIn("repeat_count", start(i, type="file_change", changes=[]))
        cmd = dict(type="command_execution", command="echo SECRET")
        for i in range(9, 12):
            progress = start(i, **cmd)
            self.assertNotIn("SECRET", repr(progress))
            self.assertEqual(progress.get("repeat_count"), 3 if i == 11 else None)

    def test_sidechains_and_unknown_ids_do_not_count(self):
        claude = Claude()
        blocks = [{"type": "tool_use", "name": name, "id": str(i), "input": {}}
                  for i, name in enumerate(["Read", "Read", "Other", "Read", "Read"])]
        event = {"type": "assistant", "message": {"content": blocks}}
        self.assertEqual(claude.feed(dict(event, isSidechain=True)), [])
        self.assertNotIn("repeat_count", repr(claude.feed(event)))
        agy = Agy()
        for _ in range(4):
            progress = agy.feed({"event": "step_update", "step_update": {
                "step_type": "tool", "state": "PENDING", "tool_name": "read",
                "tool_info": {"parameters": {}}}})
            self.assertNotIn("repeat_count", repr(progress))


class RequestContext(unittest.TestCase):
    def test_latest_input_with_cache_and_no_output(self):
        usage = {"input_tokens": 6000, "cache_read_input_tokens": 19000,
                 "cache_creation_input_tokens": 1000, "output_tokens": 900}
        total = {"input_tokens": 46000}
        first = {"input_tokens": 20000}
        def assistant(u, **extra):
            return dict(type="assistant", message={"usage": u, "content": []}, **extra)
        claude = run(Claude(), assistant(first), assistant(usage),
                     assistant(first, parent_tool_use_id="sub"), assistant(first, isSidechain=True),
                     {"type": "result", "subtype": "success", "is_error": False,
                      "usage": total, "result": "ok"})
        grok = run(Grok(), {"type": "usage", "usage": first}, {"type": "text", "data": "ok"},
                   {"type": "usage", "usage": usage},
                   {"type": "end", "stopReason": "end_turn", "usage": total})
        def step(u):
            return {"event": "step_update", "step_update": {"step_type": "agent_response",
                    "state": "DONE", "usage": u}}
        agy = run(Agy(), step(first), step({"input_tokens": 6000, "cache_read_tokens": 20000}),
                  {"event": "result", "result": {"status": "SUCCESS", "response": "ok", "usage": total}})
        for result in (claude, grok, agy):
            self.assertEqual(result["context_tokens"], 26000)
            self.assertEqual(result["usage"], total)

    def test_aggregate_or_invalid_usage_is_unknown(self):
        result = run(Codex(), {"type": "item.completed", "item": {"type": "agent_message", "text": "ok"}},
                     {"type": "turn.completed", "usage": {"input_tokens": 46000}})
        self.assertNotIn("context_tokens", result)
        for bad in (None, {}, {"input_tokens": 0}, {"input_tokens": True},
                    {"input_tokens": 9, "cache_read_input_tokens": -1}, {"input_tokens": "9"}):
            result = run(Grok(), {"type": "usage", "usage": {"input_tokens": 42}},
                         {"type": "usage", "usage": bad}, {"type": "end", "stopReason": "end_turn"})
            self.assertNotIn("context_tokens", result)
        for tail in ({"type": "text", "data": "new"}, {"type": "tool_call", "toolCallId": "t"}):
            self.assertNotIn("context_tokens", run(Grok(), {"type": "usage", "usage": {"input_tokens": 42}},
                                                   tail, {"type": "end", "stopReason": "end_turn"}))


class ClaudeErrors(unittest.TestCase):
    def test_matching_category_and_status(self):
        for category, status, code in (("rate_limit", 429, "rate_limited"),
                                       ("authentication_failed", 401, "auth_required"),
                                       ("server_error", 500, "provider_error"),
                                       ("server_error", 529, "provider_error")):
            result = claude_api_error(category, status, status)
            self.assertEqual(result["error"]["code"], code, (category, status))
            self.assertEqual(result["status"], "failed")
            self.assertEqual(result["vendor_session_id"], "s1")
            self.assertIn("usage", result)

    def test_ambiguous_markers_stay_generic(self):
        for args in (("authentication_failed", 403, 403), ("model_not_found", 404, 404),
                     ("server_error", None, None), ("unknown", None, None),
                     ("rate_limit", 429, 500), ("rate_limit", 429, None), ("rate_limit", None, 429)):
            self.assertEqual(claude_api_error(*args)["error"]["code"], "vendor_error", args)

    def test_classification_needs_an_explicit_failure(self):
        self.assertEqual(claude_api_error("rate_limit", 429, 429, is_error=None)["error"]["code"], "vendor_error")
        self.assertEqual(claude_api_error("rate_limit", 429, 429, is_error="yes")["error"]["code"], "vendor_error")
        for status, final in ((429, 429.0), (429, "429"), ("429", 429), (True, 1)):
            self.assertEqual(claude_api_error("rate_limit", status, final)["error"]["code"], "vendor_error")

    def test_explicit_subtypes_win(self):
        line = {"type": "assistant", "error": "rate_limit", "is_api_error_message": True,
                "api_error_status": 429, "parent_tool_use_id": None, "message": {"content": []}}
        result = run(Claude(), line, {"type": "result", "subtype": "error_max_turns", "is_error": True,
                                      "terminal_reason": "api_error", "api_error_status": 429})
        self.assertEqual(result["error"]["code"], "max_turns")

    def test_untrusted_marker_is_hidden_but_not_classified(self):
        claude = Claude()
        line = {"type": "assistant", "error": "rate_limit", "is_api_error_message": "yes",
                "api_error_status": 429, "parent_tool_use_id": None,
                "message": {"content": [{"type": "text", "text": "provider text"}]}}
        self.assertEqual(claude.feed(line), [])
        hidden = dict(line, error=None)
        self.assertEqual(claude.feed(hidden), [])
        result = run(claude, {"type": "result", "subtype": "success", "is_error": True,
                              "terminal_reason": "api_error", "api_error_status": 429})
        self.assertEqual(result["error"]["code"], "vendor_error")

    def test_earlier_api_error_does_not_fail_a_success(self):
        line = {"type": "assistant", "error": "rate_limit", "is_api_error_message": True,
                "api_error_status": 429, "parent_tool_use_id": None, "message": {"content": []}}
        result = run(Claude(), line, {"type": "result", "subtype": "success", "is_error": False,
                                      "result": "ok", "api_error_status": None})
        self.assertEqual(result["status"], "completed")

    def test_existing_subtype_codes_remain(self):
        result = run(Claude(), {"type": "result", "subtype": "error_max_turns", "is_error": True})
        self.assertEqual(result["error"]["code"], "max_turns")


class CodexErrors(unittest.TestCase):
    RETRY = {"type": "error", "message": "Reconnecting... 1/5 (exceeded retry limit, last status: 429 Too Many Requests)"}

    def test_retry_errors_then_success_completes(self):
        result = run(Codex(), {"type": "thread.started", "thread_id": "t1"}, self.RETRY,
                     {"type": "error", "message": "provider text"},
                     {"type": "item.completed", "item": {"id": "m", "type": "agent_message", "text": "ok"}},
                     {"type": "turn.completed", "usage": {"input_tokens": 1}})
        self.assertEqual((result["status"], result["response"]), ("completed", "ok"))

    def test_failure_text_is_never_classified(self):
        result = run(Codex(), {"type": "thread.started", "thread_id": "t1"}, self.RETRY,
                     {"type": "error", "message": "exceeded retry limit, last status: 429 Too Many Requests"},
                     {"type": "turn.failed", "usage": {"output_tokens": 2},
                      "error": {"message": "exceeded retry limit, last status: 429 Too Many Requests"}})
        self.assertEqual(result["error"]["code"], "vendor_error")
        self.assertEqual((result["vendor_session_id"], result["usage"]), ("t1", {"output_tokens": 2}))

    def test_error_metadata_only_fills_failures(self):
        noted = {"type": "error", "message": "x", "model": "m-err", "usage": {"input_tokens": 3},
                 "usage_is_incomplete": True}
        result = run(Codex(), noted, flush=True)
        self.assertEqual((result["model"], result["usage"], result["usage_is_incomplete"]),
                         ("m-err", {"input_tokens": 3}, True))
        result = run(Codex(), noted, {"type": "turn.failed", "model": "m-turn", "usage": {"input_tokens": 9}})
        self.assertEqual((result["model"], result["usage"], result["usage_is_incomplete"]),
                         ("m-turn", {"input_tokens": 9}, True))
        result = run(Codex(), noted, {"type": "turn.failed", "usage": {}, "usage_is_incomplete": False})
        self.assertEqual((result["model"], result["usage"], result["usage_is_incomplete"]), ("m-err", {}, False))
        bad = {"type": "error", "message": "x", "model": 5, "usage": [1], "usage_is_incomplete": "yes"}
        result = run(Codex(), bad, flush=True)
        self.assertFalse({"model", "usage", "usage_is_incomplete"} & result.keys())
        result = run(Codex(), noted, {"type": "item.completed", "item": {"id": "m", "type": "agent_message", "text": "ok"}},
                     {"type": "turn.completed", "usage": {"input_tokens": 1}})
        self.assertEqual(result["usage"], {"input_tokens": 1})
        self.assertNotIn("model", result)
        self.assertNotIn("usage_is_incomplete", result)

    def test_error_without_a_turn_result_fails_at_end(self):
        result = run(Codex(), {"type": "thread.started", "thread_id": "t1"}, self.RETRY, flush=True)
        self.assertEqual((result["status"], result["error"]["code"]), ("failed", "vendor_error"))
        self.assertEqual(result["vendor_session_id"], "t1")
        self.assertIsNone(run(Codex(), {"type": "thread.started", "thread_id": "t1"}, flush=True))

    def test_cancelled_turn(self):
        self.assertEqual(run(Codex(), self.RETRY, {"type": "turn.cancelled"})["status"], "cancelled")


class UnchangedAdapters(unittest.TestCase):
    def test_grok_and_agy_errors_stay_generic(self):
        grok = run(Grok(), {"type": "error", "message": "provider text"})
        self.assertEqual(grok["error"]["code"], "vendor_error")
        agy = run(Agy(), {"event": "result", "result": {"status": "ERROR", "error": "provider text",
                                                        "finished_reason": "error"}})
        self.assertEqual(agy["error"]["code"], "vendor_error")


if __name__ == "__main__":
    unittest.main()
