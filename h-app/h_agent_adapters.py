# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Native stream parsers for h-agent run --json and --stream.

Each adapter names the native output options it needs (ARGS), wraps the
prompt for the CLI's stdin (stdin), and turns decoded JSON lines into
progress events. Adapter.result holds the native terminal outcome: status
completed with response, failed with a fixed safe error, or cancelled, plus
model, vendor_session_id and usage when the CLI reported them. Tool events
carry only names and ids, never arguments or output. Native error text is
never copied, because it can hold provider diagnostics.
"""

import copy
from hashlib import sha256
import json

METADATA = ("model", "vendor_session_id", "usage", "usage_is_incomplete", "context_tokens")
REPEAT_THRESHOLD = 3


class ToolCalls:
    """Compare consecutive distinct calls within one run. Never emit their inputs."""

    def __init__(self):
        self.started = set()
        self.reset()

    def reset(self):
        self.last = None
        self.count = 0

    def start(self, name, call_id, arguments):
        if call_id and call_id in self.started:
            return []
        event = {"type": "tool.started"}
        if call_id:
            self.started.add(call_id)
            event["call_id"] = call_id
        if name:
            event["tool"] = name
        signature = None
        if name and call_id and isinstance(arguments, (dict, list, str)):
            try:
                # Sorting ignores object key order but preserves array order.
                data = json.dumps([name, arguments], sort_keys=True, allow_nan=False,
                                  separators=(",", ":"))
                signature = sha256(data.encode()).digest()
            except (ValueError, RecursionError):
                pass  # An unreadable input breaks the streak.
        self.count = self.count + 1 if signature and signature == self.last else 1
        self.last = signature
        if self.count >= REPEAT_THRESHOLD:
            event["repeat_count"] = self.count
        return [event]


def _request_input(usage, *, agy=False):
    """Count disjoint input buckets on one response. Never use a turn total."""
    if not isinstance(usage, dict):
        return None
    fields = ("cache_read_tokens",) if agy else ("cache_read_input_tokens", "cache_creation_input_tokens")
    values = [usage.get("input_tokens"), *(usage.get(key, 0) for key in fields)]
    if any(type(n) is not int or n < 0 for n in values):
        return None
    return sum(values) or None


def _context(result, count):
    if count is not None and result["status"] == "completed" and not result.get("usage_is_incomplete"):
        result["context_tokens"] = count


def _text(value):
    return value if isinstance(value, str) and value else None


# Fixed messages for the failures a CLI identifies reliably.
RATE_LIMITED = ("rate_limited", "The provider rate-limited the request.")
AUTH_REQUIRED = ("auth_required", "The provider rejected the credentials.")
PROVIDER_ERROR = ("provider_error", "The provider reported a server error.")


def _error(code, message):
    return {"status": "failed", "error": {"code": code, "message": message}}


def _usage(source, result):
    if "usage" not in result and isinstance(source.get("usage"), dict):
        result["usage"] = copy.deepcopy(source["usage"])
    if "usage_is_incomplete" not in result and isinstance(source.get("usage_is_incomplete"), bool):
        result["usage_is_incomplete"] = source["usage_is_incomplete"]


class Claude:
    """claude -p --output-format stream-json."""

    ARGS = ["--output-format", "stream-json", "--verbose", "--include-partial-messages"]
    # Native result subtypes with a fixed message.
    FAILURES = {
        "error_max_turns": ("max_turns", "The run stopped at its turn limit."),
        "error_max_budget_usd": ("budget_exceeded", "The run stopped at its budget limit."),
        "error_during_execution": ("execution_error", "The run failed during execution."),
    }

    def __init__(self):
        self.result = None
        self._tools = {}
        self._calls = ToolCalls()
        self._done = set()
        self._session = None
        self._model = None
        self._answer_model = None
        self._input = None
        self._api_error = None  # (category, HTTP status) of the last API error line

    @staticmethod
    def stdin(prompt):
        return prompt

    def feed(self, event):
        if self.result is not None:
            return []
        kind = event.get("type")
        if kind == "result":
            self._finish(event)
            return []
        # Subagent traffic is not this run's conversation.
        if event.get("parent_tool_use_id") is not None or event.get("isSidechain"):
            return []
        if kind == "system" and event.get("subtype") == "init":
            self._session = _text(event.get("session_id")) or self._session
            model = _text(event.get("model"))
            if model and not model.startswith("<"):
                self._model = model
        elif kind == "stream_event":
            inner = event.get("event")
            delta = inner.get("delta") if isinstance(inner, dict) else None
            if (inner.get("type") == "content_block_delta" and isinstance(delta, dict)
                    and delta.get("type") == "text_delta" and _text(delta.get("text"))):
                return [{"type": "assistant.delta", "text": delta["text"]}]
        elif kind == "assistant":
            return self._assistant(event)
        elif kind == "user":
            return self._user(event)
        return []

    def _assistant(self, event):
        # An API failure arrives as a synthetic message holding provider
        # text. Only its category and HTTP status are kept, for the result.
        if event.get("is_api_error_message") or event.get("isApiErrorMessage") or event.get("error"):
            if event.get("is_api_error_message") is True:
                status = event.get("api_error_status")
                self._api_error = (event.get("error"), status if type(status) is int else None)
            return []
        message = event.get("message")
        blocks = message.get("content") if isinstance(message, dict) else None
        if not isinstance(blocks, list):
            return []
        if message.get("model") != "<synthetic>":
            self._input = _request_input(message.get("usage"))
        out = []
        for block in blocks:
            if not isinstance(block, dict):
                continue
            if block.get("type") == "text" and _text(block.get("text")):
                model = _text(message.get("model"))
                self._answer_model = model if model and not model.startswith("<") else None
                out.append({"type": "assistant.message", "text": block["text"]})
            elif block.get("type") == "tool_use":
                call_id, name = _text(block.get("id")), _text(block.get("name"))
                if call_id and name:
                    self._tools[call_id] = name
                    out.extend(self._calls.start(name, call_id, block.get("input")))
                else:
                    self._calls.reset()
        return out

    def _user(self, event):
        message = event.get("message")
        blocks = message.get("content") if isinstance(message, dict) else None
        if not isinstance(blocks, list):
            return []
        out = []
        for block in blocks:
            if not isinstance(block, dict) or block.get("type") != "tool_result":
                continue
            call_id = _text(block.get("tool_use_id"))
            if call_id and call_id not in self._done:
                self._done.add(call_id)
                done = {"type": "tool.completed", "call_id": call_id}
                if call_id in self._tools:
                    done["tool"] = self._tools[call_id]
                # is_error alone does not separate a failure from a denial.
                done["outcome"] = "success" if block.get("is_error") is False else "unknown"
                out.append(done)
        return out

    def _api_failure(self, event):
        """Classify a failed run only on Claude's own category and HTTP status."""
        if (event.get("is_error") is not True or event.get("subtype") != "success"
                or event.get("terminal_reason") != "api_error" or self._api_error is None):
            return None
        category, status = self._api_error
        final = event.get("api_error_status")
        if status is None or type(final) is not int or final != status:
            return None
        if category == "rate_limit" and status == 429:
            return RATE_LIMITED
        if category == "authentication_failed" and status == 401:
            return AUTH_REQUIRED
        if category == "server_error" and 500 <= status <= 599:
            return PROVIDER_ERROR
        return None

    def _finish(self, event):
        subtype = event.get("subtype")
        if event.get("is_error") is False and subtype == "success" and isinstance(event.get("result"), str):
            result = {"status": "completed", "response": event["result"]}
            self._model = self._answer_model or self._model
        else:
            result = _error(*(self._api_failure(event) or
                              self.FAILURES.get(subtype, ("vendor_error", "The Claude run failed."))))
        session = _text(event.get("session_id")) or self._session
        if session:
            result["vendor_session_id"] = session
        if self._model:
            result["model"] = self._model
        _usage(event, result)
        _context(result, self._input)
        self.result = result


