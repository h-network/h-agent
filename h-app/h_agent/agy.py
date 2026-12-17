# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
# Copyright 2026 h-network
"""Native streaming command builder and event adapter for Antigravity CLI (agy)."""

from __future__ import annotations

import copy
import json
from typing import Any

_ACTIVE_TOOL_STATES = frozenset(
    {"ACTIVE", "RUNNING", "IN_PROGRESS", "PENDING", "STARTED"}
)
_DONE_TOOL_STATES = frozenset(
    {"DONE", "COMPLETED", "ERROR", "FAILED", "CANCELED", "CANCELLED"}
)
_CANCELLED_RESULT_STATES = frozenset({"CANCELED", "CANCELLED", "INTERRUPTED"})


def command(prompt: str) -> tuple[list[str], str | None]:
    """Return native agy streaming argv (without executable) and NDJSON stdin.

    Uses ``--input-format stream-json --output-format stream-json`` so arbitrary
    prompts (dash-leading, multiline, Unicode, or large payloads) travel on
    stdin as a single JSON line rather than through argv.
    """
    if not isinstance(prompt, str):
        raise TypeError("prompt must be a str")
    argv = [
        "--disable-slash-commands",
        "--input-format",
        "stream-json",
        "--output-format",
        "stream-json",
    ]
    stdin_text = (
        json.dumps(
            {"event": "user", "message": {"content": prompt}},
            ensure_ascii=False,
            separators=(",", ":"),
        )
        + "\n"
    )
    return argv, stdin_text


def _nonempty_str(value: Any) -> str | None:
    if isinstance(value, str) and value:
        return value
    return None


def _extract_tool_name(step: dict[str, Any]) -> str | None:
    name = _nonempty_str(step.get("tool_name"))
    if name is not None:
        return name
    tool_info = step.get("tool_info")
    if isinstance(tool_info, dict):
        return _nonempty_str(tool_info.get("name"))
    return None


def _extract_call_id(step: dict[str, Any]) -> str | None:
    call_id = _nonempty_str(step.get("call_id"))
    if call_id is not None:
        return call_id
    tool_info = step.get("tool_info")
    if isinstance(tool_info, dict):
        call_id = _nonempty_str(tool_info.get("call_id"))
        if call_id is not None:
            return call_id
    step_index = step.get("step_index")
    if isinstance(step_index, int) and not isinstance(step_index, bool):
        return f"step-{step_index}"
    if isinstance(step_index, str) and step_index:
        return f"step-{step_index}"
    return None


def _make_tool_event(
    event_type: str, tool_name: str, call_id: str | None
) -> dict[str, str]:
    ev: dict[str, str] = {"type": event_type, "tool": tool_name}
    if call_id is not None:
        ev["call_id"] = call_id
    return ev


def _classify_error(norm_status: str, raw_error: Any) -> dict[str, str]:
    if norm_status == "INVALID":
        return {
            "code": "vendor_invalid_state",
            "message": "agy reported an invalid run state.",
        }
    if norm_status == "WAITING":
        return {
            "code": "vendor_waiting",
            "message": "agy stopped while waiting for input.",
        }
    if norm_status == "RUNNING":
        return {
            "code": "vendor_incomplete",
            "message": "agy exited before reaching a terminal state.",
        }
    if isinstance(raw_error, str):
        lower = raw_error.lower()
        if (
            "invalid model" in lower
            or "not recognized as a known model" in lower
            or "unsupported effort" in lower
            or "invalid effort" in lower
        ):
            return {
                "code": "invalid_model",
                "message": "agy rejected the requested model or effort.",
            }
        if (
            "authentication" in lower
            or "unauthenticated" in lower
            or "unauthorized" in lower
            or "not logged in" in lower
            or "sign in" in lower
            or "login" in lower
        ):
            return {
                "code": "auth_required",
                "message": "agy authentication is required.",
            }
        if (
            "rate limit" in lower
            or "quota" in lower
            or "resource_exhausted" in lower
            or "429" in lower
        ):
            return {
                "code": "rate_limited",
                "message": "agy request was rate limited or exceeded quota.",
            }
        if "timeout" in lower or "timed out" in lower or "deadline" in lower:
            return {
                "code": "timeout",
                "message": "agy run timed out.",
            }
        if "permission" in lower and "denied" in lower:
            return {
                "code": "permission_denied",
                "message": "agy denied a required permission.",
            }
        if "slash command" in lower or "unavailable with --input-format" in lower:
            return {
                "code": "unsupported_input",
                "message": "agy rejected an unsupported input command.",
            }
    return {
        "code": "vendor_error",
        "message": "agy run failed.",
    }


