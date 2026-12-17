# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Offline checks for the benchmark meter: SSE parsing, validation and accounting."""

import gzip
import http.client
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import threading
import unittest

from meter import (accounting, contains, counters, finish_reason, inspect, is_delta,
                   meter, reconcile, valid_call)

CMD = "echo hi"
WORK = "/work"


def sse(*events):
    return "".join(f"data: {json.dumps(e)}\n\n" for e in events).encode()


def chat_chunk(**delta):
    return {"choices": [{"index": 0, "delta": delta}]}


def chat_call(index, name=None, arguments=None, call_id=None):
    fn = {}
    if name is not None:
        fn["name"] = name
    if arguments is not None:
        fn["arguments"] = arguments
    call = {"index": index, "function": fn}
    if call_id:
        call["id"] = call_id
    return chat_chunk(tool_calls=[call])


def bash_args(command=CMD, **extra):
    return json.dumps({"command": command, **extra})


class InspectTests(unittest.TestCase):
    def test_anthropic_usage_keeps_final_counters(self):
        events = [
            {"type": "message_start", "message": {"usage": {
                "input_tokens": 12, "output_tokens": 1, "cache_read_input_tokens": 4}}},
            {"type": "message_delta", "delta": {}, "usage": {"output_tokens": 9}},
        ]
        usage, calls = inspect(events)
        self.assertEqual(usage, {"input_tokens": 12, "output_tokens": 9,
                                 "cache_read_input_tokens": 4})
        self.assertEqual(calls, [])

    def test_anthropic_split_input_json(self):
        events = [
            {"type": "content_block_start", "index": 0,
             "content_block": {"type": "text", "text": ""}},
            {"type": "content_block_start", "index": 1,
             "content_block": {"type": "tool_use", "name": "Bash", "input": {}}},
            {"type": "content_block_delta", "index": 1,
             "delta": {"type": "input_json_delta", "partial_json": '{"comm'}},
            {"type": "content_block_delta", "index": 0,
             "delta": {"type": "text_delta", "text": "ignored"}},
            {"type": "content_block_delta", "index": 1,
             "delta": {"type": "input_json_delta", "partial_json": 'and": "ls"}'}},
        ]
        _, calls = inspect(events)
        self.assertEqual(calls, [["Bash", '{"command": "ls"}']])

    def test_chat_fragments_across_name_and_arguments(self):
        events = [
            chat_call(0, name="Ba", call_id="c1"),
            chat_call(0, name="sh", arguments='{"comm'),
            chat_call(1, name="Bash", arguments=""),
            chat_call(0, arguments='and": "x"}'),
            chat_call(1, arguments=None),
        ]
        _, calls = inspect(events)
        self.assertEqual(calls, [["Bash", '{"command": "x"}'], ["Bash", ""]])

    def test_chat_null_tool_calls_and_usage_only_chunk(self):
        events = [chat_chunk(content="hi", tool_calls=None),
                  {"choices": [], "usage": {"prompt_tokens": 7, "completion_tokens": 2}}]
        usage, calls = inspect(events)
        self.assertEqual(usage, {"prompt_tokens": 7, "completion_tokens": 2})
        self.assertEqual(calls, [])

    def test_responses_function_call_and_usage(self):
        events = [
            {"type": "response.output_item.added", "output_index": 0,
             "item": {"type": "function_call", "name": "exec_command", "arguments": ""}},
            {"type": "response.output_item.done", "output_index": 0,
             "item": {"type": "function_call", "name": "exec_command",
                      "arguments": '{"cmd": "ls"}'}},
            {"type": "response.completed",
             "response": {"usage": {"input_tokens": 5, "output_tokens": 3}}},
        ]
        usage, calls = inspect(events)
        self.assertEqual(usage, {"input_tokens": 5, "output_tokens": 3})
        self.assertEqual(calls, [["exec_command", '{"cmd": "ls"}']])

    def test_responses_ignores_message_and_reasoning_items(self):
        events = [{"type": "response.output_item.done", "output_index": i,
                   "item": {"type": kind}} for i, kind in enumerate(("message", "reasoning"))]
        self.assertEqual(inspect(events), ({}, []))

    def test_responses_unknown_item_is_rejected(self):
        event = {"type": "response.output_item.done", "output_index": 0,
                 "item": {"type": "web_search_call"}}
        with self.assertRaises(ValueError):
            inspect([event])

    def test_non_stream_usage_is_read_from_top_level(self):
        usage, calls = inspect([{"choices": [{"message": {"content": "x"}}],
                                 "usage": {"prompt_tokens": 3, "completion_tokens": 1}}])
        self.assertEqual(usage["prompt_tokens"], 3)
        self.assertEqual(calls, [])

    def test_malformed_fragment_raises_a_handled_error(self):
        # The meter converts these to a blocked request.
        with self.assertRaises(KeyError):
            inspect([{"type": "content_block_delta", "index": 3,
                      "delta": {"type": "input_json_delta", "partial_json": "{}"}}])
        with self.assertRaises(KeyError):
            inspect([{"choices": [{"delta": {"tool_calls": [{"index": 0}]}}]}])


