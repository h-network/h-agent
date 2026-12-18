#!/usr/bin/env bash
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
# Copyright 2026 h-network

# Sourced by h-agent after tuning has checked native MCP conflicts.
ha_mcp_codex() {
    local wanted=$1 arg cwd='' profile='' setting key listing rows name transport
    local -a discovery=()
    shift
    while (( $# )); do
        arg=$1
        shift
        case "$arg" in
            --) break ;;
            --worktree)
                echo 'error: cannot isolate Codex MCP servers in a new managed worktree' >&2
                return 2 ;;
            -C|--cd|-p|--profile|-c|--config|--enable|--disable)
                if (( ! $# )) || [[ $1 == -- ]]; then
                    echo "error: missing Codex argument for $arg" >&2
                    return 2
                fi
                setting=$1
                shift ;;
            --cd=*|--profile=*|--config=*|--enable=*|--disable=*) setting=${arg#*=} ;;
            -C?*|-p?*|-c?*) setting=${arg:2}; setting=${setting#=} ;;
            *) continue ;;
        esac
        case "$arg" in
            -C*|--cd*|-p*|--profile*)
                # Root and exec arguments can each supply their own context.
                if [[ $arg == -C* || $arg == --cd* ]]; then
                    if [[ -z $cwd && -n $setting ]]; then cwd=$setting; continue; fi
                elif [[ -z $profile && -n $setting ]]; then
                    profile=$setting
                    continue
                fi
                echo 'error: cannot isolate Codex MCP servers with empty or repeated directory/profile options' >&2
                return 2 ;;
            --enable*|--disable*)
                if [[ $setting == plugins ]]; then discovery+=("${arg%%=*}" plugins); fi ;;
            *)
                key=${setting%%=*}
                key=${key//[[:space:]\"\']/}
                case "$key" in
                    plugins|plugins.*|features|features.plugins) discovery+=(-c "$setting") ;;
                esac ;;
        esac
    done
    if [[ -n $profile ]]; then discovery+=(--profile "$profile"); fi

    cwd=${cwd:-.}
    [[ $cwd != - ]] || cwd=./-
    # Codex 0.166 accepts -C on mcp list but still looks in the process cwd.
    # Never print a server list or a native diagnostic (both may contain secrets).
    if ! listing=$(
        exec </dev/null 2>/dev/null
        # Even list --json probes HTTP servers for OAuth metadata. Use an
        # unreachable proxy for discovery only, including loopback targets.
        local blocked=http://127.0.0.1:0
        export HTTP_PROXY=$blocked HTTPS_PROXY=$blocked ALL_PROXY=$blocked
        export http_proxy=$blocked https_proxy=$blocked all_proxy=$blocked
        export NO_PROXY='' no_proxy=''
        # Resolve caller-relative paths before entering a different project.
        local vendor
        vendor=$(command -v codex) || exit 1
        if [[ $vendor == */* && $vendor != /* ]]; then vendor=$PWD/$vendor; fi
        if [[ -n ${CODEX_HOME:-} && $CODEX_HOME != /* ]]; then export CODEX_HOME=$PWD/$CODEX_HOME; fi
        CDPATH='' cd -P -- "$cwd" && "$vendor" "${discovery[@]}" mcp list --json
    ); then
        echo 'error: cannot isolate Codex MCP servers. Check the directory, profile and codex mcp list.' >&2
        return 2
    fi
    [[ $listing != '[]' ]] || return 0
    if ! rows=$(jq -ers --argjson wanted "$wanted" '
        select(length == 1) | .[0] | select(type == "array") |
        select(all(.[]; .name | type == "string" and test("^[A-Za-z0-9_-]+\\z"))) |
        select((map(.name) | unique | length) == length) |
        select((map(.name) - $wanted) == map(.name)) |
        map([.name, (.transport.type // "unknown")] | @tsv) | join("\n")
    ' <<<"$listing" 2>/dev/null); then
        echo 'error: cannot isolate Codex MCP servers. Check jq and codex mcp list for invalid or conflicting names.' >&2
        return 2
    fi
    while IFS=$'\t' read -r name transport; do
        [[ -n $name ]] || continue
        mcp_codex_flags+=(-c "mcp_servers.$name.enabled=false")
        # A plugin-only server has no config table to merge into. Supply a
        # matching inert transport so the disabled entry also works without
        # the plugin or when exec ignores the user configuration.
        case "$transport" in
            stdio) mcp_codex_flags+=(-c "mcp_servers.$name.command=\"/dev/null\"") ;;
            streamable_http) mcp_codex_flags+=(-c "mcp_servers.$name.url=\"http://127.0.0.1:0\"") ;;
        esac
    done <<<"$rows"
}
