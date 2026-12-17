#!/usr/bin/env bash
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
# Copyright 2026 h-network
#
# Per-run MCP isolation for Antigravity CLI (agy). Meant to be sourced, not
# executed directly.
#
#   ha_mcp_agy "$selected" "$@"
#       Prepare per-run MCP isolation for agy. `$selected` is a JSON object
#       mapping server names to h-agent registry entries (`url` + optional
#       `token_file`/`token_env`, or `command` + optional `args`/`env`).
#       `{}` means no MCP servers selected. Leaves HOME unchanged on clean
#       launches; otherwise creates a private 0700 home with symlinks to
#       existing ~/.gemini/ and ~/.gemini/config/ entries (excluding
#       mcp_config.json, plugins and plugins.json) and writes an ephemeral
#       0600 mcp_config.json. Never places token values in argv or modifies
#       the real ~/.gemini/config/mcp_config.json.
#
#   ha_exec_mcp_agy "${flags[@]}" "$@"
#       Run agy in place of `exec agy`. On clean launches (`ha_mcp_agy_active`
#       != 1), execs agy directly. On isolated launches, supervises agy with
#       HOME pointing at the private directory, forwards TERM/HUP, and cleans
#       up the private directory on exit, launch failure or signals.

ha_mcp_agy_active=0
ha_mcp_agy_home=
ha_mcp_agy_pid=
ha_mcp_agy_token_vars=()

