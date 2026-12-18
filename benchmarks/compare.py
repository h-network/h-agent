# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Pair two pinned launcher trees using identical one-shot adapters and live inference."""
import argparse
from contextlib import contextmanager, nullcontext
from functools import partial
import json
from pathlib import Path
import shutil
import subprocess
import tempfile

from agy_lab import gateway
from listings import request
from run import HERE, VENDORS, run_cli, trial

REVISIONS = {
    "historical": "9200a585f25b79c5ed52e2b387736d86c523a09f",
    "lean": "b1feec42dcea601473ad22322a54ba75ae382031",
}
CASES = ("linux-service", "junos-export", "review-bugs")
CLIENTS = (*VENDORS, "agy")


@contextmanager
def launchers():
    """The earlier Bash tree lacks run. Put the same Python entry point beside each."""
    with tempfile.TemporaryDirectory() as tmp:
        trees = {}
        for label, sha in REVISIONS.items():
            dest = Path(tmp) / label
            dest.mkdir()
            archive = subprocess.check_output(["git", "archive", sha, "h-app"], cwd=HERE.parent)
            subprocess.run(["tar", "-xf", "-"], cwd=dest, input=archive, check=True)
            trees[label] = dest / "h-app"
        shutil.copytree(trees["lean"] / "h_agent", trees["historical"] / "h_agent")
        yield trees


def launch(vendor, work, env, prompt, args, *, tree, window):
    home = Path(env["HOME"])
    # Do not let the ordinary benchmark's explicit Bash setting mask the old toolset.
    env.pop("AGENT_CLAUDE_TOOLS", None)
    url, model = env["AGENT_PROVIDER_URL"], env["AGENT_PROVIDER_MODEL"]
    if vendor == "claude":
        env["CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC"] = "1"
    else:
        # Only Claude accepted the local endpoint environment in the older release.
        del env["AGENT_PROVIDER_URL"], env["AGENT_PROVIDER_MODEL"]
    if vendor == "codex":
        env["AGENT_MODEL"] = model
        (home / ".codex").mkdir()
        (home / ".codex/config.toml").write_text(f'''model_provider="offline"
analytics.enabled=false
check_for_update_on_startup=false
features.enable_request_compression=false
[model_providers.offline]
name="Offline"
base_url="{url}/v1"
wire_api="responses"
requires_openai_auth=false
request_max_retries=0
stream_max_retries=0
''')
    elif vendor == "grok":
        env.update(AGENT_MODEL="localtest", GROK_FOLDER_TRUST="0")
        (home / ".grok").mkdir()
        (home / ".grok/config.toml").write_text(f'''[features]
telemetry=false
[cli]
auto_update=false
[model.localtest]
model={json.dumps(model)}
api_key="local-test-only"
base_url="{url}/v1"
name="Local test"
api_backend="chat_completions"
context_window={int(window)}
''')
    with gateway(url, model) if vendor == "agy" else nullcontext({}) as overrides:
        prefix = ["python3", "-I", "-B", tree / "h_agent/__main__.py"]
        return run_cli(vendor, work, {**env, **overrides}, prompt, args, prefix=prefix)


def schedule(reps, vendors, cases):
    for rep in range(1, reps + 1):
        for i, case in enumerate(cases):
            offset = (rep - 1 + i) % len(vendors)
            for vendor in vendors[offset:] + vendors[:offset]:
                arms = list(REVISIONS)
                if (rep - 1 + i + vendors.index(vendor)) % 2:
                    arms.reverse()
                for arm in arms:
                    yield rep, case, vendor, arm


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("endpoint")
    parser.add_argument("--reps", type=int, default=3)
    parser.add_argument("--vendors", nargs="+", choices=CLIENTS, default=CLIENTS)
    parser.add_argument("--cases", nargs="+", choices=CASES, default=CASES)
    args = parser.parse_args()
    if args.reps <= 0 or any(len(set(xs)) != len(xs) for xs in (args.vendors, args.cases)):
        parser.error("use positive reps and unique cases and vendors")
    served, = request(args.endpoint, "/v1/models")["data"]
    with launchers() as trees:
        for rep, case, vendor, arm in schedule(args.reps, args.vendors, args.cases):
            execute = partial(launch, tree=trees[arm], window=served["max_model_len"])
            try:
                row = trial(args.endpoint, served["id"], vendor, case, rep, launch=execute)
            except (OSError, ValueError, subprocess.SubprocessError) as exc:
                row = dict(model=served["id"], vendor=vendor, case=case, rep=rep,
                           status="harness_error", passed=False, error=type(exc).__name__, totals=None)
            print(json.dumps(dict(arm=arm, **row), separators=(",", ":")), flush=True)


if __name__ == "__main__":
    main()
