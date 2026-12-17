#!/usr/bin/env bash
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
# Lean Claude launch flags. Source this file, then call it after MCP is applied:
#   ha_lean_claude "$@"
# Appends to the global flags array.
# Tool selection, model, effort, permissions, capture and resume stay with the
# launcher. Login, hooks and project instructions are untouched (no --bare).

# Succeeds when a flag is already in the launcher flags or in the native
# arguments before a literal --.
ha_lean_claude_has() {
    local name=$1 arg
    shift
    for arg in ${flags[@]+"${flags[@]}"}; do
        [ "$arg" = "$name" ] && return 0
    done
    for arg in "$@"; do
        [ "$arg" = -- ] && break
        [ "$arg" = "$name" ] && return 0
    done
    return 1
}

ha_lean_claude() {
    # Skills and slash commands stay off.
    ha_lean_claude_has --disable-slash-commands "$@" ||
        flags+=(--disable-slash-commands)
    # Only explicitly supplied servers should enter the default context.
    ha_lean_claude_has --strict-mcp-config "$@" ||
        flags+=(--strict-mcp-config)
    return 0
}
