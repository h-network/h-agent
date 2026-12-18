# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
# Copyright 2026 h-network
"""Benchmark-only loopback Gemini-to-OpenAI chat transport for agy.

This module is strictly for controlled local benchmark comparisons against a
loopback ``benchmarks.meter`` instance. It does not execute any tools, does
not claim direct vendor support for OpenAI-compatible endpoints, and refuses
any non-loopback target URL.
"""

from __future__ import annotations

from collections import defaultdict, deque
from contextlib import contextmanager
import http.client
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import re
import threading
from typing import Any
from urllib.parse import parse_qs, urlsplit

MAX_BODY = 32 << 20
_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
_GEMINI_GENERATE_RE = re.compile(
    r"^/v1(?:beta|alpha)?/models/[^/:]+:(streamGenerateContent|generateContent)$"
)
_FINISH_REASON_MAP = {
    "stop": "STOP",
    "tool_calls": "STOP",
    "function_call": "STOP",
    "length": "MAX_TOKENS",
    "content_filter": "SAFETY",
}


def _validate_loopback_url(meter_url: str) -> tuple[str, int]:
    if not isinstance(meter_url, str) or not meter_url:
        raise ValueError("meter_url must be a non-empty loopback http:// URL")
    parsed = urlsplit(meter_url)
    if (
        parsed.scheme != "http"
        or parsed.hostname not in _LOOPBACK_HOSTS
        or parsed.port is None
        or parsed.username is not None
        or parsed.password is not None
        or parsed.path not in ("", "/")
        or parsed.query
        or parsed.fragment
    ):
        raise ValueError("meter_url must be a plain loopback http://host:port URL")
    return parsed.hostname, parsed.port


def _normalize_schema(value: Any) -> Any:
    """Convert Gemini uppercase JSON Schema types (OBJECT, STRING, ...) to lowercase."""
    if isinstance(value, dict):
        out: dict[str, Any] = {}
        for key, item in value.items():
            if key == "type" and isinstance(item, str):
                out[key] = item.lower()
            else:
                out[key] = _normalize_schema(item)
        return out
    if isinstance(value, list):
        return [_normalize_schema(item) for item in value]
    return value


def _serialize_tool_response(response: Any) -> str:
    if isinstance(response, str):
        return response
    if (
        isinstance(response, dict)
        and set(response.keys()) == {"output"}
        and isinstance(response["output"], str)
    ):
        return response["output"]
    return json.dumps(response if response is not None else {}, ensure_ascii=False)