class DeltaTests(unittest.TestCase):
    def test_first_output_forms(self):
        self.assertTrue(is_delta({"type": "content_block_start",
                                  "content_block": {"type": "tool_use"}}))
        self.assertFalse(is_delta({"type": "content_block_start",
                                   "content_block": {"type": "text"}}))
        self.assertTrue(is_delta({"type": "content_block_delta",
                                  "delta": {"type": "text_delta", "text": "a"}}))
        self.assertTrue(is_delta({"type": "response.output_text.delta", "delta": "a"}))
        self.assertFalse(is_delta({"type": "response.output_text.delta", "delta": ""}))
        self.assertTrue(is_delta({"type": "response.output_item.added",
                                  "item": {"type": "function_call"}}))
        self.assertFalse(is_delta({"type": "response.output_item.added",
                                   "item": {"type": "message"}}))

    def test_chat_role_only_and_empty_deltas_are_not_output(self):
        self.assertFalse(is_delta(chat_chunk(role="assistant")))
        self.assertFalse(is_delta(chat_chunk(role="assistant", content="")))
        self.assertFalse(is_delta({"choices": [], "usage": {"prompt_tokens": 1}}))
        self.assertFalse(is_delta({"type": "message_start"}))
        self.assertTrue(is_delta(chat_chunk(content="a")))
        self.assertTrue(is_delta(chat_chunk(tool_calls=[{"index": 0}])))


class ValidCallTests(unittest.TestCase):
    def ok(self, name="Bash", arguments=None, command=CMD):
        return valid_call(name, arguments or bash_args(), command, WORK)

    def test_accepts_shell_tools_and_command_keys(self):
        self.assertTrue(self.ok())
        self.assertTrue(self.ok("exec_command", json.dumps({"cmd": CMD})))
        self.assertTrue(self.ok("run_terminal_cmd"))

    def test_rejects_wrong_tool_command_or_missing_expectation(self):
        self.assertFalse(self.ok("Write"))
        self.assertFalse(self.ok(arguments=bash_args("echo bye")))
        self.assertFalse(self.ok(command=""))
        self.assertFalse(self.ok(command=None))

    def test_rejects_both_command_keys_and_extra_behavior(self):
        both = json.dumps({"command": CMD, "cmd": CMD})
        self.assertFalse(self.ok(arguments=both))
        for extra in ({"cwd": "/etc"}, {"workdir": "/tmp"}, {"shell": "zsh"},
                      {"run_in_background": True}):
            self.assertFalse(self.ok(arguments=bash_args(**extra)), extra)

    def test_allows_expected_directory_and_shell(self):
        for extra in ({"cwd": "."}, {"workdir": WORK}, {"cwd": ""}, {"shell": "/bin/bash"},
                      {"run_in_background": False}):
            self.assertTrue(self.ok(arguments=bash_args(**extra)), extra)

    def test_bad_json_raises_value_error(self):
        with self.assertRaises(ValueError):
            self.ok(arguments='{"command": "ec')


class ContainsTests(unittest.TestCase):
    def test_searches_nested_strings_only(self):
        body = {"messages": [{"content": [{"type": "text", "text": "see MARK now"}]}], "n": 5}
        self.assertTrue(contains(body, "MARK"))
        self.assertFalse(contains(body, "absent"))
        self.assertFalse(contains({"keys_MARK": 1}, "MARK"))
        self.assertFalse(contains({"n": 123}, "12"))


