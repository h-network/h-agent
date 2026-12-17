# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Operator-approved selectors and non-sensitive discovery for h-agent serve.

The operator grants logical accounts, tuning profiles and optional model and
effort allow-lists per token scope and provider. A client can only choose
what its scope was granted. Nothing here starts a vendor CLI, reads a login
file or makes an inference request.
"""

import json
import os
from pathlib import Path
import re
import shutil

from . import history
from .jobs import Problem
from .runner import EFFORTS, PROVIDERS

GRANTS_ENV = "H_AGENT_SERVE_GRANTS"
GRANTS_FILE_ENV = "H_AGENT_SERVE_GRANTS_FILE"
MAX_GRANTS_BYTES = 64 * 1024
PROMPT_BYTES = 65536
SCOPE = re.compile(r"[A-Za-z0-9_-]{1,64}")
ACCOUNT = re.compile(r"(?!\.{1,2}$)(?!.*\.\.)[A-Za-z0-9._-]{1,64}")
PROFILE = re.compile(r"[A-Za-z0-9_][A-Za-z0-9._-]{0,63}")
MODEL = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9._:-]{0,127}")
KEYS = ("accounts", "profiles", "models", "efforts")
ORDER = ("", "none", "minimal", "low", "medium", "high", "xhigh", "max", "ultra")
STREAMING = {"claude": "delta+message", "codex": "message", "agy": "delta", "grok": "delta+message"}
ACCOUNT_HOMES = {"claude": ".claude", "codex": ".codex", "grok": ".grok"}


def _names(values, pattern, key):
    if (not isinstance(values, list) or len(values) != len(set(map(str, values)))
            or not all(isinstance(v, str) and pattern.fullmatch(v) for v in values)):
        raise ValueError(f"invalid grant list {key}")
    return tuple(values)


def parse_grants(raw):
    """Return {scope: {provider: {key: tuple}}}. Raise ValueError if invalid."""
    data = json.loads(raw, object_pairs_hook=history.unique)
    if not isinstance(data, dict) or data.keys() != {"scopes"} or not isinstance(data["scopes"], dict):
        raise ValueError("grants need one scopes object")
    grants = {}
    for scope, providers in data["scopes"].items():
        if scope != "*" and not SCOPE.fullmatch(scope) or not isinstance(providers, dict):
            raise ValueError("invalid grant scope")
        grants[scope] = {}
        for provider, entry in providers.items():
            if provider not in PROVIDERS or not isinstance(entry, dict) or entry.keys() - set(KEYS):
                raise ValueError("invalid grant provider")
            parsed = {}
            for key in entry:
                pattern = {"accounts": ACCOUNT, "profiles": PROFILE, "models": MODEL,
                           "efforts": re.compile("|".join(map(re.escape, sorted(EFFORTS[provider]))))}[key]
                parsed[key] = _names(entry[key], pattern, key)
            if provider == "agy" and any(a != "default" for a in parsed.get("accounts", ())):
                raise ValueError("agy supports only the default account")
            grants[scope][provider] = parsed
    return grants


class Policy:
    def __init__(self, grants=None, environ=os.environ):
        self.grants = grants or {}
        self.environ = environ
        self._check_service()

    @classmethod
    def load(cls, environ=os.environ):
        raw, path = environ.get(GRANTS_ENV), environ.get(GRANTS_FILE_ENV)
        if raw is not None and path is not None:
            raise ValueError("set only one grants source")
        if path is not None:
            with open(path, "rb") as file:
                data = file.read(MAX_GRANTS_BYTES + 1)
            if len(data) > MAX_GRANTS_BYTES:
                raise ValueError("grants file is too large")
            raw = data.decode("utf-8")
        try:
            return cls(parse_grants(raw) if raw is not None else {}, environ)
        except (RecursionError, UnicodeError) as exc:
            raise ValueError("invalid grants") from exc

    # Environment facts. Read live so tests and operators see current values.
    def _local(self):
        return bool(self.environ.get("AGENT_PROVIDER_URL"))

    def _check_service(self):
        """Local inference needs the model the operator serves."""
        model = self.environ.get("AGENT_PROVIDER_MODEL") or ""
        if self._local() and (not model.strip() or len(model) > 256
                              or any(ord(c) < 32 or ord(c) == 127 for c in model)):
            raise ValueError("local inference needs AGENT_PROVIDER_MODEL")

    def _service_ready(self):
        """Fixed safe error if the environment changed to an invalid state."""
        try:
            self._check_service()
        except ValueError:
            raise Problem(503, "service_misconfigured") from None

    def _installed(self, provider):
        return shutil.which(provider, path=self.environ.get("PATH")) is not None

    def _grant(self, scope, provider):
        # An exact scope entry, even an empty one, replaces the "*" fallback.
        entry = self.grants[scope] if scope in self.grants else self.grants.get("*", {})
        return entry.get(provider, {})

    def _home(self):
        return Path(self.environ.get("HOME") or Path.home())

    def _account_state(self, provider, name):
        if provider == "agy":
            # agy has one login and nothing to prepare. Only default exists.
            return "prepared" if name == "default" else "missing"
        path = self._home() / (ACCOUNT_HOMES[provider] + ("" if name == "default" else "-" + name))
        return "prepared" if path.is_dir() and not (name != "default" and path.is_symlink()) else "missing"

    def _profile_file(self):
        path = self.environ.get("AGENT_PROFILE_FILE") or Path.home() / ".config/h-agent/profiles.json"
        try:
            with open(path, encoding="utf-8") as file:
                data = json.load(file, object_pairs_hook=history.unique)
            if not isinstance(data, dict):
                raise ValueError
            return data
        except (OSError, ValueError, RecursionError):
            return {}

    def _profile(self, name, data):
        """Return (state, limits) for a profile name found in the file."""
        profiles = data.get("profiles")
        if not isinstance(profiles, dict) or not isinstance(profiles.get(name), dict):
            return "missing", None
        try:
            limits = history.Limits.resolve(dict(self.environ, AGENT_PROFILE=name), {}, service=True)
        except ValueError:
            return "invalid", None
        return "available", limits

    # Authorization
    def authorize(self, scope, params, *, legacy=False, launch=False):
        """Raise Problem unless this scope may launch this validated request.

        legacy=True is for the unversioned API: it can never select an account
        or profile, and the early local-mode and missing-CLI rejections still
        surface as a failed job. launch=True is the worker's final check just
        before a job starts: it skips those same early rejections because the
        route already applied them. Grants always apply.
        """
        provider = params.get("provider")
        if provider not in PROVIDERS:
            raise Problem(400, "invalid_request")
        if not legacy:
            self._service_ready()
        account, profile = params.get("account"), params.get("profile")
        if legacy and (account is not None or profile is not None):
            raise Problem(400, "invalid_request")
        early = not (legacy or launch)
        model, effort = params.get("model"), params.get("effort")
        grant = self._grant(scope, provider)
        for value, key in ((account, "accounts"), (profile, "profiles")):
            if value is not None and value not in grant.get(key, ()):
                raise Problem(403, "selector_not_granted")
        for value, key in ((model, "models"), (effort, "efforts")):
            if value is not None and key in grant and value not in grant[key]:
                raise Problem(403, "selector_not_granted")
        if self._local():
            # A named account never works with the operator's local endpoint,
            # so even the final check refuses it. The rest keeps its old
            # failed-job behavior on routes that did not reject it early.
            if account is not None:
                raise Problem(409, "selector_conflict")
            if early and provider == "agy":
                raise Problem(409, "provider_unavailable")
            if early and model is not None:
                raise Problem(409, "selector_conflict")
        if early and not self._installed(provider):
            raise Problem(409, "selector_unavailable")
        if account is not None and self._account_state(provider, account) == "missing":
            raise Problem(409, "selector_unavailable")
        if profile is not None and self._profile(profile, self._profile_file())[0] != "available":
            raise Problem(409, "selector_unavailable")

    # Discovery
    def capabilities(self, scope):
        self._service_ready()
        env, local = self.environ, self._local()
        data = self._profile_file()
        top = data.get("vendors") if isinstance(data.get("vendors"), dict) else {}
        defaults = history.Limits.resolve(env, {}, service=True)
        ceiling = history.Limits.resolve(
            env, {"history_turns": history.MAX_TURNS, "history_budget_bytes": history.MAX_BYTES,
                  "history_age": "999999999d"}, service=True)
        providers = {}
        for provider in PROVIDERS:
            installed = self._installed(provider)
            entry = {"installed": installed, "available": installed, "streaming": STREAMING[provider]}
            if not installed:
                entry["reason"] = "not_installed"
            if local and provider == "agy":
                entry.update(available=False, reason="local_unsupported")
            grant = self._grant(scope, provider)
            entry["efforts"] = [e for e in ORDER if e in EFFORTS[provider]
                                and ("efforts" not in grant or e in grant["efforts"])]
            if local and provider != "agy":
                entry["model"] = {"fixed": env["AGENT_PROVIDER_MODEL"]}
            else:
                entry["model"] = {"allowed": list(grant["models"]) if "models" in grant else None,
                                  "preferences": self._preferences(top.get(provider), grant, provider),
                                  "entitlement": "unverified"}
            entry["accounts"] = [] if local else [
                {"name": name, "state": self._account_state(provider, name)}
                for name in grant.get("accounts", ())]
            # A granted profile that is missing or invalid cannot be selected,
            # so it is not advertised.
            entry["profiles"] = []
            for name in grant.get("profiles", ()):
                state, limits = self._profile(name, data)
                if state == "available":
                    entry["profiles"].append({"name": name, "history": self._limits(limits)})
            providers[provider] = entry
        return {
            "mode": "local" if local else "hosted",
            "limits": {"prompt_bytes": PROMPT_BYTES, "history": {
                "turns": {"default": defaults.turns, "max": ceiling.turns},
                "budget_bytes": {"default": defaults.budget, "max": ceiling.budget},
                "age_seconds": {"default": defaults.age,
                               "max": ceiling.age if "H_AGENT_HISTORY_AGE" in env else None}}},
            "providers": providers,
        }

    @staticmethod
    def _limits(limits):
        return {"turns": limits.turns, "budget_bytes": limits.budget, "age_seconds": limits.age}

    @staticmethod
    def _preferences(entries, grant, provider):
        """Configured pairs this scope could actually select."""
        found = []
        for item in entries[:16] if isinstance(entries, list) else ():
            model = item.get("model") if isinstance(item, dict) else None
            effort = item.get("effort") if isinstance(item, dict) else None
            if not (isinstance(model, str) and MODEL.fullmatch(model)):
                continue
            if "models" in grant and model not in grant["models"]:
                continue
            if effort is not None and (not isinstance(effort, str) or effort not in EFFORTS[provider]):
                continue
            if effort is not None and "efforts" in grant and effort not in grant["efforts"]:
                continue
            found.append({"model": model} if effort is None else {"model": model, "effort": effort})
        return found
