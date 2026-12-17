# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
# Copyright 2026 h-network
"""Grok Build one-shot adapter: native argv and streaming-json parsing.

command() builds the native argument vector (without the executable). The
caller owns the process, its exit status, missing-terminal detection and
cancellation. Adapter turns decoded streaming-json lines into progress events
and records the native terminal outcome in Adapter.result. It never emits
run lifecycle events.
"""

import copy

_COMPLETED = "end_turn"
_CANCELLED = "cancelled"
_LIMITS = frozenset({"max_tokens", "max_turn_requests"})
_TOOL_DONE = frozenset({"completed", "failed"})


def command(prompt):
    """Return (argv, stdin_text) for one streaming Grok run.

    Headless Grok ignores piped stdin, so the prompt is read from the
    stdin pseudo-file. It never appears in argv, which keeps dash-leading,
    multiline and non-ASCII text intact. Grok trims surrounding whitespace.
    """
    if not isinstance(prompt, str):
        raise TypeError("prompt must be a string")
    if not prompt.strip():
        raise ValueError("prompt is empty")
    argv = ["--prompt-file", "/dev/stdin", "--output-format", "streaming-json"]
    return argv, prompt


def _failure(code, message):
    return {"code": code, "message": message}


class Adapter:
    """Incremental parser for Grok `--output-format streaming-json`."""

    def __init__(self):
        self.result = None
        self._segment = ""      # text of the model response in progress
        self._candidate = ""    # last closed response not followed by a tool
        self._tools = {}        # call_id -> [tool name or None, done]

    def feed(self, event):
        if not isinstance(event, dict):
            return []
        kind = event.get("type")
        if self.result is not None:
            # A failed run may still receive the native end line, which can
            # carry spend fields. Status never changes after the terminal.
            if kind == "end" and self.result["status"] == "failed":
                self._enrich(event)
            return []
        if kind == "text":
            data = event.get("data")
            if isinstance(data, str) and data:
                self._segment += data
                return [{"type": "assistant.delta", "text": data}]
        elif kind == "usage":
            if self._segment:
                self._candidate, self._segment = self._segment, ""
        elif kind == "tool_call":
            return self._tool_call(event)
        elif kind == "tool_call_update":
            return self._tool_update(event)
        elif kind == "end":
            return self._end(event)
        elif kind == "error":
            self._error(event)
        return []

    def _tool_call(self, event):
        call_id = event.get("toolCallId")
        if not isinstance(call_id, str) or not call_id:
            return []
        # Text before a tool call is commentary, not the final answer.
        self._segment = self._candidate = ""
        out = []
        entry = self._tools.get(call_id)
        name = event.get("toolName")
        if entry is None:
            entry = self._tools[call_id] = [name if isinstance(name, str) and name else None, False]
            out.append(self._tool_event("tool.started", call_id, entry[0]))
        elif entry[0] is None and isinstance(name, str) and name:
            entry[0] = name
        if event.get("status") in _TOOL_DONE and not entry[1]:
            entry[1] = True
            out.append(self._tool_event("tool.completed", call_id, entry[0]))
        return out

    def _tool_update(self, event):
        call_id = event.get("toolCallId")
        entry = self._tools.get(call_id) if isinstance(call_id, str) else None
        if entry is None or entry[1] or event.get("status") not in _TOOL_DONE:
            return []
        entry[1] = True
        return [self._tool_event("tool.completed", call_id, entry[0])]

    @staticmethod
    def _tool_event(kind, call_id, name):
        out = {"type": kind, "call_id": call_id}
        if name:
            out["tool"] = name
        return out

    def _end(self, event):
        reason = event.get("stopReason")
        result = {}
        if reason == _COMPLETED:
            response = self._segment or self._candidate
            result = {"status": "completed", "response": response}
        elif reason == _CANCELLED:
            result = {"status": "cancelled"}
        elif reason == "refusal":
            result = {"status": "failed", "error": _failure("refused", "Grok declined to answer.")}
        elif reason in _LIMITS:
            result = {"status": "failed", "error": _failure("limit_reached", "Grok reached a usage or turn limit.")}
        else:
            result = {"status": "failed", "error": _failure("vendor_error", "Grok ended without a usable result.")}
        self.result = result
        self._enrich(event)
        if result["status"] == "completed" and result["response"]:
            return [{"type": "assistant.message", "text": result["response"]}]
        return []

    def _error(self, event):
        self.result = {"status": "failed", "error": _failure("vendor_error", "Grok reported an error.")}
        self._enrich(event)

    def _enrich(self, event):
        """Copy identity and raw usage from a native terminal line."""
        result = dict(self.result)
        session = event.get("sessionId")
        if "vendor_session_id" not in result and isinstance(session, str) and session:
            result["vendor_session_id"] = session
        models = event.get("modelUsage")
        if "model" not in result and isinstance(models, dict) and len(models) == 1:
            (name,) = models
            if isinstance(name, str) and name:
                result["model"] = name
        usage = event.get("usage")
        if "usage" not in result and isinstance(usage, dict):
            result["usage"] = copy.deepcopy(usage)
        if "usage_is_incomplete" not in result and isinstance(event.get("usage_is_incomplete"), bool):
            result["usage_is_incomplete"] = event["usage_is_incomplete"]
        self.result = result
