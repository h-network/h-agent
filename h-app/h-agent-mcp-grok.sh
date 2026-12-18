#!/usr/bin/env bash
# The launcher sets self_dir, toolset, mcp_active, mcp_names and mcp_selected.
# shellcheck disable=SC2154
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
# Grok's tool filters hide MCP operations, but the client still connects.
# Apply all native add/disable commands to one private config per launch.

ha_grok_private_config() {
    # Local inference has already prepared an isolated GROK_HOME.
    if [ -n "${AGENT_PROVIDER_URL:-}" ]; then return 0; fi
    local source=${GROK_HOME:-$HOME/.grok} item
    if [[ $source != /* ]]; then source=$PWD/$source; fi
    # shellcheck source=h-app/h-agent-local-grok.sh
    . "$self_dir/h-agent-local-grok.sh" || return 2
    ha_grok_create_home || return 2
    # Preserve native settings, including the operator's approval policy.
    # Never point the config writer at the original file, even via a symlink.
    if [ -e "$source/config.toml" ]; then
        if [ ! -f "$source/config.toml" ] ||
           ! (umask 077 && cat <"$source/config.toml" >"$ha_local_grok_home/config.toml"); then
            echo 'error: cannot prepare private Grok settings' >&2
            return 2
        fi
    fi
    # Preserve native resume even if the first ever session uses MCP.
    if [ -d "$source" ] && [ ! -e "$source/sessions" ]; then
        (umask 077 && mkdir -p -- "$source/sessions") || return 2
    fi
    for item in hooks hooks.json sessions trusted_folders.toml trusted-plugins \
                agents skills plugins installed-plugins mcp_preferences.json \
                managed_config.toml requirements.toml; do
        if [ -e "$source/$item" ]; then
            ln -s -- "$source/$item" "$ha_local_grok_home/$item" || return 2
        fi
    done
    # Grok reads and refreshes the selected login in its original location.
    if [ -z "${GROK_AUTH_PATH:-}" ] && [ -f "$source/auth.json" ]; then
        export GROK_AUTH_PATH="$source/auth.json"
    fi
    export GROK_HOME=$ha_local_grok_home
}

# Grok can have both project and user definitions for one name. Check all
# matches before launch or allowing 'mcp add' to write a private file.
grok_mcp_state() {
    jq -r --arg name "$1" --argjson entry "$2" --arg auth "$3" '
        map(select(.name == $name)) |
        if length == 0 then "missing"
        elif all(.[]; .enabled != false and (
            if $entry.url then .url == $entry.url and (.headers.Authorization // "") == $auth
            else .command == $entry.command and (.args // []) == ($entry.args // [])
                 and (.env // {}) == ($entry.env // {}) end))
        then "present"
        else "conflict" end'
}

ha_mcp_grok() {
    local inventory native='[]' excluded name entry header var url state item
    local -a add
    # Inspect also sees .mcp.json, plugin servers and compatibility sources
    # missing from mcp list. Include project entries even if trust is pending.
    export GROK_CLAUDE_MCPS_ENABLED=false GROK_CURSOR_MCPS_ENABLED=false GROK_MANAGED_MCPS_ENABLED=false
    if ! inventory=$(GROK_FOLDER_TRUST=0 grok inspect --json </dev/null 2>/dev/null |
        jq -ecs 'select(length == 1) | .[0] |
            select((.plugins|type) == "array" and (.mcpServers|type) == "array") |
            (if any(.plugins[]; .enabled != false) then "plugins" else "clear" end),
            (.mcpServers | map(.name) | unique |
             if all(.[]; type == "string" and test("^[A-Za-z0-9_][A-Za-z0-9_.:-]*\\z")) then . else error end)' 2>/dev/null); then
        echo 'error: cannot check Grok plugins and MCP servers. Check grok inspect --json and jq.' >&2
        return 2
    fi
    if [ "$toolset" = lean ] && [[ $inventory == '"plugins"'* ]]; then
        echo 'error: Grok plugins are enabled. Disable them in Grok or choose a profile with toolset=full.' >&2
        return 2
    fi
    inventory=${inventory#*$'\n'}
    if [[ $inventory == '[]' && $mcp_active = 0 ]]; then return 0; fi
    excluded=$(jq -r --argjson wanted "$mcp_names" '(. - $wanted)[]' <<<"$inventory") || return 2
    if [ "$mcp_active" = 1 ]; then
        if ! native=$(GROK_FOLDER_TRUST=0 grok mcp list --json </dev/null 2>/dev/null |
            jq -ecs 'select(length == 1) | .[0] | select(type == "array")' 2>/dev/null); then
            echo 'error: cannot list Grok MCP servers to check for conflicting names' >&2
            return 2
        fi
    fi
    ha_grok_private_config || return $?
    while IFS= read -r name; do
        [ -n "$name" ] || continue
        if ! grok mcp disable "$name" </dev/null >/dev/null 2>&1; then
            echo 'error: could not isolate native Grok MCP servers' >&2
            return 2
        fi
    done <<<"$excluded"
    [ "$mcp_active" = 1 ] || return 0
    local names
    names=$(jq -r '.[]' <<<"$mcp_names") || return 2
    while IFS= read -r name; do
        entry=$(jq -c --arg n "$name" '.[$n]' <<<"$mcp_selected") || return 2
        var=$(mcp_token_var "$name")
        url=$(jq -r '.url // empty' <<<"$entry")
        header=''
        if [ -n "${!var:-}" ]; then header="Bearer \${$var}"; fi
        state=$(grok_mcp_state "$name" "$entry" "$header" <<<"$native") || return 2
        if [ "$state" = present ]; then continue; fi
        if [ "$state" != missing ] || jq -e --arg n "$name" 'index($n) != null' <<<"$inventory" >/dev/null; then
            echo "error: MCP server '$name' differs in Grok. Resolve the name conflict before launch." >&2
            return 2
        fi
        add=(grok mcp add)
        if [ -n "$url" ]; then
            add+=(--transport http)
            [ -z "$header" ] || add+=(--header "Authorization: $header")
            add+=("$name" "$url")
        else
            while IFS= read -r -d '' item; do add+=(-e "$item"); done < <(
                jq -j '.env // {} | to_entries[] | "\(.key)=\(.value)\u0000"' <<<"$entry")
            add+=("$name" --)
            while IFS= read -r -d '' item; do add+=("$item"); done < <(
                jq -j '[.command] + (.args // []) | .[] + "\u0000"' <<<"$entry")
        fi
        if ! "${add[@]}" </dev/null >/dev/null 2>&1; then
            echo "error: could not configure Grok MCP server '$name' for this launch" >&2
            return 2
        fi
    done <<<"$names"
}
