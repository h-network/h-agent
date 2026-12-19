# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Offline managed Telegram setup, launch and restart with the installed client."""
import json
from pathlib import Path
import subprocess
import sys

from installed import FAKE_TOKEN, HERE, exercise

sys.path.insert(0, str(HERE.parents[2] / "h-app/test/rest-v1"))
from support import cleanup_install, installed


def main():
    prefix, fakebin, root = map(Path, installed())
    try:
        # The symlinked fake vendor is a Python script. Verify its actual environment
        # without dumping inherited values, including the ephemeral service token.
        (fakebin / "sitecustomize.py").write_text("""
import os, sys
if os.path.basename(sys.argv[0]) == 'claude':
    leak = any(name in os.environ for name in ('H_AGENT_TOKEN', 'H_AGENT_SERVE_TOKENS', 'TELEGRAM_BOT_TOKEN'))
    leak |= any('OFFLINE_ONLY_FAKE_TELEGRAM_BOT_TOKEN' in arg for arg in [*sys.argv, *os.environ.values()])
    with open(os.environ['TEST_ENV_CHECK'], 'a') as f:
        print('leak' if leak else 'clean', file=f)
""")
        (root / "home").mkdir()
        env = dict(HOME=str(root / "home"), XDG_CONFIG_HOME=str(root / "config"),
                   XDG_STATE_HOME=str(root / "state"), XDG_CACHE_HOME=str(root / "cache"),
                   XDG_DATA_HOME=str(root / "data"), LANG="C.UTF-8",
                   PATH=f"{prefix}/bin:{fakebin}:/usr/local/bin:/usr/bin:/bin",
                   FAKE_VENDOR_LOG=str(root / "vendor.log"), TEST_ENV_CHECK=str(root / "checks"),
                   PYTHONPATH=str(fakebin), AGENT_MCP="0", AGENT_CAPTURE="0")
        cmd = [str(prefix / "bin/h-agent"), "telegram"]
        setup = subprocess.run([*cmd, "setup"], input=FAKE_TOKEN + "\n510\n\n\n\n\n\n\n", cwd=root,
                               env=env, text=True, capture_output=True, timeout=40)
        assert FAKE_TOKEN not in setup.stdout + setup.stderr
        assert setup.returncode == 0, setup.stdout + setup.stderr
        settings = root / "config/h-agent/telegram.env"
        assert settings.stat().st_mode & 0o777 == 0o600
        assert (root / "home/telegram-workspace").is_dir()
        saved = settings.read_bytes()
        for answers, valid in [("\n" * 8, True), ("\n-123\n\n\n\n\n\n\n", False)]:
            repeated = subprocess.run([*cmd, "setup"], input=answers, cwd=root, env=env,
                                      text=True, capture_output=True, timeout=40)
            assert FAKE_TOKEN not in repeated.stdout + repeated.stderr
            assert (repeated.returncode == 0) == valid
            assert settings.read_bytes() == saved
        env["AGENT_SKIP_PERMISSIONS"] = "1"  # Must not override the saved "no".
        exercise(prefix, env, root, "initial")
        exercise(prefix, env, root, "restart")
        assert set((root / "checks").read_text().split()) == {"clean"}
        first, second = [json.loads(row) for row in (root / "vendor.log").read_text().splitlines()]
        assert "turn-initial" in first["stdin"] and "turn-restart" in second["stdin"]
        assert "reply-initial" in second["stdin"], "restart lost session history"
        assert first["env"]["AGENT_SKIP_PERMISSIONS"] == "0"
        assert "--dangerously-skip-permissions" not in first["argv"]
        env["AGENT_SKIP_PERMISSIONS"] = "0"
        subprocess.run([*cmd, "setup"], input="\n" * 6 + "y\nn\n", cwd=root, env=env,
                       text=True, capture_output=True, check=True, timeout=40)
        exercise(prefix, env, root, "switch")
        third, fourth = [json.loads(row) for row in (root / "vendor.log").read_text().splitlines()[2:]]
        assert third["vendor"] == "codex" and "--dangerously-bypass-approvals-and-sandbox" in third["argv"]
        assert "reply-restart" in third["stdin"] and "reply-initial" not in third["stdin"]
        assert fourth["vendor"] == "claude" and "--dangerously-skip-permissions" in fourth["argv"]
        assert "switch-ok" in fourth["stdin"] and "reply-restart" not in fourth["stdin"]
        assert not list((root / "home/.h-agent/sessions/http").rglob("*.jsonl"))
    finally:
        cleanup_install()
    print("Telegram managed setup, delivery, secret isolation, restart and shutdown passed")


if __name__ == "__main__":
    main()