class AccountingTests(unittest.TestCase):
    def test_totals_across_vendor_names_and_routes(self):
        records = [
            {"http": 200, "usage": {"prompt_tokens": 10, "completion_tokens": 2}},
            {"http": 200, "usage": {"input_tokens": 5, "output_tokens": 3}},
            {"http": 200, "usage": {"input_tokens": 1, "output_tokens": 0}},
        ]
        self.assertEqual(accounting(records), {"input": 16, "output": 5, "requests": 3})

    def test_background_calls_are_counted(self):
        records = [
            {"http": 200, "usage": {"input_tokens": 100, "output_tokens": 10}},
            {"http": 200, "usage": {"input_tokens": 4, "output_tokens": 1},
             "disconnected": True},
            {"http": 200, "usage": {"input_tokens": 2, "output_tokens": 2}, "calls": 1,
             "blocked": "ValueError"},
        ]
        self.assertEqual(accounting(records), {"input": 106, "output": 13, "requests": 3})

    def test_failures_and_unanswered_requests_are_not_requests(self):
        records = [{"http": 200, "usage": {"input_tokens": 1, "output_tokens": 1}},
                   {"http": 500}, {"http": 400, "usage": {"input_tokens": 9, "output_tokens": 9}},
                   {"blocked": "ValueError"}]
        self.assertEqual(accounting(records), {"input": 1, "output": 1, "requests": 1})

    def test_no_successes_is_zero(self):
        self.assertEqual(accounting([]), {"input": 0, "output": 0, "requests": 0})
        self.assertEqual(accounting([{"http": 429}]), {"input": 0, "output": 0, "requests": 0})

    def test_unreliable_usage_makes_totals_unavailable(self):
        good = {"http": 200, "usage": {"input_tokens": 1, "output_tokens": 1}}
        for usage in ({}, {"input_tokens": 1}, {"input_tokens": 1.0, "output_tokens": 1},
                      {"input_tokens": True, "output_tokens": 1},
                      {"input_tokens": "1", "output_tokens": 1},
                      {"input_tokens": None, "output_tokens": 1}):
            self.assertIsNone(accounting([good, {"http": 200, "usage": usage}]), usage)
        self.assertIsNone(accounting([good, {"http": 200}]))


class ReconcileTests(unittest.TestCase):
    TOTALS = {"input": 10, "output": 4, "requests": 2}

    def sample(self, **over):
        base = {"input": 100, "output": 40, "cache": 30, "requests": 7}
        base.update(over)
        return base

    def test_matching_delta_returns_cache(self):
        after = {"input": 110, "output": 44, "cache": 38, "requests": 9}
        self.assertEqual(reconcile(self.sample(), after, self.TOTALS), 8)

    def test_mismatch_in_any_counter_is_rejected(self):
        for key, bad in (("input", 111), ("output", 45), ("requests", 10)):
            after = {"input": 110, "output": 44, "cache": 38, "requests": 9}
            after[key] = bad
            self.assertIsNone(reconcile(self.sample(), after, self.TOTALS), key)

    def test_foreign_traffic_is_rejected(self):
        after = {"input": 5000, "output": 44, "cache": 38, "requests": 9}
        self.assertIsNone(reconcile(self.sample(), after, self.TOTALS))

    def test_missing_metrics_or_totals(self):
        after = {"input": 110, "output": 44, "cache": 38, "requests": 9}
        self.assertIsNone(reconcile({}, after, self.TOTALS))
        self.assertIsNone(reconcile(self.sample(), {}, self.TOTALS))
        self.assertIsNone(reconcile(self.sample(), after, None))
        self.assertIsNone(reconcile(self.sample(), after, {}))
        no_requests = {k: v for k, v in after.items() if k != "requests"}
        self.assertIsNone(reconcile(self.sample(), no_requests, self.TOTALS))

    def test_missing_cache_series_gives_no_cache_value(self):
        before = {"input": 1, "output": 1, "requests": 1}
        after = {"input": 11, "output": 5, "requests": 3}
        self.assertIsNone(reconcile(before, after, self.TOTALS))