class Codex:
    """codex exec --json. The launcher places --json after exec."""

    ARGS = ["--json"]
    TOOLS = {
        "command_execution": "exec_command",
        "file_change": "apply_patch",
        "mcp_tool_call": "mcp_tool_call",
        "web_search": "web_search",
        "collab_tool_call": "collab_tool_call",
    }

    def __init__(self):
        self.result = None
        self._meta = {}
        self._calls = ToolCalls()
        self._answer = None
        self._done = set()
        self._saw_error = False
        self._error_meta = {}  # model and usage from error lines, for failures only

    @staticmethod
    def stdin(prompt):
        return prompt

    def feed(self, event):
        kind = event.get("type")
        if self.result is not None:
            return []
        if kind == "error":
            # Codex also reports retries this way ("Reconnecting... 2/5"), so
            # only turn.failed ends the run.
            self._saw_error = True
            if _text(event.get("model")):
                self._error_meta["model"] = event["model"]
            if isinstance(event.get("usage"), dict):
                self._error_meta["usage"] = copy.deepcopy(event["usage"])
            if isinstance(event.get("usage_is_incomplete"), bool):
                self._error_meta["usage_is_incomplete"] = event["usage_is_incomplete"]
            return []
        if kind in ("item.started", "item.completed"):
            return self._item(kind, event.get("item"))
        if kind == "thread.started":
            if _text(event.get("thread_id")):
                self._meta["vendor_session_id"] = event["thread_id"]
            return []
        if _text(event.get("model")):
            self._meta["model"] = event["model"]
        if kind == "turn.completed" and self._answer is not None:
            result = {"status": "completed", "response": self._answer}
        elif kind in ("turn.cancelled", "turn.canceled"):
            result = {"status": "cancelled"}
        elif kind in ("turn.completed", "turn.failed"):
            # Codex failures carry only message text, which providers can
            # control, so none is classified further.
            result = _error("vendor_error", "Codex failed to complete the turn.")
        else:
            return []
        result.update(self._meta)
        _usage(event, result)
        if result["status"] == "failed":
            self._fill_from_errors(result)
        self.result = result
        return []

    def _fill_from_errors(self, result):
        # The turn's own fields win; error lines only fill what is missing.
        for key, value in self._error_meta.items():
            result.setdefault(key, value)

    def flush(self):
        """At the end of the stream, an error line without a turn result fails the run."""
        if self.result is None and self._saw_error:
            self.result = {**_error("vendor_error", "Codex failed to complete the turn."), **self._meta}
            self._fill_from_errors(self.result)
        return []

    @staticmethod
    def _outcome(item):
        status = item.get("status")
        if status == "failed":
            return "failed"
        if status == "declined":
            return "denied"
        if status != "completed":
            return "unknown"
        if item.get("type") == "command_execution":
            code = item.get("exit_code")
            return "unknown" if type(code) is not int else "success" if code == 0 else "failed"
        if item.get("type") == "mcp_tool_call":
            res = item.get("result")
            flagged = isinstance(res, dict) and (res.get("isError") is True or res.get("is_error") is True)
            return "failed" if flagged or item.get("error") is not None else "success"
        return "success"

    @staticmethod
    def _arguments(item):
        # Compare inputs only. An item's id, changing status and output
        # would hide repetitions. File-change summaries omit the patch.
        if item["type"] == "command_execution" and _text(item.get("command")):
            return [item["command"], item.get("cwd")]
        if item["type"] == "web_search":
            return _text(item.get("query"))
        if (item["type"] == "mcp_tool_call" and _text(item.get("server"))
                and _text(item.get("tool")) and item.get("arguments") is not None):
            return [item["server"], item["tool"], item["arguments"]]
        return None

    def _item(self, kind, item):
        if not isinstance(item, dict):
            return []
        name, call_id = item.get("type"), _text(item.get("id"))
        if name == "agent_message" and kind == "item.completed" and isinstance(item.get("text"), str):
            self._answer = item["text"]
            return [{"type": "assistant.message", "text": item["text"]}] if item["text"] else []
        # Codex also emits nonfatal warning items with type "error".
        if name not in self.TOOLS:
            return []
        if not call_id:
            self._calls.reset()
            return []
        if kind == "item.started":
            if call_id in self._done:
                return []
            return self._calls.start(self.TOOLS[name], call_id, self._arguments(item))
        if call_id in self._done:
            return []
        self._done.add(call_id)
        if call_id not in self._calls.started:
            self._calls.reset()  # Completed without an observable start.
        return [{"type": "tool.completed", "tool": self.TOOLS[name], "call_id": call_id,
                 "outcome": self._outcome(item)}]


