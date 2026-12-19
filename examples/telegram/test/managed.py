# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Offline managed bot smoke test. Run npm ci in sdk/ first to seed the npm cache."""
import json
import os
from pathlib import Path
import shlex
import shutil
import signal
import socket
import subprocess
import sys
import time

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[2] / "h-app/test/rest-v1"))
from support import cleanup_install, installed

FAKE_TOKEN = "123456789:OFFLINE_ONLY_FAKE_TELEGRAM_BOT_TOKEN"


def exercise(cmd, env, root, number):
    home = Path(env["HOME"])
    (home / "round").write_text(str(number))
    reply, port = home / f"reply-{number}", home / f"port-{number}"
    log = root / f"launcher-{number}.log"
    with log.open("w") as out:
        proc = subprocess.Popen(cmd, cwd=root, env=env, stdin=subprocess.DEVNULL, stdout=out,
                                stderr=subprocess.STDOUT, start_new_session=True)
        try:
            deadline = time.monotonic() + 40
            while proc.poll() is None and not reply.exists() and time.monotonic() < deadline:
                time.sleep(0.05)
            if not reply.exists():
                raise AssertionError("Missing Telegram reply. " + log.read_text().replace(FAKE_TOKEN, "[redacted]"))
            proc.terminate()
            proc.wait(timeout=10)
            assert proc.returncode == 0, proc.returncode
            assert reply.read_text() == f"reply-{number}"
            assert FAKE_TOKEN not in log.read_text()
            with socket.socket() as sock:
                sock.settimeout(1)
                assert sock.connect_ex(("127.0.0.1", int(port.read_text()))) != 0, "orphaned service"
        finally:
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    os.killpg(proc.pid, signal.SIGKILL)
                    proc.wait()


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
        cache = subprocess.check_output(["npm", "config", "get", "cache"], text=True).strip()
        env = dict(HOME=str(root / "home"), XDG_CONFIG_HOME=str(root / "config"),
                   XDG_STATE_HOME=str(root / "state"), XDG_CACHE_HOME=str(root / "cache"),
                   XDG_DATA_HOME=str(root / "data"), LANG="C.UTF-8",
                   PATH=f"{prefix}/bin:{fakebin}:" + os.environ["PATH"],
                   FAKE_VENDOR_LOG=str(root / "vendor.log"), TEST_ENV_CHECK=str(root / "checks"),
                   PYTHONPATH=str(fakebin), AGENT_MCP="0", AGENT_CAPTURE="0",
                   NODE_OPTIONS="--import=" + (HERE / "managed.mjs").as_uri(),
                   npm_config_offline="true", npm_config_cache=cache)
        # A future environment change must fail closed instead of polling Telegram.
        guard = fakebin / "node"
        guard.write_text(f"""#!/bin/sh
[ "$NODE_OPTIONS" = {shlex.quote(env["NODE_OPTIONS"])} ] || exit 99
exec {shlex.quote(shutil.which("node"))} "$@"
""")
        guard.chmod(0o700)
        cmd = [str(prefix / "bin/h-agent"), "telegram"]
        setup = subprocess.run([*cmd, "setup"], input=FAKE_TOKEN + "\n510\n\n\n\n", cwd=root,
                               env=env, text=True, capture_output=True, timeout=40)
        assert FAKE_TOKEN not in setup.stdout + setup.stderr
        assert setup.returncode == 0, setup.stdout + setup.stderr
        settings = root / "config/h-agent/telegram.env"
        assert settings.stat().st_mode & 0o777 == 0o600
        assert (root / "home/telegram-workspace").is_dir()
        saved = settings.read_bytes()
        for answers, valid in [("\n" * 5, True), ("\n-123\n\n\n\n", False)]:
            repeated = subprocess.run([*cmd, "setup"], input=answers, cwd=root, env=env,
                                      text=True, capture_output=True, timeout=40)
            assert FAKE_TOKEN not in repeated.stdout + repeated.stderr
            assert (repeated.returncode == 0) == valid
            assert settings.read_bytes() == saved
        exercise(cmd, env, root, 1)
        # Second start must use the installed SDK even with an empty npm cache.
        env["npm_config_cache"] = str(root / "empty-npm-cache")
        exercise(cmd, env, root, 2)
        assert set((root / "checks").read_text().split()) == {"clean"}
        first, second = [json.loads(row) for row in (root / "vendor.log").read_text().splitlines()]
        assert "round-1" in first["stdin"] and "round-2" in second["stdin"]
        assert "reply-1" in second["stdin"], "restart lost session history"
    finally:
        cleanup_install()
    print("Telegram managed setup, delivery, secret isolation, restart and shutdown passed")


if __name__ == "__main__":
    main()