class Quiet(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass


class Upstream:
    """A loopback stand-in for the model server."""

    def __init__(self, replies=None, metrics=None, status=200, headers=()):
        self.replies = replies or {}
        self.headers = headers
        self.requests = []
        self.metrics = metrics
        self.status = status
        outer = self

        class Handler(Quiet):
            def do_POST(self):
                body = self.rfile.read(int(self.headers["Content-Length"]))
                outer.requests.append((self.path, json.loads(body)))
                reply = outer.replies[self.path]
                reply = reply.pop(0) if isinstance(reply, list) else reply
                self.send_response(outer.status)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Content-Length", str(len(reply)))
                for name, value in outer.headers:
                    self.send_header(name, value)
                self.end_headers()
                self.wfile.write(reply)

            def do_GET(self):
                if self.path != "/metrics" or outer.metrics is None:
                    return self.send_error(404)
                body = outer.metrics.encode()
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_port}"

    def __enter__(self):
        threading.Thread(target=self.server.serve_forever, args=(.05,), daemon=True).start()
        return self

    def __exit__(self, *_):
        self.server.shutdown()
        self.server.server_close()


def post(base, path, body, headers=None):
    host, port = base.removeprefix("http://").split(":")
    conn = http.client.HTTPConnection(host, int(port), timeout=10)
    raw = body if isinstance(body, bytes) else json.dumps(body).encode()
    conn.request("POST", path, raw, headers or {"Content-Type": "application/json"})
    res = conn.getresponse()
    data = res.read()
    conn.close()
    return res.status, data


CHAT = "/v1/chat/completions"
CHAT_TEXT = sse(chat_chunk(role="assistant"), chat_chunk(content="hi"),
                {"choices": [], "usage": {"prompt_tokens": 8, "completion_tokens": 2}})
CHAT_TOOL = sse(chat_call(0, name="Ba", call_id="c"), chat_call(0, name="sh", arguments='{"comm'),
                chat_call(0, arguments='and": "echo hi"}'),
                {"choices": [], "usage": {"prompt_tokens": 20, "completion_tokens": 6}})