class Grok:
    """grok --output-format streaming-json --prompt-file /dev/stdin."""

    ARGS = ["--output-format", "streaming-json"]
    LIMITS = ("max_tokens", "max_turn_requests")

    def __init__(self):
        self.result = None
        self._segment = ""     # response text in progress
        self._candidate = ""   # last closed response not followed by a tool
        self._input = None
        self._tools = {}       # call_id -> [name or None, completed]
        self._calls = ToolCalls()

    @staticmethod
    def stdin(prompt):
        return prompt

    def feed(self, event):
        kind = event.get("type")
        if self.result is not None:
            # A failed run may still receive the native end line with usage.
            if kind == "end" and self.result["status"] == "failed":
                self._enrich(event)
            return []
        if kind == "text" and _text(event.get("data")):
            self._input = None
            self._segment += event["data"]
            return [{"type": "assistant.delta", "text": event["data"]}]
        if kind == "usage":
            self._input = _request_input(event.get("usage"))
            if self._segment:
                self._candidate, self._segment = self._segment, ""
        elif kind in ("tool_call", "tool_call_update"):
            self._input = None
            return self._tool(kind, event)
        elif kind == "end":
            return self._end(event)
        elif kind == "error":
            self.result = _error("vendor_error", "Grok reported an error.")
        return []

    @staticmethod
    def _outcome(event):
        if event.get("status") == "failed":
            return "failed"
        raw = event.get("rawOutput")
        if not isinstance(raw, dict):
            return "unknown"
        code = raw.get("exit_code")
        if raw.get("timed_out") is True or raw.get("signal") is not None or (type(code) is int and code):
            return "failed"
        return "success" if type(code) is int and raw.get("timed_out") is False else "unknown"

    def _tool(self, kind, event):
        call_id = _text(event.get("toolCallId"))
        if not call_id:
            if kind == "tool_call":
                self._calls.reset()
            return []
        out = []
        entry = self._tools.get(call_id)
        if entry is None:
            if kind == "tool_call_update":
                return []
            # Text before a tool call is commentary, not the answer.
            self._segment = self._candidate = ""
            entry = self._tools[call_id] = [_text(event.get("toolName")), False]
            out.extend(self._calls.start(entry[0], call_id, event.get("rawInput")))
        elif entry[0] is None:
            entry[0] = _text(event.get("toolName"))
        if event.get("status") in ("completed", "failed") and not entry[1]:
            entry[1] = True
            out.append(self._event("tool.completed", call_id, entry[0], self._outcome(event)))
        return out

    @staticmethod
    def _event(kind, call_id, name, outcome=None):
        out = {"type": kind, "call_id": call_id}
        if name:
            out["tool"] = name
        if outcome:
            out["outcome"] = outcome
        return out

    def _end(self, event):
        reason = event.get("stopReason")
        if reason == "end_turn":
            self.result = {"status": "completed", "response": self._segment or self._candidate}
        elif reason == "cancelled":
            self.result = {"status": "cancelled"}
        elif reason == "refusal":
            self.result = _error("refused", "Grok declined to answer.")
        elif reason in self.LIMITS:
            self.result = _error("limit_reached", "Grok reached a usage or turn limit.")
        else:
            self.result = _error("vendor_error", "Grok ended without a usable result.")
        self._enrich(event)
        if self.result["status"] == "completed" and self.result["response"]:
            return [{"type": "assistant.message", "text": self.result["response"]}]
        return []

    def _enrich(self, event):
        if "vendor_session_id" not in self.result and _text(event.get("sessionId")):
            self.result["vendor_session_id"] = event["sessionId"]
        models = event.get("modelUsage")
        if "model" not in self.result and isinstance(models, dict) and len(models) == 1:
            (name,) = models
            if _text(name):
                self.result["model"] = name
        _usage(event, self.result)
        _context(self.result, self._input)


