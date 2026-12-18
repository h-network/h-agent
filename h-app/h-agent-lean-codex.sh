#!/usr/bin/env bash
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
# Copyright 2026 h-network

# Sourced by h-agent. Leave native MCP and the launcher's server flags intact.
ha_lean_codex() {
    local arg key setting supplied
    local -a overrides=() defaults=(
        features.multi_agent=false features.multi_agent_v2=false
        features.apps=false features.plugins=false
        features.memories=false features.view_image=false features.image_generation=false
        features.goals=false features.sleep_tool=false features.tool_suggest=false
        features.skip_host_skill_discovery=true features.skill_search=false
        skills.include_instructions=false cloud.skills.enabled=false
        skills.bundled.enabled=false 'web_search="disabled"'
        tools.experimental_request_user_input.enabled=false tools.update_plan.enabled=false
    )
    while (( $# )); do
        arg=$1
        shift
        case "$arg" in
            --) break ;;
            --search) overrides+=(web_search); continue ;;
            --enable|--disable|-c|--config)
                (( $# )) || break
                [[ $1 != -- ]] || break
                case "$arg" in
                    --enable|--disable) key=features.$1 ;;
                    *) key=${1%%=*} ;;
                esac
                shift ;;
            --enable=*|--disable=*) key=features.${arg#*=} ;;
            --config=*) key=${arg#*=}; key=${key%%=*} ;;
            -c?*) key=${arg#-c}; key=${key#=}; key=${key%%=*} ;;
            *) continue ;;
        esac
        overrides+=("${key//[[:space:]]/}")
    done

    for setting in "${defaults[@]}"; do
        key=${setting%%=*}
        for supplied in "${overrides[@]}"; do
            # A native inline table may override a whole subtree.
            [[ $key == "$supplied" || $key == "$supplied".* ]] && continue 2
        done
        flags+=(-c "$setting")
    done
    return 0
}