class MeterTests(unittest.TestCase):
    def run_meter(self, replies, fn, evidence=None, **kw):
        with Upstream(replies, **kw) as up:
            with meter(up.url, CMD, WORK, evidence) as server:
                fn(server, up)
                return server, up

    def test_text_request_is_recorded_and_forwarded_intact(self):
        def go(server, up):
            status, data = post(server.url, CHAT, {"stream": True, "messages": []})
            self.assertEqual((status, data), (200, CHAT_TEXT))
        server, up = self.run_meter({CHAT: CHAT_TEXT}, go)
        (record,) = server.records
        self.assertEqual(record["http"], 200)
        self.assertEqual(record["calls"], 0)
        self.assertEqual(record["usage"], {"prompt_tokens": 8, "completion_tokens": 2})
        self.assertIn("first_delta_ms", record)
        self.assertNotIn("blocked", record)
        self.assertEqual(accounting(server.records), {"input": 8, "output": 2, "requests": 1})

    def test_request_is_adjusted_before_forwarding(self):
        def go(server, up):
            post(server.url, CHAT, {"stream": True, "max_tokens": 99999, "tools": [{}, {}]})
            post(server.url, "/v1/responses", {"max_output_tokens": 5000})
            post(server.url, "/v1/messages", {})
        replies = {CHAT: CHAT_TEXT, "/v1/responses": sse({"type": "response.completed",
                   "response": {"usage": {"input_tokens": 1, "output_tokens": 1}}}),
                   "/v1/messages": b"{}"}
        server, up = self.run_meter(replies, go)
        sent = dict(up.requests)
        self.assertEqual(sent[CHAT]["max_tokens"], 2048)
        self.assertEqual(sent[CHAT]["stream_options"], {"include_usage": True})
        self.assertEqual(sent["/v1/responses"]["max_output_tokens"], 2048)
        self.assertEqual(sent["/v1/messages"]["max_tokens"], 2048)
        self.assertEqual(server.records[0]["tools"], 2)

    def test_split_valid_tool_call_is_accepted_once(self):
        def go(server, up):
            self.assertEqual(post(server.url, CHAT, {"stream": True})[0], 200)
            self.assertEqual(post(server.url, CHAT, {"stream": True})[0], 400)
        server, _ = self.run_meter({CHAT: [CHAT_TOOL, CHAT_TOOL]}, go)
        first, second = server.records
        self.assertEqual(first["calls"], 1)
        self.assertNotIn("blocked", first)
        self.assertEqual(second["blocked"], "ValueError")
        self.assertTrue(server.called)
        self.assertTrue(server.blocked)
        # The refused model reply still cost tokens and stays in the totals.
        self.assertEqual(accounting(server.records),
                         {"input": 40, "output": 12, "requests": 2})

    def test_wrong_command_is_blocked_and_stops_later_requests(self):
        bad = sse(chat_call(0, name="Bash", arguments=bash_args("rm -rf x")))
        def go(server, up):
            self.assertEqual(post(server.url, CHAT, {"stream": True})[0], 400)
            self.assertEqual(post(server.url, CHAT, {"stream": True})[0], 400)
        server, up = self.run_meter({CHAT: [bad, CHAT_TEXT]}, go)
        self.assertEqual(len(up.requests), 1)  # second request never left the meter
        self.assertEqual(len(server.records), 1)
        self.assertEqual(server.records[0]["blocked"], "ValueError")
        self.assertIsNone(accounting(server.records))  # block raised before usage

    def test_tool_calls_beyond_one_are_blocked(self):
        two = sse(chat_call(0, name="Bash", arguments=bash_args()),
                  chat_call(1, name="Bash", arguments=bash_args()))
        server, _ = self.run_meter({CHAT: two}, lambda s, u: post(s.url, CHAT, {}))
        self.assertEqual(server.records[0]["blocked"], "ValueError")

    def test_malformed_event_is_blocked(self):
        server, _ = self.run_meter({CHAT: b"data: {not json\n\n"},
                                   lambda s, u: self.assertEqual(post(s.url, CHAT, {})[0], 400))
        self.assertEqual(server.records[0]["blocked"], "JSONDecodeError")

    def test_unknown_route_and_bad_bodies(self):
        def go(server, up):
            self.assertEqual(post(server.url, "/v1/other", {})[0], 404)
            self.assertEqual(post(server.url, "/v1/messages?x=1", {})[0], 200)
            self.assertEqual(post(server.url, CHAT, b"not json")[0], 400)
        server, _ = self.run_meter({"/v1/messages": b"{}"}, go)
        self.assertEqual([r["route"] for r in server.records], ["/v1/messages", CHAT])
        self.assertEqual(server.records[1]["blocked"], "JSONDecodeError")

    def test_gzip_request_is_forwarded_decoded(self):
        def go(server, up):
            body = gzip.compress(json.dumps({"stream": True, "messages": ["a"]}).encode())
            status, _ = post(server.url, CHAT, body, {"Content-Encoding": "gzip"})
            self.assertEqual(status, 200)
        _, up = self.run_meter({CHAT: CHAT_TEXT}, go)
        self.assertEqual(up.requests[0][1]["messages"], ["a"])

    def test_identical_request_is_marked_repeat(self):
        def go(server, up):
            for _ in range(2):
                post(server.url, CHAT, {"messages": ["same"]})
            post(server.url, CHAT, {"messages": ["different"]})
        server, _ = self.run_meter({CHAT: CHAT_TEXT}, go)
        self.assertEqual([r.get("repeat") for r in server.records], [None, True, None])

    def test_evidence_marks_requests_that_contain_it(self):
        def go(server, up):
            post(server.url, CHAT, {"messages": [{"content": "plain"}]})
            post(server.url, CHAT, {"messages": [{"content": "has SENTINEL in it"}]})
        server, _ = self.run_meter({CHAT: CHAT_TEXT}, go, evidence="SENTINEL")
        self.assertEqual([r.get("evidence") for r in server.records], [None, True])

    def test_request_cap(self):
        def go(server, up):
            statuses = [post(server.url, CHAT, {"n": i})[0] for i in range(8)]
            self.assertEqual(statuses, [200] * 6 + [400] * 2)
        server, up = self.run_meter({CHAT: CHAT_TEXT}, go)
        self.assertEqual(len(server.records), 6)
        self.assertEqual(len(up.requests), 6)

    def test_upstream_error_is_relayed_and_not_counted(self):
        def go(server, up):
            self.assertEqual(post(server.url, CHAT, {})[0], 503)
        server, _ = self.run_meter({CHAT: b'{"error": "busy"}'}, go, status=503)
        (record,) = server.records
        self.assertEqual(record["http"], 503)
        self.assertNotIn("usage", record)
        self.assertEqual(accounting(server.records), {"input": 0, "output": 0, "requests": 0})

    def test_anthropic_stream_is_accounted(self):
        stream = sse({"type": "message_start", "message": {"usage": {
                         "input_tokens": 30, "output_tokens": 1}}},
                     {"type": "content_block_start", "index": 0,
                      "content_block": {"type": "tool_use", "name": "Bash", "input": {}}},
                     {"type": "content_block_delta", "index": 0, "delta": {
                         "type": "input_json_delta", "partial_json": '{"command"'}},
                     {"type": "content_block_delta", "index": 0, "delta": {
                         "type": "input_json_delta", "partial_json": ': "echo hi"}'}},
                     {"type": "message_delta", "delta": {}, "usage": {"output_tokens": 11}})
        server, _ = self.run_meter({"/v1/messages": stream},
                                   lambda s, u: post(s.url, "/v1/messages", {}))
        self.assertEqual(server.records[0]["calls"], 1)
        self.assertEqual(accounting(server.records), {"input": 30, "output": 11, "requests": 1})


