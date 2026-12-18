#!/usr/bin/env bash
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
# Lean Claude launch flags. Source this file, then call it after MCP is applied:
#   ha_lean_claude "$@"
# Appends to the global flags array (and may rewrite its one --settings value).
# Tool selection, model, effort, permissions, capture and resume stay with the
# launcher. Login, hooks, project instructions and explicit MCP are untouched
# (no --bare, no --safe-mode, no --setting-sources).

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

# Succeeds when the caller already chose disallowed tools, in either spelling.
ha_lean_claude_denies() {
    local arg
    for arg in ${flags[@]+"${flags[@]}"} "$@"; do
        [ "$arg" = -- ] && break
        case "$arg" in
            --disallowed-tools|--disallowed-tools=*|--disallowedTools|--disallowedTools=*) return 0 ;;
        esac
    done
    return 1
}

# Succeeds when --tools is given, in the launcher flags or natively, and names
# the Agent tool or the full default set.
ha_lean_claude_tools_allow_agent() {
    local arg listing=0 value
    for arg in ${flags[@]+"${flags[@]}"} "$@"; do
        [ "$arg" = -- ] && break
        case "$arg" in
            --tools) listing=1; continue ;;
            --tools=*) value=${arg#--tools=} ;;
            -*) listing=0; continue ;;
            *) [ "$listing" = 1 ] || continue; value=$arg ;;
        esac
        case ",$value," in
            *,Agent,*|*,Task,*|*,default,*) return 0 ;;
        esac
    done
    return 1
}

# Print the settings files Claude reads for plugins: the user's, the working
# directory's .claude (shared and local) and, inside a git work tree, the
# repository root's settings.local.json. Claude 2.1.311 reads no other file from
# the root (its settings.json is ignored from a subdirectory), no directory
# between, and nothing above the root; neither do we. Outside a git work tree
# only the working directory counts.
ha_lean_claude_settings_files() {
    local dir=$PWD root='' config=${CLAUDE_CONFIG_DIR:-$HOME/.claude}
    printf '%s\0' "$config/settings.json"
    while :; do
        if [ -e "$dir/.git" ]; then root=$dir; break; fi
        [ -n "$dir" ] || break
        dir=${dir%/*}
    done
    printf '%s\0' "$PWD/.claude/settings.json" "$PWD/.claude/settings.local.json"
    if [ -n "$root" ] && [ "$root" != "$PWD" ]; then
        printf '%s\0' "$root/.claude/settings.local.json"
    fi
}

# Print a JSON object that turns off every plugin those files enable. Claude has
# no switch that disables all plugins, and a second --settings replaces the
# first, so the names are read from the files and merged into the launcher's
# single --settings. Files that do not mention enabledPlugins cost no process.
ha_lean_claude_plugins_off() {
    local file text off='{}' part
    while IFS= read -r -d '' file; do
        if [ ! -f "$file" ] || [ ! -r "$file" ]; then continue; fi
        text=$(<"$file")
        case $text in *'"enabledPlugins"'*) ;; *) continue ;; esac
        if ! command -v jq >/dev/null 2>&1; then
            echo 'error: install jq to filter Claude plugin settings or choose a profile with toolset=full.' >&2
            return 2
        fi
        part=$(jq -c '(.enabledPlugins // {}) | if type == "object" then
                      with_entries(select(.value != false) | .value = false) else {} end' \
                   "$file" 2>/dev/null) || continue
        off=$(jq -cn --argjson a "$off" --argjson b "$part" '$a + $b' 2>/dev/null) || continue
    done < <(ha_lean_claude_settings_files)
    printf '%s' "$off"
}

ha_lean_claude_plugins() {
    local off merged i index=-1 current='{}' arg
    # A native --settings is the caller's choice; leave it alone.
    for arg in "$@"; do
        [ "$arg" = -- ] && break
        case "$arg" in --settings|--settings=*) return 0 ;; esac
    done
    off=$(ha_lean_claude_plugins_off) || return $?
    [ "$off" != '{}' ] || return 0
    for ((i = ${#flags[@]} - 2; i >= 0; i--)); do
        if [ "${flags[i]}" = --settings ]; then
            index=$i
            current=${flags[i + 1]}
            break
        fi
    done
    merged=$(jq -ce --argjson off "$off" \
        'if type == "object" then .enabledPlugins = ((.enabledPlugins // {}) + $off) else error end' \
        <<<"$current" 2>/dev/null) || return 0
    if [ "$index" -ge 0 ]; then
        flags[index + 1]=$merged
    else
        flags+=(--settings "$merged")
    fi
}

ha_lean_claude() {
    local denied=Agent
    # Claude also enters print mode when stdout is redirected. A slash-prefixed
    # prompt must not invoke a local skill through run, serve or native print.
    if ! ha_lean_claude_has --disable-slash-commands "$@"; then
        if [[ ! -t 1 ]] || ha_lean_claude_has -p "$@" || ha_lean_claude_has --print "$@"; then
            flags+=(--disable-slash-commands)
        else
            # Keep /model and /effort local, even with Claude's wider toolset.
            denied=Agent,Skill
        fi
    fi
    # Only explicitly supplied servers should enter the default context.
    ha_lean_claude_has --strict-mcp-config "$@" ||
        flags+=(--strict-mcp-config)
    # Installed plugins (their skills, agents, hooks and MCP servers) stay off.
    ha_lean_claude_plugins "$@" || return $?
    # Vendor subagents stay off unless --tools asked for them. The = form is
    # required: a separate value makes the option swallow the prompt argument.
    ha_lean_claude_tools_allow_agent "$@" || ha_lean_claude_denies "$@" ||
        flags+=("--disallowed-tools=$denied")
    return 0
}
