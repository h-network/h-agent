#!/usr/bin/env bash
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
# Per-run tuning only. Never source a user's profile as shell code.

ha_profiles_file() {
    printf '%s' "${AGENT_PROFILE_FILE:-$HOME/.config/h-agent/profiles.json}"
}

# Read one document. Keep arbitrary keys, paths, credentials and native flags
# out of profiles. Never print jq's input snippets on a parse/validation error.
ha_read_profiles() {
    local file=$1
    if [ ! -f "$file" ] || [ ! -r "$file" ]; then
        echo 'error: cannot read profiles.json. Check AGENT_PROFILE_FILE.' >&2
        return 2
    fi
    if ! command -v jq >/dev/null 2>&1; then
        echo 'error: profiles.json requires jq' >&2
        return 2
    fi
    # A parsed jq object has already lost duplicate keys. Each stream value
    # closes one path, with nonempty containers closed by a one-element event.
    jq --stream -cse '
        def only($allowed): type == "object" and ((keys - $allowed) | length == 0);
        def scalar_id: type == "string" and test("^[A-Za-z0-9_][A-Za-z0-9._:/+@~-]*\\z");
        def level($cli):
            . as $e | type == "string" and
            (if $cli == "codex" then ["none","minimal","low","medium","high","xhigh","max","ultra"]
             elif $cli == "grok" then ["none","minimal","low","medium","high","xhigh","max"]
             elif $cli == "agy" then ["none","low","medium","high","xhigh","max"]
             else ["low","medium","high","xhigh","max"] end | index($e)) != null;
        def vendors:
            only(["claude","codex","agy","grok"]) and all(to_entries[];
                .key as $cli | .value | type == "array" and length > 0 and
                all(.[]; only(["model","effort"]) and (.model | scalar_id) and
                    (if has("effort") then .effort | level($cli) else true end)));
        def count($max): type == "number" and . == floor and . >= 0 and . <= $max;
        def profile:
            only(["effort","vendors","toolset","claude_tools","mcp_servers",
                  "history_turns","history_age","history_budget_bytes"]) and
            (if has("history_turns") then .history_turns | count(64) else true end) and
            (if has("history_budget_bytes") then .history_budget_bytes | count(1048576) else true end) and
            (if has("history_age") then .history_age |
                type == "string" and test("^[1-9][0-9]{0,8}[mhd]\\z") else true end) and
            (if has("toolset") then .toolset == "lean" or .toolset == "full" else true end) and
            (if has("effort") then .effort | level("common") else true end) and
            (if has("vendors") then .vendors | vendors else true end) and
            (if has("claude_tools") then .claude_tools |
                type == "array" and length > 0 and
                (. - ["Bash","Read","Write","Edit","Glob","Grep"] | length == 0)
             else true end) and
            (if has("mcp_servers") then .mcp_servers |
                type == "array" and length == (unique | length) and
                all(.[]; type == "string" and test("^[A-Za-z0-9_-]+\\z"))
             else true end);
        map(if length == 1 then .[0][:-1] else .[0] end) as $paths |
        select(($paths | unique | length) == length) |
        fromstream(.[]) |
        select(only(["vendors","profiles"]) and
            (if has("vendors") then .vendors | vendors else true end) and
            (if has("profiles") then .profiles | type == "object" and all(to_entries[];
                (.key | test("^[A-Za-z0-9_][A-Za-z0-9_.-]*\\z")) and (.value | profile))
             else true end))' "$file" 2>/dev/null || {
        echo 'error: invalid profiles.json. Check vendors, model and effort pairs, history limits, tools and MCP names. Unknown fields are rejected.' >&2
        return 2
    }
}

ha_profile_command() {
    case "${1:-}" in
        help|-h|--help)
            echo 'usage: h-agent profile <list|check>'
            echo 'Read AGENT_PROFILE_FILE (default ~/.config/h-agent/profiles.json).'
            return 0 ;;
        list|check) [ "$#" = 1 ] || return 2 ;;
        *) echo 'usage: h-agent profile <list|check>' >&2; return 2 ;;
    esac
    local file config
    file=$(ha_profiles_file)
    if [ "$1" = list ] && [ ! -e "$file" ] && [ -z "${AGENT_PROFILE_FILE:-}" ]; then return 0; fi
    config=$(ha_read_profiles "$file") || return $?
    if [ "$1" = check ]; then
        echo 'profiles.json is valid'
    else
        jq -r '.profiles // {} | keys[]' <<<"$config"
    fi
}

