# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""A tiny fake of the h-agent v1 service for the browser check. Standard library.

usage: fake_service.py PORT TOKEN. It echoes prompts, never calls a model and
keeps everything in memory. A prompt containing "slow" streams slowly so Stop
can be tested. Unknown conversations answer 404, like the real service.
"""
import json, sys, threading, time, uuid, re
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
TOKEN = sys.argv[2]
runs, convs = {}, {}
lock = threading.Lock()
def prov(models, fixed=None, streaming="delta+message"):
    return {"installed": True, "available": True, "streaming": streaming, "efforts": ["low", "high"],
            "model": {"fixed": fixed} if fixed else {"allowed": None, "preferences": [{"model": m} for m in models], "entitlement": "unverified"},
            "accounts": [], "profiles": []}
CAPS = {"mode": "hosted", "limits": {"prompt_bytes": 65536, "history": {"turns": {"default": 3, "max": 64}, "budget_bytes": {"default": 30720, "max": 1048576}, "age_seconds": {"default": None, "max": None}}},
        "providers": {"claude": prov(["sonnet"]), "codex": prov(["gpt-x"], streaming="message"), "agy": {**prov([]), "available": False, "reason": "local_unsupported"}, "grok": prov([], fixed="local-model")}}
def ev(run, type, **kw):
    run["events"].append({"run_id": run["id"], "sequence": len(run["events"]) + 1, "provider": run["provider"], "type": type, **kw})
def work(run):
    ev(run, "run.started"); time.sleep(.2)
    prompt = run["prompt"]
    text = "ECHO: " + prompt
    if run["provider"] == "codex":
        ev(run, "assistant.message", text=text)
    else:
        for ch in [text[i:i+6] for i in range(0, len(text), 6)]:
            if run["cancel"]: break
            ev(run, "assistant.delta", text=ch); time.sleep(.5 if "slow" in prompt else .05)
        if not run["cancel"]:
            ev(run, "tool.started", tool="Bash", call_id="c1"); time.sleep(.3); ev(run, "tool.completed", tool="Bash", call_id="c1")
            ev(run, "assistant.message", text=text)
    if "slow" in prompt:
        for _ in range(40):
            if run["cancel"]: break
            time.sleep(.1)
    with lock:
        if run["cancel"]:
            ev(run, "run.cancelled", status="cancelled"); run["status"] = "cancelled"
        else:
            ev(run, "run.completed", status="completed", response=text, model="fake-model", usage={"input_tokens": 3, "output_tokens": 5, "odd_counter": {"x": 1}})
            run["status"] = "completed"
            convs.setdefault(run["conv"], []).append({"run_id": run["id"], "prompt": prompt, "response": text, "completed_at": "2026-12-17T05:00:00Z", "provider": run["provider"]})
class H(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    def log_message(self, *a): pass
    def send(self, status, obj):
        b = json.dumps(obj).encode()
        self.send_response(status); self.send_header("Content-Type", "application/json"); self.send_header("Content-Length", str(len(b))); self.end_headers(); self.wfile.write(b)
    def auth(self):
        if self.headers.get("Authorization") != "Bearer " + TOKEN:
            self.send(401, {"error": "unauthorized"}); return False
        return True
    def snap(self, run):
        d = {"run_id": run["id"], "status": run["status"]}
        if run["status"] in ("completed", "cancelled", "failed"): d["result"] = run["events"][-1]
        return d
    def do_GET(self):
        if self.path.startswith("/api/") and not self.auth(): return
        p, _, q = self.path.partition("?")
        if p == "/api/v1/capabilities": return self.send(200, CAPS)
        if p == "/api/v1/sessions": return self.send(200, {"sessions": sorted(convs)})
        m = re.fullmatch(r"/api/v1/sessions/([^/]+)/history", p)
        if m:
            c = convs.get(m.group(1))
            if c is None: return self.send(404, {"error": "not_found"})
            params = dict(x.split("=") for x in q.split("&") if x)
            limit = int(params.get("limit", 20)); end = int(params.get("before", len(c)))
            start = max(0, end - limit)
            return self.send(200, {"conversation_id": m.group(1), "exchanges": [{k: v for k, v in e.items() if k != "provider"} for e in c[start:end]], "has_more": start > 0, "next_cursor": str(start) if start > 0 else None})
        m = re.fullmatch(r"/api/v1/runs/([a-f0-9]+)(/events)?", p)
        if m and m.group(1) in runs:
            run = runs[m.group(1)]
            if not m.group(2): return self.send(200, self.snap(run))
            after = int(dict(x.split("=") for x in q.split("&"))["after"])
            self.send_response(200); self.send_header("Content-Type", "text/event-stream"); self.send_header("Connection", "close"); self.end_headers()
            sent = after
            try:
                while True:
                    while sent < len(run["events"]):
                        e = run["events"][sent]; sent += 1
                        self.wfile.write(f"id: {e['sequence']}\ndata: {json.dumps(e)}\n\n".encode()); self.wfile.flush()
                        if "status" in e: return
                    time.sleep(.05)
            except OSError: return
        self.send(404, {"error": "not_found"})
    def do_POST(self):
        if not self.auth(): return
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
        if self.path == "/api/v1/runs":
            run = {"id": uuid.uuid4().hex, "status": "running", "events": [], "cancel": False, "provider": body["provider"], "prompt": body["prompt"], "conv": body["conversation_id"], "body": body}
            runs[run["id"]] = run; self.__class__.last = body
            threading.Thread(target=work, args=(run,), daemon=True).start()
            return self.send(202, self.snap(run))
        m = re.fullmatch(r"/api/v1/runs/([a-f0-9]+)/cancel", self.path)
        if m and m.group(1) in runs:
            runs[m.group(1)]["cancel"] = True; time.sleep(.3); return self.send(200, self.snap(runs[m.group(1)]))
        self.send(404, {"error": "not_found"})
    def do_DELETE(self): self.send(404, {"error": "not_found"})
ThreadingHTTPServer(("127.0.0.1", int(sys.argv[1])), H).serve_forever()
