# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""A run-scoped loopback meter for a trusted local vLLM server."""
from contextlib import contextmanager
import gzip
import hashlib
import http.client
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import threading
import time
from urllib.parse import urlsplit


ROUTES = {"/v1/messages", "/v1/responses", "/v1/chat/completions"}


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


def inspect(events):
    """Return final server counters and fully assembled tool calls, including SSE fragments."""
    usage, calls = {}, {}
    for e in events:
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
        if len(meter.records) >= 6 or meter.blocked:
            return self.send_error(400)
        record = {"route": path}
        meter.records.append(record)
        conn = http.client.HTTPConnection(meter.host, meter.port, timeout=60)
        try:
            body = self.rfile.read(int(self.headers["Content-Length"]))
            if self.headers.get("Content-Encoding") == "gzip":
                body = gzip.decompress(body)
            msg = json.loads(body)
            record["tools"] = len(msg.get("tools") or [])
            digest = hashlib.sha256(body).digest()
            if digest in meter.seen:
                record["repeat"] = True
            meter.seen.add(digest)
            if path == "/v1/chat/completions" and msg.get("stream"):
                msg.setdefault("stream_options", {})["include_usage"] = True
            limit = "max_output_tokens" if path == "/v1/responses" else "max_tokens"
            msg[limit] = min(msg.get(limit) or 2048, 2048)
            start = time.monotonic()
            conn.request("POST", path, json.dumps(msg), {"Content-Type": "application/json"})
            res = conn.getresponse()
            record["http"] = res.status
            chunks, events = [], []
            for line in res:
                chunks.append(line)
                if line.startswith(b"data:") and line[5:].strip() != b"[DONE]":
                    event = json.loads(line[5:])
                    if "first_delta_ms" not in record and is_delta(event):
                        record["first_delta_ms"] = elapsed(start)
                        record["since_start_ms"] = elapsed(meter.start)
                    events.append(event)
            raw = b"".join(chunks)
            record["elapsed_ms"] = elapsed(start)
            if res.status == 200:
                if not events:
                    events = [json.loads(raw)]
                usage, calls = inspect(events)
                record["usage"] = usage
                record["calls"] = len(calls)
                if calls and (len(calls) != 1 or meter.called or not valid_call(
                        *calls[0], meter.command, meter.work)):
                    raise ValueError("unexpected tool call")
                if calls:
                    meter.called = True
                if meter.evidence and contains(msg, meter.evidence):
                    record["evidence"] = True
            self.send_response(res.status)
            self.send_header("Content-Type", res.getheader("Content-Type", "application/json"))
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            try:
                self.wfile.write(raw)
            except (BrokenPipeError, ConnectionResetError):
                # Background inference can outlive the native client.
                record["disconnected"] = True
        except (ValueError, KeyError, TypeError, OSError, http.client.HTTPException) as exc:
            meter.blocked = True
            record["blocked"] = type(exc).__name__
            self.send_error(400, "Benchmark request failed validation")
        finally:
            conn.close()


@contextmanager
def meter(endpoint, command, work, evidence):
    url = urlsplit(endpoint)
    with ThreadingHTTPServer(("127.0.0.1", 0), Meter) as server:
        server.daemon_threads = False  # join any outstanding background requests
        server.host, server.port = url.hostname, url.port
        server.seen = set()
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
    if totals and all(delta.get(k) == v for k, v in totals.items()):
        return delta.get("cache")
    return None
