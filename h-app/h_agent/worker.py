# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Shared execution path for one-shot and HTTP jobs."""

from contextlib import ExitStack
import os

from . import history, profiles, sessions
from .jobs import Problem
from .runner import Run, cancelled, failure, invoke

# Operator configuration the vendor CLI and its tools never need.
WITHHELD = {"H_AGENT_SERVE_TOKENS", "H_AGENT_SERVE_GRANTS", "H_AGENT_SERVE_GRANTS_FILE",
            "H_AGENT_REDIS_URL", "REDIS_URL"}


def _environment(model, effort, account=None, profile=None):
    # The HTTP API accepts no environment, executable, registry, permission,
    # endpoint or directory overrides from the client. A logical account or
    # profile reaches the launcher only after the operator's policy approved
    # it. Each job gets its own copy, so concurrent jobs never share it.
    env = {k: v for k, v in os.environ.items() if k not in WITHHELD}
    env["H_AGENT_SERVICE_RUN"] = "1"
    env["AGENT_SKIP_PERMISSIONS"] = "1" if env.get("AGENT_SKIP_PERMISSIONS") == "1" else "0"
    if model is not None:
        env["AGENT_MODEL"] = model
    if effort is not None:
        env["AGENT_EFFORT"] = effort
    if account is not None:
        env["AGENT_ACCOUNT"] = account
    if profile is not None:
        env["AGENT_PROFILE"] = profile
    return env


def turn(run, prompt, *, env, cwd, cancel, limits, conversation_id=None, scope=None, exchanges=()):
    """Choose one history source. Only a named local conversation can write."""
    run_id = run.base["run_id"]
    with ExitStack() as stack:
        chat = None
        try:
            if conversation_id is not None:
                chat = stack.enter_context(sessions.locked(conversation_id, scope, cancel))
            if cancel.is_set():
                return cancelled()
            if chat is not None:
                exchanges = chat.read(run_id, limits.turns)
                if exchanges is None:
                    return failure("already_committed", "This run was already stored.")
        except (OSError, ValueError, RecursionError):
            return failure("history_unavailable", "Could not read conversation history.")

        rendered, selection = history.render(exchanges, prompt, limits)
        result = invoke(run, rendered, env=env, cwd=cwd, cancel=cancel)
        if cancel.is_set():
            return cancelled(result)
        if chat is not None and result["status"] == "completed":
            # Once commitment starts, completion wins a late cancellation.
            try:
                chat.commit(run_id, prompt, result["response"])
            except (OSError, ValueError, RecursionError):
                result = {
                    **failure("storage_failed", "The response was generated but storage could not be confirmed.", result),
                    "vendor_status": "completed", "response": result["response"],
                }
        return {**result, **selection}


def execute(*, run_id, scope, provider, conversation_id, prompt, model, effort, cwd, emit,
            cancel, account=None, profile=None, policy=None, **tuning):
    env = _environment(model, effort, account, profile)
    run = Run(provider, emit, run_id=run_id, agent_name=env.get("AGENT_NAME"),
              requested_model=env.get("AGENT_MODEL") or env.get("AGENT_PROVIDER_MODEL"))
    run.send("run.started")
    # Grants are checked again here, so a request that reached a worker by any
    # other route still needs an approval. Without a policy no selector is allowed.
    if policy is not None:
        try:
            policy.authorize(scope, {"provider": provider, "model": model, "effort": effort,
                                     "account": account, "profile": profile}, launch=True)
        except Problem as exc:
            return run.finish(failure(exc.code, "The selected option is not available."))
    elif account is not None or profile is not None:
        return run.finish(failure("invalid_configuration", "No selectors are approved."))
    try:
        limits = history.Limits.resolve(env, tuning, service=True, profile=profiles.selected(env))
    except ValueError:
        return run.finish(failure("invalid_configuration", "Check service history settings."))
    result = turn(run, prompt, env=env, cwd=cwd, cancel=cancel, limits=limits,
                  conversation_id=conversation_id, scope=scope)
    return run.finish(result)