def gemini_to_openai_request(
    payload: dict[str, Any], model: str, *, stream: bool
) -> dict[str, Any]:
    """Translate a Gemini generateContent request body to OpenAI chat completions."""
    messages: list[dict[str, Any]] = []

    sys_inst = payload.get("systemInstruction")
    if isinstance(sys_inst, dict):
        sys_parts = [
            p["text"]
            for p in sys_inst.get("parts") or ()
            if isinstance(p, dict) and isinstance(p.get("text"), str) and p["text"]
        ]
        if sys_parts:
            messages.append({"role": "system", "content": "\n".join(sys_parts)})

    pending_ids: dict[str, deque[str]] = defaultdict(deque)
    call_seq = 0

    for item in payload.get("contents") or ():
        if not isinstance(item, dict):
            continue
        role = item.get("role", "user")
        parts = item.get("parts") or ()

        if role == "model":
            text_chunks: list[str] = []
            tool_calls: list[dict[str, Any]] = []
            tool_responses: list[dict[str, Any]] = []
            for part in parts:
                if not isinstance(part, dict):
                    continue
                if isinstance(part.get("text"), str) and not part.get("thought"):
                    text_chunks.append(part["text"])
                elif isinstance(part.get("functionCall"), dict):
                    fc = part["functionCall"]
                    fn_name = fc.get("name", "")
                    call_id = fc.get("id")
                    if not isinstance(call_id, str) or not call_id:
                        call_seq += 1
                        call_id = f"call_{call_seq}"
                    pending_ids[fn_name].append(call_id)
                    args = fc.get("args")
                    args_json = json.dumps(
                        args if isinstance(args, dict) else {},
                        ensure_ascii=False,
                        separators=(",", ":"),
                    )
                    tool_calls.append(
                        {
                            "id": call_id,
                            "type": "function",
                            "function": {"name": fn_name, "arguments": args_json},
                        }
                    )
                elif isinstance(part.get("functionResponse"), dict):
                    # agy emits functionResponse parts under role="model".
                    fr = part["functionResponse"]
                    fn_name = fr.get("name", "")
                    call_id = fr.get("id")
                    if not isinstance(call_id, str) or not call_id:
                        if pending_ids[fn_name]:
                            call_id = pending_ids[fn_name].popleft()
                        else:
                            call_seq += 1
                            call_id = f"call_{call_seq}"
                    tool_responses.append(
                        {
                            "role": "tool",
                            "tool_call_id": call_id,
                            "name": fn_name,
                            "content": _serialize_tool_response(fr.get("response")),
                        }
                    )
            if text_chunks or tool_calls or not tool_responses:
                msg: dict[str, Any] = {
                    "role": "assistant",
                    "content": "".join(text_chunks) if text_chunks else (None if tool_calls else ""),
                }
                if tool_calls:
                    msg["tool_calls"] = tool_calls
                messages.append(msg)
            messages.extend(tool_responses)
        else:
            text_chunks = []
            for part in parts:
                if not isinstance(part, dict):
                    continue
                if isinstance(part.get("functionResponse"), dict):
                    fr = part["functionResponse"]
                    fn_name = fr.get("name", "")
                    call_id = fr.get("id")
                    if not isinstance(call_id, str) or not call_id:
                        if pending_ids[fn_name]:
                            call_id = pending_ids[fn_name].popleft()
                        else:
                            call_seq += 1
                            call_id = f"call_{call_seq}"
                    messages.append(
                        {
                            "role": "tool",
                            "tool_call_id": call_id,
                            "name": fn_name,
                            "content": _serialize_tool_response(fr.get("response")),
                        }
                    )
                elif isinstance(part.get("text"), str):
                    text_chunks.append(part["text"])
            if text_chunks:
                messages.append({"role": "user", "content": "\n".join(text_chunks)})

    openai_req: dict[str, Any] = {
        "model": model,
        "messages": messages,
        "stream": bool(stream),
    }
    if stream:
        openai_req["stream_options"] = {"include_usage": True}

    openai_tools: list[dict[str, Any]] = []
    for group in payload.get("tools") or ():
        if not isinstance(group, dict):
            continue
        for fd in group.get("functionDeclarations") or ():
            if not isinstance(fd, dict) or not isinstance(fd.get("name"), str):
                continue
            fn_def: dict[str, Any] = {"name": fd["name"]}
            if isinstance(fd.get("description"), str):
                fn_def["description"] = fd["description"]
            params = fd.get("parameters")
            if isinstance(params, dict):
                fn_def["parameters"] = _normalize_schema(params)
            else:
                fn_def["parameters"] = {"type": "object", "properties": {}}
            openai_tools.append({"type": "function", "function": fn_def})
    if openai_tools:
        openai_req["tools"] = openai_tools

    gen_cfg = payload.get("generationConfig")
    if isinstance(gen_cfg, dict):
        max_out = gen_cfg.get("maxOutputTokens")
        if type(max_out) is int and max_out > 0:
            openai_req["max_tokens"] = max_out
        temp = gen_cfg.get("temperature")
        if isinstance(temp, (int, float)) and not isinstance(temp, bool):
            openai_req["temperature"] = temp
        top_p = gen_cfg.get("topP")
        if isinstance(top_p, (int, float)) and not isinstance(top_p, bool):
            openai_req["top_p"] = top_p
        stop = gen_cfg.get("stopSequences")
        if isinstance(stop, list) and all(isinstance(s, str) for s in stop) and stop:
            openai_req["stop"] = stop

    return openai_req


def openai_usage_to_gemini(usage: dict[str, Any] | None) -> dict[str, int] | None:
    """Translate OpenAI chat completion usage counters to Gemini usageMetadata."""
    if not isinstance(usage, dict) or not usage:
        return None
    out: dict[str, int] = {}
    prompt = usage.get("prompt_tokens")
    completion = usage.get("completion_tokens")
    total = usage.get("total_tokens")
    if type(prompt) is int:
        out["promptTokenCount"] = prompt
    if type(completion) is int:
        out["candidatesTokenCount"] = completion
    if type(total) is int:
        out["totalTokenCount"] = total
    elif type(prompt) is int and type(completion) is int:
        out["totalTokenCount"] = prompt + completion
    prompt_details = usage.get("prompt_tokens_details")
    if isinstance(prompt_details, dict) and type(prompt_details.get("cached_tokens")) is int:
        out["cachedContentTokenCount"] = prompt_details["cached_tokens"]
    comp_details = usage.get("completion_tokens_details")
    # vLLM includes reasoning in completion_tokens. agy adds thoughts to
    # candidates when computing output_tokens, so give it disjoint counts.
    reasoning = comp_details.get("reasoning_tokens") if isinstance(comp_details, dict) else None
    if type(reasoning) is int and type(completion) is int and 0 <= reasoning <= completion:
        out["thoughtsTokenCount"] = reasoning
        out["candidatesTokenCount"] = completion - reasoning
    return out or None