class WholeResponseTests(unittest.TestCase):
    CALL = {"name": "Bash", "arguments": bash_args()}

    def test_tool_calls_in_every_complete_form(self):
        chat = {"choices": [{"message": {"tool_calls": [{"function": self.CALL}]}}]}
        legacy = {"choices": [{"message": {"function_call": self.CALL}}]}
        anthropic = {"type": "message", "content": [
            {"type": "text", "text": "x"},
            {"type": "tool_use", "name": "Bash", "input": {"command": CMD}}]}
        responses = {"object": "response", "output": [
            {"type": "reasoning"}, {"type": "function_call", **self.CALL}]}
        for body in (chat, legacy, anthropic, responses):
            _, calls = inspect([body])
            self.assertEqual(len(calls), 1, body)
            self.assertTrue(valid_call(*calls[0], CMD, WORK), body)

    def test_text_only_and_stream_envelopes_are_not_calls(self):
        for body in ({"choices": [{"message": {"content": "x", "tool_calls": None}}]},
                     {"type": "message", "content": [{"type": "text", "text": "x"}]},
                     {"type": "message_start", "message": {"content": []}},
                     {"type": "response.completed", "response": {"output": [
                         {"type": "function_call", **self.CALL}]}}):
            self.assertEqual(inspect([body])[1], [], body)

    def test_unknown_response_item_is_rejected(self):
        with self.assertRaises(ValueError):
            inspect([{"object": "response", "output": [{"type": "web_search_call"}]}])

    def test_finish_reason_by_vendor(self):
        cases = [
            ([chat_chunk(content="a"), {"choices": [{"delta": {}, "finish_reason": "length"}]}],
             "length"),
            ([{"choices": [{"message": {}, "finish_reason": "tool_calls"}]}], "tool_calls"),
            ([{"type": "message_start", "message": {"stop_reason": None}},
              {"type": "message_delta", "delta": {"stop_reason": "max_tokens"}}], "max_tokens"),
            ([{"type": "message", "stop_reason": "end_turn"}], "end_turn"),
            ([{"type": "response.created", "response": {"status": "in_progress"}},
              {"type": "response.incomplete", "response": {
                  "status": "incomplete", "incomplete_details": {"reason": "max_output_tokens"}}}],
             "max_output_tokens"),
            ([{"type": "response.completed", "response": {"status": "completed"}}], "completed"),
            ([{"object": "response", "status": "incomplete",
               "incomplete_details": {"reason": "max_output_tokens"}}], "max_output_tokens"),
        ]
        for events, expected in cases:
            self.assertEqual(finish_reason(events), expected, events)

    def test_finish_reason_absent_or_unsafe_is_omitted(self):
        self.assertIsNone(finish_reason([chat_chunk(content="a")]))
        self.assertIsNone(finish_reason([{"type": "response.created",
                                          "response": {"status": "in_progress"}}]))
        for value in ("secret text with spaces", "x" * 65, 5, "", {"a": 1}):
            self.assertIsNone(finish_reason([{"choices": [{"finish_reason": value}]}]), value)


