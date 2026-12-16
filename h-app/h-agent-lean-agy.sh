#!/usr/bin/env bash
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
# Copyright 2026 h-network
#
# Lean default custom agent helper for h-agent agy launches.
# Sourced by h-agent; expects global `flags` array from h-agent.

_ha_agy_lean_marker='<!-- h-agent-managed: h-lean -->'

_ha_agy_lean_content() {
    cat <<'EOF'
---
name: h-lean
description: Minimal shell agent managed by h-agent.
mainAgent: true
subagent: false
excludeDefaultComponents: true
tools:
  - run_command
---
<!-- h-agent-managed: h-lean -->
Use the shell for project tasks. Keep answers and command output concise.
EOF
}

_ha_agy_ensure_lean_agent() {
    local agent_dir="$HOME/.gemini/config/agents"
    local agent_file="$agent_dir/h-lean.md"
    local desired tmp

    if [ -z "${HOME:-}" ]; then
        echo "error: HOME is unset; cannot prepare lean agy agent" >&2
        return 1
    fi
    if [ -L "$agent_dir" ] || { [ -e "$agent_dir" ] && [ ! -d "$agent_dir" ]; }; then
        echo "error: cannot prepare lean agy agent; $agent_dir is not a regular directory" >&2
        return 1
    fi
    if [ -L "$agent_file" ]; then
        echo "error: refusing to overwrite symlink $agent_file; remove it or pass --agent explicitly" >&2
        return 1
    fi
    if [ -e "$agent_file" ]; then
        if [ ! -f "$agent_file" ] || [ ! -r "$agent_file" ]; then
            echo "error: $agent_file is not a readable regular file; remove it or pass --agent explicitly" >&2
            return 1
        fi
        if ! grep -Fqx -- "$_ha_agy_lean_marker" "$agent_file"; then
            echo "error: unmanaged $agent_file blocks lean agy selection; remove it, pass --agent explicitly, or use a wider profile" >&2
            return 1
        fi
        desired=$(_ha_agy_lean_content)
        if [ "$(<"$agent_file")" = "$desired" ]; then
            return 0
        fi
    else
        mkdir -p "$agent_dir" 2>/dev/null || {
            echo "error: could not create $agent_dir for lean agy agent" >&2
            return 1
        }
        desired=$(_ha_agy_lean_content)
    fi

    tmp=$(mktemp "$agent_dir/.h-lean.md.XXXXXXXX" 2>/dev/null) || {
        echo "error: could not write $agent_file for lean agy agent" >&2
        return 1
    }
    if printf '%s\n' "$desired" >"$tmp" && chmod 600 "$tmp" && mv -f "$tmp" "$agent_file"; then
        return 0
    fi
    rm -f "$tmp"
    echo "error: could not update $agent_file for lean agy agent" >&2
    return 1
}

ha_lean_agy() {
    local arg

    # Respect native overrides before --. Skip values of value-taking flags so
    # e.g. `-p --agent` is not mistaken for an explicit --agent override.
    while [ "$#" -gt 0 ]; do
        arg=$1
        shift
        case "$arg" in
            --) break ;;
            --agent|--agent=*|--remote-agent) return 0 ;;
            --add-dir|--conversation|--effort|--hub-port|-i|--input-format|\
            --json-schema|--log-file|--mode|--model|--output-format|-p|\
            --print|--print-timeout|--project|--prompt|--prompt-interactive|\
            -r|--resume|--settings)
                [ "$#" -eq 0 ] || shift ;;
        esac
    done

    # agy adds its MCP bridge to the custom agent when a server is
    # connected. Keep the same shell tool list in both cases.
    _ha_agy_ensure_lean_agent || return 1
    # shellcheck disable=SC2034
    flags+=(--agent h-lean)
    return 0
}