_ha_mcp_agy_token_var() {
    if declare -F mcp_token_var >/dev/null 2>&1; then
        mcp_token_var "$1" agy
        return 0
    fi
    local n=${1//_/__}
    n=${n//-/_h}
    printf 'HAGENT_MCP_TOKEN_%s' "$n"
}

_ha_mcp_agy_file_has_enabled_server() {
    local cfg=$1 rc=0
    [ -s "$cfg" ] || return 1
    jq -e '
        (.mcpServers // {}) |
        type == "object" and
        any(to_entries[]; (.value | type == "object") and (.value.disabled != true))
    ' "$cfg" >/dev/null 2>&1 || rc=$?
    # rc=0: enabled server found; rc=1: valid JSON with no enabled servers;
    # rc>1: parse/read error -> fail safe and isolate.
    [ "$rc" -ne 1 ]
}

_ha_mcp_agy_has_native_enabled() {
    local orig_home=$1 plugin_cfg
    if _ha_mcp_agy_file_has_enabled_server "$orig_home/.gemini/config/mcp_config.json"; then
        return 0
    fi
    if [ -d "$orig_home/.gemini/config/plugins" ]; then
        for plugin_cfg in "$orig_home/.gemini/config/plugins"/*/mcp_config.json; do
            [ -e "$plugin_cfg" ] || continue
            if _ha_mcp_agy_file_has_enabled_server "$plugin_cfg"; then
                return 0
            fi
        done
    fi
    return 1
}

_ha_mcp_agy_dir_has_workspace_mcp() {
    local base=$1 cdir plugin_cfg pjson rc
    for cdir in .agents .agent _agents _agent; do
        [ -d "$base/$cdir" ] || continue
        if _ha_mcp_agy_file_has_enabled_server "$base/$cdir/mcp_config.json"; then
            return 0
        fi
        if [ -d "$base/$cdir/plugins" ]; then
            for plugin_cfg in "$base/$cdir/plugins"/*/mcp_config.json; do
                [ -e "$plugin_cfg" ] || continue
                if _ha_mcp_agy_file_has_enabled_server "$plugin_cfg"; then
                    return 0
                fi
            done
        fi
        pjson="$base/$cdir/plugins.json"
        if [ -s "$pjson" ]; then
            rc=0
            jq -e '
                if type == "array" then length > 0
                elif type == "object" then length > 0
                else true end
            ' "$pjson" >/dev/null 2>&1 || rc=$?
            if [ "$rc" -ne 1 ]; then
                return 0
            fi
        fi
    done
    return 1
}

_ha_mcp_agy_has_workspace_mcp() {
    local cur parent git_root=""
    cur=$(pwd -P 2>/dev/null) || return 0
    # Find nearest .git root so we scan from cwd up to the repository root
    # (or only cwd if outside a Git repository).
    local probe=$cur
    while :; do
        if [ -e "$probe/.git" ]; then
            git_root=$probe
            break
        fi
        parent=${probe%/*}
        [ -n "$parent" ] || parent=/
        [ "$parent" != "$probe" ] || break
        probe=$parent
    done

    probe=$cur
    while :; do
        if _ha_mcp_agy_dir_has_workspace_mcp "$probe"; then
            return 0
        fi
        if [ -z "$git_root" ] || [ "$probe" = "$git_root" ]; then
            break
        fi
        parent=${probe%/*}
        [ -n "$parent" ] || parent=/
        [ "$parent" != "$probe" ] || break
        probe=$parent
    done
    return 1
}

ha_mcp_agy_signal() {
    [ -z "$ha_mcp_agy_pid" ] || kill -s "$1" "$ha_mcp_agy_pid" 2>/dev/null
    return 0
}

ha_mcp_agy_cleanup() {
    [ -z "$ha_mcp_agy_pid" ] || kill -s KILL "$ha_mcp_agy_pid" 2>/dev/null
    case "$ha_mcp_agy_home" in
        */h-agent-agy.??????*)
            rm -f -- "$ha_mcp_agy_home/.gemini/config/mcp_config.json" 2>/dev/null || true
            rm -rf -- "$ha_mcp_agy_home" 2>/dev/null || {
                sleep 0.1
                rm -rf -- "$ha_mcp_agy_home" 2>/dev/null || true
            } ;;
    esac
    ha_mcp_agy_home=''
    ha_mcp_agy_pid=''
    ha_mcp_agy_active=0
    ha_mcp_agy_token_vars=()
}

_ha_mcp_agy_link_dir_except() {
    local src_dir=$1 dst_dir=$2
    shift 2
    [ -d "$src_dir" ] || return 0
    local entry base skip skipped
    shopt -s dotglob nullglob
    for entry in "$src_dir"/*; do
        base=${entry##*/}
        skipped=0
        for skip in "$@"; do
            if [ "$base" = "$skip" ]; then
                skipped=1
                break
            fi
        done
        [ "$skipped" = 0 ] || continue
        ln -s -- "$entry" "$dst_dir/$base" || {
            shopt -u dotglob nullglob
            return 1
        }
    done
    shopt -u dotglob nullglob
    return 0
}

_ha_mcp_agy_write_config() {
    local selected=$1 target=$2
    local name var names entry_count
    entry_count=$(jq -r 'length' <<<"$selected") || return 1
    if [ "$entry_count" -eq 0 ]; then
        (umask 077 && printf '{"mcpServers":{}}\n' >"$target") || return 1
        return 0
    fi

    # Build a safe name->env_var_name map (var names only, never secret values).
    local var_map='{}'
    names=$(jq -r 'keys[]' <<<"$selected") || return 1
    while IFS= read -r name; do
        [ -n "$name" ] || continue
        var=$(_ha_mcp_agy_token_var "$name")
        ha_mcp_agy_token_vars+=("$var")
        var_map=$(jq -cn --argjson m "$var_map" --arg k "$name" --arg v "$var" '$m + {($k): $v}') || return 1
    done <<<"$names"

    # Read token values exclusively from jq's `env` object so secrets never enter argv.
    (
        umask 077
        jq --argjson vars "$var_map" '
            {
                mcpServers: (
                    to_entries | map(
                        .key as $name |
                        .value as $v |
                        ($vars[$name] // "") as $envvar |
                        (if $envvar != "" then (env[$envvar] // "") else "" end) as $tok |
                        if ($v.url // "") != "" then
                            {
                                key: $name,
                                value: (
                                    {serverUrl: $v.url, disabled: false}
                                    + (if $tok != "" then {headers: {Authorization: ("Bearer " + $tok)}} else {} end)
                                )
                            }
                        else
                            {
                                key: $name,
                                value: (
                                    {command: $v.command, args: ($v.args // []), disabled: false}
                                    + (if ($v.env // null) != null and (($v.env | length) > 0) then {env: $v.env} else {} end)
                                )
                            }
                        end
                    ) | from_entries
                )
            }
        ' <<<"$selected" >"$target"
    ) || return 1
}

ha_mcp_agy() {
    local selected=${1:-"{}"}
    [ "$#" -gt 0 ] && shift

    if ! command -v jq >/dev/null 2>&1; then
        echo 'error: agy MCP isolation requires jq' >&2
        return 2
    fi
    if ! jq -e 'type == "object"' <<<"$selected" >/dev/null 2>&1; then
        echo 'error: ha_mcp_agy expects a JSON object for selected servers' >&2
        return 2
    fi

    ha_mcp_agy_cleanup

    if _ha_mcp_agy_has_workspace_mcp; then
        echo 'error: workspace MCP configuration would run outside h-agent isolation. Disable or remove workspace MCP servers before launching agy.' >&2
        return 2
    fi

    local orig_home=${HOME:-}
    local selected_count
    selected_count=$(jq -r 'length' <<<"$selected") || return 2

    # Clean launch: nothing selected and no enabled native or global-plugin MCP servers.
    if [ "$selected_count" -eq 0 ] && { [ -z "$orig_home" ] || ! _ha_mcp_agy_has_native_enabled "$orig_home"; }; then
        return 0
    fi

    if [ -z "$orig_home" ]; then
        echo 'error: HOME is unset; cannot prepare isolated agy MCP environment' >&2
        return 1
    fi

    ha_mcp_agy_home=$(umask 077 && mktemp -d "${TMPDIR:-/tmp}/h-agent-agy.XXXXXX") || return 1
    trap ha_mcp_agy_cleanup EXIT
    trap 'exit 143' TERM
    trap 'exit 129' HUP
    trap 'exit 130' INT

    if ! (umask 077 && mkdir -p "$ha_mcp_agy_home/.gemini/config"); then
        ha_mcp_agy_cleanup
        return 1
    fi

    # Symlink only existing entries under ~/.gemini/ (except config) and
    # ~/.gemini/config/ (except mcp_config.json, plugins and plugins.json).
    if ! _ha_mcp_agy_link_dir_except "$orig_home/.gemini" "$ha_mcp_agy_home/.gemini" config \
       || ! _ha_mcp_agy_link_dir_except "$orig_home/.gemini/config" "$ha_mcp_agy_home/.gemini/config" mcp_config.json plugins plugins.json; then
        ha_mcp_agy_cleanup
        return 1
    fi

    if ! _ha_mcp_agy_write_config "$selected" "$ha_mcp_agy_home/.gemini/config/mcp_config.json"; then
        ha_mcp_agy_cleanup
        return 1
    fi

    ha_mcp_agy_active=1
    return 0
}

ha_exec_mcp_agy() {
    if [ "${ha_mcp_agy_active:-0}" != 1 ]; then
        exec agy "$@"
    fi
    if [ -z "$ha_mcp_agy_home" ] || [ ! -d "$ha_mcp_agy_home" ]; then
        echo 'error: ha_mcp_agy must succeed before ha_exec_mcp_agy' >&2
        return 3
    fi

    local status var
    trap 'ha_mcp_agy_signal TERM' TERM
    trap 'ha_mcp_agy_signal HUP' HUP
    # The terminal sends Ctrl-C to agy too, so INT is never forwarded.
    trap : INT

    (
        trap - EXIT TERM HUP INT QUIT
        export HOME="$ha_mcp_agy_home"
        for var in ${ha_mcp_agy_token_vars[@]+"${ha_mcp_agy_token_vars[@]}"}; do
            unset "$var"
        done
        exec agy "$@"
    ) <&0 &
    ha_mcp_agy_pid=$!
    while :; do
        status=0
        wait "$ha_mcp_agy_pid" || status=$?
        kill -0 "$ha_mcp_agy_pid" 2>/dev/null || break
    done
    ha_mcp_agy_pid=
    ha_mcp_agy_cleanup
    trap - EXIT TERM HUP INT
    return "$status"
}
