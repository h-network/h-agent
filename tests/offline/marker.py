"""One read-only MCP tool. Only a tools/call request creates the proof."""
import json
import secrets
import sys
from pathlib import Path

for line in sys.stdin:
    request = json.loads(line)
    if "id" not in request:
        continue
    reply = {"jsonrpc": "2.0", "id": request["id"]}
    method = request["method"]
    params = request.get("params", {})
    if method == "initialize":
        reply["result"] = {
            "protocolVersion": params["protocolVersion"],
            "serverInfo": {"name": "lab", "version": "1"},
            "capabilities": {"tools": {}},
        }
    elif method == "tools/list":
        reply["result"] = {"tools": [{
            "name": "marker", "description": "Return a fresh verification string.",
            "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
            "annotations": {"readOnlyHint": True},
        }]}
    elif method == "tools/call" and params.get("name") == "marker":
        marker = secrets.token_hex(16)
        with Path(sys.argv[1]).open("a") as proof:
            print(marker, file=proof)
        reply["result"] = {"content": [{"type": "text", "text": marker}]}
    elif method == "ping":
        reply["result"] = {}
    else:
        reply["error"] = {"code": -32601, "message": "Method not found"}
    print(json.dumps(reply), flush=True)
