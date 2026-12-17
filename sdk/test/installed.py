# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Install the service with QA's disposable CLI fixtures and the demo's same-origin host."""
import json
import os
from pathlib import Path
import subprocess
import sys
import threading

SDK = Path(__file__).resolve().parents[1]
ROOT = Path(os.environ.get("H_AGENT_CHECKOUT", SDK.parent)).resolve()
sys.path[:0] = [str(ROOT / "h-app/test/rest-v1"), str(ROOT / "examples/web")]
from support import Service, cleanup_install
from serve import make_server


def exercise(service, origin, previous):
    payload = {"origin": origin, "token": service.tokens["a1"], "previous": previous}
    return json.loads(subprocess.check_output(
        ["node", "test/installed.mjs"], cwd=SDK, timeout=60, text=True, input=json.dumps(payload)))


def main():
    service = Service()
    try:
        service.start()
        front = make_server(f"127.0.0.1:{service.port}", port=0, sdk=SDK / "dist")
        with front:
            threading.Thread(target=front.serve_forever, daemon=True).start()
            origin = f"http://127.0.0.1:{front.server_port}"
            try:
                ids = exercise(service, origin, None)
                if len(service.launches()) != 12:
                    raise AssertionError("Expected five launches per SDK client and two from the demo")
                service.restart()
                front.upstream = ("127.0.0.1", service.port)
                exercise(service, origin, ids)
                if len(service.launches()) != 12:
                    raise AssertionError("Unexpected launch after restart")
            finally:
                front.shutdown()
    finally:
        service.close()
        cleanup_install()
    print("Node, Chromium and the demo passed installed-service checks including restart and launch counts")


if __name__ == "__main__":
    main()