class HardeningTests(unittest.TestCase):
    def run_meter(self, replies, fn, **kw):
        limit = kw.pop("limit", 2048)
        with Upstream(replies, **kw) as up:
            with meter(up.url, CMD, WORK, None, limit) as server:
                fn(server, up)
                return server, up

    def test_whole_response_tool_call_is_validated(self):
        good = json.dumps({"choices": [{"message": {"tool_calls": [{"function": {
            "name": "Bash", "arguments": bash_args()}}]}, "finish_reason": "tool_calls"}],
            "usage": {"prompt_tokens": 3, "completion_tokens": 1}}).encode()
        bad = good.replace(b"echo hi", b"rm -rf x")
        def go(server, up):
            self.assertEqual(post(server.url, CHAT, {})[0], 400)
            self.assertEqual(post(server.url, CHAT, {})[0], 400)  # now blocked
        server, up = self.run_meter({CHAT: [bad, good]}, go)
        self.assertEqual(server.records[0]["blocked"], "ValueError")
        self.assertEqual(len(up.requests), 1)

        def go_good(server, up):
            self.assertEqual(post(server.url, CHAT, {})[0], 200)
        server, _ = self.run_meter({CHAT: good}, go_good)
        self.assertEqual(server.records[0]["calls"], 1)
        self.assertEqual(server.records[0]["finish_reason"], "tool_calls")

    def test_finish_reason_is_recorded_without_text(self):
        reply = sse(chat_chunk(content="SECRET words"),
                    {"choices": [{"delta": {}, "finish_reason": "length"}]},
                    {"choices": [], "usage": {"prompt_tokens": 1, "completion_tokens": 1}})
        server, _ = self.run_meter({CHAT: reply}, lambda s, u: post(s.url, CHAT, {"stream": True}))
        self.assertEqual(server.records[0]["finish_reason"], "length")
        self.assertNotIn("SECRET", json.dumps(server.records))
        server, _ = self.run_meter({CHAT: CHAT_TEXT}, lambda s, u: post(s.url, CHAT, {}))
        self.assertNotIn("finish_reason", server.records[0])

    def test_limit_option_clamps_every_route(self):
        def go(server, up):
            post(server.url, CHAT, {"max_tokens": 500, "max_completion_tokens": 40})
            post(server.url, CHAT, {"max_completion_tokens": 900})
            post(server.url, CHAT, {})
            post(server.url, "/v1/responses", {"max_output_tokens": 70})
            post(server.url, "/v1/messages", {"max_tokens": 10})
            post(server.url, "/v1/messages", {"max_tokens": "many"})
        replies = {CHAT: CHAT_TEXT, "/v1/responses": b"{}", "/v1/messages": b"{}"}
        _, up = self.run_meter(replies, go, limit=64)
        sent = [body for _, body in up.requests]
        self.assertEqual({k: sent[0][k] for k in sent[0]}, {"max_tokens": 64,
                                                            "max_completion_tokens": 40})
        self.assertEqual(sent[1], {"max_completion_tokens": 64})
        self.assertEqual(sent[2], {"max_tokens": 64})
        self.assertEqual(sent[3], {"max_output_tokens": 64})
        self.assertEqual(sent[4], {"max_tokens": 10})
        self.assertEqual(sent[5], {"max_tokens": 64})

    def test_invalid_limit_is_refused(self):
        for bad in (0, -1, 1.5, True, "5", None):
            with self.assertRaises(ValueError):
                with meter("http://127.0.0.1:1", CMD, WORK, None, bad):
                    pass

    def test_malformed_requests_are_blocked_not_crashed(self):
        gz = gzip.compress(json.dumps({"stream": True}).encode() * 20)
        cases = [
            (gz[:-8], {"Content-Encoding": "gzip"}),
            (b"plain", {"Content-Encoding": "gzip"}),
            (gz + b"junk", {"Content-Encoding": "gzip"}),
            (b"{}", {"Content-Encoding": "br"}),
            (b"[1, 2]", {}),
            (b'"text"', {}),
            (b"\xff\xfe", {}),
        ]
        for body, headers in cases:
            def go(server, up):
                self.assertEqual(post(server.url, CHAT, body, headers)[0], 400)
            server, up = self.run_meter({CHAT: CHAT_TEXT}, go)
            self.assertTrue(server.blocked, body)
            self.assertIn("blocked", server.records[0], body)
            self.assertEqual(up.requests, [], body)

    def test_malformed_replies_are_blocked_not_crashed(self):
        for reply in (sse({"message": "text", "choices": []}), sse({"usage": 5}),
                      sse({"choices": [{"delta": "x"}]}), sse(["list"]), b"not json"):
            def go(server, up):
                self.assertEqual(post(server.url, CHAT, {"stream": True})[0], 400)
            server, _ = self.run_meter({CHAT: reply}, go)
            self.assertTrue(server.blocked, reply)
            self.assertIn("blocked", server.records[0], reply)

    def test_missing_or_hostile_content_length(self):
        for header in ("-1", "x", str(1 << 40)):
            with Upstream({CHAT: CHAT_TEXT}) as up, meter(up.url, CMD, WORK, None) as server:
                host, port = server.url.removeprefix("http://").split(":")
                conn = http.client.HTTPConnection(host, int(port), timeout=5)
                conn.putrequest("POST", CHAT)
                conn.putheader("Content-Length", header)
                conn.endheaders()
                self.assertEqual(conn.getresponse().status, 400, header)
                conn.close()
                self.assertTrue(server.blocked)

    def test_gzip_reply_is_inspected_and_relayed_unchanged(self):
        packed = gzip.compress(CHAT_TEXT)
        def go(server, up):
            self.assertEqual(post(server.url, CHAT, {"stream": True}), (200, packed))
        server, _ = self.run_meter({CHAT: packed}, go, headers=[("Content-Encoding", "gzip")])
        self.assertEqual(accounting(server.records), {"input": 8, "output": 2, "requests": 1})

    def test_corrupt_or_unknown_reply_encoding_is_blocked(self):
        for packed, name in ((gzip.compress(CHAT_TEXT)[:-6], "gzip"), (CHAT_TEXT, "br")):
            server, _ = self.run_meter({CHAT: packed}, lambda s, u: post(s.url, CHAT, {}),
                                       headers=[("Content-Encoding", name)])
            self.assertTrue(server.blocked, name)

    def test_concurrent_requests_keep_cap_and_single_call(self):
        def burst(path, replies, count=12):
            results = []
            def go(server, up):
                barrier = threading.Barrier(count)
                def one(n):
                    barrier.wait()
                    results.append(post(server.url, path, {"stream": True, "n": n})[0])
                threads = [threading.Thread(target=one, args=(n,)) for n in range(count)]
                for thread in threads:
                    thread.start()
                for thread in threads:
                    thread.join()
            server, up = self.run_meter({path: replies}, go)
            return server, up, sorted(results)

        server, up, results = burst(CHAT, CHAT_TEXT)
        self.assertEqual(results, [200] * 6 + [400] * 6)
        self.assertEqual((len(server.records), len(up.requests)), (6, 6))

        server, up, results = burst(CHAT, CHAT_TOOL, 8)
        self.assertEqual(results.count(200), 1)
        self.assertEqual(sum(r.get("calls") == 1 and "blocked" not in r
                             for r in server.records), 1)


