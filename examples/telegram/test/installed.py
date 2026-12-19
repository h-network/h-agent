# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Exercise the Telegram client through an installed h-agent and disposable vendor."""
import json
from pathlib import Path
import subprocess
import sys

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[2] / "h-app/test/rest-v1"))
from support import Service, cleanup_install


def exercise(service, saved=None):
    config = {"baseUrl": f"http://127.0.0.1:{service.port}", "token": service.tokens["a1"], "saved": saved}
    return json.loads(subprocess.check_output(
        ["node", str(HERE / "installed.mjs")], input=json.dumps(config), text=True, timeout=30))


def main():
    grants = {"scopes": {"alpha": {"claude": {"models": ["test-model"], "efforts": ["high"]}}}}
    service = Service(extra_env={"H_AGENT_SERVE_GRANTS": json.dumps(grants)})
    try:
        service.start()
        saved = exercise(service)
        service.restart()
        exercise(service, saved)
        first, no_recall, restored, slow, fresh = service.launches()
        assert first["env"]["AGENT_MODEL"] == "test-model"
        assert first["env"]["AGENT_EFFORT"] == "high"
        assert "first-turn" not in no_recall["stdin"]
        assert "first-turn" in restored["stdin"] and "second-turn" in restored["stdin"]
        assert [row["pid"] for row in service.terminations()] == [slow["pid"]]
        assert "first-turn" not in fresh["stdin"] and "third-turn" not in fresh["stdin"]
    finally:
        service.close()
        cleanup_install()
    print("Telegram installed-service checks passed, including restart and cancellation")


if __name__ == "__main__":
    main()
