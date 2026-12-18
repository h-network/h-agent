# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
# Copyright 2026 h-network
import json
import os
import re
import shutil
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from h_agent.codex import Adapter, command

HERE = Path(__file__).resolve().parent


class CodexTest(unittest.TestCase):
    def test_command(self):
        prompt = "--help ' $(exit 1)\n" + "🍀" * 10000
        argv, stdin = command(prompt)
        self.assertEqual(argv, ["exec", "--json", "--ephemeral", "-c", "allow_login_shell=false", "-"])
        self.assertEqual(stdin, prompt)

    def test_only_managed_turns_disable_login_shells(self):
        with tempfile.TemporaryDirectory() as home:
            vendor = Path(home) / "codex"
            vendor.write_text("""#!/bin/sh
if [ "$*" = "mcp list --json" ]; then echo '[]'; exit; fi
printf '%s\\n' "$@" >args
cat >/dev/null
echo '{"type":"item.completed","item":{"type":"agent_message","text":"ok"}}'
echo '{"type":"turn.completed"}'
""")
            vendor.chmod(0o700)
            env = {"HOME": home, "AGENT_MCP": "0", "AGENT_CAPTURE": "0",
                   "PATH": f"{home}:{Path(sys.executable).parent}:{os.defpath}"}
            for args, count in ((["codex"], 0), (["codex", "exec", "-"], 0),
                                (["run", "codex", "--json", "-"], 1)):
                with self.subTest(args=args):
                    subprocess.run([HERE.parent / "h-agent", *args], env=env, cwd=home,
                                   input=b"hello", stdout=subprocess.PIPE, check=True, timeout=5)
                    flags = (Path(home) / "args").read_text().splitlines()
                    self.assertEqual(flags.count("allow_login_shell=false"), count)

    def test_capture_command_survives_install_path_quoting(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            bindir = home / """agent's "test" $dir"""
            bindir.mkdir()
            for filename in ("h-agent", "h-agent-tuning.sh", "h-agent-lean-codex.sh", "h-agent-mcp-codex.sh"):
                shutil.copy2(HERE.parent / filename, bindir)
            hook = bindir / "h-agent-capture"
            hook.write_text('#!/bin/sh\nprintf "%s" "$1" > captured\n')
            hook.chmod(0o700)
            vendor = home / "codex"
            vendor.write_text('#!/bin/sh\nif [ "$*" = "mcp list --json" ]; then echo "[]"; else printf "%s\\n" "$@"; fi\n')
            vendor.chmod(0o700)
            env = {"HOME": tmp, "PATH": f"{tmp}:{os.defpath}"}
            output = subprocess.check_output([bindir / "h-agent", "codex"], cwd=home, env=env, text=True)
            # The generated TOML basic strings use JSON-compatible escapes.
            commands = re.findall(r'command=("(?:[^"\\]|\\.)*")', output)
            self.assertEqual(len(commands), 3)
            self.assertEqual(len(set(commands)), 1)
            subprocess.run(["/bin/sh", "-c", json.loads(commands[0])], cwd=home, env=env, check=True)
            self.assertEqual((home / "captured").read_text(), "codex")

    def replay(self, filename):
        adapter = Adapter()
        progress = []
        for line in (HERE / "fixtures" / "codex" / filename).read_text().splitlines():
            progress.extend(adapter.feed(json.loads(line)))
        return progress, adapter.result

    def test_success_and_warning(self):
        progress, result = self.replay("success.jsonl")
        self.assertEqual(progress, [
            {"type": "assistant.message", "text": "Checking"},
            {"type": "tool.started", "tool": "exec_command", "call_id": "c1"},
            {"type": "tool.completed", "tool": "exec_command", "call_id": "c1"},
            {"type": "tool.started", "tool": "mcp_tool_call", "call_id": "c2"},
            {"type": "assistant.message", "text": "OK\n✓"},
            {"type": "tool.completed", "tool": "mcp_tool_call", "call_id": "c2"},
        ])
        self.assertEqual(result, {
            "status": "completed", "vendor_session_id": "thread-1", "response": "OK\n✓",
            "usage": {"input_tokens": 10, "cached_input_tokens": 0,
                      "cache_write_input_tokens": 0, "output_tokens": 2,
                      "reasoning_output_tokens": 0},
        })

    def test_error_then_failure(self):
        progress, result = self.replay("failure.jsonl")
        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["usage"], {"output_tokens": 7})
        self.assertNotIn("response", result)
        self.assertNotIn("private", str((progress, result)))

    def test_failure_after_message(self):
        for kind in ("error", "turn.failed"):
            adapter = Adapter()
            adapter.feed({"type": "item.completed", "item": {
                "type": "agent_message", "text": "Draft"}})
            self.assertIsNone(adapter.result)
            adapter.feed({"type": kind, "message": "private"})
            adapter.feed({"type": "turn.completed"})
            self.assertEqual(adapter.result["status"], "failed")
            self.assertNotIn("private", str(adapter.result["error"]))
            self.assertNotIn("response", adapter.result)

    def test_missing_usage(self):
        adapter = Adapter()
        adapter.feed({"type": "turn.started", "model": "reported", "usage": {"a": 2}})
        adapter.feed({"type": "item.completed", "item": {"type": "agent_message", "text": "OK"}})
        self.assertIsNone(adapter.result)
        adapter.feed({"type": "turn.completed", "usage_is_incomplete": False})
        self.assertEqual(adapter.result, {"status": "completed", "response": "OK",
                                          "model": "reported", "usage_is_incomplete": False})

    def test_invalid_or_unrelated(self):
        adapter = Adapter()
        for event in ({"type": "new"}, {"type": "item.started", "item": None},
                      {"type": "item.completed", "item": {"type": []}}):
            self.assertEqual(adapter.feed(event), [])
            self.assertIsNone(adapter.result)
        adapter.feed({"type": "turn.completed", "usage": {}})
        self.assertEqual(adapter.result["error"]["code"], "invalid_vendor_output")
        self.assertEqual(adapter.result["usage"], {})

    def test_cancelled(self):
        adapter = Adapter()
        usage = {"input_tokens": 0, "future": {"count": 12}}
        adapter.feed({"type": "turn.cancelled", "usage": usage, "usage_is_incomplete": True})
        self.assertEqual(adapter.result, {"status": "cancelled", "usage": usage,
                                          "usage_is_incomplete": True})


