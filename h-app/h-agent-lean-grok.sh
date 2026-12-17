#!/usr/bin/env bash
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
# Copyright 2026 h-network
#
# Lean Grok launch flags. Meant to be sourced, not executed.
#
#   ha_lean_grok [native arguments...]
#
# Appends to the launcher's global `flags` array and returns 0. Reads the
# global `mcp_active` (0 or 1). Arguments after -- are prompt text and are
# never inspected. A flag the caller already passed is never repeated or
# contradicted.
#
# Grok loads plugin hooks independently of the tool list and agent definition.
# Ask the CLI for its effective plugins (including project configuration) before
# launching. Never copy credentials, modify plugin state or print the inventory.
ha_grok_check_plugins() {
    local state
    if ! state=$(grok inspect --json </dev/null 2>/dev/null |
        jq -ser 'if length != 1 or (.[0].plugins | type) != "array" then error
                 elif all(.[0].plugins[]; .enabled == false) then "clear"
                 else "enabled" end' 2>/dev/null); then
        echo 'error: cannot check Grok plugins. Lean sessions require grok inspect --json and jq.' >&2
        return 2
    fi
    if [ "$state" != clear ]; then
        echo 'error: Grok plugins are enabled. Disable them in Grok or choose a profile with toolset=full.' >&2
        return 2
    fi
}

ha_lean_grok() {
    local agent=0 variant=shell arg skip_next=0 headless=0 tools=0 subagents=0 memory=0 web=0 plan=0
    for arg in "$@"; do
        if [ "$skip_next" = 1 ]; then skip_next=0; continue; fi
        case "$arg" in
            --) break ;;
            -p|--single|--print|--prompt-json|--prompt-file) headless=1; skip_next=1 ;;
            -p?*|--single=*|--print=*|--prompt-json=*|--prompt-file=*) headless=1 ;;
            --agent) agent=1; skip_next=1 ;;
            --agent=*) agent=1 ;;
            --plugin-dir|--plugin-dir=*)
                echo 'error: Grok --plugin-dir requires a profile with toolset=full.' >&2
                return 2 ;;
            --tools|--disallowed-tools) tools=1; skip_next=1 ;;
            --tools=*|--disallowed-tools=*) tools=1 ;;
            --no-subagents) subagents=1 ;;
            --no-memory|--experimental-memory) memory=1 ;;
            --disable-web-search) web=1 ;;
            --no-plan) plan=1 ;;
        esac
    done
    # Grok ignores --tools in the TUI. Frontmatter limits both modes and
    # disables the independent skill listing, even with no skill tool enabled.
    if [ "$agent" = 0 ] && [ -z "${GROK_AGENT:-}" ]; then
        if [ "$tools" = 1 ]; then variant=native
        elif [ "${mcp_active:-0}" = 1 ]; then variant=mcp
        fi
        local definition="${self_dir:-${BASH_SOURCE[0]%/*}}/h-agent-lean-grok-$variant.md"
        if [ ! -s "$definition" ] || [ ! -r "$definition" ]; then
            echo 'error: missing Grok agent definition. Reinstall h-agent with its matching installer.' >&2
            return 2
        fi
        export GROK_AGENT="$definition"
    fi
    if [ "$headless" = 1 ] && [ "$tools" = 0 ]; then
        flags+=(--tools run_terminal_cmd)
        [ "${mcp_active:-0}" = 1 ] || flags+=(--disallowed-tools "search_tool,use_tool")
    fi
    [ "$subagents" = 1 ] || flags+=(--no-subagents)
    [ "$memory" = 1 ] || flags+=(--no-memory)
    [ "$web" = 1 ] || flags+=(--disable-web-search)
    [ "$plan" = 1 ] || flags+=(--no-plan)
    return 0
}
