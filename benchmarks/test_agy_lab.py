# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
# Copyright 2026 h-network
"""Offline unit and real-agy loopback tests for benchmarks/agy_lab.py."""

from __future__ import annotations

import http.server
import json
import os
import pathlib
import shutil
import socketserver
import subprocess
import tempfile
import threading
import unittest

import agy_lab

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent
H_AGENT_BIN = REPO_ROOT / "h-app" / "h-agent"


class TranslationTests(unittest.TestCase):
    def test_gemini_to_openai_request_translates_system_tools_and_calls(self) -> None:
        gemini_req = {
            "systemInstruction": {"parts": [{"text": "Use the shell."}]},
            "contents": [
                {"role": "user", "parts": [{"text": "Read marker.txt"}]},
                {
                    "role": "model",
                    "parts": [
                        {
                            "functionCall": {
                                "name": "run_command",
                                "args": {
                                    "CommandLine": "cat marker.txt",
                                    "WaitMsBeforeAsync": 5000,
                                    "toolSummary": "Read marker",
                                },
                            }
                        }
                    ],
                },
                {
                    "role": "user",
                    "parts": [
                        {
                            "functionResponse": {
                                "name": "run_command",
                                "response": {"output": "TOKEN_42\n"},
                            }
                        }
                    ],
                },
            ],
            "tools": [
                {
                    "functionDeclarations": [
                        {
                            "name": "run_command",
                            "description": "Execute shell command",
                            "parameters": {
                                "type": "OBJECT",
                                "properties": {
                                    "CommandLine": {"type": "STRING"},
                                    "WaitMsBeforeAsync": {"type": "INTEGER"},
                                },
                                "required": ["CommandLine", "WaitMsBeforeAsync"],
                            },
                        }
                    ]
                }
            ],
            "generationConfig": {"maxOutputTokens": 512, "temperature": 0.2},
        }
        out = agy_lab.gemini_to_openai_request(gemini_req, "qwen-test", stream=True)
        self.assertEqual(out["model"], "qwen-test")
        self.assertTrue(out["stream"])
        self.assertEqual(out["stream_options"], {"include_usage": True})
        self.assertEqual(out["max_tokens"], 512)
        self.assertEqual(out["temperature"], 0.2)
        self.assertEqual(
            [m["role"] for m in out["messages"]],
            ["system", "user", "assistant", "tool"],
        )
        self.assertEqual(out["messages"][0]["content"], "Use the shell.")
        call = out["messages"][2]["tool_calls"][0]
        self.assertEqual(call["function"]["name"], "run_command")
        self.assertEqual(
            json.loads(call["function"]["arguments"])["CommandLine"], "cat marker.txt"
        )
        self.assertEqual(out["messages"][3]["tool_call_id"], call["id"])
        self.assertEqual(out["messages"][3]["content"], "TOKEN_42\n")
        schema = out["tools"][0]["function"]["parameters"]
        self.assertEqual(schema["type"], "object")
        self.assertEqual(schema["properties"]["CommandLine"]["type"], "string")
        self.assertEqual(schema["properties"]["WaitMsBeforeAsync"]["type"], "integer")

    def test_openai_sse_tool_call_and_usage_translation(self) -> None:
        sse = b"".join(
            [
                b'data: {"choices":[{"index":0,"delta":{"role":"assistant","tool_calls":[{"index":0,"id":"c1","type":"function","function":{"name":"run_command","arguments":"{\\"CommandLine\\":"}}]}}]}\n\n',
                b'data: {"choices":[{"index":0,"delta":{"tool_calls":[{"index":0,"function":{"arguments":"\\"cat x\\",\\"WaitMsBeforeAsync\\":5000,\\"toolSummary\\":\\"Read x\\"}"}}]}}]}\n\n',
                b'data: {"choices":[{"index":0,"delta":{},"finish_reason":"tool_calls"}],"usage":{"prompt_tokens":100,"completion_tokens":25,"total_tokens":125,"prompt_tokens_details":{"cached_tokens":40},"completion_tokens_details":{"reasoning_tokens":7}}}\n\n',
                b"data: [DONE]\n\n",
            ]
        )
        chunks = agy_lab.openai_response_to_gemini_chunks(sse, "text/event-stream")
        self.assertEqual(len(chunks), 1)
        part = chunks[0]["candidates"][0]["content"]["parts"][0]
        self.assertEqual(part["functionCall"]["id"], "c1")
        self.assertEqual(part["functionCall"]["name"], "run_command")
        self.assertEqual(part["functionCall"]["args"]["CommandLine"], "cat x")
        self.assertEqual(
            chunks[0]["usageMetadata"],
            {
                "promptTokenCount": 100,
                "candidatesTokenCount": 18,
                "totalTokenCount": 125,
                "cachedContentTokenCount": 40,
                "thoughtsTokenCount": 7,
            },
        )

    def test_rejects_non_loopback_meter_urls(self) -> None:
        for bad in (
            "http://192.0.2.1:8000",
            "http://127.0.0.1:8000/subpath",
            "https://127.0.0.1:8000",
            "http://example.com:8000",
            "http://user:pass@127.0.0.1:8000",
            "http://127.0.0.1:8000?a=1",
            "",
        ):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                with agy_lab.gateway(bad, "test-model"):
                    pass


