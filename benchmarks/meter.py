# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""A run-scoped loopback meter for a trusted local vLLM server."""
from contextlib import contextmanager
import hashlib
import http.client
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import re
import threading
import time
from urllib.parse import urlsplit
import zlib


ROUTES = {"/v1/messages", "/v1/responses", "/v1/chat/completions"}
MAX_BODY = 32 << 20
LIMIT_KEYS = {"/v1/responses": ("max_output_tokens",),
              "/v1/chat/completions": ("max_tokens", "max_completion_tokens")}
SAFE_REASON = re.compile(r"[A-Za-z0-9_.-]{1,64}\Z")


def unzip(data):
    """Decode one complete gzip member within MAX_BODY, or raise ValueError."""
    inflater = zlib.decompressobj(16 + zlib.MAX_WBITS)
    out = inflater.decompress(data, MAX_BODY + 1)
    if len(out) > MAX_BODY or inflater.unconsumed_tail or not inflater.eof or inflater.unused_data:
        raise ValueError("invalid compressed body")
    return out


def clamp(value, limit):
    return min(value, limit) if type(value) is int and value > 0 else limit


def elapsed(start):
    return round(1000 * (time.monotonic() - start))


def is_delta(event):
    kind = event.get("type", "")
    if kind == "content_block_start":
        return event["content_block"].get("type") == "tool_use"
    if kind == "response.output_item.added":
        return event["item"].get("type") == "function_call"
    if kind.endswith(".delta") or kind == "content_block_delta":
        return bool(event.get("delta"))
    return any(any(v for k, v in c.get("delta", {}).items() if k != "role")
               for c in event.get("choices", []))


def whole_calls(e):
    """Tool calls in a complete (non-stream) response object."""
    found = []
    blocks = e.get("content") if e.get("type") == "message" else None
    for block in blocks or ():
        if block["type"] == "tool_use":
            found.append([block["name"], json.dumps(block["input"])])
    for item in e.get("output") or ():
        if item["type"] == "function_call":
            found.append([item["name"], item["arguments"]])
        elif item["type"] not in ("message", "reasoning"):
            raise ValueError("unexpected Responses item")
    for choice in e.get("choices") or ():
        message = choice.get("message") or {}
        for call in message.get("tool_calls") or ():
            found.append([call["function"]["name"], call["function"]["arguments"]])
        if message.get("function_call"):
            found.append([message["function_call"]["name"], message["function_call"]["arguments"]])
    return found


def finish_reason(events):
    """The vendor's stop reason when reported; never any generated text."""
    reason = None
    for e in events:
        kind = e.get("type", "")
        found = [e.get("stop_reason"), (e.get("delta") or {}).get("stop_reason")
                 if kind == "message_delta" else None]
        for choice in e.get("choices") or ():
            found.append(choice.get("finish_reason"))
        for record in (e.get("response"), e if e.get("object") == "response" else None):
            if isinstance(record, dict):
                details = record.get("incomplete_details") or {}
                found.append(details.get("reason") or (
                    record.get("status") not in ("in_progress", "queued") and record.get("status")))
        for value in found:
            if isinstance(value, str) and SAFE_REASON.match(value):
                reason = value
    return reason


def inspect(events):
    """Return final server counters and fully assembled tool calls, including SSE fragments."""
    usage, calls = {}, {}
    for e in events:
        for number, call in enumerate(whole_calls(e)):
            calls[("whole", len(calls), number)] = call
        kind = e.get("type")
        for record in (e.get("message", {}), e.get("response", {}), e):
            usage.update(record.get("usage") or {})
        if kind == "content_block_start":
            block = e["content_block"]
            if block["type"] == "tool_use":
                calls[e["index"]] = [block["name"], ""]
        if kind == "content_block_delta" and e["delta"]["type"] == "input_json_delta":
            calls[e["index"]][1] += e["delta"]["partial_json"]
        if kind == "response.output_item.done":
            item = e["item"]
            if item["type"] == "function_call":
                calls[e["output_index"]] = [item["name"], item["arguments"]]
            elif item["type"] not in ("message", "reasoning"):
                raise ValueError("unexpected Responses item")
        for choice in e.get("choices", []):
            for call in choice.get("delta", {}).get("tool_calls") or []:
                fn = call["function"]
                pair = calls.setdefault(call["index"], ["", ""])
                pair[0] += fn.get("name") or ""
                pair[1] += fn.get("arguments") or ""
    return usage, list(calls.values())


