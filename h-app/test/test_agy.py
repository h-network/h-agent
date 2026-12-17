# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
# Copyright 2026 h-network
"""Tests for h_agent.agy and h-agent-lean-agy.sh."""

from __future__ import annotations

import http.server
import json
import os
import pathlib
import pty
import select
import shutil
import socketserver
import stat
import subprocess
import tempfile
import threading
import time
import unittest

from h_agent import agy

TEST_DIR = pathlib.Path(__file__).resolve().parent
H_APP_DIR = TEST_DIR.parent
FIXTURES_DIR = TEST_DIR / "fixtures" / "agy"
LEAN_SCRIPT = H_APP_DIR / "h-agent-lean-agy.sh"
H_AGENT_BIN = H_APP_DIR / "h-agent"


def _load_fixture(name: str) -> list[dict]:
    path = FIXTURES_DIR / name
    events = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line:
            events.append(json.loads(line))
    return events


def _run_ha_lean_agy(
    home: pathlib.Path,
    args: list[str],
    *,
    mcp_active: int = 0,
    initial_flags: list[str] | None = None,
) -> tuple[int, list[str], str]:
    """Source h-agent-lean-agy.sh in a clean bash subshell and run ha_lean_agy."""
    init_flags = initial_flags or []
    script = r"""
set -uo pipefail
source "$1"
shift
mcp_active=$1
shift
init_count=$1
shift
flags=()
while [ "$init_count" -gt 0 ]; do
    flags+=("$1")
    shift
    init_count=$((init_count - 1))
done
ha_lean_agy "$@"
rc=$?
if [ "${#flags[@]}" -gt 0 ]; then
    printf '%s\0' "${flags[@]}"
fi
exit "$rc"
"""
    cmd = [
        "bash",
        "-c",
        script,
        "test-lean-agy",
        str(LEAN_SCRIPT),
        str(mcp_active),
        str(len(init_flags)),
        *init_flags,
        *args,
    ]
    env = {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "HOME": str(home),
    }
    proc = subprocess.run(cmd, env=env, capture_output=True, check=False)
    raw = proc.stdout
    out_flags = [
        part.decode("utf-8") for part in raw.split(b"\x00")[:-1]
    ] if raw else []
    return proc.returncode, out_flags, proc.stderr.decode("utf-8", errors="replace")


class CommandTests(unittest.TestCase):
    def test_basic_command_uses_stream_json_stdin_without_executable(self) -> None:
        argv, stdin_text = agy.command("Say OK.")
        self.assertNotIn("agy", argv)
        self.assertEqual(
            argv,
            [
                "--disable-slash-commands",
                "--input-format",
                "stream-json",
                "--output-format",
                "stream-json",
            ],
        )
        self.assertIsNotNone(stdin_text)
        assert stdin_text is not None
        self.assertTrue(stdin_text.endswith("\n"))
        self.assertEqual(stdin_text.count("\n"), 1)
        self.assertEqual(
            json.loads(stdin_text),
            {"event": "user", "message": {"content": "Say OK."}},
        )

    def test_preserves_dash_leading_multiline_unicode_and_large_prompts(self) -> None:
        prompts = [
            "-p --help --model fake",
            "--",
            "-",
            "line 1\nline 2\r\nline 3",
            "日本語 🚀 café — \"quoted\" 'single' \\slash\\",
            "",
            "x" * 16384,
        ]
        for prompt in prompts:
            with self.subTest(prompt_preview=prompt[:30]):
                argv, stdin_text = agy.command(prompt)
                self.assertNotIn(prompt, argv)
                self.assertIsNotNone(stdin_text)
                assert stdin_text is not None
                self.assertTrue(stdin_text.endswith("\n"))
                self.assertEqual(stdin_text.count("\n"), 1)
                self.assertEqual(
                    json.loads(stdin_text),
                    {"event": "user", "message": {"content": prompt}},
                )

    def test_rejects_non_string_prompt(self) -> None:
        with self.assertRaises(TypeError):
            agy.command(123)  # type: ignore[arg-type]