def _parse_tool_args(raw_args: str) -> dict[str, Any]:
    if not raw_args:
        return {}
    try:
        parsed = json.loads(raw_args)
    except json.JSONDecodeError:
        return {}
    return parsed if isinstance(parsed, dict) else {}


def _build_gemini_parts(
    text: str | None, tool_calls: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    parts: list[dict[str, Any]] = []
    if text:
        parts.append({"text": text})
    for tc in tool_calls:
        fn = tc.get("function") or {}
        fc: dict[str, Any] = {
            "name": fn.get("name", ""),
            "args": _parse_tool_args(fn.get("arguments", "")),
        }
        if isinstance(tc.get("id"), str) and tc["id"]:
            fc["id"] = tc["id"]
        parts.append({"functionCall": fc})
    return parts


def openai_response_to_gemini_chunks(
    raw_body: bytes, content_type: str
) -> list[dict[str, Any]]:
    """Translate an OpenAI JSON or SSE chat completion payload into Gemini chunks."""
    if "text/event-stream" in content_type.lower() or raw_body.lstrip().startswith(b"data:"):
        chunks: list[dict[str, Any]] = []
        assembled_calls: dict[int, dict[str, Any]] = {}
        finish_reason: str | None = None
        usage_meta: dict[str, int] | None = None

        for raw_line in raw_body.splitlines():
            if not raw_line.startswith(b"data:"):
                continue
            payload = raw_line[5:].strip()
            if not payload or payload == b"[DONE]":
                continue
            event = json.loads(payload)
            if event.get("usage"):
                usage_meta = openai_usage_to_gemini(event["usage"])
            for choice in event.get("choices") or ():
                delta = choice.get("delta") or {}
                if isinstance(delta.get("content"), str) and delta["content"]:
                    chunks.append(
                        {
                            "candidates": [
                                {
                                    "content": {
                                        "role": "model",
                                        "parts": [{"text": delta["content"]}],
                                    },
                                    "index": 0,
                                }
                            ]
                        }
                    )
                for tc in delta.get("tool_calls") or ():
                    idx = tc.get("index", 0)
                    slot = assembled_calls.setdefault(
                        idx, {"id": "", "function": {"name": "", "arguments": ""}}
                    )
                    if isinstance(tc.get("id"), str) and tc["id"]:
                        slot["id"] = tc["id"]
                    fn = tc.get("function") or {}
                    if isinstance(fn.get("name"), str):
                        slot["function"]["name"] += fn["name"]
                    if isinstance(fn.get("arguments"), str):
                        slot["function"]["arguments"] += fn["arguments"]
                if isinstance(choice.get("finish_reason"), str) and choice["finish_reason"]:
                    finish_reason = _FINISH_REASON_MAP.get(choice["finish_reason"], "STOP")

        final_parts = _build_gemini_parts(
            None, [assembled_calls[k] for k in sorted(assembled_calls)]
        )
        final_cand: dict[str, Any] = {
            "content": {"role": "model", "parts": final_parts},
            "finishReason": finish_reason or "STOP",
            "index": 0,
        }
        final_chunk: dict[str, Any] = {"candidates": [final_cand]}
        if usage_meta:
            final_chunk["usageMetadata"] = usage_meta
        chunks.append(final_chunk)
        return chunks

    data = json.loads(raw_body)
    choice = (data.get("choices") or [{}])[0]
    message = choice.get("message") or {}
    parts = _build_gemini_parts(
        message.get("content") if isinstance(message.get("content"), str) else None,
        list(message.get("tool_calls") or ()),
    )
    reason = _FINISH_REASON_MAP.get(choice.get("finish_reason") or "", "STOP")
    chunk: dict[str, Any] = {
        "candidates": [
            {
                "content": {"role": "model", "parts": parts},
                "finishReason": reason,
                "index": 0,
            }
        ]
    }
    usage_meta = openai_usage_to_gemini(data.get("usage"))
    if usage_meta:
        chunk["usageMetadata"] = usage_meta
    return [chunk]


class _GatewayHandler(BaseHTTPRequestHandler):
    def log_message(self, *args: object) -> None:
        pass

    def _send_json(self, status: int, obj: dict[str, Any]) -> None:
        body = json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _send_gemini_error(self, status: int, message: str) -> None:
        self._send_json(
            status,
            {"error": {"code": status, "message": message, "status": "INVALID_ARGUMENT"}},
        )

    def do_GET(self) -> None:
        # Auxiliary model discovery calls are not forwarded to the meter.
        self._send_gemini_error(404, "not found")

    def do_POST(self) -> None:
        parsed = urlsplit(self.path)
        match = _GEMINI_GENERATE_RE.match(parsed.path)
        if not match:
            self._send_gemini_error(404, "unsupported route")
            return
        action = match.group(1)
        is_sse = (
            action == "streamGenerateContent"
            and parse_qs(parsed.query).get("alt", [""])[0] == "sse"
        )
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if not 0 <= length <= MAX_BODY:
                raise ValueError("invalid request size")
            raw = self.rfile.read(length)
            payload = json.loads(raw)
            if not isinstance(payload, dict):
                raise ValueError("expected JSON object")
        except (ValueError, json.JSONDecodeError):
            self._send_gemini_error(400, "invalid Gemini request")
            return

        openai_req = gemini_to_openai_request(
            payload, self.server.model, stream=(action == "streamGenerateContent")
        )
        req_bytes = json.dumps(openai_req, ensure_ascii=False, separators=(",", ":")).encode(
            "utf-8"
        )

        # Forward ONLY to the validated loopback meter_url/v1/chat/completions.
        conn = http.client.HTTPConnection(
            self.server.meter_host, self.server.meter_port, timeout=60
        )
        try:
            conn.request(
                "POST",
                "/v1/chat/completions",
                req_bytes,
                {"Content-Type": "application/json"},
            )
            res = conn.getresponse()
            res_body = res.read(MAX_BODY + 1)
            res_status = res.status
            res_ctype = res.getheader("Content-Type", "application/json")
        except (OSError, http.client.HTTPException):
            self._send_gemini_error(502, "upstream loopback meter unavailable")
            return
        finally:
            conn.close()

        if len(res_body) > MAX_BODY:
            self._send_gemini_error(502, "upstream response too large")
            return
        if res_status != 200:
            self._send_gemini_error(
                res_status, f"meter rejected request (HTTP {res_status})"
            )
            return

        try:
            chunks = openai_response_to_gemini_chunks(res_body, res_ctype)
        except (ValueError, json.JSONDecodeError):
            self._send_gemini_error(502, "invalid upstream response")
            return

        if is_sse:
            sse_bytes = b"".join(
                b"data: "
                + json.dumps(chunk, ensure_ascii=False, separators=(",", ":")).encode(
                    "utf-8"
                )
                + b"\n\n"
                for chunk in chunks
            )
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Content-Length", str(len(sse_bytes)))
            self.end_headers()
            self.wfile.write(sse_bytes)
        else:
            self._send_json(200, chunks[-1])


@contextmanager
def gateway(meter_url: str, model: str):
    """Run an ephemeral loopback Gemini-to-OpenAI gateway forwarding to meter_url.

    Yields a dict of environment overrides suitable for a clean agy HOME.
    """
    host, port = _validate_loopback_url(meter_url)
    if not isinstance(model, str) or not model.strip():
        raise ValueError("model must be a non-empty string")

    with ThreadingHTTPServer(("127.0.0.1", 0), _GatewayHandler) as server:
        server.meter_host = host
        server.meter_port = port
        server.model = model
        thread = threading.Thread(
            target=server.serve_forever, args=(0.05,), daemon=True
        )
        thread.start()
        url = f"http://127.0.0.1:{server.server_port}"
        try:
            yield {
                "AGY_LLM_GATEWAY_URL": url,
                "AGY_LLM_GATEWAY_API_KEY": "agy-lab-loopback-key",
                "GEMINI_API_KEY": "agy-lab-loopback-key",
                "GOOGLE_GEMINI_BASE_URL": url,
            }
        finally:
            server.shutdown()
            thread.join()
