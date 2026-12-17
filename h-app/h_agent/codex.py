# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
# Copyright 2026 h-network
"""Translate one Codex exec JSONL turn into h-agent progress and a result."""

_TOOLS = {
    "command_execution": "exec_command",
    "file_change": "apply_patch",
    "mcp_tool_call": "mcp_tool_call",
    "web_search": "web_search",
    "collab_tool_call": "collab_tool_call",
}


def command(prompt: str) -> tuple[list[str], str | None]:
    # Login profiles can replace the caller's PATH before a shell tool runs.
    return ["exec", "--json", "--ephemeral", "-c", "allow_login_shell=false", "-"], prompt


class Adapter:
    def __init__(self):
        self.result: dict | None = None
        self._metadata = {}
        self._answer = None

    def feed(self, event: dict) -> list[dict]:
        kind = event.get("type")
        if self.result is not None:
            # A fatal stream error may be followed by a more complete turn.failed.
            if kind == "turn.failed" and self.result["status"] == "failed":
                self._usage(event, self.result)
            return []

        if kind in ("item.started", "item.completed"):
            return self._item(kind, event.get("item"))

        if kind not in ("thread.started", "turn.started", "turn.completed",
                        "turn.failed", "error", "turn.cancelled", "turn.canceled"):
            return []
        model = event.get("model")
        if isinstance(model, str) and model:
            self._metadata["model"] = model
        if kind == "thread.started":
            thread_id = event.get("thread_id")
            if isinstance(thread_id, str) and thread_id:
                self._metadata["vendor_session_id"] = thread_id
            return []
        if kind == "turn.started":
            return []

        result = self._metadata.copy()
        self._usage(event, result)
        if kind == "turn.completed" and self._answer is not None:
            result.update(status="completed", response=self._answer)
        elif kind in ("turn.cancelled", "turn.canceled"):
            result.update(status="cancelled")
        else:
            if kind == "turn.completed":
                error = {"code": "invalid_vendor_output", "message": "Codex returned no answer."}
            else:
                error = {"code": "vendor_error", "message": "Codex failed to complete the turn."}
            result.update(status="failed", error=error)
        self.result = result
        return []

    @staticmethod
    def _usage(event, result):
        if isinstance(event.get("usage"), dict):
            result["usage"] = event["usage"]
        if isinstance(event.get("usage_is_incomplete"), bool):
            result["usage_is_incomplete"] = event["usage_is_incomplete"]

    def _item(self, kind, item):
        if not isinstance(item, dict):
            return []
        name = item.get("type")
        if name == "agent_message" and kind == "item.completed":
            text = item.get("text")
            self._answer = text if isinstance(text, str) else None
            if self._answer is not None:
                return [{"type": "assistant.message", "text": text}]
        # Codex also emits nonfatal warning items with type "error".
        call_id = item.get("id")
        if (isinstance(name, str) and name in _TOOLS
                and isinstance(call_id, str) and call_id):
            phase = "tool.started" if kind == "item.started" else "tool.completed"
            return [{"type": phase, "tool": _TOOLS[name], "call_id": call_id}]
        return []