class AdapterFixtureTests(unittest.TestCase):
    def test_success_deltas_fixture(self) -> None:
        adapter = agy.Adapter()
        emitted: list[dict] = []
        events = _load_fixture("success_deltas.jsonl")
        for ev in events[:-1]:
            emitted.extend(adapter.feed(ev))
            self.assertIsNone(adapter.result)

        # Feed terminal event.
        emitted.extend(adapter.feed(events[-1]))
        self.assertEqual(
            emitted,
            [
                {"type": "assistant.delta", "text": "Hello, "},
                {"type": "assistant.delta", "text": "world!\n"},
            ],
        )
        self.assertEqual(
            adapter.result,
            {
                "status": "completed",
                "response": "Hello, world!\n",
                "vendor_session_id": "conv-success-001",
                "model": "gemini-4-neon-high",
                "usage": {
                    "input_tokens": 550,
                    "output_tokens": 6,
                    "thinking_tokens": 10,
                    "cache_read_tokens": 200,
                    "total_tokens": 556,
                },
            },
        )
        # Mutating source event usage must not mutate adapter.result.
        events[-1]["result"]["usage"]["input_tokens"] = 999999
        assert adapter.result is not None
        self.assertEqual(adapter.result["usage"]["input_tokens"], 550)

    def test_tools_multi_fixture_omits_tool_payloads_and_deduplicates(self) -> None:
        adapter = agy.Adapter()
        emitted: list[dict] = []
        for ev in _load_fixture("tools_multi.jsonl"):
            emitted.extend(adapter.feed(ev))

        self.assertEqual(
            emitted,
            [
                {"type": "tool.started", "tool": "run_command", "call_id": "step-1"},
                {"type": "tool.completed", "tool": "run_command", "call_id": "step-1"},
                {"type": "tool.started", "tool": "manage_task", "call_id": "step-2"},
                {"type": "tool.completed", "tool": "manage_task", "call_id": "step-2"},
                {"type": "assistant.delta", "text": "Done.\n"},
            ],
        )
        serialized = json.dumps({"events": emitted, "result": adapter.result})
        self.assertNotIn("SECRET_TOKEN_12345", serialized)
        self.assertNotIn("parameters", serialized)
        self.assertNotIn("output", json.dumps(emitted))
        assert adapter.result is not None
        self.assertNotIn("model", adapter.result)
        self.assertEqual(adapter.result["status"], "completed")
        self.assertEqual(adapter.result["response"], "Done.\n")

    def test_missing_usage_omits_missing_fields(self) -> None:
        adapter = agy.Adapter()
        for ev in _load_fixture("missing_usage.jsonl"):
            adapter.feed(ev)

        self.assertEqual(
            adapter.result,
            {
                "status": "completed",
                "response": "OK",
                "vendor_session_id": "conv-nousage-003",
            },
        )

    def test_error_invalid_model_is_safe_and_preserves_usage(self) -> None:
        adapter = agy.Adapter()
        emitted: list[dict] = []
        for ev in _load_fixture("error_invalid_model.jsonl"):
            emitted.extend(adapter.feed(ev))

        self.assertEqual(emitted, [])
        self.assertEqual(
            adapter.result,
            {
                "status": "failed",
                "error": {
                    "code": "invalid_model",
                    "message": "agy rejected the requested model or effort.",
                },
                "usage": {
                    "input_tokens": 0,
                    "output_tokens": 0,
                    "thinking_tokens": 0,
                    "cache_read_tokens": 0,
                    "total_tokens": 0,
                },
            },
        )
        self.assertNotIn("SUPER_SECRET_KEY", json.dumps(adapter.result))

    def test_cancelled_fixture_preserves_incomplete_usage_and_unmatched_tool(self) -> None:
        adapter = agy.Adapter()
        emitted: list[dict] = []
        for ev in _load_fixture("cancelled.jsonl"):
            emitted.extend(adapter.feed(ev))

        self.assertEqual(
            emitted,
            [
                {"type": "tool.started", "tool": "run_command", "call_id": "step-1"},
                {"type": "assistant.delta", "text": "Partial"},
            ],
        )
        self.assertEqual(
            adapter.result,
            {
                "status": "cancelled",
                "vendor_session_id": "conv-cancel-004",
                "model": "gemini-4-neon-medium",
                "usage": {"input_tokens": 320, "output_tokens": 3},
                "usage_is_incomplete": True,
            },
        )


