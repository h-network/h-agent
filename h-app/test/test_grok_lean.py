# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Check Grok's first model request and a plugin hook with no hosted login."""

import json
import os
import shlex
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path


class Capture(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        body = self.rfile.read(int(self.headers["Content-Length"]))
        packet = json.loads(body)
        names = [entry["function"]["name"] for entry in packet.get("tools", [])]
        if b"MAIN_PROMPT" in body and names and names != ["session_title"]:
            self.server.requests.append((names, body))
        chunk = {"id": "test", "model": packet["model"], "created": 1,
                 "object": "chat.completion.chunk",
                 "choices": [{"index": 0, "delta": {"role": "assistant", "content": "OK"},
                              "finish_reason": "stop"}],
                 "usage": {"prompt_tokens": 10, "completion_tokens": 1, "total_tokens": 11}}
        response = ("data: " + json.dumps(chunk) + "\n\ndata: [DONE]\n\n").encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Content-Length", str(len(response)))
        self.end_headers()
        self.wfile.write(response)


@unittest.skipUnless(shutil.which("grok") and shutil.which("jq"), "requires Grok Build and jq")
class GrokLeanTest(unittest.TestCase):
    def test_listing_and_plugin_hook_are_independent(self):
        with tempfile.TemporaryDirectory() as tmp, ThreadingHTTPServer(("127.0.0.1", 0), Capture) as server:
            server.requests = []
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                self.check_launches(Path(tmp), server)
            finally:
                server.shutdown()
                thread.join()

    def check_launches(self, root, server):
        home, work = root / "home", root / "project"
        home.mkdir()
        work.mkdir()
        launcher = Path(__file__).resolve().parents[1] / "h-agent"
        env = dict(PATH=os.environ["PATH"], HOME=str(home), AGENT_MODEL="loopback",
                   AGENT_CAPTURE="0", AGENT_EFFORT="", GROK_DISABLE_AUTOUPDATER="1",
                   GROK_TELEMETRY_ENABLED="0", HTTP_PROXY="http://127.0.0.1:1",
                   HTTPS_PROXY="http://127.0.0.1:1", NO_PROXY="127.0.0.1", TERM="dumb",
                   AGENT_PROFILE_FILE=str(home / "profiles.json"))
        subprocess.run(["git", "init", "-q"], env=env, cwd=work, check=True)

        def write(file, data):
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_text(data, encoding="utf-8")

        def launch(**extra):
            return subprocess.run([launcher, "grok", "-p", "MAIN_PROMPT say OK", "--output-format", "json"],
                                  cwd=work, env={**env, **extra}, capture_output=True, timeout=20)

        config = home / ".grok/config.toml"
        write(config, '[features]\ntelemetry=false\n[cli]\nauto_update=false\n[model.loopback]\n'
              f'base_url="http://127.0.0.1:{server.server_port}/v1"\napi_key="fixture"\n'
              'api_backend="chat_completions"\nmodel="loopback"\ncontext_window=128000\n')
        write(home / "profiles.json", '{"profiles":{"full":{"toolset":"full"}}}')
        write(work / "AGENTS.md", "PROJECT_RULE is a project instruction.")
        for path, name in [(home, "user"), (work, "project")]:
            write(path / ".grok/skills" / name / "SKILL.md",
                  f"---\nname: {name}\ndescription: {name}_SKILL marker\n---\nTest\n")
        write(work / ".grok/agents/extra.md", "---\nname: extra\ndescription: EXTRA_ROLE\n---\nTest\n")
        lean = launch()
        self.assertEqual(lean.returncode, 0, lean.stderr[-240:])
        tools, body = server.requests.pop()
        self.assertEqual(tools, ["run_terminal_command"])
        self.assertIn(b"PROJECT_RULE", body)
        markers = (b"user_SKILL", b"project_SKILL", b"EXTRA_ROLE")
        for marker in markers:
            self.assertNotIn(marker, body)

        # Watching the process start catches leaks even if the vendor hides
        # tools. The three native sources must not modify the registry.
        script = root / "server.py"
        write(script, """import json, pathlib, sys
pathlib.Path(sys.argv[1]).touch()
for line in sys.stdin:
    msg = json.loads(line)
    if "id" not in msg:
        continue
    res = {"tools": []}
    if msg["method"] == "initialize":
        res = {"protocolVersion": msg["params"]["protocolVersion"],
               "capabilities": {"tools": {}}, "serverInfo": {"name": "check", "version": "1"}}
    print(json.dumps({"jsonrpc": "2.0", "id": msg["id"], "result": res}), flush=True)
""")
        def stdio(name):
            return {"command": sys.executable, "args": [str(script), str(root / name)]}

        def table(name):
            entry = stdio(name)
            return (f'\n[mcp_servers.{name}]\ncommand={json.dumps(entry["command"])}\n'
                    f'args={json.dumps(entry["args"])}\n')

        project = work / ".grok/config.toml"
        workspace = work / ".mcp.json"
        write(config, config.read_text() + table("user_server"))
        write(project, table("repo_server"))
        write(workspace, json.dumps({"mcpServers": {"shared_server": stdio("shared_server")}}))
        saved = {file: file.read_bytes() for file in (config, project, workspace)}
        registry = home / ".config/h-agent/mcp.json"
        write(registry, json.dumps({"selected": stdio("selected")}))
        for label in ("selected", "disabled", "removed"):
            if label == "removed":
                write(registry, "{}")
            result = launch(AGENT_MCP="0" if label == "disabled" else "1")
            self.assertEqual(result.returncode, 0, result.stderr[-240:])
            self.assertEqual((root / "selected").exists(), label == "selected")
            (root / "selected").unlink(missing_ok=True)
            for name in ("user_server", "repo_server", "shared_server"):
                self.assertFalse((root / name).exists(), (label, name))
            for file, original in saved.items():
                self.assertEqual(file.read_bytes(), original)
            server.requests.clear()

        hook = root / "hook"
        plugin = home / ".grok/plugins/orchid"
        write(plugin / ".grok-plugin/plugin.json", '{"name":"orchid","version":"1.0.0"}')
        command = "touch " + shlex.quote(str(hook))
        write(plugin / "hooks/hooks.json", json.dumps({"hooks": {"SessionStart": [
            {"hooks": [{"type": "command", "command": command}]}]}}))
        write(config, config.read_text() + '\n[plugins]\nenabled=["orchid"]\n')
        before = config.read_bytes()
        denied = launch()
        self.assertEqual(denied.returncode, 2)
        self.assertFalse(hook.exists())
        self.assertEqual(server.requests, [])
        self.assertEqual(config.read_bytes(), before)

        # A positive control proves that the planted markers and hook are live.
        full = launch(AGENT_PROFILE="full")
        self.assertEqual(full.returncode, 0, full.stderr[-240:])
        self.assertTrue(hook.exists())
        _, body = server.requests.pop()
        for marker in markers:
            self.assertIn(marker, body)
