# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Worker used by serve. Standalone launches never import the session store."""

import os
import sys

from . import sessions
from .runner import Run, cancelled, failure, invoke

check_ready = sessions.check_ready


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


def _turn(chat, run, prompt, env, cwd, cancel):
    with chat.lease(cancel) as acquired:
        if not acquired or cancel.is_set():
            return cancelled()
        if chat.client.exists(chat.marker):
            return failure("already_committed", "This run was already stored.")
        rendered, truncated = chat.recall(prompt)
        result = invoke(run, rendered, env=env, cwd=cwd, cancel=cancel)
        if chat.lost.is_set():
            return failure("lease_lost", "Stopped after losing the conversation lease.", result)
        if cancel.is_set():
            return cancelled(result)
        if truncated:
            result["history_truncated"] = True
        if result["status"] == "completed":
            # Once commitment starts, completion wins a late cancellation.
            try:
                chat.commit(prompt, result["response"])
            except Exception:
                return {
                    **failure("storage_failed", "The response was generated but storage could not be confirmed.", result),
                    "vendor_status": "completed", "response": result["response"],
                }
        return result


def execute(*, run_id, scope, provider, chat_id, prompt, model, effort, cwd, emit, cancel):
    env = _environment(model, effort)
    run = Run(provider, emit, run_id=run_id, agent_name=env.get("AGENT_NAME"),
              requested_model=env.get("AGENT_MODEL") or env.get("AGENT_PROVIDER_MODEL"))
    run.send("run.started")
    try:
        client = sessions.connection()
    except Exception:
        return run.finish(failure("history_unavailable", "Conversation storage is unavailable."))
    with client:
        try:
            chat = sessions.Conversation(client, scope, chat_id, run_id)
            result = _turn(chat, run, prompt, env, cwd, cancel)
        except Exception:
            return run.finish(failure("history_unavailable", "Could not read conversation history."))
        terminal = run.finish(result)
        try:
            chat.monitor(terminal)
        except Exception:
            # Telemetry cannot turn a committed exchange into a failed run.
            print("h-agent: could not publish completion for " + run_id, file=sys.stderr)
        return terminal
