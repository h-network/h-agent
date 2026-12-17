# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""One-shot Claude Code adapter: native argv and a stream-json parser.

command() builds the argv for a headless streaming run. Adapter turns the
native stream into small progress events plus one terminal result. Neither
launches a process or emits run lifecycle events; the caller owns both.
"""

import copy

# The executable is not included. The prompt travels on stdin so a leading
# dash, newlines and any Unicode reach the CLI untouched. The session is not
# persisted: continuity comes from the caller's history, not native resume.
_ARGV = [
    "-p",
    "--output-format", "stream-json",
    "--verbose",
    "--include-partial-messages",
    "--no-session-persistence",
]


def command(prompt):
    if not isinstance(prompt, str):
        raise TypeError("prompt must be a string")
    return list(_ARGV), prompt


# Generic, fixed failure text. Native result text can carry provider
# diagnostics, so it is never copied into an error.
_FAILURES = {
    "api_error": ("provider_error", "The provider returned an error."),
    "error_max_turns": ("max_turns", "The run stopped at its turn limit."),
    "error_max_budget_usd": ("budget_exceeded", "The run stopped at its budget limit."),
    "error_during_execution": ("execution_error", "The run failed during execution."),
}
_DEFAULT_FAILURE = ("vendor_error", "The Claude run failed.")
_CANCEL_MARKERS = ("abort", "cancel", "interrupt")


def _is_cancel(*values):
    return any(isinstance(v, str) and any(m in v.lower() for m in _CANCEL_MARKERS)
               for v in values)


class Adapter:
    def __init__(self):
        self.result = None
        self._tools = {}
        self._session_id = None
        self._model = None

    def feed(self, event):
        if self.result is not None or not isinstance(event, dict):
            return []
        kind = event.get("type")
        if kind == "result":
            self._finish(event)
            return []
        # Nested (subagent) traffic is not this run's conversation.
        if event.get("parent_tool_use_id") is not None:
            return []
        if kind == "system":
            if event.get("subtype") == "init":
                self._remember(event)
            return []
        if kind == "stream_event":
            return self._stream(event.get("event"))
        if kind == "assistant":
            return self._assistant(event)
        if kind == "user":
            return self._user(event)
        return []

    def _remember(self, event):
        sid = event.get("session_id")
        if isinstance(sid, str) and sid:
            self._session_id = sid
        model = event.get("model")
        if isinstance(model, str) and model and not model.startswith("<"):
            self._model = model

    @staticmethod
    def _stream(inner):
        if not isinstance(inner, dict) or inner.get("type") != "content_block_delta":
            return []
        delta = inner.get("delta")
        if isinstance(delta, dict) and delta.get("type") == "text_delta":
            text = delta.get("text")
            if isinstance(text, str) and text:
                return [{"type": "assistant.delta", "text": text}]
        return []

    def _assistant(self, event):
        # Native API failures arrive as a synthetic message holding raw
        # provider text. The terminal result reports them instead.
        if event.get("is_api_error_message") or event.get("error"):
            return []
        message = event.get("message")
        blocks = message.get("content") if isinstance(message, dict) else None
        if not isinstance(blocks, list):
            return []
        if self._model is None and isinstance(message.get("model"), str) \
                and not message["model"].startswith("<"):
            self._model = message["model"]
        out = []
        for block in blocks:
            if not isinstance(block, dict):
                continue
            if block.get("type") == "text":
                text = block.get("text")
                if isinstance(text, str) and text:
                    out.append({"type": "assistant.message", "text": text})
            elif block.get("type") == "tool_use":
                call_id, name = block.get("id"), block.get("name")
                if isinstance(call_id, str) and isinstance(name, str):
                    self._tools[call_id] = name
                    out.append({"type": "tool.started", "tool": name, "call_id": call_id})
        return out

    def _user(self, event):
        message = event.get("message")
        blocks = message.get("content") if isinstance(message, dict) else None
        if not isinstance(blocks, list):
            return []
        out = []
        for block in blocks:
            if isinstance(block, dict) and block.get("type") == "tool_result":
                call_id = block.get("tool_use_id")
                if isinstance(call_id, str):
                    done = {"type": "tool.completed", "call_id": call_id}
                    if call_id in self._tools:
                        done["tool"] = self._tools[call_id]
                    out.append(done)
        return out

    def _finish(self, event):
        subtype = event.get("subtype")
        reason = event.get("terminal_reason")
        result = {}
        if _is_cancel(subtype, reason):
            result["status"] = "cancelled"
        elif event.get("is_error") is not False or subtype != "success":
            code, message = (_FAILURES.get(reason) or _FAILURES.get(subtype)
                             or _DEFAULT_FAILURE)
            result["status"] = "failed"
            result["error"] = {"code": code, "message": message}
        elif isinstance(event.get("result"), str):
            result["status"] = "completed"
            result["response"] = event["result"]
        else:
            result["status"] = "failed"
            result["error"] = {"code": "malformed_result",
                               "message": "The Claude result was incomplete."}
        sid = event.get("session_id")
        if not (isinstance(sid, str) and sid):
            sid = self._session_id
        if sid:
            result["vendor_session_id"] = sid
        if self._model:
            result["model"] = self._model
        if isinstance(event.get("usage"), dict):
            result["usage"] = copy.deepcopy(event["usage"])
        if isinstance(event.get("usage_is_incomplete"), bool):
            result["usage_is_incomplete"] = event["usage_is_incomplete"]
        self.result = result
