# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Measure just the command and stdout strings with the target vLLM tokenizer."""
import argparse
import http.client
import json
import os
from pathlib import Path
import subprocess
import tempfile
from urllib.parse import urlsplit


def request(endpoint, path, body=None, timeout=30):
    url = urlsplit(endpoint)
    if url.scheme != "http" or url.username or url.path.rstrip("/") or url.query or url.fragment:
        raise ValueError("use an HTTP server root without credentials, path or query")
    conn = http.client.HTTPConnection(url.hostname, url.port, timeout=timeout)
    try:
        conn.request("GET" if body is None else "POST", path,
                     None if body is None else json.dumps(body), {"Content-Type": "application/json"})
        response = conn.getresponse()
        if response.status != 200:
            raise RuntimeError(f"{path} returned HTTP {response.status}")
        return json.load(response)
    finally:
        conn.close()


def populate(work, count):
    for n in range(1, count + 1):
        path = work / f"report-{n:03}.txt"
        path.write_text(f"record {n:03}\n", encoding="utf-8")
        path.chmod(0o644)
        os.utime(path, (1704067200, 1704067200))


def output(work, command):
    text = None
    for part in command.split(" | "):
        text = subprocess.check_output(part.split(), cwd=work, text=True, input=text,
                                       env=dict(PATH="/usr/bin:/bin", LC_ALL="C", TZ="UTC"))
    return text


def patterns():
    """Only print outputs from the fixed public source snapshot or synthetic cases."""
    root = Path(__file__).resolve().parents[1]
    # Tree IDs survive changes to commit metadata. Use the original commit time
    # for ls because git archive gives a bare tree the current time.
    base = "f6975a13d832e2b20d467defb6613ecf1f120563"
    snapshot = "b2168d1cdb6b8abed79292124f54159d22fa1356"
    mtime = 1797442794  # 2026-12-16 17:39:54 UTC
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp)
        for count in (0, 1, 10, 100):
            populate(work, count)
            for cmd in ("ls -l", "ls -1", "ls -1 | head -n 5", "ls -1 | wc -l"):
                yield count, cmd, output(work, cmd)
    with tempfile.TemporaryDirectory() as tmp:
        archive = subprocess.check_output(["git", "archive", snapshot], cwd=root)
        subprocess.run(["tar", "-xf", "-"], cwd=tmp, input=archive, check=True)
        for entry in Path(tmp).rglob("*"):
            os.utime(entry, (mtime, mtime), follow_symlinks=False)
        for cmd in ("ls -l", "ls -l ", "ls -1", "ls -la h-app/test", "ls -1 h-app/test",
                    "cat h-app/h_agent/runner.py", "grep -n ^def h-app/h_agent/runner.py"):
            yield "h-agent", cmd, output(tmp, cmd)
    for option in ("--shortstat", "--name-only", "--stat"):
        # The command text itself is a tokenizer input in the published suite.
        sample = f"git diff {option} 9200a58 afec06a"
        yield "h-agent", sample, output(root, f"git diff {option} {base} {snapshot}")
    work = root / "benchmarks/cases/linux-service/work"
    for cmd in ("cat journal.log", "tail -n 5 journal.log", "grep -m1 level=fatal journal.log"):
        yield "service", cmd, output(work, cmd)


def listings(endpoint, model):
    def tokens(text):
        return request(endpoint, "/tokenize", dict(model=model, prompt=text,
                                                   add_special_tokens=False))["count"]

    for count, cmd, text in patterns():
        yield dict(model=model, fixture=count, command=cmd, command_tokens=tokens(cmd),
                   stdout_bytes=len(text.encode()), stdout_tokens=tokens(text) if text else 0)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("endpoint")
    args = parser.parse_args()
    served, = request(args.endpoint, "/v1/models")["data"]
    for row in listings(args.endpoint, served["id"]):
        print(json.dumps(row), flush=True)