class LeanTest(unittest.TestCase):
    def flags(self, *args, active=0):
        with tempfile.TemporaryDirectory() as home:
            output = subprocess.check_output([
                "bash", "-euc", """
                source "$1"
                mcp_active=$2
                shift 2
                flags=(--model example -c mcp_servers.demo.enabled=true)
                ha_lean_codex "$@"
                printf '%s\\0' "${flags[@]}"
                """, "test", HERE.parent / "h-agent-lean-codex.sh", str(active), *args,
            ], cwd=home, env={"HOME": home, "PATH": os.defpath})
        flags = output.decode().split("\0")[:-1]
        self.assertEqual(flags[:4], ["--model", "example", "-c", "mcp_servers.demo.enabled=true"])
        self.assertEqual(flags[4::2], ["-c"] * len(flags[5::2]))
        return flags[5::2]

    def test_defaults(self):
        flags = self.flags()
        self.assertEqual(flags, self.flags("exec", "--json", "-", active=1))
        self.assertCountEqual(flags, [
            "features.multi_agent=false", "features.multi_agent_v2=false",
            "features.apps=false", "features.plugins=false",
            "features.memories=false", "features.view_image=false", "features.image_generation=false",
            "features.goals=false", "features.sleep_tool=false", "features.tool_suggest=false",
            "features.skip_host_skill_discovery=true", "features.skill_search=false",
            "skills.include_instructions=false", "cloud.skills.enabled=false",
            "skills.bundled.enabled=false", 'web_search="disabled"',
            "tools.experimental_request_user_input.enabled=false", "tools.update_plan.enabled=false",
        ])

    def test_overrides(self):
        flags = self.flags("--enable", "apps", "--disable=plugins", "--search",
                           "-c", "features.goals = true", "--config=tools.update_plan.enabled=true",
                           "exec", "-cfeatures.memories=true", "--config", "skills={}",
                           "-c=features.view_image=true", "--", "--enable", "multi_agent")
        self.assertEqual(set(self.flags()) - set(flags), {
            "features.apps=false", "features.plugins=false", 'web_search="disabled"',
            "features.goals=false", "tools.update_plan.enabled=false", "features.memories=false",
            "skills.include_instructions=false", "skills.bundled.enabled=false",
            "features.view_image=false",
        })
        self.assertIn("features.multi_agent=false", flags)

    def test_subagent_switches_are_independent(self):
        for args, version, other in (
            (("--enable", "multi_agent"), "multi_agent", "multi_agent_v2"),
            (("--enable=multi_agent_v2",), "multi_agent_v2", "multi_agent"),
            (("exec", "-c", "features.multi_agent_v2=true"), "multi_agent_v2", "multi_agent"),
        ):
            with self.subTest(args=args):
                flags = self.flags(*args)
                self.assertNotIn(f"features.{version}=false", flags)
                self.assertIn(f"features.{other}=false", flags)
        self.assertEqual(self.flags("--", "--enable", "multi_agent_v2"), self.flags())

    def test_local_skill_opt_in_keeps_plugin_default(self):
        args = ("--disable", "skip_host_skill_discovery", "-c", "skills.include_instructions=true")
        self.assertEqual(set(self.flags()) - set(self.flags(*args)), {
            "features.skip_host_skill_discovery=true", "skills.include_instructions=false",
        })
        self.assertNotIn("features.plugins=false", self.flags(*args, "--enable", "plugins"))