class Agy:
    """agy --input-format stream-json --output-format stream-json."""

    ARGS = ["--input-format", "stream-json", "--output-format", "stream-json"]
    ACTIVE = frozenset({"ACTIVE", "RUNNING", "IN_PROGRESS", "PENDING", "STARTED"})
    DONE = frozenset({"DONE", "COMPLETED", "ERROR", "FAILED", "CANCELED", "CANCELLED"})

    def __init__(self):
        self.result = None
        self._session = None
        self._model = None
        self._calls = ToolCalls()
        self._input = None
        self._done = set()

    @staticmethod
    def stdin(prompt):
        # One NDJSON user message is one turn.
        return json.dumps({"event": "user", "message": {"content": prompt}},
                          ensure_ascii=False, separators=(",", ":")) + "\n"

    def feed(self, event):
        if self.result is not None:
            return []
        self._session = _text(event.get("conversation_id")) or self._session
        kind = event.get("event")
        if kind == "init" and isinstance(event.get("init"), dict):
            init = event["init"]
            self._session = _text(init.get("conversation_id")) or self._session
            self._model = _text(init.get("model")) or self._model
        elif kind == "step_update" and isinstance(event.get("step_update"), dict):
            return self._step(event["step_update"])
        elif kind == "result":
            self._finish(event.get("result"))
        return []

    def _step(self, step):
        self._session = _text(step.get("conversation_id")) or self._session
        if step.get("step_type") == "agent_response":
            self._input = _request_input(step.get("usage"), agy=True)
            text = _text(step.get("text_delta"))
            return [{"type": "assistant.delta", "text": text}] if text else []
        if step.get("step_type") != "tool":
            return []
        self._input = None
        info = step.get("tool_info") if isinstance(step.get("tool_info"), dict) else {}
        name = _text(step.get("tool_name")) or _text(info.get("name"))
        if not name:
            self._calls.reset()
            return []
        call_id = _text(step.get("call_id")) or _text(info.get("call_id"))
        index = step.get("step_index")
        if not call_id and type(index) in (int, str) and index != "":
            call_id = f"step-{index}"
        state = step.get("state").strip().upper() if isinstance(step.get("state"), str) else ""
        base = {"tool": name, **({"call_id": call_id} if call_id else {})}
        out = []
        if state in self.ACTIVE or state in self.DONE:
            out.extend(self._calls.start(name, call_id, info.get("parameters")))
        if state in self.DONE and (call_id is None or call_id not in self._done):
            self._done.add(call_id)
            # DONE looks the same for success, failure and a tool that never
            # ran. Only an explicit failure state counts.
            out.append({"type": "tool.completed", **base,
                        "outcome": "failed" if state in ("ERROR", "FAILED") else "unknown"})
        return out

    def _finish(self, payload):
        if not isinstance(payload, dict):
            self.result = _error("invalid_vendor_output", "agy reported a malformed result.")
            return
        status = payload.get("status").strip().upper() if isinstance(payload.get("status"), str) else ""
        if status == "SUCCESS" and isinstance(payload.get("response"), str):
            result = {"status": "completed", "response": payload["response"]}
        elif status in ("CANCELED", "CANCELLED", "INTERRUPTED"):
            result = {"status": "cancelled"}
        else:
            result = _error("vendor_error", "agy run failed.")
        session = _text(payload.get("conversation_id")) or self._session
        if session:
            result["vendor_session_id"] = session
        model = _text(payload.get("model")) or self._model
        if model:
            result["model"] = model
        _usage(payload, result)
        _context(result, self._input)
        self.result = result


ADAPTERS = {"claude": Claude, "codex": Codex, "grok": Grok, "agy": Agy}
