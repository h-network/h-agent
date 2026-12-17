# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Offline checks for local_smoke.py using a fake launcher and a loopback /v1/models server."""
import contextlib
import io
import json
import os
from pathlib import Path
import stat
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest import mock

import local_smoke

# Fake launcher: records its environment (names plus selected values) and plays a scenario.
LAUNCHER = r'''#!/usr/bin/env python3
import json, os, sys
prompt = sys.stdin.read()
marker = prompt.rsplit(": ", 1)[1].strip()
vendor = sys.argv[2]
with open("@LOG@", "a") as log:
    log.write(json.dumps(dict(vendor=vendor, argv=sys.argv[1:], env=dict(os.environ), cwd=os.getcwd(),
                              git=os.path.isdir(".git"))) + "\n")
mode = open("@MODE@").read().strip()
usage = {"input_tokens": 7, "output_tokens": 2, "cache_read_input_tokens": 0}
def done(**kw):
    print(json.dumps(dict(type="run.completed", status="completed", response=marker, usage=usage, **kw)))
if mode == "ok":
    print(json.dumps({"type": "run.started"})); done()
elif mode == "wrong":
    print(json.dumps(dict(type="run.completed", status="completed", response="nope " + marker, usage=usage)))
elif mode == "tool":
    print(json.dumps({"type": "tool.started"})); done()
elif mode == "failed":
    print(json.dumps(dict(type="run.failed", status="failed", error={"code": "vendor_error", "message": "secret-detail"})))
elif mode == "two":
    done(); done()
elif mode == "garbage":
    print("not json")
elif mode == "exit":
    done(); sys.exit(3)
elif mode == "hang":
    import time; time.sleep(60)
'''


class Models(BaseHTTPRequestHandler):
    ids = ["served-model"]

    def log_message(self, *_):
        pass

    def do_GET(self):
        self.server.authorization = self.headers.get("Authorization")
        body = json.dumps({"data": [{"id": i} for i in self.ids]}).encode()
        self.send_response(200 if self.path == "/v1/models" else 404)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


class SmokeTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        tmp = Path(self.tmp.name)
        self.bin = tmp / "bin"
        self.bin.mkdir()
        for vendor in ("claude", "codex", "grok"):
            (self.bin / vendor).write_text("#!/bin/sh\n")
            (self.bin / vendor).chmod(0o755)
        self.launcher = tmp / "h-agent"
        self.log = tmp / "log.jsonl"
        self.mode = tmp / "mode"
        self.launcher.write_text(LAUNCHER.replace("@LOG@", str(self.log)).replace("@MODE@", str(self.mode)))
        self.launcher.chmod(0o755)
        self.env = {"PATH": f"{self.bin}:/usr/local/bin:/usr/bin:/bin", "HOME": "/real/home", "ANTHROPIC_API_KEY": "sk-real", "OPENAI_API_KEY": "sk-real2",
                    "XAI_API_KEY": "sk-real3", "CODEX_HOME": "/real/codex", "MY_SECRET": "s3cret"}

    def run_smoke(self, *args, mode="ok", extra=None):
        self.mode.write_text(mode)
        env = dict(self.env, **(extra or {}))
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.dict(os.environ, env, clear=True), contextlib.redirect_stdout(out), \
                contextlib.redirect_stderr(err):
            try:
                code = local_smoke.main(["--launcher", str(self.launcher), *args])
            except SystemExit as exc:
                code = exc.code
        rows = [json.loads(line) for line in out.getvalue().splitlines()]
        return code, rows, out.getvalue() + err.getvalue()

    def calls(self):
        return [json.loads(line) for line in self.log.read_text().splitlines()] if self.log.exists() else []

    def test_pass_and_sterile_environment(self):
        code, rows, _ = self.run_smoke("--endpoint", "http://10.9.8.7:8000/v1/", "--model", "m")
        self.assertEqual(code, 0)
        self.assertEqual([r["vendor"] for r in rows], ["claude", "codex", "grok"])
        for row in rows:
            self.assertTrue(row["passed"])
            self.assertEqual((row["code"], row["tools"]), (None, 0))
            self.assertEqual(row["usage"]["input_tokens"], 7)
        for call in self.calls():
            env = call["env"]
            self.assertEqual(call["argv"][:3], ["run", call["vendor"], "--stream"])
            self.assertTrue(call["git"])
            self.assertEqual(env["AGENT_PROVIDER_URL"], "http://10.9.8.7:8000/v1/")
            self.assertEqual(env["AGENT_PROVIDER_MODEL"], "m")
            self.assertIn("10.9.8.7", env["NO_PROXY"].split(","))
            self.assertEqual((env["AGENT_SKIP_PERMISSIONS"], env["AGENT_MCP"], env["AGENT_CAPTURE"]),
                             ("0", "0", "0"))
            self.assertNotEqual(env["HOME"], "/real/home")
            self.assertEqual(Path(call["cwd"]).parent, Path(env["HOME"]).parent)
            for name in ("ANTHROPIC_API_KEY", "OPENAI_API_KEY", "XAI_API_KEY", "CODEX_HOME", "MY_SECRET",
                         "AGENT_PROVIDER_TOKEN"):
                self.assertNotIn(name, env)
            self.assertEqual(env.get("AGENT_CLAUDE_TOOLS"), "none" if call["vendor"] == "claude" else None)

    def test_token_passes_through_but_never_printed(self):
        code, rows, text = self.run_smoke("--endpoint", "http://10.9.8.7:8000", "--model", "model-x",
                                          extra={"AGENT_PROVIDER_TOKEN": "tok-123"})
        self.assertEqual(code, 0)
        self.assertEqual({c["env"]["AGENT_PROVIDER_TOKEN"] for c in self.calls()}, {"tok-123"})
        for secret in ("tok-123", "10.9.8.7", "model-x", "mk-", "Use no tools", "sk-real"):
            self.assertNotIn(secret, text)

    def test_vendor_subset_and_order(self):
        code, rows, _ = self.run_smoke("--endpoint", "http://h:1", "--model", "m", "--vendors", "grok", "claude")
        self.assertEqual((code, [r["vendor"] for r in rows]), (0, ["grok", "claude"]))
        self.assertEqual([c["vendor"] for c in self.calls()], ["grok", "claude"])

    def test_failures_exit_nonzero_with_sanitized_codes(self):
        cases = {"wrong": "marker_mismatch", "tool": "tool_used", "failed": "vendor_error",
                 "two": "no_single_terminal", "garbage": "invalid_output", "exit": "exit_mismatch"}
        for mode, expected in cases.items():
            with self.subTest(mode=mode):
                code, rows, text = self.run_smoke("--endpoint", "http://h:1", "--model", "m",
                                                  "--vendors", "claude", mode=mode)
                self.assertEqual(code, 1)
                self.assertEqual((rows[0]["passed"], rows[0]["code"]), (False, expected))
                self.assertNotIn("secret-detail", text)

    def test_missing_selected_cli_fails_even_if_others_pass(self):
        (self.bin / "codex").unlink()
        code, rows, _ = self.run_smoke("--endpoint", "http://h:1", "--model", "m")
        self.assertEqual(code, 1)
        self.assertEqual({r["vendor"]: r["code"] for r in rows},
                         {"claude": None, "codex": "cli_missing", "grok": None})
        self.assertEqual([c["vendor"] for c in self.calls()], ["claude", "grok"])

    def test_unselected_missing_cli_is_ignored(self):
        (self.bin / "grok").unlink()
        code, _, _ = self.run_smoke("--endpoint", "http://h:1", "--model", "m", "--vendors", "claude", "codex")
        self.assertEqual(code, 0)

    def test_timeout(self):
        code, rows, _ = self.run_smoke("--endpoint", "http://h:1", "--model", "m", "--vendors", "claude",
                                       "--timeout", "1", mode="hang")
        self.assertEqual((code, rows[0]["code"]), (1, "timeout"))

    def test_endpoint_forms(self):
        for given, root in (("http://h:8000", "http://h:8000"), ("http://h:8000/", "http://h:8000"),
                            ("http://h:8000/v1", "http://h:8000"), ("http://h:8000/v1/", "http://h:8000")):
            self.assertEqual(local_smoke.root(given), (root, "h"))
        self.assertEqual(local_smoke.root("https://h:8000/v1"), ("https://h:8000", "h"))
        for bad in (None, "", "h:8000", "http://[", "http://u:p@h:8000", "http://h:8000/other",
                    "http://h:8000/v1/x", "http://h:8000?x=1", "http://h:99999", "ftp://h"):
            with self.subTest(bad=bad), self.assertRaises(local_smoke.Usage):
                local_smoke.root(bad)

    def test_usage_errors_run_nothing(self):
        for args in (["--model", "m"], ["--endpoint", "http://h:1"], ["--endpoint", "http://h:1", "--model", "m",
                                                                    "--discover"],
                     ["--endpoint", "http://h:1", "--model", "m", "--timeout", "0"]):
            with self.subTest(args=args):
                code, rows, _ = self.run_smoke(*args)
                self.assertEqual((code, rows), (2, []))
        self.assertEqual(self.calls(), [])

    def serve(self, ids):
        Models.ids = ids
        server = ThreadingHTTPServer(("127.0.0.1", 0), Models)
        self.server = server
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return f"http://127.0.0.1:{server.server_port}"

    def test_discovery(self):
        url = self.serve(["only-one"])
        code, rows, _ = self.run_smoke("--endpoint", url + "/v1", "--discover", "--vendors", "claude")
        self.assertEqual(code, 0)
        self.assertEqual(self.calls()[0]["env"]["AGENT_PROVIDER_MODEL"], "only-one")
        self.assertIsNone(self.server.authorization)

    def test_authenticated_discovery(self):
        url = self.serve(["model"])
        code, _, text = self.run_smoke("--endpoint", url, "--discover", "--vendors", "codex",
                                       extra={"AGENT_PROVIDER_TOKEN": "fixture-token"})
        self.assertEqual(code, 0)
        self.assertEqual(self.server.authorization, "Bearer fixture-token")
        self.assertNotIn("fixture-token", text)

    def test_discovery_needs_exactly_one_model(self):
        for ids in ([], ["a", "b"]):
            url = self.serve(ids)
            with self.subTest(ids=ids):
                code, rows, _ = self.run_smoke("--endpoint", url, "--discover")
                self.assertEqual((code, rows), (2, []))
        code, rows, _ = self.run_smoke("--endpoint", "http://127.0.0.1:1", "--discover")
        self.assertEqual((code, rows), (2, []))


if __name__ == "__main__":
    unittest.main()
