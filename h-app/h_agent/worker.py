# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Shared execution path for one-shot and HTTP jobs."""

from contextlib import ExitStack
import os

from . import history, sessions
from .runner import Run, cancelled, failure, invoke


def _environment(model, effort):
    # The HTTP API accepts no environment, executable, account, profile,
    # registry, permission, endpoint or directory overrides from the client.
    env = {k: v for k, v in os.environ.items()
           if k not in {"H_AGENT_SERVE_TOKENS", "H_AGENT_REDIS_URL", "REDIS_URL"}}
    env["H_AGENT_SERVICE_RUN"] = "1"
    env["AGENT_SKIP_PERMISSIONS"] = "1" if env.get("AGENT_SKIP_PERMISSIONS") == "1" else "0"
    if model is not None:
        env["AGENT_MODEL"] = model
    if effort is not None:
        env["AGENT_EFFORT"] = effort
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
            cancel, **tuning):
    env = _environment(model, effort)
    run = Run(provider, emit, run_id=run_id, agent_name=env.get("AGENT_NAME"),
              requested_model=env.get("AGENT_MODEL") or env.get("AGENT_PROVIDER_MODEL"))
    run.send("run.started")
    try:
        limits = history.Limits.resolve(env, tuning, service=True)
    except ValueError:
        return run.finish(failure("invalid_configuration", "Check service history settings."))
    result = turn(run, prompt, env=env, cwd=cwd, cancel=cancel, limits=limits,
                  conversation_id=conversation_id, scope=scope)
    return run.finish(result)
