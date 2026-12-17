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
    return subprocess.check_output(command.split(), cwd=work, text=True,
                                   env=dict(PATH="/usr/bin:/bin", LC_ALL="C", TZ="UTC"))


def listings(endpoint, model):
    def tokens(text):
        return request(endpoint, "/tokenize", dict(model=model, prompt=text,
                                                   add_special_tokens=False))["count"]

    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp)
        for count in (0, 1, 10, 100):
            populate(work, count)
            for cmd in ("ls -l", "ls -1", "ls -1 | head -n 5", "ls -1 | wc -l"):
                text = output(work, cmd.split(" | ")[0])
                if "head" in cmd:
                    text = "".join(text.splitlines(True)[:5])
                if "wc" in cmd:
                    text = f"{len(text.splitlines())}\n"
                yield dict(model=model, files=count, command=cmd, command_tokens=tokens(cmd),
                           stdout_bytes=len(text.encode()), stdout_tokens=tokens(text) if text else 0)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("endpoint")
    args = parser.parse_args()
    served, = request(args.endpoint, "/v1/models")["data"]
    for row in listings(args.endpoint, served["id"]):
        print(json.dumps(row), flush=True)
