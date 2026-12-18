#!/usr/bin/env bash
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
# Copyright 2026 h-network
#
# Run Grok Build against a local Chat Completions endpoint. Meant to be
# sourced, not executed.
#
#   ha_local_grok "$@"               validate the endpoint, set the globals
#                                    `model` (a local alias) and `url`, create
#                                    and export a private GROK_HOME
#   ha_exec_local_grok "${flags[@]}" "$@"
#                                    run grok in place of exec, then clean up
#
# Reads `url` (or AGENT_PROVIDER_URL), AGENT_PROVIDER_MODEL and the optional
# AGENT_PROVIDER_TOKEN. Call ha_local_grok before apply_mcp: the private
# GROK_HOME holds one generated config.toml, so MCP registrations and every
# later grok command use it and the real ~/.grok is never read or written.
# HOME is unchanged. The home has no login, and vendor credentials and
# endpoint overrides are removed from the environment, so a run cannot fall
# back to the hosted service. The token travels only in grok's environment,
# never in a file or an argument vector, and grok's tool shells do not
# inherit it. The home is removed on exit and on TERM, HUP or INT. ha_local_grok
# replaces any EXIT trap.
#
# Native session history is temporary. Use h-agent run grok --session NAME
# for cross-launch continuity.

ha_local_grok_alias=h-local
ha_local_grok_home=
ha_local_grok_pid=

ha_local_grok() {
    local arg
    for arg in "$@"; do
        case "$arg" in
            --) break ;;
            --continue|-c|--resume|--resume=*|-r|--fork-session)
                echo 'error: local Grok has a temporary home. Use h-agent run grok --session NAME for continuity.' >&2
                return 3 ;;
        esac
    done
    local raw=${url:-${AGENT_PROVIDER_URL:-}} id=${AGENT_PROVIDER_MODEL:-}
    if [ -z "$raw" ] || [ -z "$id" ]; then
        echo 'error: a local Grok run needs AGENT_PROVIDER_URL and AGENT_PROVIDER_MODEL' >&2
        return 3
    fi
    case "$raw$id" in
        *[[:cntrl:][:space:]\"\\]*)
            echo 'error: AGENT_PROVIDER_URL and AGENT_PROVIDER_MODEL cannot contain whitespace, quotes or backslashes' >&2
            return 3 ;;
    esac
    raw=${raw%"${raw##*[!/]}"}
    raw=${raw%/v1}
    raw=${raw%"${raw##*[!/]}"}
    case "$raw" in
        http://?*|https://?*) ;;
        *) echo 'error: AGENT_PROVIDER_URL must be an http:// or https:// server address' >&2
           return 3 ;;
    esac
    case "$raw" in
        *[@?#]*)
            echo 'error: AGENT_PROVIDER_URL must not contain credentials, a query or a fragment' >&2
            return 3 ;;
    esac
    ha_grok_create_home || return 1
    if ! (umask 077 && cat >"$ha_local_grok_home/config.toml" <<TOML
[features]
telemetry = false
[cli]
auto_update = false
[models]
default = "$ha_local_grok_alias"
[shell_environment_policy]
exclude = ["H_AGENT_LOCAL_GROK_KEY", "AGENT_PROVIDER_*"]
[model.$ha_local_grok_alias]
model = "$id"
name = "Local $id"
base_url = "$raw/v1"
env_key = "H_AGENT_LOCAL_GROK_KEY"
api_backend = "chat_completions"
TOML
    ); then
        ha_local_grok_cleanup
        return 1
    fi
    export GROK_HOME=$ha_local_grok_home GROK_DISABLE_AUTOUPDATER=1 GROK_TELEMETRY_ENABLED=0
    unset XAI_API_KEY GROK_CODE_XAI_API_KEY GROK_MODELS_BASE_URL GROK_MODELS_LIST_URL \
        GROK_CLI_CHAT_PROXY_BASE_URL GROK_CONFIG GROK_CONFIG_PATH \
        GROK_AUTH_PROVIDER_COMMAND GROK_AUTH_PROVIDER_LABEL GROK_AUTH_TOKEN_TTL \
        GROK_OIDC_ISSUER GROK_OIDC_CLIENT_ID GROK_DEPLOYMENT_KEY
    # The shared launcher appends --model.
    # shellcheck disable=SC2034
    model=$ha_local_grok_alias
    url=$raw
}

ha_local_grok_signal() {
    [ -z "$ha_local_grok_pid" ] || kill -s "$1" "$ha_local_grok_pid" 2>/dev/null
    return 0
}

ha_local_grok_cleanup() {
    [ -z "$ha_local_grok_pid" ] || kill -s KILL "$ha_local_grok_pid" 2>/dev/null
    case "$ha_local_grok_home" in
        */h-agent-grok.??????*) rm -rf -- "$ha_local_grok_home" ;;
    esac
    ha_local_grok_home=''
    ha_local_grok_pid=''
}

ha_exec_local_grok() {
    local status
    if [ -z "$ha_local_grok_home" ] || [ "${GROK_HOME:-}" != "$ha_local_grok_home" ]; then
        echo 'error: ha_local_grok must succeed before ha_exec_local_grok' >&2
        return 3
    fi
    trap 'ha_local_grok_signal TERM' TERM
    trap 'ha_local_grok_signal HUP' HUP
    # The terminal sends Ctrl-C to grok too, so INT is never forwarded.
    trap : INT
    # An asynchronous child lets this shell run its traps while grok runs,
    # and stays in the terminal's foreground group. <&0 keeps its stdin.
    (
        trap - EXIT TERM HUP INT QUIT
        if [ -n "${AGENT_PROVIDER_URL:-}" ]; then
            H_AGENT_LOCAL_GROK_KEY=${AGENT_PROVIDER_TOKEN:-local-endpoint-no-token}
            export H_AGENT_LOCAL_GROK_KEY
            unset AGENT_PROVIDER_TOKEN
        fi
        exec grok "$@"
    ) <&0 &
    ha_local_grok_pid=$!
    while :; do
        wait "$ha_local_grok_pid"
        status=$?
        kill -0 "$ha_local_grok_pid" 2>/dev/null || break
    done
    ha_local_grok_pid=
    ha_local_grok_cleanup
    trap - EXIT TERM HUP INT
    return "$status"
}

ha_grok_create_home() {
    ha_local_grok_cleanup
    ha_local_grok_home=$(umask 077 && mktemp -d "${TMPDIR:-/tmp}/h-agent-grok.XXXXXX") || return 1
    trap ha_local_grok_cleanup EXIT
    trap 'exit 143' TERM
    trap 'exit 129' HUP
    trap 'exit 130' INT
}
