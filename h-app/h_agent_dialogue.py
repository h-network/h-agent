# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Read only typed native user/assistant records, never model request dumps."""
from datetime import datetime, timezone
import json
import os
import re

from h_agent_session_info import LIMIT, UUID, _codex_header, _fields, _grok_graph, _open


def _utc(value):
    if value is None:
        return None
    if isinstance(value, str):
        value = re.sub(r"(\.\d{6})\d+", r"\1", value)
        stamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if stamp.tzinfo is None:
            return None
    else:
        stamp = datetime.fromtimestamp(value, timezone.utc)
    return stamp.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def _records(path):
    # Snapshot the file end. A live writer can be partway through its last row.
    with _open(path) as source:
        remaining = os.fstat(source.fileno()).st_size
        while remaining:
            line = source.readline(min(remaining, LIMIT + 1))
            if len(line) > LIMIT:
                raise ValueError("oversized record")
            if not line.endswith(b"\n"):
                if len(line) < remaining:
                    raise ValueError("transcript changed")
                return
            remaining -= len(line)
            if line.strip():
                row = json.loads(line)
                if not isinstance(row, dict):
                    raise ValueError("invalid record")
                yield row


def _text(content):
    if isinstance(content, str):
        return content
    return "\n".join(b["text"] for b in content or [] if isinstance(b, dict)
                     and b.get("type") in ("text", "Text") and isinstance(b.get("text"), str))


def _claude(session, cwd):
    seen = set()
    for row in _records(session.path):
        role = row.get("type")
        if (role not in ("user", "assistant") or row.get("sessionId") != session.sid
                or (cwd is not None and row.get("cwd", cwd) != cwd)
                or any(row.get(k) for k in ("isSidechain", "isMeta", "isCompactSummary",
                                           "isApiErrorMessage", "is_api_error_message",
                                           "parent_tool_use_id", "toolUseResult"))):
            continue
        msg = row.get("message") or {}
        if msg.get("model") == "<synthetic>" or msg.get("role", role) != role:
            continue
        if row.get("uuid"):
            if row["uuid"] in seen:
                continue
            seen.add(row["uuid"])
        text = _text(msg.get("content"))
        if role == "user" and text.lstrip().startswith((
                "<local-command-", "<command-", "<system-reminder>", "<task-notification>",
                "<teammate-message", "[Request interrupted by user")):
            continue
        yield role, text, row.get("timestamp")


def _codex(session, cwd):
    records = _records(session.path)
    if not _codex_header(next(records, {}), session.sid, cwd):
        raise ValueError("wrong rollout")
    # response_item also contains system-generated prompts encoded as users.
    # Prefer the UI's completed items. Older rollouts use direct message events.
    for row in records:
        if row.get("type") != "event_msg":
            continue
        payload = row.get("payload") or {}
        if payload.get("thread_id", session.sid) != session.sid:
            continue
        kind = payload.get("type")
        if kind == "item_completed":
            item = payload.get("item") or {}
            role = {"UserMessage": "user", "AgentMessage": "assistant"}.get(item.get("type"))
            if role:
                yield role, _text(item.get("content")), row.get("timestamp")
        elif kind in ("user_message", "agent_message"):
            yield "user" if kind == "user_message" else "assistant", payload.get("message"), row.get("timestamp")


def _agy(session):
    for row in _records(session.path):
        if row.get("status", "DONE") != "DONE":
            continue
        kind, text = row.get("type"), row.get("content")
        if not isinstance(text, str):
            continue
        if kind == "USER_INPUT" and row.get("source", "USER_EXPLICIT") == "USER_EXPLICIT":
            if text.startswith("<USER_REQUEST>"):
                # The CLI appends settings changes, time and other metadata.
                body, end, _ = text.partition("</USER_REQUEST>")
                if not end:
                    raise ValueError("incomplete user request")
                text = body[len("<USER_REQUEST>"):].strip("\n")
            elif text.startswith("<"):
                continue
            yield "user", text, row.get("created_at")
        elif kind == "PLANNER_RESPONSE" and row.get("source", "MODEL") == "MODEL":
            yield "assistant", text, row.get("created_at")


def _grok(session):
    chunks, current, when = [], None, None
    for row in _records(session.path):
        params = row.get("params") or {}
        if params.get("sessionId") != session.sid:
            continue
        update = params.get("update") or {}
        kind = update.get("sessionUpdate")
        role = {"user_message_chunk": "user", "agent_message_chunk": "assistant"}.get(kind)
        if current and role != current:
            yield current, "".join(chunks), when
            chunks, current = [], None
        if not role or row.get("method") != "session/update":
            continue
        content = update.get("content") or {}
        if content.get("type") == "text" and isinstance(content.get("text"), str):
            if not chunks:
                current = role
                when = row["timestamp_us"] / 1e6 if "timestamp_us" in row else row.get("timestamp")
            chunks.append(content["text"])
    if chunks:
        yield current, "".join(chunks), when


def _agent_host(session):
    # v1 stores completed UI turns in repeated root field 8. Field 1 instead
    # contains rendered model input, including tools and private instructions.
    with _grok_graph(session) as (fields, blob):
        for tag, ref in fields:
            if tag != 8:
                continue
            completed = list(_fields(dict(blob(ref))[1]))
            turn = dict(completed)
            if not UUID.fullmatch(turn[3].decode("ascii")):
                raise ValueError("invalid turn")
            user = dict(blob(turn[1]))
            if user[2] != turn[10]:
                raise ValueError("mismatched prompt")
            yield "user", user[1].decode(), user[25] / 1000
            for field, part in completed:
                if field != 2:
                    continue
                for variant, data in blob(part):
                    if variant == 1:  # assistant text, never tool or reasoning variants
                        text = dict(_fields(data))
                        yield "assistant", text[1].decode(), text[2] / 1000


def dialogue(cli, session, cwd):
    if cli == "claude":
        records = _claude(session, cwd)
    elif cli == "codex":
        records = _codex(session, cwd)
    elif cli == "agy":
        records = _agy(session)
    elif session.path.name == "updates.jsonl":
        records = _grok(session)
    else:
        records = _agent_host(session)
    # Validate before writing any stdout. A damaged history must never look
    # like a complete shorter conversation to a consumer about to roll over.
    result = []
    for role, text, ts in records:
        if isinstance(text, str) and text.strip():
            text.encode("utf-8")
            result.append(dict(role=role, text=text, ts=_utc(ts)))
    if not result:
        raise ValueError("no recognized dialogue")
    return result
