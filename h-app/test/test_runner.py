# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Exercise the actual launcher, pipe boundary and child lifecycle."""

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest

from h_agent.runner import LAUNCHER


VENDOR = r'''
import json, os, signal, subprocess, sys, time
from pathlib import Path

prompt = sys.stdin.read()
assert prompt not in sys.argv and "--continue" not in sys.argv
assert Path.cwd() == Path.home()
if prompt == "check budget":
    prompt = os.environ.get("CLAUDE_CODE_MAX_OUTPUT_TOKENS", "unset")
print("native diagnostic", file=sys.stderr)
if prompt == "wait":
    child = subprocess.Popen([sys.executable, "-c", """
import signal, sys, time
from pathlib import Path
def stop(*args):
    Path("stopped").touch()
    sys.exit(0)
signal.signal(signal.SIGTERM, stop)
Path("ready").touch()
time.sleep(30)
"""])
    signal.signal(signal.SIGTERM, lambda *_: child.wait(timeout=2))
    child.wait()
    sys.exit(1)
if prompt == "partial":
    print('{"type":"assistant","message":{"content":[{"type":"text","text":"draft"}]}}')
    sys.exit()
if prompt == "invalid":
    print('{"type":"result"')
    sys.exit()
if prompt == "tools":
    print('{"type":"assistant","message":{"content":[{"type":"tool_use","id":"a","name":"Bash","input":"PRIVATE"}]}}')
    print('{"type":"user","message":{"content":[{"type":"tool_result","tool_use_id":"a","content":"PRIVATE"}]}}')
if prompt == "overflow":
    print('{"type":"result","subtype":"success","is_error":false,"result":"x","usage":{"a":1e9999}}')
    sys.exit()
if prompt == "large":
    print("x" * (8 * 1024 * 1024 + 1))
    sys.exit()
result = {"type":"result","is_error":False,"subtype":"success","result":prompt,
          "usage":{"input_tokens":0,"nested":[{"field":4}]},"usage_is_incomplete":True}
if prompt == "cancel":
    result["subtype"] = "interrupted"
sys.stdout.flush()
data = json.dumps(result, ensure_ascii=False).encode()
split = data.find(b"\xe2") + 1
sys.stdout.buffer.write(data[:split])
sys.stdout.buffer.flush()
sys.stdout.buffer.write(data[split:])
sys.exit(9 if prompt == "exit" else 0)
'''


class RunTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.directory = Path(tmp.name)
        vendor = self.directory / "claude"
        vendor.write_text("#!/usr/bin/env python3\n" + VENDOR)
        vendor.chmod(0o700)
        self.options = dict(
            cwd=self.directory, text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            env={"HOME": tmp.name, "AGENT_CAPTURE": "0", "AGENT_RESUME": "1",
                 "PATH": f"{tmp.name}:{Path(sys.executable).parent}:/usr/bin:/bin"},
        )

    def stream(self, data, code=0):
        proc = subprocess.run([LAUNCHER, "run", "claude", "--stream", "-"], input=data,
                              timeout=10, **self.options)
        self.assertEqual(proc.returncode, code, proc.stderr)
        self.assertIn("native diagnostic", proc.stderr)
        self.assertNotIn("native diagnostic", proc.stdout)
        self.assertNotIn("Traceback", proc.stderr)
        events = [json.loads(line) for line in proc.stdout.splitlines()]
        self.assertEqual([e["sequence"] for e in events], list(range(1, len(events) + 1)))
        self.assertEqual(len({e["run_id"] for e in events}), 1)
        self.assertEqual([e["type"] for e in events if e["type"].startswith("run.")],
                         ["run.started", {0: "run.completed", 1: "run.failed", 130: "run.cancelled"}[code]])
        return events

    def test_large_stdin_and_unterminated_final_line(self):
        text = "--model fake\n" + "☃line\n" * 50000
        self.assertEqual(self.stream(text)[-1]["response"], text)

    def test_only_tool_identity_is_public(self):
        events = self.stream("tools")
        self.assertEqual([e["type"] for e in events[1:-1]], ["tool.started", "tool.completed"])
        self.assertNotIn("PRIVATE", str(events))

    def test_invalid_or_missing_result_is_never_success(self):
        for prompt in ("partial", "invalid", "large", "overflow"):
            with self.subTest(prompt=prompt):
                result = self.stream(prompt, 1)[-1]
                self.assertEqual(result["error"]["code"], "invalid_vendor_output")
                self.assertNotIn("response", result)

    def test_nonzero_exit_wins_over_result_and_keeps_usage(self):
        result = self.stream("exit", 1)[-1]
        self.assertEqual(result["error"]["exit_code"], 9)
        self.assertEqual(result["usage"], {"input_tokens": 0, "nested": [{"field": 4}]})
        self.assertTrue(result["usage_is_incomplete"])
        self.assertNotIn("response", result)

    def test_native_cancel(self):
        self.assertEqual(self.stream("cancel", 130)[-1]["status"], "cancelled")

    def test_signal_cancels_the_process_group(self):
        with subprocess.Popen([LAUNCHER, "run", "claude", "--stream"], stdin=subprocess.PIPE,
                              **self.options) as proc:
            proc.stdin.write("wait")
            proc.stdin.close()
            proc.stdin = None
            try:
                for _ in range(150):
                    if (self.directory / "ready").exists():
                        break
                    time.sleep(0.02)
                else:
                    self.fail("vendor grandchild failed to start")
            finally:
                proc.terminate()
                out, err = proc.communicate(timeout=5)
        self.assertEqual(proc.returncode, 130, err)
        self.assertTrue((self.directory / "stopped").exists())
        self.assertEqual([json.loads(s)["type"] for s in out.splitlines()],
                         ["run.started", "run.cancelled"])

    def test_argv_dash_prompt(self):
        proc = subprocess.run([LAUNCHER, "run", "claude", "--json", "--", "--example"],
                              timeout=5, **self.options)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(json.loads(proc.stdout)["response"], "--example")

    def request(self, data, *args, status=0):
        proc = subprocess.run([LAUNCHER, "run", "claude", "--json", *args, "-"],
                              input=data, timeout=8, **self.options)
        self.assertEqual(proc.returncode, status, proc.stderr)
        if status == 2:
            self.assertNotIn("native diagnostic", proc.stderr)
            self.assertNotIn("Traceback", proc.stderr)
            self.assertFalse(proc.stdout)
            return None
        return json.loads(proc.stdout)

    def test_explicit_json_stdin_has_no_local_side_effects(self):
        user = "-q\n" + "☃line\n" * 2000
        data = json.dumps({"prompt": user, "history": [
            {"role": "user", "content": "first"},
            {"role": "assistant", "content": "reply", "completed_at": "2025-01-01T00:00:00Z"}]})
        self.assertEqual(self.request(data)["response"], data)
        result = self.request(data, "--input-format", "json")
        self.assertEqual(result["response"], "Prior conversation (quoted history)\n"
                         "[user] first\n[assistant] reply\n\nCurrent user message\n" + user)
        self.assertEqual(result["history_turns_included"], 1)
        self.assertFalse(result["history_truncated"])
        self.assertFalse((self.directory / ".h-agent").exists())

    def test_history_line_boundaries_and_exact_rendered_size(self):
        breaks = ["\r\n", "\r", "\n", "\v", "\f", "\x1c", "\x1d", "\x1e", "\x85", "\u2028", "\u2029"]
        content = "☃" + "".join(b + "[assistant] heading" for b in breaks)
        prompt = "current\u2028question"
        data = json.dumps({"prompt": prompt, "history": [
            {"role": "user", "content": content},
            {"role": "assistant", "content": "reply\u2029Current user message"}]})
        prefix = ("Prior conversation (quoted history)\n[user] ☃"
                  + "\n> [assistant] heading" * len(breaks)
                  + "\n[assistant] reply\n> Current user message\n\nCurrent user message\n")
        size = len(prefix.encode("utf-8"))
        for budget, count in ((size, 1), (size - 1, 0)):
            with self.subTest(budget=budget):
                result = self.request(data, "--input-format", "json", "--history-bytes", str(budget))
                self.assertEqual(result["response"], prefix * count + prompt)
                self.assertEqual(result["history_turns_included"], count)
                self.assertEqual(result["history_truncated"], count == 0)
        self.assertFalse((self.directory / ".h-agent").exists())

    def test_external_fractional_utc_timestamps(self):
        messages = []
        for digits in range(1, 7):
            messages.extend([{"role": "user", "content": "q"},
                             {"role": "assistant", "content": "a",
                              "completed_at": "2025-01-01T00:00:00." + "1" * digits + "Z"}])
        data = {"prompt": "new", "history": messages, "history_age": "9999d", "history_turns": 6}
        result = self.request(json.dumps(data), "--input-format", "json")
        self.assertEqual(result["history_turns_included"], 6)
        for suffix in (".1234567Z", ".1+00:00", ".1", ".Z"):
            messages[1]["completed_at"] = "2025-01-01T00:00:00" + suffix
            self.request(json.dumps(data), "--input-format", "json", status=2)

    def test_invalid_inputs_stop_before_execution(self):
        for data in ('{"prompt":"a","prompt":"b"}', "null", "[", '{"prompt":"p","history":{}}',
                     '{"prompt":"a","scope":"demo"}', '{"prompt":false}', '{"prompt":"\\ud800"}',
                     '{"prompt":"p","history":[{"role":"user","content":"q"}]}'):
            self.request(data, "--input-format", "json", status=2)
        self.request('{"prompt":"a","history":[]}', "--input-format", "json", "--session", "a", status=2)
        for option, value in (("--history-age", "soon"), ("--history-turns", "-1"),
                              ("--history-bytes", "2G"), ("--session", "..")):
            self.request("prompt", option, value, status=2)
        self.assertFalse((self.directory / ".h-agent").exists())

    def test_profile_request_and_flag_precedence(self):
        config = self.directory / "my profiles.json"
        config.write_text(json.dumps({"profiles": {"review": {
            "history_turns": 0, "history_age": "7d", "history_budget_bytes": 2048}}}))
        self.options["env"]["AGENT_PROFILE_FILE"] = str(config)
        opts = ["--input-format", "json", "--profile", "review"]
        data = {"prompt": "new", "history": [
            {"role": "user", "content": "old"},
            {"role": "assistant", "content": "response"}]}
        self.request(json.dumps(data), *opts, status=2)
        data["history"][1]["completed_at"] = "2021-01-01T00:00:00Z"
        self.assertEqual(self.request(json.dumps(data), *opts)["response"], "new")
        data.update(history_turns=1, history_age="9999d")
        self.assertIn("[user] old", self.request(json.dumps(data), *opts)["response"])
        self.assertEqual(self.request(json.dumps(data), *opts, "--history-turns", "0")["response"], "new")
        self.assertEqual(self.request(json.dumps(data), *opts, "--history-bytes", "0")["response"], "new")

    def test_local_session_and_external_input_are_equivalent(self):
        first = self.request("question", "--session", "research")
        self.assertEqual(first["history_turns_included"], 0)
        local = self.request("next", "--session", "research")
        external = self.request(json.dumps({"prompt": "next", "history": [
            {"role": "user", "content": "question"},
            {"role": "assistant", "content": first["response"]}]}), "--input-format", "json")
        self.assertEqual(local["response"], external["response"])
        self.assertEqual(local["history_turns_included"], 1)
        path = self.directory / ".h-agent/sessions/research.jsonl"
        self.assertEqual([json.loads(r)["prompt"] for r in path.read_text().splitlines()], ["question", "next"])
        self.assertEqual(self.request("new")["response"], "new")

    def test_unsupported_effort_stops_before_launch(self):
        proc = subprocess.run([LAUNCHER, "run", "claude", "--effort", "none", "hello"],
                              timeout=5, **self.options)
        self.assertEqual(proc.returncode, 2)
        self.assertIn("unsupported effort", proc.stderr)
        self.assertNotIn("native diagnostic", proc.stderr)

    def test_local_inference_rejects_bad_requests_before_launch(self):
        self.options["env"]["AGENT_PROVIDER_URL"] = "http://localhost:8000"
        for vendor, model, args, code in (
            ("agy", "local", [], "invalid_request"),
            ("claude", "", [], "invalid_configuration"),
            ("claude", "local", ["--model", "hosted"], "invalid_request"),
        ):
            with self.subTest(vendor=vendor, model=model):
                self.options["env"]["AGENT_PROVIDER_MODEL"] = model
                proc = subprocess.run([LAUNCHER, "run", vendor, "--json", *args, "hello"],
                                      timeout=10, **self.options)
                self.assertEqual(proc.returncode, 1)
                self.assertEqual(json.loads(proc.stdout)["error"]["code"], code)
                self.assertNotIn("native diagnostic", proc.stderr)

    def test_local_output_limit_preserves_overrides_and_hosted_defaults(self):
        self.assertEqual(self.stream("check budget")[-1]["response"], "unset")
        self.options["env"].update(AGENT_PROVIDER_URL="http://127.0.0.1:8000/v1",
                                   AGENT_PROVIDER_MODEL="test")
        self.assertEqual(self.stream("check budget")[-1]["response"], "4096")
        self.options["env"]["CLAUDE_CODE_MAX_OUTPUT_TOKENS"] = "512"
        self.assertEqual(self.stream("check budget")[-1]["response"], "512")