class Adapter:
    """Stateful parser for agy ``--output-format stream-json`` events."""

    def __init__(self) -> None:
        self.result: dict[str, Any] | None = None
        self._vendor_session_id: str | None = None
        self._model: str | None = None
        self._started_tools: set[str] = set()
        self._completed_tools: set[str] = set()

    def feed(self, event: dict[str, Any]) -> list[dict[str, Any]]:
        """Consume one parsed NDJSON event and return zero or more progress events."""
        if self.result is not None or not isinstance(event, dict):
            return []

        top_cid = _nonempty_str(event.get("conversation_id"))
        if top_cid is not None:
            self._vendor_session_id = top_cid

        kind = event.get("event")
        if kind == "init":
            self._handle_init(event.get("init"))
            return []
        if kind == "step_update":
            return self._handle_step_update(event.get("step_update"))
        if kind == "result":
            self.result = self._build_result(event.get("result"))
            return []
        return []

    def _handle_init(self, payload: Any) -> None:
        if not isinstance(payload, dict):
            return
        cid = _nonempty_str(payload.get("conversation_id"))
        if cid is not None:
            self._vendor_session_id = cid
        model = _nonempty_str(payload.get("model"))
        if model is not None:
            self._model = model

    def _handle_step_update(self, step: Any) -> list[dict[str, Any]]:
        if not isinstance(step, dict):
            return []

        cid = _nonempty_str(step.get("conversation_id"))
        if cid is not None:
            self._vendor_session_id = cid

        step_type = step.get("step_type")
        if step_type == "agent_response":
            delta = step.get("text_delta")
            if isinstance(delta, str) and delta:
                return [{"type": "assistant.delta", "text": delta}]
            return []

        if step_type == "tool":
            tool_name = _extract_tool_name(step)
            if tool_name is None:
                return []
            call_id = _extract_call_id(step)
            raw_state = step.get("state")
            state = raw_state.strip().upper() if isinstance(raw_state, str) else ""
            events: list[dict[str, Any]] = []
            if state in _ACTIVE_TOOL_STATES:
                if call_id is None or call_id not in self._started_tools:
                    if call_id is not None:
                        self._started_tools.add(call_id)
                    events.append(_make_tool_event("tool.started", tool_name, call_id))
            elif state in _DONE_TOOL_STATES:
                if call_id is not None and call_id not in self._started_tools:
                    self._started_tools.add(call_id)
                    events.append(_make_tool_event("tool.started", tool_name, call_id))
                if call_id is None or call_id not in self._completed_tools:
                    if call_id is not None:
                        self._completed_tools.add(call_id)
                    events.append(
                        _make_tool_event("tool.completed", tool_name, call_id)
                    )
            return events

        return []

    def _build_result(self, payload: Any) -> dict[str, Any]:
        if not isinstance(payload, dict):
            return {
                "status": "failed",
                "error": {
                    "code": "invalid_vendor_output",
                    "message": "agy emitted a malformed result payload.",
                },
            }

        raw_status = payload.get("status")
        norm_status = raw_status.strip().upper() if isinstance(raw_status, str) else ""

        vendor_session_id = (
            _nonempty_str(payload.get("conversation_id")) or self._vendor_session_id
        )
        model = _nonempty_str(payload.get("model")) or self._model

        raw_usage = payload.get("usage")
        usage = copy.deepcopy(raw_usage) if isinstance(raw_usage, dict) else None
        usage_is_incomplete = payload.get("usage_is_incomplete")

        out: dict[str, Any] = {}
        if norm_status == "SUCCESS":
            response = payload.get("response")
            if isinstance(response, str):
                out["status"] = "completed"
                out["response"] = response
            else:
                out["status"] = "failed"
                out["error"] = {
                    "code": "invalid_vendor_output",
                    "message": "agy completed without a text response.",
                }
        elif norm_status in _CANCELLED_RESULT_STATES:
            out["status"] = "cancelled"
        else:
            out["status"] = "failed"
            out["error"] = _classify_error(norm_status, payload.get("error"))

        if vendor_session_id is not None:
            out["vendor_session_id"] = vendor_session_id
        if model is not None:
            out["model"] = model
        if usage is not None:
            out["usage"] = usage
        if isinstance(usage_is_incomplete, bool):
            out["usage_is_incomplete"] = usage_is_incomplete
        return out
