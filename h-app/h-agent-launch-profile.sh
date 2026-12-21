#!/usr/bin/env bash
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
# Sourced by h-agent for interactive sessions and run. Results stay in the launcher.

# Accept an HTTP(S) base with an optional port and path, without credentials.
hap_valid_provider() {
    local endpoint='^https?://([a-zA-Z0-9_][a-zA-Z0-9._-]*|\[[a-fA-F0-9:]*:[a-fA-F0-9:]+\])(:([0-9]{1,5}))?(/[a-zA-Z0-9._~%/-]*)?$'
    local invalid_model='[[:space:][:cntrl:]"\\]'
    [[ -n $2 && $2 != -* && ! $2 =~ $invalid_model && $1 =~ $endpoint ]] || return 1
    local port=${BASH_REMATCH[3]}
    [[ -z $port ]] || (( 10#$port > 0 && 10#$port <= 65535 ))
}

# shellcheck disable=SC2034
hap_resolve_launch_profile() {
    local name=${AGENT_LAUNCH_PROFILE:-default} file values line
    case "$name" in
        .*|*..*|*[!a-zA-Z0-9._-]*)
            echo 'error: invalid AGENT_LAUNCH_PROFILE name' >&2
            return 2 ;;
    esac
    file=${XDG_CONFIG_HOME:-$HOME/.config}/h-agent/profiles/$name.json
    hap_provider_url='' hap_model='' hap_effort=high hap_skip_permissions=1
    hap_memory=0 hap_subagents=0 hap_web_search=0
    hap_auto_compact=600000 hap_context_window=''

    if [[ $name != default || -e $file || -L $file ]]; then
        if [[ ! -f $file || ! -r $file ]]; then
            echo "error: missing or unreadable launch profile: $file" >&2
            return 2
        fi
        if ! command -v jq >/dev/null; then
            echo 'error: reading launch profiles requires jq' >&2
            return 2
        fi
        # Validate one complete object before assigning any fields.
        values=$(jq -sr '
            def valid:
                if .key == "provider_url" then
                    .value | type == "string" and length > 0 and (test("[[:cntrl:]]") | not)
                elif .key == "model" or .key == "effort" then
                    .value | type == "string" and (test("[[:cntrl:]]") | not)
                elif .key == "auto_compact" or .key == "context_window" then
                    .value | type == "number" and . > 0 and . <= 999999999 and . == floor
                elif (.key | IN("skip_permissions", "memory", "subagents", "web_search")) then
                    .value | type == "boolean"
                else false end;
            if length == 1 and (.[0] | type == "object" and all(to_entries[]; valid)) then
                .[0] | to_entries[] | .key + "=" + (.value |
                    if . == true then "1" elif . == false then "0"
                    elif type == "number" then floor | tostring else . end)
            else error("invalid launch profile") end
        ' <"$file" 2>/dev/null) || {
            echo "error: invalid launch profile: $file" >&2
            return 2
        }
        while IFS= read -r line; do
            [[ -z $line ]] || printf -v "hap_${line%%=*}" '%s' "${line#*=}"
        done <<<"$values"
    fi
    if [[ -n $hap_provider_url ]] && ! hap_valid_provider "$hap_provider_url" "$hap_model"; then
        echo 'error: local launch profile requires a valid provider_url and model' >&2
        return 2
    fi
    hap_effort=${AGENT_EFFORT-$hap_effort}
    if [[ ${AGENT_SKIP_PERMISSIONS+x} ]]; then
        hap_skip_permissions=${AGENT_SKIP_PERMISSIONS:-1}
    fi
}
