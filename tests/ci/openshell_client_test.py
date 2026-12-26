# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Client acceptance through a real gRPC channel and a scripted OpenShell gateway."""

from concurrent.futures import ThreadPoolExecutor
import json
import os
import signal
import time
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from openshell_transport_test import Fixture, grpc, pb, rpc
from h_agent_remote import CHUNK_SIZE, ClientError, events


def lines(cli, answer, number):
    items = [{"type": "run.started"}, {"type": "assistant.message", "text": answer},
             {"type": "run.completed", "status": "completed", "response": answer}]
    return b"".join((json.dumps(dict(item, provider=cli, sequence=n, run_id=f"{number:032x}"),
                                ensure_ascii=False) + "\n").encode() for n, item in enumerate(items, 1))


class GatewayFixture(Fixture):
    def ExecSandbox(self, request, context):
        if request.command[0] == "python3":
            self.record(request, context)
            directory, name = request.command[-4:-2]
            yield pb.ExecSandboxEvent(stdout={"data": f"/workspace/{directory}/{name}\n".encode()})
            yield pb.ExecSandboxEvent(exit={"exit_code": 0})
            return
        yield from super().ExecSandbox(request, context)


class ClientTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.config = self.home / ".config/h-agent/remote/openshell-grpc.json"
        self.transcript = self.home / ".h-agent/sessions/router.jsonl"
        self.env = {"HOME": str(self.home), "PATH": str(self.home / "empty"),
                    "OPENSHELL_GATEWAY_BEARER_TOKEN": "fixture-secret", "AGENT_SKIP_PERMISSIONS": "1",
                    "AGENT_PROVIDER_TOKEN": "never-forward", "AGENT_MCP": "1"}
        self.service = GatewayFixture()
        executor = ThreadPoolExecutor(max_workers=2)
        self.addCleanup(executor.shutdown)
        server = grpc.server(executor)
        rpc.add_OpenShellServicer_to_server(self.service, server)
        self.port = server.add_insecure_port("127.0.0.1:0")
        server.start()
        self.addCleanup(lambda: server.stop(0).wait(5))
        self.setup_args = ["setup", "openshell", f"127.0.0.1:{self.port}", "--bearer",
                           "--workspace", "team", "--sandbox", "box"]
        installed = os.environ.get("H_AGENT_TEST_CLIENT")
        self.launch = (["/bin/bash", installed] if installed else
                       [sys.executable, "-I", "-B", str(Path(__file__).resolve().parents[2] /
                                                       "h-app/h_agent_remote.py")])

    def invoke(self, *args, ok=True, stdin=None):
        proc = subprocess.run([*self.launch, *args], env=self.env, cwd=self.home, text=True,
                              input=stdin, capture_output=True, timeout=15)
        self.assertEqual(proc.returncode == 0, ok, (args, proc.stdout, proc.stderr))
        self.assertNotIn("fixture-secret", proc.stdout + proc.stderr)
        return proc

    def execution(self):
        return [r for r, _, _ in self.service.calls if isinstance(r, pb.ExecSandboxRequest)]

    def respond(self, cli, text, number=1, exit_code=0):
        data = lines(cli, text, number)
        split_at = data.index(b'"text"') + 10
        self.service.events = [{"stdout": {"data": data[:split_at]}}, {"stderr": {"data": b"diagnostic"}},
                               {"stdout": {"data": data[split_at:]}}, {"exit": {"exit_code": exit_code}}]

    def test_create_handoff_delete_reconnect(self):
        self.invoke(*self.setup_args, "--create", "--image", "lab:v1")
        self.assertEqual(self.config.stat().st_mode & 0o777, 0o600)
        self.assertNotIn("fixture-secret", self.config.read_text())
        self.respond("codex", "北")
        result = self.invoke("run", "codex", "--session", "router", "--json", "Which direction?")
        self.assertEqual(json.loads(result.stdout)["response"], "北")
        self.invoke("sandbox", "delete", "other", ok=False)
        self.assertFalse(any(isinstance(r, pb.DeleteSandboxRequest) for r, _, _ in self.service.calls))
        self.invoke("sandbox", "delete", "box")
        self.assertEqual(self.invoke("session", "list").stdout, "router\n")
        self.invoke(*self.setup_args[:-1], "replacement", "--create", "--image", "lab:v1")
        self.respond("claude", "North", 2)
        result = self.invoke("run", "claude", "--session", "router", "--stream", "Translate")
        self.assertEqual([json.loads(s)["type"] for s in result.stdout.splitlines()],
                         ["run.started", "assistant.message", "run.completed"])
        first, second = self.execution()
        self.assertEqual(first.sandbox, "box")
        self.assertEqual(second.sandbox, "replacement")
        self.assertEqual(list(second.command), ["h-agent", "run", "claude", "--input-format", "json", "--stream", "-"])
        self.assertEqual(dict(second.environment), {"AGENT_MCP": "0", "AGENT_SKIP_PERMISSIONS": "0", "AGENT_CAPTURE": "0"})
        self.assertTrue(all(auth == "Bearer fixture-secret" for _, auth, _ in self.service.calls))
        self.assertEqual(json.loads(second.stdin), {"prompt": "Translate", "history": [
            {"role": "user", "content": "Which direction?"}, {"role": "assistant", "content": "北"}]})
        self.assertEqual(len(self.transcript.read_text().splitlines()), 2)
        self.respond("grok", "OK", 3)
        self.invoke("run", "grok", "--session", "router", "--history-turns", "0", "Ignore previous")
        self.assertEqual(json.loads(self.execution()[-1].stdin)["history"], [])

    def test_failed_setup_preserves_settings_and_never_uses_local_cli(self):
        self.invoke(*self.setup_args)
        original = self.config.read_bytes()
        self.service.error = grpc.StatusCode.UNAUTHENTICATED
        self.invoke(*self.setup_args[:-1], "other", ok=False)
        self.assertEqual(self.config.read_bytes(), original)
        self.invoke("run", "agy", "--session", "router", "hello", ok=False)
        self.assertFalse(self.execution())
        self.assertFalse(self.transcript.exists())
        del self.env["OPENSHELL_GATEWAY_BEARER_TOKEN"]
        calls = len(self.service.calls)
        self.invoke("status", ok=False)
        self.assertEqual(len(self.service.calls), calls)

    def test_attachment_bytes_are_separate_from_prompt_and_history(self):
        self.invoke(*self.setup_args)
        self.respond("codex", "received")
        file = self.home / "report.bin"
        file.write_bytes(b"binary content\0\xff" + bytes(CHUNK_SIZE))
        self.invoke("run", "codex", "--session", "router", "--attach", str(file), "read this")
        upload, second, run = self.execution()
        self.assertEqual(len(upload.stdin), CHUNK_SIZE)
        self.assertEqual(second.command[-2], str(CHUNK_SIZE))
        self.assertEqual(second.command[-4], upload.command[-4])
        self.assertEqual(upload.stdin + second.stdin, file.read_bytes())
        self.assertNotIn(b"binary content", run.stdin)
        self.assertNotIn(b"binary content", self.transcript.read_bytes())
        self.assertIn(f"/workspace/{upload.command[-4]}/report.bin".encode(), run.stdin)
        self.assertEqual(json.loads(self.transcript.read_text())["prompt"], "read this")

    def test_interrupt_during_execution_cancels_once_without_commit(self):
        self.invoke(*self.setup_args)
        self.service.events = [{"stdout": {"data": lines("claude", "a", 1).splitlines(keepends=True)[0]}}]
        self.service.block = True
        with subprocess.Popen([*self.launch, "run", "claude", "--session", "router", "--stream", "try"],
                              env=self.env, cwd=self.home, text=True, stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE) as process:
            try:
                deadline = time.monotonic() + 10
                while not self.execution() and time.monotonic() < deadline:
                    time.sleep(.02)
                self.assertEqual(len(self.execution()), 1)
                process.send_signal(signal.SIGINT)
                stdout, stderr = process.communicate(timeout=5)
                self.assertEqual(process.returncode, 130, stderr)
                self.assertNotIn("run.completed", stdout)
                self.assertTrue(self.service.cancelled.wait(2))
                self.assertFalse(self.transcript.exists())
                self.assertEqual(len(self.execution()), 1)
            finally:
                if process.poll() is None:
                    process.kill()

    def test_exit_mismatch_does_not_publish_success_or_write(self):
        self.invoke(*self.setup_args)
        self.respond("claude", "false success", exit_code=1)
        proc = self.invoke("run", "claude", "--stream", "--session", "router", "try", ok=False)
        self.assertNotIn("run.completed", proc.stdout)
        self.assertFalse(self.transcript.exists())
        self.assertEqual(len(self.execution()), 1)

    def test_explicit_json_and_provider_selection(self):
        self.invoke(*self.setup_args, "--provider-url", "http://inference:8000", "--provider-model", "lab")
        self.respond("codex", "un", 2)
        payload = {"prompt": "Translate", "history": [
            {"role": "user", "content": "1"}, {"role": "assistant", "content": "one"}]}
        result = self.invoke("run", "codex", "--input-format", "json", "-", stdin=json.dumps(payload))
        self.assertEqual(result.stdout, "un\n")
        request, = self.execution()
        self.assertEqual(json.loads(request.stdin), payload)
        self.assertEqual(request.environment["AGENT_PROVIDER_MODEL"], "lab")
        self.assertNotIn("AGENT_PROVIDER_TOKEN", request.environment)
        self.assertFalse((self.home / ".h-agent").exists())
        self.invoke("run", "codex", "--model", "different", "try", ok=False)
        self.assertEqual(len(self.execution()), 1)

    def test_fail_closed_on_malformed_stream(self):
        raw = lines("codex", "OK", 1)
        for data in (raw[:-1], raw + raw, raw.replace(b'"sequence": 2', b'"sequence": 1'),
                     raw.replace(b'"provider": "codex"', b'"provider": "grok"', 1),
                     raw.replace(b"run.completed", b"run.failed"), raw.replace(b'"response": "OK"', b'"response": ""'),
                     raw.replace(b'"run_id": "0', b'"run_id": "a', 1)):
            with self.subTest(data=data), self.assertRaises(ClientError):
                list(events([("stdout", data), ("exit", 0)], "codex"))


if __name__ == "__main__":
    unittest.main()