class CounterTests(unittest.TestCase):
    METRICS = "\n".join([
        "# HELP vllm:prompt_tokens_total prompt",
        'vllm:prompt_tokens_total{engine="0",model_name="m"} 1200.0',
        'vllm:prompt_tokens_total{engine="1",model_name="m"} 300.0',
        'vllm:prompt_tokens_cached_total{engine="0",model_name="m"} 50.0',
        'vllm:generation_tokens_total{engine="0",model_name="m"} 7.0',
        'vllm:request_success_total{finished_reason="stop",model_name="m"} 3.0',
        'vllm:request_success_total{finished_reason="length",model_name="m"} 1.0',
        'vllm:prompt_tokens_by_source_total{source="x"} 999.0',
        "vllm:prompt_tokens_total 5.0",
        "",
    ])

    def test_labelled_series_are_summed_by_name(self):
        with Upstream(metrics=self.METRICS) as up:
            self.assertEqual(counters(up.url), {"input": 1500, "output": 7,
                                                "cache": 50, "requests": 4})

    def test_unavailable_metrics_give_nothing(self):
        with Upstream() as up:
            self.assertEqual(counters(up.url), {})
        self.assertEqual(counters("http://127.0.0.1:1"), {})

    def test_missing_series_are_left_out(self):
        with Upstream(metrics='vllm:generation_tokens_total{a="b"} 2\n') as up:
            self.assertEqual(counters(up.url), {"output": 2})


if __name__ == "__main__":
    unittest.main()
