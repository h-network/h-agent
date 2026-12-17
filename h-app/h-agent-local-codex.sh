#!/usr/bin/env bash
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
# Copyright 2026 h-network

# Sourced after tuning. The launcher validates url and appends --model.
ha_local_codex() {
    local arg key base provider definition
    if [[ -z ${url:-} || -z ${AGENT_PROVIDER_MODEL:-} ]]; then
        echo 'error: local Codex requires AGENT_PROVIDER_URL and AGENT_PROVIDER_MODEL' >&2
        return 3
    fi
    while (( $# )); do
        arg=$1
        shift
        case "$arg" in
            --) break ;;
            --oss|--oss=*|--local-provider|--local-provider=*|--remote|--remote=*|\
            -p|-p?*|--profile|--profile=*)
                echo 'error: native Codex provider, remote or profile conflicts with AGENT_PROVIDER_URL' >&2
                return 3 ;;
            -c|--config) key=${1:-}; (( $# == 0 )) || shift ;;
            --config=*) key=${arg#--config=} ;;
            -c?*) key=${arg#-c}; key=${key#=} ;;
            --enable) key=features.${1:-}; (( $# == 0 )) || shift ;;
            --enable=*) key=features.${arg#*=} ;;
            *) continue ;;
        esac
        key=${key%%=*}
        key=${key//[[:space:]\"\']/}
        case "$key" in
            model|model_provider|model_providers|model_providers.*|oss_provider|\
            profile|profiles|profiles.*|openai_base_url|chatgpt_base_url|\
            features.enable_request_compression)
                echo 'error: native Codex configuration conflicts with AGENT_PROVIDER_URL' >&2
                return 3 ;;
        esac
    done

    # A fresh key prevents merging authentication or headers from a saved provider.
    provider="h_agent_local_${BASHPID}_${RANDOM}"
    base=${url//\\/\\\\}
    base=${base//\"/\\\"}
    definition="name=\"h-agent local\",base_url=\"$base/v1\",wire_api=\"responses\""
    definition+=',requires_openai_auth=false,supports_websockets=false'
    if [[ -n ${AGENT_PROVIDER_TOKEN:-} ]]; then
        export AGENT_PROVIDER_TOKEN
        definition+=',env_key="AGENT_PROVIDER_TOKEN"'
    fi
    unset OPENAI_API_KEY CODEX_API_KEY OPENAI_BASE_URL
    # Consumed by the shared launcher.
    # shellcheck disable=SC2034
    model=$AGENT_PROVIDER_MODEL
    flags+=(
        -c "model_provider=\"$provider\""
        -c "model_providers.$provider={$definition}"
        -c features.enable_request_compression=false
        -c features.api_key_model_discovery=false
        -c features.remote_plugin=false
        -c features.plugin_discovery_prefetch=false
        -c check_for_update_on_startup=false
        -c analytics.enabled=false
        -c feedback.enabled=false
        -c 'otel.exporter="none"'
        -c 'otel.trace_exporter="none"'
        -c 'otel.metrics_exporter="none"'
    )
}
