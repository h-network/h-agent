# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Validate the same profile document as h-agent-tuning.sh without spawning a CLI."""

import json
from pathlib import Path
import re

from . import history
from .runner import COMMON_EFFORTS, EFFORTS

TOOLS = {"Bash", "Read", "Write", "Edit", "Glob", "Grep"}
FIELDS = history.FIELDS | {"vendors", "effort", "toolset", "claude_tools", "mcp_servers"}


def _effort(entry, levels):
    if "effort" in entry:
        value = entry["effort"]
        if not isinstance(value, str) or not value or value not in levels:
            raise ValueError


def _vendors(vendors):
    if not isinstance(vendors, dict) or vendors.keys() - EFFORTS.keys():
        raise ValueError
    for provider, pairs in vendors.items():
        if not isinstance(pairs, list) or not pairs:
            raise ValueError
        for pair in pairs:
            if not isinstance(pair, dict) or pair.keys() - {"model", "effort"}:
                raise ValueError
            model = pair.get("model")
            if not isinstance(model, str) or not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9._:/+@~-]*", model):
                raise ValueError
            _effort(pair, EFFORTS[provider])


def _validate(profile):
    if not isinstance(profile, dict) or profile.keys() - FIELDS:
        raise ValueError
    _vendors(profile.get("vendors", {}))
    _effort(profile, COMMON_EFFORTS)
    if profile.get("toolset", "lean") not in ("lean", "full"):
        raise ValueError
    if "claude_tools" in profile:
        tools = profile["claude_tools"]
        if not isinstance(tools, list) or not tools or not all(isinstance(t, str) and t in TOOLS for t in tools):
            raise ValueError
    servers = profile.get("mcp_servers", [])
    if not isinstance(servers, list) or not all(
            isinstance(s, str) and re.fullmatch(r"[A-Za-z0-9_-]+", s) for s in servers):
        raise ValueError
    if len(servers) != len(set(servers)):
        raise ValueError
    # jq accepts integral JSON numbers like 2.0. Normalize only file values,
    # leaving the stricter JSON request and external-history contracts intact.
    for key in ("history_turns", "history_budget_bytes"):
        value = profile.get(key)
        if isinstance(value, float) and value.is_integer():
            profile[key] = int(value)
    history.options(profile)


def load(env):
    """The launcher validates the whole file, including unselected profiles."""
    path = env.get("AGENT_PROFILE_FILE") or Path(env.get("HOME") or Path.home()) / ".config/h-agent/profiles.json"
    try:
        with open(path, encoding="utf-8") as file:
            data = json.load(file, object_pairs_hook=history.unique)
        if not isinstance(data, dict) or data.keys() - {"vendors", "profiles"}:
            raise ValueError
        _vendors(data.get("vendors", {}))
        profiles = data.get("profiles", {})
        if not isinstance(profiles, dict):
            raise ValueError
        for name, profile in profiles.items():
            if not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.-]*", name):
                raise ValueError
            _validate(profile)
        return data
    except (OSError, RecursionError, ValueError):
        raise ValueError("check profiles.json with h-agent profile check") from None


def selected(env, document=None):
    name = env.get("AGENT_PROFILE")
    if not name:
        return {}
    if document is None:
        document = load(env)
    try:
        return document["profiles"][name]
    except KeyError:
        raise ValueError("check the selected profile with h-agent profile list") from None