# Inspect native overrides without consuming or reconstructing the caller's
# actual argv. Only the local function's positional parameters are shifted.
ha_resolve_tuning() {
    local vendor=$1 file profile=${AGENT_PROFILE:-} config selected arg setting
    local native_model="" native_effort=0 native_tools=0 native_mcp=0 key
    model=""
    effort=high
    toolset=lean
    tools=Bash
    profile_mcp=null
    resume=${AGENT_RESUME:-0}
    case "$resume" in
        0|1) ;;
        *) echo 'error: AGENT_RESUME must be 0 or 1' >&2; return 2 ;;
    esac
    shift
    while [ "$#" -gt 0 ]; do
        arg=$1
        shift
        case "$vendor:$arg" in
            *:--) break ;;
            codex:resume|codex:fork|claude:-c|grok:-c|agy:-c|*:-r|*:--continue|*:--resume|*:--resume=*|agy:--conversation|agy:--conversation=*) resume=0 ;;
            *:--model|codex:-m|grok:-m) native_model=${1:-}; [ "$#" = 0 ] || shift ;;
            *:--model=*|codex:-m=*|grok:-m=*) native_model=${arg#*=} ;;
            codex:-m?*|grok:-m?*) native_model=${arg#-m} ;;
            # Changing the directory or native profile could change the set
            # enumerated by codex mcp list before the launch.
            codex:--cd|codex:--cd=*|codex:-C*|codex:--profile|codex:--profile=*|codex:-p*) native_mcp=1 ;;
            codex:--remote|codex:--remote=*|grok:--cwd|grok:--cwd=*|grok:-C*|grok:--worktree|grok:--worktree=*)
                echo 'error: cannot isolate native MCP servers across workspaces. Start h-agent in the target directory.' >&2
                return 2 ;;
            codex:-c|codex:--config|codex:--config=*|codex:-c?*)
                case "$arg" in
                    -c|--config) setting=${1:-}; [ "$#" = 0 ] || shift ;;
                    --config=*) setting=${arg#--config=} ;;
                    *) setting=${arg#-c}; setting=${setting#=} ;;
                esac
                key=${setting%%=*}
                key=${key//[[:space:]\"\']/}
                case "$key" in
                    mcp_servers|mcp_servers.*|project_root_markers|projects|projects.*|profile|profiles|profiles.*)
                        echo 'error: native MCP or project config conflicts with per-launch filtering. Use h-agent mcp add or a native profile.' >&2
                        return 2 ;;
                esac
                case "$setting" in
                    model=*) native_model=${setting#model=}; native_model=${native_model%\"}; native_model=${native_model#\"} ;;
                    model_reasoning_effort=*) native_effort=1 ;;
                esac ;;
            *:--effort|*:--effort=*|grok:--reasoning-effort|grok:--reasoning-effort=*) native_effort=1 ;;
            claude:--tools|claude:--tools=*) native_tools=1 ;;
            claude:--mcp-config|claude:--mcp-config=*)
                if [ "${AGENT_MCP:-1}" = 0 ]; then
                    echo 'error: native MCP configuration conflicts with AGENT_MCP=0' >&2
                    return 2
                fi
                native_mcp=1 ;;
        esac
    done
    file=$(ha_profiles_file)
    if [ -e "$file" ] || [ -n "${AGENT_PROFILE_FILE:-}" ] || [ -n "$profile" ]; then
        config=$(ha_read_profiles "$file") || return $?
        # A requested model may select a later pair. Never apply the first
        # model's effort to a different explicit model, or retry a failed run.
        selected=$(jq -ce --arg vendor "$vendor" --arg name "$profile" \
            --arg model "${native_model:-${AGENT_MODEL:-}}" \
            --arg explicit "${AGENT_MODEL+x}${AGENT_PROVIDER_URL:+x}" '
            (if $name == "" then {} else .profiles[$name] end) as $p |
            select($p != null) |
            ($p.vendors[$vendor] // []) as $local |
            (.vendors[$vendor] // []) as $base |
            (if $model != "" or $explicit != "" then $model else ($local[0].model // $base[0].model) end) as $id |
            {model: $id,
             effort: (($local | map(select(.model == $id))[0].effort) // $p.effort //
                      ($base | map(select(.model == $id))[0].effort) // "high"),
             toolset: ($p.toolset // "lean"),
             tools: ($p.claude_tools | if . then join(" ") else null end),
             mcp: $p.mcp_servers}' <<<"$config") || {
            echo 'error: unknown AGENT_PROFILE. Run h-agent profile list.' >&2
            return 2
        }
        model=$(jq -r '.model // empty' <<<"$selected")
        effort=$(jq -r '.effort' <<<"$selected")
        toolset=$(jq -r '.toolset' <<<"$selected")
        if [ "$toolset" = full ]; then tools="Bash Read Write Edit Glob Grep"; fi
        tools=$(jq -r --arg default "$tools" '.tools // $default' <<<"$selected")
        profile_mcp=$(jq -c '.mcp' <<<"$selected")
    fi
    model=${AGENT_MODEL-$model}
    effort=${AGENT_EFFORT-$effort}
    tools=${AGENT_CLAUDE_TOOLS-$tools}
    if [ -n "$native_model" ]; then model=""; fi
    if [ "$native_effort" = 1 ]; then effort=""; fi
    if [ "$native_tools" = 1 ]; then tools=""; fi
    if [ "$profile_mcp" != null ] && [ "$native_mcp" = 1 ]; then
        echo 'error: cannot combine native MCP, Codex directory or native profile overrides with a profile server list' >&2
        return 2
    fi
    if [ -n "${AGENT_PROVIDER_URL:-}" ]; then
        if [ -n "$native_model" ] || [ -n "${AGENT_MODEL:-}" ]; then
            echo 'error: use AGENT_PROVIDER_MODEL to select the local model' >&2
            return 2
        fi
        model=""
    fi
    return 0
}