def valid_call(name, arguments, command, work):
    if command and name == "run_command":
        data = json.loads(arguments)
        allowed = {"CommandLine", "WaitMsBeforeAsync", "toolSummary", "IsDaemon",
                   "NotificationTimeoutSeconds"}
        wait = data.get("WaitMsBeforeAsync")
        return (data.keys() <= allowed and data.get("CommandLine") == command
                and data.get("IsDaemon", False) is False
                and type(wait) is int and 500 <= wait <= 10000
                and isinstance(data.get("toolSummary"), str)
                and type(data.get("NotificationTimeoutSeconds", 0)) is int)
    if not command or name not in ("Bash", "exec_command", "shell_command",
                                   "run_terminal_command", "run_terminal_cmd"):
        return False
    data = json.loads(arguments)
    return (data.get("command", data.get("cmd")) == command
            and not ({"command", "cmd"} <= data.keys())
            and all(data.get(k) in (None, "", ".", str(work)) for k in ("cwd", "workdir"))
            and data.get("shell") in (None, "bash", "/bin/bash")
            and not data.get("run_in_background"))


def contains(value, needle):
    if isinstance(value, dict):
        return any(contains(v, needle) for v in value.values())
    if isinstance(value, list):
        return any(contains(v, needle) for v in value)
    return isinstance(value, str) and needle in value


