#!/usr/bin/env bash
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
# Sourced by h-agent for interactive sessions. Results stay in the launcher.
# shellcheck disable=SC2034
hap_resolve_launch_profile() {
    local name=${AGENT_LAUNCH_PROFILE:-default} file values line
    case "$name" in
        .*|*..*|*[!a-zA-Z0-9._-]*)
            echo 'error: invalid AGENT_LAUNCH_PROFILE name' >&2
            return 2 ;;
    esac
    file=${XDG_CONFIG_HOME:-$HOME/.config}/h-agent/profiles/$name.json
    hap_model='' hap_effort=high hap_skip_permissions=1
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
                if .key == "model" or .key == "effort" then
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
    hap_effort=${AGENT_EFFORT-$hap_effort}
    if [[ ${AGENT_SKIP_PERMISSIONS+x} ]]; then
        hap_skip_permissions=${AGENT_SKIP_PERMISSIONS:-1}
    fi
}
