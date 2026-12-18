#!/usr/bin/env python3
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""One fresh process. Only the prompt can transfer a codeword between runs."""

import json
import os
from pathlib import Path
import re
import sys
import time

vendor = Path(sys.argv[0]).name
if vendor == "codex" and sys.argv[-3:] == ["mcp", "list", "--json"]:
    print("[]")
    sys.exit(0)
if vendor == "grok" and sys.argv[1:] == ["inspect", "--json"]:
    print('{"plugins":[],"mcpServers":[]}')
    sys.exit(0)
assert not {"H_AGENT_SERVE_TOKENS", "H_AGENT_REDIS_URL", "REDIS_URL"} & os.environ.keys()
assert os.environ["AGENT_SKIP_PERMISSIONS"] == "0"
assert "--continue" not in sys.argv and "resume" not in sys.argv
prompt = sys.stdin.read()
if vendor == "agy":
    prompt = json.loads(prompt)["message"]["content"]
assert prompt and prompt not in sys.argv
if prompt.startswith("Wait "):
    Path("waiting").touch()
    for _ in range(500):
        if Path("release").exists():
            break
        time.sleep(0.02)
    else:
        sys.exit(1)
if prompt.endswith("Inspect input"):
    reply = prompt
elif prompt.endswith("Recall"):
    words = re.findall(r"^\[user\] (?:Wait|Remember) ([0-9a-f]+)$", prompt, re.M)
    reply = words[-1] if words else "unknown"
else:
    reply = "ack"
usage = {"output_tokens": 0, "nested": {"test": 7}}


def emit(**event):
    print(json.dumps(event))


if vendor == "claude":
    emit(type="result", subtype="success", is_error=False, result=reply, usage=usage)
elif vendor == "codex":
    emit(type="item.completed", item={"type": "agent_message", "text": reply})
    emit(type="turn.completed", usage=usage)
elif vendor == "agy":
    emit(event="result", result={"response": reply, "status": "SUCCESS", "usage": usage})
elif vendor == "grok":
    emit(type="text", data=reply)
    emit(type="end", stopReason="end_turn", usage=usage)