class Meter(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def do_POST(self):
        path = urlsplit(self.path).path
        if path not in ROUTES:
            return self.send_error(404)
        meter = self.server
        with meter.lock:
            if len(meter.records) >= 6 or meter.blocked:
                return self.send_error(400)
            record = {"route": path}
            meter.records.append(record)
        conn = http.client.HTTPConnection(meter.host, meter.port, timeout=60)
        try:
            size = int(self.headers["Content-Length"])
            if not 0 <= size <= MAX_BODY:
                raise ValueError("request size")
            body = self.rfile.read(size)
            encoding = (self.headers.get("Content-Encoding") or "identity").lower()
            if encoding == "gzip":
                body = unzip(body)
            elif encoding != "identity":
                raise ValueError("request encoding")
            msg = json.loads(body)
            record["tools"] = len(msg.get("tools") or [])
            if record["tools"]:
                schemas = json.dumps(msg["tools"], ensure_ascii=False, separators=(",", ":"))
                record["tool_bytes"] = len(schemas.encode("utf-8"))
            digest = hashlib.sha256(body).digest()
            with meter.lock:
                if digest in meter.seen:
                    record["repeat"] = True
                meter.seen.add(digest)
            if path == "/v1/chat/completions" and msg.get("stream"):
                msg.setdefault("stream_options", {})["include_usage"] = True
            names = LIMIT_KEYS.get(path, ("max_tokens",))
            for name in [n for n in names if n in msg] or names[:1]:
                msg[name] = clamp(msg.get(name), meter.limit)
            start = time.monotonic()
            conn.request("POST", path, json.dumps(msg), {"Content-Type": "application/json"})
            res = conn.getresponse()
            record["http"] = res.status
            packed = (res.getheader("Content-Encoding") or "identity").lower()
            if packed not in ("identity", "gzip"):
                raise ValueError("response encoding")
            chunks, events = [], []
            if packed == "gzip":
                raw = res.read()
                lines = unzip(raw).splitlines(True) if res.status == 200 else ()
            else:
                lines = res
            for line in lines:
                if packed == "identity":
                    chunks.append(line)
                if line.startswith(b"data:") and line[5:].strip() != b"[DONE]":
                    event = json.loads(line[5:])
                    if "first_delta_ms" not in record and is_delta(event):
                        record["first_delta_ms"] = elapsed(start)
                        record["since_start_ms"] = elapsed(meter.start)
                    events.append(event)
            if packed == "identity":
                raw = b"".join(chunks)
            record["elapsed_ms"] = elapsed(start)
            if res.status == 200:
                if not events:
                    events = [json.loads(unzip(raw) if packed == "gzip" else raw)]
                usage, calls = inspect(events)
                record["usage"] = usage
                record["calls"] = len(calls)
                reason = finish_reason(events)
                if reason:
                    record["finish_reason"] = reason
                valid = len(calls) == 1 and valid_call(*calls[0], meter.command, meter.work)
                with meter.lock:
                    if calls and (not valid or meter.called):
                        raise ValueError("unexpected tool call")
                    meter.called = meter.called or bool(calls)
                if meter.evidence and contains(msg, meter.evidence):
                    record["evidence"] = True
            self.send_response(res.status)
            self.send_header("Content-Type", res.getheader("Content-Type", "application/json"))
            if packed == "gzip":
                self.send_header("Content-Encoding", "gzip")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            try:
                self.wfile.write(raw)
            except (BrokenPipeError, ConnectionResetError):
                # Background inference can outlive the native client.
                record["disconnected"] = True
        except Exception as exc:
            with meter.lock:
                meter.blocked = True
            record["blocked"] = type(exc).__name__
            self.send_error(400, "Benchmark request failed validation")
        finally:
            conn.close()


@contextmanager
def meter(endpoint, command, work, evidence, limit=2048):
    if type(limit) is not int or limit < 1:
        raise ValueError("limit must be a positive integer")
    url = urlsplit(endpoint)
    with ThreadingHTTPServer(("127.0.0.1", 0), Meter) as server:
        server.daemon_threads = False  # join any outstanding background requests
        server.host, server.port = url.hostname, url.port
        server.seen, server.lock, server.limit = set(), threading.Lock(), limit
        server.records, server.called, server.blocked = [], False, False
        server.command, server.work, server.evidence = command, work, evidence
        server.url = f"http://127.0.0.1:{server.server_port}"
        server.start = time.monotonic()
        thread = threading.Thread(target=server.serve_forever, args=(.05,), daemon=True)
        thread.start()
        try:
            yield server
        finally:
            server.shutdown()
            thread.join()


def counters(endpoint):
    """Use host-wide deltas only when reconciled against this run's request usage."""
    url = urlsplit(endpoint)
    conn = http.client.HTTPConnection(url.hostname, url.port, timeout=4)
    keys = dict(prompt_tokens_total="input", generation_tokens_total="output",
                prompt_tokens_cached_total="cache", request_success_total="requests")
    result = {}
    try:
        conn.request("GET", "/metrics")
        response = conn.getresponse()
        if response.status == 200:
            for raw in response:
                for key, name in keys.items():
                    if raw.startswith(f"vllm:{key}{{".encode()):
                        result[name] = result.get(name, 0) + int(float(raw.split()[-1]))
    except (OSError, ValueError, http.client.HTTPException):
        return {}
    finally:
        conn.close()
    return result


def accounting(records):
    success = [r for r in records if r.get("http") == 200]
    total = dict(input=0, output=0, requests=len(success))
    for record in success:
        u = record.get("usage", {})
        for key, fallback in (("input", "prompt_tokens"), ("output", "completion_tokens")):
            count = u.get(key + "_tokens", u.get(fallback))
            if type(count) is not int:
                return None
            total[key] += count
    return total


def reconcile(before, after, totals):
    delta = {k: after[k] - before[k] for k in before.keys() & after.keys()}
    if (totals and all(delta.get(k) == v for k, v in totals.items())
            and 0 <= delta.get("cache", -1) <= totals["input"]):
        return delta.get("cache")
    return None