class RealAgyRoundTripTests(unittest.TestCase):
    @unittest.skipUnless(shutil.which("agy"), "agy binary not installed")
    def test_real_agy_executes_read_only_command_via_loopback_stub(self) -> None:
        requests_seen: list[tuple[str, dict]] = []
        marker = "LAB_MARKER_94821"

        class OpenAIStub(http.server.BaseHTTPRequestHandler):
            def do_POST(self) -> None:
                body = self.rfile.read(int(self.headers.get("Content-Length", "0")))
                msg = json.loads(body)
                requests_seen.append((self.path, msg))
                turn = len(requests_seen)
                if turn == 1:
                    args = json.dumps(
                        {
                            "CommandLine": "cat marker.txt",
                            "WaitMsBeforeAsync": 5000,
                            "toolSummary": "Read marker file",
                        },
                        separators=(",", ":"),
                    )
                    events = [
                        {
                            "choices": [
                                {
                                    "index": 0,
                                    "delta": {
                                        "role": "assistant",
                                        "tool_calls": [
                                            {
                                                "index": 0,
                                                "id": "call_read_1",
                                                "type": "function",
                                                "function": {
                                                    "name": "run_command",
                                                    "arguments": args,
                                                },
                                            }
                                        ],
                                    },
                                }
                            ]
                        },
                        {
                            "choices": [{"index": 0, "delta": {}, "finish_reason": "tool_calls"}],
                            "usage": {
                                "prompt_tokens": 120,
                                "completion_tokens": 18,
                                "completion_tokens_details": {"reasoning_tokens": 7},
                                "total_tokens": 138,
                            },
                        },
                    ]
                else:
                    # Verify tool output from real agy reached turn 2.
                    tool_msgs = [m for m in msg["messages"] if m.get("role") == "tool"]
                    answer = marker if any(marker in m.get("content", "") for m in tool_msgs) else "MISSING"
                    events = [
                        {
                            "choices": [
                                {"index": 0, "delta": {"role": "assistant", "content": answer}}
                            ]
                        },
                        {
                            "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}],
                            "usage": {
                                "prompt_tokens": 180,
                                "completion_tokens": 12,
                                "total_tokens": 192,
                            },
                        },
                    ]
                sse = b"".join(
                    b"data: " + json.dumps(e, separators=(",", ":")).encode("utf-8") + b"\n\n"
                    for e in events
                ) + b"data: [DONE]\n\n"
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Content-Length", str(len(sse)))
                self.end_headers()
                self.wfile.write(sse)

            def do_GET(self) -> None:
                requests_seen.append((f"GET {self.path}", {}))
                self.send_response(404)
                self.end_headers()

            def log_message(self, *args: object) -> None:
                pass

        with socketserver.TCPServer(("127.0.0.1", 0), OpenAIStub) as stub:
            stub_port = stub.server_address[1]
            thread = threading.Thread(target=stub.serve_forever, daemon=True)
            thread.start()
            try:
                with tempfile.TemporaryDirectory() as home, tempfile.TemporaryDirectory() as repo:
                    subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
                    (pathlib.Path(repo) / "marker.txt").write_text(
                        marker + "\n", encoding="utf-8"
                    )
                    cfg_dir = pathlib.Path(home) / ".gemini" / "antigravity-cli"
                    cfg_dir.mkdir(parents=True, exist_ok=True)
                    (cfg_dir / "settings.json").write_text(
                        '{"modelProvider":"gemini"}\n', encoding="utf-8"
                    )
                    with agy_lab.gateway(
                        f"http://127.0.0.1:{stub_port}", "lab-qwen-stub"
                    ) as gw_env:
                        env = {
                            "HOME": home,
                            "PATH": os.environ["PATH"],
                            "AGENT_CAPTURE": "0",
                            "AGENT_MCP": "0",
                            **gw_env,
                        }
                        proc = subprocess.run(
                            [
                                str(H_AGENT_BIN),
                                "run",
                                "agy",
                                "--json",
                                "Read marker.txt and reply with its exact contents.",
                            ],
                            cwd=repo,
                            env=env,
                            capture_output=True,
                            text=True,
                            timeout=25,
                            check=False,
                        )
            finally:
                stub.shutdown()
                thread.join()

        self.assertEqual(proc.returncode, 0, proc.stderr)
        result = json.loads(proc.stdout)
        self.assertEqual(result["status"], "completed")
        self.assertEqual(result["response"].strip(), marker)
        self.assertEqual(len(requests_seen), 2)
        self.assertEqual(requests_seen[0][0], "/v1/chat/completions")
        self.assertEqual(requests_seen[1][0], "/v1/chat/completions")
        self.assertEqual(requests_seen[0][1]["model"], "lab-qwen-stub")
        tool_names = [t["function"]["name"] for t in requests_seen[0][1]["tools"]]
        self.assertEqual(tool_names, ["run_command", "manage_task"])
        self.assertEqual(result["usage"]["input_tokens"], 300)
        self.assertEqual(result["usage"]["output_tokens"], 30)
        self.assertEqual(result["usage"]["thinking_tokens"], 7)

    @unittest.skipUnless(shutil.which("agy"), "agy binary not installed")
    def test_meter_denial_fails_cleanly_without_running_tools(self) -> None:
        class DenyingMeter(http.server.BaseHTTPRequestHandler):
            def do_POST(self) -> None:
                self.rfile.read(int(self.headers.get("Content-Length", "0")))
                self.send_error(400, "Benchmark request failed validation")

            def log_message(self, *args: object) -> None:
                pass

        with socketserver.TCPServer(("127.0.0.1", 0), DenyingMeter) as stub:
            stub_port = stub.server_address[1]
            thread = threading.Thread(target=stub.serve_forever, daemon=True)
            thread.start()
            try:
                with tempfile.TemporaryDirectory() as home, tempfile.TemporaryDirectory() as repo:
                    subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
                    # Also verifies clean HOME without settings.json works via AGY_LLM_GATEWAY_URL.
                    with agy_lab.gateway(
                        f"http://127.0.0.1:{stub_port}", "lab-qwen-stub"
                    ) as gw_env:
                        env = {
                            "HOME": home,
                            "PATH": os.environ["PATH"],
                            "AGENT_CAPTURE": "0",
                            "AGENT_MCP": "0",
                            **gw_env,
                        }
                        proc = subprocess.run(
                            [str(H_AGENT_BIN), "run", "agy", "--json", "Say OK."],
                            cwd=repo,
                            env=env,
                            capture_output=True,
                            text=True,
                            timeout=20,
                            check=False,
                        )
            finally:
                stub.shutdown()
                thread.join()

        self.assertNotEqual(proc.returncode, 0)
        result = json.loads(proc.stdout)
        self.assertEqual(result["status"], "failed")


if __name__ == "__main__":
    unittest.main()
