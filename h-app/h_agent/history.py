# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Storage-independent validation, selection and rendering of prior dialogue."""

from dataclasses import dataclass
from datetime import datetime, timezone
import json
from pathlib import Path
import re
import time

FIELDS = {"history_turns", "history_age", "history_budget_bytes"}
MAX_TURNS = 64
MAX_BYTES = 1024 * 1024
HEADER = "Prior conversation (quoted history)\n"
CURRENT = "\nCurrent user message\n"


def unique(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("duplicate JSON field")
    return result


def text(value):
    if not isinstance(value, str) or "\0" in value:
        raise ValueError("expected text without NUL")
    value.encode("utf-8")
    return value


def byte_size(value):
    match = re.fullmatch(r"([0-9]+)(?:([KM])(?:i?B)?|B)?", value, re.I)
    if not match:
        raise ValueError("expected bytes or a size such as 16K")
    return int(match[1]) * {"": 1, "K": 1024, "M": 1024**2}[(match[2] or "").upper()]


def age_seconds(value):
    match = isinstance(value, str) and re.fullmatch(r"([1-9][0-9]{0,8})([mhd])", value)
    if not match:
        raise ValueError("history_age must be a duration such as 30m, 2h or 7d")
    return int(match[1]) * {"m": 60, "h": 3600, "d": 86400}[match[2]]


def options(values):
    """Extract only the history fields. Validate each source before merging."""
    found = {k: values[k] for k in FIELDS if k in values}
    for key, maximum in (("history_turns", MAX_TURNS), ("history_budget_bytes", MAX_BYTES)):
        if key in found and (type(found[key]) is not int or not 0 <= found[key] <= maximum):
            raise ValueError(f"{key} must be an integer from 0 to {maximum}")
    if "history_age" in found:
        age_seconds(found["history_age"])
    return found


@dataclass(frozen=True)
class Limits:
    turns: int = 3
    budget: int = 30 * 1024
    age: int | None = None

    @classmethod
    def resolve(cls, env, request, overrides=None, *, service=False):
        values = {}
        name = env.get("AGENT_PROFILE")
        if name:
            path = env.get("AGENT_PROFILE_FILE") or Path.home() / ".config/h-agent/profiles.json"
            try:
                with open(path, encoding="utf-8") as file:
                    profile = json.load(file, object_pairs_hook=unique)["profiles"][name]
                if not isinstance(profile, dict):
                    raise ValueError
                values = options(profile)
            except (OSError, KeyError, TypeError, RecursionError, ValueError):
                raise ValueError("check the selected profile and its history settings") from None
        values.update(options(request))
        values.update(options(overrides or {}))
        turns = values.get("history_turns", cls.turns)
        budget = values.get("history_budget_bytes", cls.budget)
        age = age_seconds(values["history_age"]) if "history_age" in values else None
        # The HTTP operator can cap per-request tuning. Keep the old message
        # setting as a cap rounded down to whole exchanges during upgrades.
        if service:
            caps = {}
            if "H_AGENT_HISTORY_TURNS" in env:
                caps["history_turns"] = int(env["H_AGENT_HISTORY_TURNS"])
            elif "H_AGENT_HISTORY_MESSAGES" in env:
                messages = int(env["H_AGENT_HISTORY_MESSAGES"])
                if not 0 <= messages <= 2 * MAX_TURNS:
                    raise ValueError("invalid legacy message cap")
                caps["history_turns"] = messages // 2
            if "H_AGENT_HISTORY_BYTES" in env:
                caps["history_budget_bytes"] = byte_size(env["H_AGENT_HISTORY_BYTES"])
            options(caps)
            turns = min(turns, caps.get("history_turns", turns))
            budget = min(budget, caps.get("history_budget_bytes", budget))
            if "H_AGENT_HISTORY_AGE" in env:
                cap = age_seconds(env["H_AGENT_HISTORY_AGE"])
                age = cap if age is None else min(age, cap)
        return cls(turns, budget, age)


def timestamp(value):
    if not isinstance(value, str) or not re.fullmatch(
            r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d{1,6})?Z", value):
        raise ValueError("expected a UTC completed_at such as 2026-12-16T10:00:00Z")
    # Python 3.10 fromisoformat only accepts three or six fractional digits.
    seconds, dot, fraction = value[:-1].partition(".")
    if dot:
        seconds += "." + fraction.ljust(6, "0")
    return datetime.fromisoformat(seconds).replace(tzinfo=timezone.utc).timestamp()


@dataclass(frozen=True)
class Exchange:
    prompt: str
    response: str
    completed: float | None = None


def parse_history(messages, limits):
    if not isinstance(messages, list) or len(messages) % 2:
        raise ValueError("history requires complete user and assistant pairs")
    exchanges = []
    for i in range(0, len(messages), 2):
        user, assistant = messages[i:i + 2]
        if (not isinstance(user, dict) or user.keys() != {"role", "content"}
                or user["role"] != "user" or not isinstance(assistant, dict)
                or assistant.keys() - {"role", "content", "completed_at"}
                or assistant.get("role") != "assistant"):
            raise ValueError("expected user then assistant messages with role and content")
        completed = None
        if limits.age is not None or "completed_at" in assistant:
            completed = timestamp(assistant.get("completed_at"))
        exchanges.append(Exchange(text(user["content"]), text(assistant.get("content")), completed))
    return exchanges


def _quote(role, content):
    # Match str.splitlines boundaries, including a final empty continuation.
    quoted = re.sub(r"\r\n|[\n\r\v\f\x1c-\x1e\x85\u2028\u2029]", "\n> ", content)
    return f"[{role}] {quoted}\n"


def render(exchanges, prompt, limits, *, now=None):
    """Return a prompt and selection metadata. Never split an exchange."""
    cutoff = None
    if limits.age is not None:
        cutoff = (time.time() if now is None else now) - limits.age
    remaining = limits.budget - len((HEADER + CURRENT).encode())
    selected = []
    for pair in reversed(exchanges):
        if len(selected) >= limits.turns or remaining <= 0:
            break
        if cutoff is not None and pair.completed < cutoff:
            continue
        block = _quote("user", pair.prompt) + _quote("assistant", pair.response)
        remaining -= len(block.encode("utf-8"))
        if remaining < 0:
            break
        selected.append(block)
    prefix = HEADER + "".join(reversed(selected)) + CURRENT if selected else ""
    return prefix + prompt, {"history_turns_included": len(selected),
                             "history_truncated": len(selected) < len(exchanges)}