class AdapterEdgeCaseTests(unittest.TestCase):
    def test_explicit_empty_usage_is_distinct_from_missing(self):
        adapter = agy.Adapter()
        adapter.feed({"event": "result", "result": {"status": "SUCCESS", "response": "ok", "usage": {}}})
        self.assertEqual(adapter.result["usage"], {})

    def test_ignores_unknown_events_and_post_terminal_events(self) -> None:
        adapter = agy.Adapter()
        self.assertEqual(adapter.feed({"event": "future_event", "x": 1}), [])
        self.assertEqual(adapter.feed("not-a-dict"), [])  # type: ignore[arg-type]
        self.assertEqual(
            adapter.feed(
                {
                    "event": "step_update",
                    "step_update": {"step_type": "thinking", "text_delta": "secret"},
                }
            ),
            [],
        )
        self.assertEqual(
            adapter.feed(
                {
                    "event": "result",
                    "result": {"status": "SUCCESS", "response": "final"},
                }
            ),
            [],
        )
        self.assertEqual(
            adapter.result,
            {"status": "completed", "response": "final"},
        )
        # Post-terminal events are ignored and do not overwrite result.
        self.assertEqual(
            adapter.feed(
                {
                    "event": "step_update",
                    "step_update": {
                        "step_type": "agent_response",
                        "text_delta": "late",
                    },
                }
            ),
            [],
        )
        self.assertEqual(
            adapter.feed(
                {
                    "event": "result",
                    "result": {"status": "ERROR", "error": "late error"},
                }
            ),
            [],
        )
        self.assertEqual(
            adapter.result,
            {"status": "completed", "response": "final"},
        )

    def test_error_classifications_never_leak_raw_text(self) -> None:
        cases = [
            ("INTERRUPTED", "", "cancelled", None),
            ("INVALID", "secret=/etc/passwd", "failed", "vendor_invalid_state"),
            ("WAITING", "secret=abc", "failed", "vendor_waiting"),
            ("RUNNING", "secret=abc", "failed", "vendor_incomplete"),
            ("ERROR", "Authentication required: token=xyz", "failed", "auth_required"),
            ("ERROR", "HTTP 429 quota exceeded key=xyz", "failed", "rate_limited"),
            ("ERROR", "Request timed out key=xyz", "failed", "timeout"),
            ("ERROR", "Permission denied for /secret/path", "failed", "permission_denied"),
            (
                "ERROR",
                "/model is unavailable with --input-format stream-json",
                "failed",
                "unsupported_input",
            ),
            ("ERROR", "boom secret=xyz", "failed", "vendor_error"),
        ]
        for raw_status, raw_error, expected_status, expected_code in cases:
            with self.subTest(raw_status=raw_status, expected_code=expected_code):
                adapter = agy.Adapter()
                adapter.feed(
                    {
                        "event": "result",
                        "result": {"status": raw_status, "error": raw_error},
                    }
                )
                assert adapter.result is not None
                self.assertEqual(adapter.result["status"], expected_status)
                serialized = json.dumps(adapter.result)
                self.assertNotIn("secret", serialized)
                self.assertNotIn("xyz", serialized)
                if expected_code is None:
                    self.assertNotIn("error", adapter.result)
                else:
                    self.assertEqual(adapter.result["error"]["code"], expected_code)

    def test_malformed_result_and_missing_response_fail_safely(self) -> None:
        adapter = agy.Adapter()
        adapter.feed({"event": "result", "result": "bad"})
        assert adapter.result is not None
        self.assertEqual(adapter.result["status"], "failed")
        self.assertEqual(adapter.result["error"]["code"], "invalid_vendor_output")

        adapter2 = agy.Adapter()
        adapter2.feed({"event": "result", "result": {"status": "SUCCESS"}})
        assert adapter2.result is not None
        self.assertEqual(adapter2.result["status"], "failed")
        self.assertEqual(adapter2.result["error"]["code"], "invalid_vendor_output")

    def test_explicit_call_id_and_result_model_override(self) -> None:
        adapter = agy.Adapter()
        adapter.feed({"event": "init", "init": {"model": "init-model"}})
        ev = adapter.feed(
            {
                "event": "step_update",
                "step_update": {
                    "step_index": 7,
                    "call_id": "call-abc",
                    "state": "ACTIVE",
                    "step_type": "tool",
                    "tool_info": {"name": "run_command"},
                },
            }
        )
        self.assertEqual(
            ev, [{"type": "tool.started", "tool": "run_command", "call_id": "call-abc"}]
        )
        adapter.feed(
            {
                "event": "result",
                "result": {
                    "status": "SUCCESS",
                    "response": "ok",
                    "model": "resolved-model",
                },
            }
        )
        assert adapter.result is not None
        self.assertEqual(adapter.result["model"], "resolved-model")


class LeanAgyBashTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.home = pathlib.Path(self._tmp.name)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_generates_managed_agent_and_appends_flag(self) -> None:
        rc, out_flags, stderr = _run_ha_lean_agy(
            self.home,
            ["--output-format", "stream-json"],
            mcp_active=0,
            initial_flags=["--dangerously-skip-permissions", "--effort", "high"],
        )
        self.assertEqual(rc, 0, stderr)
        self.assertEqual(
            out_flags,
            [
                "--dangerously-skip-permissions",
                "--effort",
                "high",
                "--agent",
                "h-lean",
            ],
        )
        agent_file = self.home / ".gemini" / "config" / "agents" / "h-lean.md"
        self.assertTrue(agent_file.is_file())
        content = agent_file.read_text(encoding="utf-8")
        self.assertIn("name: h-lean", content)
        self.assertIn("mainAgent: true", content)
        self.assertIn("subagent: false", content)
        self.assertIn("excludeDefaultComponents: true", content)
        self.assertIn("  - run_command", content)
        self.assertIn("<!-- h-agent-managed: h-lean -->", content)

        # Second invocation reuses the managed file cleanly.
        rc2, out_flags2, stderr2 = _run_ha_lean_agy(self.home, [])
        self.assertEqual(rc2, 0, stderr2)
        self.assertEqual(out_flags2, ["--agent", "h-lean"])

    def test_updates_outdated_managed_agent_atomically(self) -> None:
        agent_file = self.home / ".gemini" / "config" / "agents" / "h-lean.md"
        agent_file.parent.mkdir(parents=True)
        agent_file.write_text(
            "---\nname: h-lean\n---\n<!-- h-agent-managed: h-lean -->\nold body\n",
            encoding="utf-8",
        )
        rc, out_flags, stderr = _run_ha_lean_agy(self.home, [])
        self.assertEqual(rc, 0, stderr)
        self.assertEqual(out_flags, ["--agent", "h-lean"])
        updated = agent_file.read_text(encoding="utf-8")
        self.assertIn("excludeDefaultComponents: true", updated)
        self.assertNotIn("old body", updated)

    def test_respects_native_agent_overrides_before_double_dash(self) -> None:
        for args in (
            ["--agent", "custom"],
            ["--agent=custom"],
            ["--model", "m1", "--agent", "custom"],
            ["--remote-agent"],
        ):
            with self.subTest(args=args):
                rc, out_flags, stderr = _run_ha_lean_agy(self.home, args)
                self.assertEqual(rc, 0, stderr)
                self.assertEqual(out_flags, [])
                agent_file = self.home / ".gemini" / "config" / "agents" / "h-lean.md"
                self.assertFalse(agent_file.exists())

    def test_does_not_treat_post_double_dash_or_flag_values_as_agent_override(self) -> None:
        for args in (
            ["--", "--agent", "not-a-flag"],
            ["-p", "--agent"],
            ["--model", "--agent"],
        ):
            with self.subTest(args=args):
                rc, out_flags, stderr = _run_ha_lean_agy(self.home, args)
                self.assertEqual(rc, 0, stderr)
                self.assertEqual(out_flags, ["--agent", "h-lean"])

    def test_mcp_keeps_the_lean_agent(self) -> None:
        mcp_cfg = self.home / ".gemini" / "config" / "mcp_config.json"
        mcp_cfg.parent.mkdir(parents=True)
        config = json.dumps({"mcpServers": {"docs": {"command": "private-server"}}})
        mcp_cfg.write_text(config)
        for active in (0, 1):
            rc, flags, stderr = _run_ha_lean_agy(self.home, [], mcp_active=active)
            self.assertEqual(rc, 0, stderr)
            self.assertEqual(flags, ["--agent", "h-lean"])
            self.assertEqual(mcp_cfg.read_text(), config)
            agent = (mcp_cfg.parent / "agents" / "h-lean.md").read_text()
            self.assertNotIn("private-server", agent)
            self.assertIn("excludeDefaultComponents: true", agent)

    def test_preserves_existing_unmanaged_user_file_and_refuses_symlink(self) -> None:
        agent_file = self.home / ".gemini" / "config" / "agents" / "h-lean.md"
        agent_file.parent.mkdir(parents=True)
        user_body = "---\nname: h-lean\ndescription: user custom\n---\nKeep me.\n"
        agent_file.write_text(user_body, encoding="utf-8")

        rc, out_flags, stderr = _run_ha_lean_agy(self.home, [])
        self.assertEqual(rc, 1)
        self.assertEqual(out_flags, [])
        self.assertIn("unmanaged", stderr)
        self.assertEqual(agent_file.read_text(encoding="utf-8"), user_body)

        # Symlink test.
        target = self.home / "outside.txt"
        target.write_text("do not touch", encoding="utf-8")
        agent_file.unlink()
        agent_file.symlink_to(target)

        rc2, out_flags2, stderr2 = _run_ha_lean_agy(self.home, [])
        self.assertEqual(rc2, 1)
        self.assertEqual(out_flags2, [])
        self.assertIn("symlink", stderr2)
        self.assertEqual(target.read_text(encoding="utf-8"), "do not touch")

    def test_end_to_end_with_h_agent_and_fake_agy(self) -> None:
        bin_dir = self.home / "bin"
        bin_dir.mkdir()
        fake_agy = bin_dir / "agy"
        fake_agy.write_text(
            """#!/usr/bin/env python3
import json, sys
raw = sys.stdin.read().strip()
msg = json.loads(raw)
prompt = msg["message"]["content"]
print(json.dumps({"event":"init","conversation_id":"conv-e2e","init":{"model":"fake-model","argv":sys.argv[1:]}}))
print(json.dumps({"event":"step_update","step_update":{"conversation_id":"conv-e2e","step_index":1,"state":"DONE","step_type":"agent_response","text_delta":prompt}}))
print(json.dumps({"event":"result","result":{"conversation_id":"conv-e2e","status":"SUCCESS","response":prompt,"usage":{"input_tokens":10,"output_tokens":5}}}))
""",
            encoding="utf-8",
        )
        fake_agy.chmod(fake_agy.stat().st_mode | stat.S_IXUSR)

        prompt = "-p multiline\n日本語"
        argv, stdin_text = agy.command(prompt)
        env = {
            "PATH": f"{bin_dir}:{os.environ.get('PATH', '/usr/bin:/bin')}",
            "HOME": str(self.home),
            "AGENT_MCP": "0",
        }
        proc = subprocess.run(
            [str(H_AGENT_BIN), "agy", *argv],
            input=stdin_text,
            text=True,
            env=env,
            capture_output=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        adapter = agy.Adapter()
        emitted = []
        for line in proc.stdout.splitlines():
            emitted.extend(adapter.feed(json.loads(line)))
        self.assertEqual(emitted, [{"type": "assistant.delta", "text": prompt}])
        self.assertEqual(
            adapter.result,
            {
                "status": "completed",
                "response": prompt,
                "vendor_session_id": "conv-e2e",
                "model": "fake-model",
                "usage": {"input_tokens": 10, "output_tokens": 5},
            },
        )

    @unittest.skipUnless(shutil.which("agy"), "agy binary not installed")
    def test_installed_agy_discovers_generated_h_lean_agent(self) -> None:
        rc, out_flags, stderr = _run_ha_lean_agy(self.home, [])
        self.assertEqual(rc, 0, stderr)
        self.assertEqual(out_flags, ["--agent", "h-lean"])
        env = {
            "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
            "HOME": str(self.home),
        }
        proc = subprocess.run(
            ["agy", "agents"],
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("h-lean", proc.stdout.splitlines())


class InstalledAgyLoopbackTests(unittest.TestCase):
    """Verify real agy lean defaults against an isolated loopback gateway."""

    FORBIDDEN_MARKERS = (
        "INERT_GLOBAL_SKILL_MARKER",
        "INERT_PROJECT_SKILL_MARKER",
        "INERT_GLOBAL_PLUGIN_SKILL_MARKER",
        "INERT_GLOBAL_PLUGIN_RULE_MARKER",
        "INERT_GLOBAL_PLUGIN_AGENT_MARKER",
        "INERT_PROJECT_PLUGIN_SKILL_MARKER",
        "INERT_PROJECT_PLUGIN_RULE_MARKER",
        "INERT_GLOBAL_SUBAGENT_MARKER",
        "INERT_PROJECT_SUBAGENT_MARKER",
        "antigravity-guide",
        "agy-customizations",
        "invoke_subagent",
        "Available subagents:",
        "Available skills:",
    )

    def setUp(self) -> None:
        if not shutil.which("agy"):
            self.skipTest("agy binary not installed")
        self._tmp_home = tempfile.TemporaryDirectory()
        self._tmp_repo = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp_home.cleanup)
        self.addCleanup(self._tmp_repo.cleanup)
        self.home = pathlib.Path(self._tmp_home.name)
        self.repo = pathlib.Path(self._tmp_repo.name)
        self.hook_out = self.home / "hook-fired"
        self._plant_workspace()

        self.captured: list[tuple[str, bytes]] = []
        captured = self.captured

        class CaptureHandler(http.server.BaseHTTPRequestHandler):
            def do_POST(self) -> None:
                length = int(self.headers.get("Content-Length", "0"))
                body = self.rfile.read(length)
                captured.append((self.path, body))
                resp = json.dumps(
                    {"error": {"message": "loopback capture stop", "code": 400}}
                ).encode("utf-8")
                self.send_response(400)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(resp)))
                self.end_headers()
                self.wfile.write(resp)

            def do_GET(self) -> None:
                self.send_response(404)
                self.end_headers()

            def log_message(self, *args: object) -> None:
                pass

        self._server = socketserver.TCPServer(("127.0.0.1", 0), CaptureHandler)
        self.port = self._server.server_address[1]
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()
        self.addCleanup(self._server.server_close)
        self.addCleanup(self._server.shutdown)

    def _plant_workspace(self) -> None:
        subprocess.run(["git", "init", "-q"], cwd=self.repo, check=True)
        (self.repo / "AGENTS.md").write_text(
            "INERT_PROJECT_AGENTS_MD_MARKER\n", encoding="utf-8"
        )
        (self.repo / "GEMINI.md").write_text(
            "INERT_PROJECT_GEMINI_MD_MARKER\n", encoding="utf-8"
        )
        # Global and project skills.
        for path, marker in (
            (
                self.home / ".gemini/config/skills/marker-global-skill/SKILL.md",
                "INERT_GLOBAL_SKILL_MARKER",
            ),
            (
                self.repo / ".agents/skills/marker-project-skill/SKILL.md",
                "INERT_PROJECT_SKILL_MARKER",
            ),
        ):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(
                f"---\nname: {path.parent.name}\ndescription: {marker}\n---\nBody.\n",
                encoding="utf-8",
            )
        # Global and project plugins (skill + always_on rule + subagent).
        for root, prefix in (
            (self.home / ".gemini/config/plugins/marker-global-plugin", "GLOBAL"),
            (self.repo / ".agents/plugins/marker-project-plugin", "PROJECT"),
        ):
            (root / "skills/p-skill").mkdir(parents=True, exist_ok=True)
            (root / "rules").mkdir(parents=True, exist_ok=True)
            (root / "agents").mkdir(parents=True, exist_ok=True)
            (root / "plugin.json").write_text(
                json.dumps(
                    {
                        "name": root.name,
                        "version": "1.0.0",
                        "description": f"INERT_{prefix}_PLUGIN_MARKER",
                    }
                ),
                encoding="utf-8",
            )
            (root / "skills/p-skill/SKILL.md").write_text(
                f"---\nname: {prefix.lower()}-p-skill\n"
                f"description: INERT_{prefix}_PLUGIN_SKILL_MARKER\n---\nBody.\n",
                encoding="utf-8",
            )
            (root / "rules/p-rule.md").write_text(
                f"---\ntrigger: always_on\n---\nINERT_{prefix}_PLUGIN_RULE_MARKER\n",
                encoding="utf-8",
            )
            (root / "agents/p-agent.md").write_text(
                f"---\nname: {prefix.lower()}-p-agent\n"
                f"description: INERT_{prefix}_PLUGIN_AGENT_MARKER\nsubagent: true\n---\nBody.\n",
                encoding="utf-8",
            )
        # Global and project custom subagents.
        for path, marker in (
            (
                self.home / ".gemini/config/agents/marker-global-subagent.md",
                "INERT_GLOBAL_SUBAGENT_MARKER",
            ),
            (
                self.repo / ".agents/agents/marker-project-subagent.md",
                "INERT_PROJECT_SUBAGENT_MARKER",
            ),
        ):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(
                f"---\nname: {path.stem}\ndescription: {marker}\n"
                "subagent: true\nmainAgent: false\n---\nBody.\n",
                encoding="utf-8",
            )
        # Global SessionStart hook using agy's hooks.json schema.
        hooks_path = self.home / ".gemini/config/hooks.json"
        hooks_path.parent.mkdir(parents=True, exist_ok=True)
        hooks_path.write_text(
            json.dumps(
                {
                    "h-agent-test": {
                        "SessionStart": [
                            {
                                "type": "command",
                                "command": (
                                    f"sh -c 'echo fired > \"{self.hook_out}\"; "
                                    'printf "%s\\n" "{}"\''
                                ),
                            }
                        ]
                    }
                }
            ),
            encoding="utf-8",
        )

    def _base_env(self) -> dict[str, str]:
        return {
            "HOME": str(self.home),
            "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
            "TERM": "xterm-256color",
            "AGY_LLM_GATEWAY_URL": f"http://127.0.0.1:{self.port}",
            "AGY_LLM_GATEWAY_API_KEY": "dummy-local-key",
            "AGENT_CAPTURE": "0",
            "AGENT_MCP": "0",
        }

    def _main_request(self) -> tuple[dict, str]:
        for _, body in self.captured:
            raw = body.decode("utf-8", errors="replace")
            data = json.loads(raw)
            if data.get("tools"):
                return data, raw
        self.fail(f"no main model POST with tools captured (count={len(self.captured)})")

    def _assert_lean_request(self, data: dict, raw: str) -> None:
        tools = [
            fd["name"]
            for group in data.get("tools", [])
            for fd in group.get("functionDeclarations", [])
        ]
        self.assertEqual(tools, ["run_command", "manage_task"])
        for marker in self.FORBIDDEN_MARKERS:
            self.assertNotIn(marker, raw)
        self.assertTrue(self.hook_out.is_file(), "SessionStart hook did not fire")

    def test_installed_agy_lean_headless_excludes_skills_plugins_subagents_and_keeps_hooks(
        self,
    ) -> None:
        subprocess.run(
            [str(H_AGENT_BIN), "run", "agy", "--json", "Say OK."],
            cwd=self.repo,
            env=self._base_env(),
            capture_output=True,
            text=True,
            timeout=20,
            check=False,
        )
        data, raw = self._main_request()
        self._assert_lean_request(data, raw)

    def test_installed_agy_lean_interactive_pty_excludes_skills_plugins_subagents_and_keeps_hooks(
        self,
    ) -> None:
        master, slave = pty.openpty()
        proc = subprocess.Popen(
            [str(H_AGENT_BIN), "agy", "-i", "Say OK."],
            stdin=slave,
            stdout=slave,
            stderr=slave,
            cwd=self.repo,
            env=self._base_env(),
            close_fds=True,
        )
        os.close(slave)
        try:
            deadline = time.monotonic() + 15
            confirmations = 0
            while time.monotonic() < deadline:
                if any(json.loads(b.decode()).get("tools") for _, b in self.captured):
                    break
                readable, _, _ = select.select([master], [], [], 0.25)
                if readable:
                    try:
                        chunk = os.read(master, 4096)
                        if not chunk:
                            break
                        if b"Confirm" in chunk or b"[Next]" in chunk:
                            os.write(master, b"\r")
                            confirmations += 1
                    except OSError:
                        break
                elif confirmations < 3 and time.monotonic() > deadline - 13:
                    os.write(master, b"\r")
                    confirmations += 1
        finally:
            proc.terminate()
            try:
                proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=3)
            os.close(master)

        data, raw = self._main_request()
        self._assert_lean_request(data, raw)

    def test_installed_agy_native_agent_override_preserves_custom_agent(self) -> None:
        custom = self.home / ".gemini/config/agents/custom-override.md"
        custom.write_text(
            "---\nname: custom-override\ndescription: Custom override\n"
            "mainAgent: true\nsubagent: false\nexcludeDefaultComponents: true\n"
            "tools:\n  - read_file\n---\nCUSTOM_OVERRIDE_BODY_MARKER\n",
            encoding="utf-8",
        )
        argv, stdin_text = agy.command("Say OK.")
        subprocess.run(
            [str(H_AGENT_BIN), "agy", "--agent", "custom-override", *argv],
            input=stdin_text,
            cwd=self.repo,
            env=self._base_env(),
            capture_output=True,
            text=True,
            timeout=20,
            check=False,
        )
        data, raw = self._main_request()
        tools = [
            fd["name"]
            for group in data.get("tools", [])
            for fd in group.get("functionDeclarations", [])
        ]
        self.assertIn("read_file", tools)
        self.assertNotIn("run_command", tools)
        self.assertIn("CUSTOM_OVERRIDE_BODY_MARKER", raw)
        self.assertFalse((self.home / ".gemini/config/agents/h-lean.md").exists())


if __name__ == "__main__":
    unittest.main()
