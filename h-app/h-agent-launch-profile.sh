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

hap_profile_path() {
    case "$1" in
        ''|.*|*..*|*[!a-zA-Z0-9._-]*)
            echo 'error: invalid AGENT_LAUNCH_PROFILE name' >&2
            return 2 ;;
    esac
    printf '%s/h-agent/profiles/%s.json\n' "${XDG_CONFIG_HOME:-$HOME/.config}" "$1"
}

# Called only after probing. Keep the umask and cleanup trap local to this save.
hap_save_provider_profile() (
    local file staged answer window=${4:-} replace=0
    file=$(hap_profile_path "$1") || return 2
    if ! hap_valid_provider "$2" "$3" || [[ -n $window && ! $window =~ ^[1-9][0-9]{0,8}$ ]]; then
        echo 'error: invalid provider URL, model or context window' >&2
        return 2
    fi
    if [[ -L $file || ( -e $file && ! -f $file ) ]]; then
        echo 'error: refusing a symlink or nonregular profile' >&2
        return 1
    fi
    if [[ -f $file ]]; then
        if [[ ! -t 0 ]]; then
            echo 'error: replacing a profile requires interactive confirmation' >&2
            return 1
        fi
        printf 'Replace the entire profile %s and discard all existing preferences? [y/N] ' "$file" >&2
        IFS= read -r answer || return 1
        case "$answer" in
            [yY]|[yY][eE][sS]) replace=1 ;;
            *) echo 'Profile unchanged.' >&2; return 1 ;;
        esac
    fi

    umask 077
    mkdir -p -- "${file%/*}" || return 1
    staged=$(mktemp "${file%/*}/.profile.XXXXXXXX") || return 1
    trap 'rm -f -- "$staged"' EXIT
    jq -n --arg url "$2" --arg model "$3" --argjson window "${window:-null}" '
        {provider_url: $url, model: $model}
        + (if $window then {context_window: $window} else {} end)
    ' >"$staged" || return 1
    if (( replace )); then
        [[ -f $file && ! -L $file ]] && mv -f -- "$staged" "$file" || return 1
    else
        # A concurrent creator must not be overwritten without confirmation.
        ln -- "$staged" "$file" || return 1
    fi
    printf 'Saved profile %s\n' "$file" >&2
)

# shellcheck disable=SC2034
hap_resolve_launch_profile() {
    local name=${AGENT_LAUNCH_PROFILE:-default} file values line
    file=$(hap_profile_path "$name") || return 2
    hap_provider_url='' hap_model='' hap_effort=high hap_skip_permissions=1
    hap_memory=0 hap_subagents=0 hap_web_search=0 hap_cloud_mcp=0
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
                elif (.key | IN("skip_permissions", "memory", "subagents", "web_search", "cloud_mcp")) then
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
