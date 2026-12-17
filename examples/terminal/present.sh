#!/usr/bin/env bash
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
# Run through record.sh. Only install into, and forget sessions in, its fresh home.
set -euo pipefail
[[ -f ../.demo && "$HOME" == "$PWD/../home" && ! -e "$HOME/.h-agent" ]] || {
    echo 'Start the isolated demo with examples/terminal/record.sh.' >&2
    exit 1
}

reset=$'\e[0m'
white=$'\e[38;2;232;241;255m'
blue=$'\e[38;2;114;183;255m'
gold=$'\e[38;2;255;218;99m'
mint=$'\e[38;2;82;224;183m'
muted=$'\e[38;2;133;157;185m'
rule=$'\e[38;2;44;67;91m'
trap 'printf "\033[0m\033[?25h"' EXIT
printf '\033[?25l'

# An 86-column terminal with one highlighted chapter at a time.
chapter() {
    local item
    printf '\033[H\033[2J\n   %s%s  ' "$white" 'h-agent'
    for item in '01  Install' '02  Handoff' '03  History'; do
        if [[ ${item:0:2} == "$1" ]]; then
            printf '   \033[48;2;111;185;255m\033[38;2;9;19;32m %s %s' "$item" "$reset"
        else
            printf '    %s%s %s' "$muted" "$item" "$reset"
        fi
    done
    printf '       %s● %slocal vLLM\n   %s' "$mint" "$white" "$rule"
    printf '─%.0s' {1..80}
    printf '%s\n\n' "$reset"
}

# Draw the lettering in the terminal itself. The cast contains every frame.
wordmark() {
    local lines=() line i
    while IFS= read -r line; do lines+=("$line"); done
    for i in "${!lines[@]}"; do
        printf '\033[38;2;%s;%s;255m%*s%s\n' "$((98-6*i))" "$((225-19*i))" "$1" '' "${lines[i]}"
    done
    printf '%s' "$reset"
}

# Only script literals are commands. Model output goes straight to the display.
step() {
    local explanation=$1 command=$2 line i
    printf '   %s# %s%s\n' "$blue" "$explanation" "$reset"
    sleep 0.3
    printf '   %s$ %s' "$mint" "$gold"
    while IFS= read -r line; do
        for ((i=0; i<${#line}; i+=2)); do
            printf '%s' "${line:i:2}"
            sleep 0.025
        done
        printf '\n'
    done <<< "$command"
    printf '%s' "$white"
    bash -eo pipefail -c "$command" 2>>../diagnostics | sed 's/^/     /'
    printf '%s\n' "$reset"
    sleep 2
}

chapter 01
wordmark 14 <<'ART'
██╗  ██╗       █████╗  ██████╗ ███████╗███╗   ██╗████████╗
██║  ██║      ██╔══██╗██╔════╝ ██╔════╝████╗  ██║╚══██╔══╝
███████║█████╗███████║██║  ███╗█████╗  ██╔██╗ ██║   ██║
██╔══██║╚════╝██╔══██║██║   ██║██╔══╝  ██║╚██╗██║   ██║
██║  ██║      ██║  ██║╚██████╔╝███████╗██║ ╚████║   ██║
╚═╝  ╚═╝      ╚═╝  ╚═╝ ╚═════╝ ╚══════╝╚═╝  ╚═══╝   ╚═╝
ART
printf '\n                %sClaude Code    %s───▶    %sCodex    %s───▶    %sGrok Build%s\n\n\n' \
    "$white" "$mint" "$white" "$mint" "$white" "$reset"
# The displayed shell expands HOME when executing this literal.
# shellcheck disable=SC2016
step 'Install from the checkout. The three vendor CLIs are already here.' \
    'make -s install PREFIX="$HOME/.local"'
[[ $(command -v h-agent) == "$HOME/.local/bin/h-agent" ]]
step 'Start with an empty session list.' 'h-agent session list --json'

chapter 02
printf '   %sOne conversation%s   /   %s--session ops%s\n\n' "$white" "$muted" "$mint" "$reset"
step 'Claude Code picks a name. Save the exchange in ops.' \
    'h-agent run claude --session ops "Pick one moon. Reply with its name only."'
step 'Switch to Codex without repeating the name.' \
    'h-agent run codex --session ops "Make it a .test hostname. Hostname only."'
step 'Ask Grok for the URL and inspect how many turns it received.' \
    "h-agent run grok --session ops --json 'Its HTTPS URL for /health? URL only.' |
       jq -C '{provider, history_turns_included, response}'"

chapter 03
step 'All three CLIs shared one local conversation.' 'h-agent session list --json'
step 'Forget it and check the list again.' \
    'h-agent session forget ops && h-agent session list --json'
printf '\n'
wordmark 5 <<'ART'
██╗  ██╗      ███╗   ██╗███████╗████████╗██╗    ██╗ ██████╗ ██████╗ ██╗  ██╗
██║  ██║      ████╗  ██║██╔════╝╚══██╔══╝██║    ██║██╔═══██╗██╔══██╗██║ ██╔╝
███████║█████╗██╔██╗ ██║█████╗     ██║   ██║ █╗ ██║██║   ██║██████╔╝█████╔╝
██╔══██║╚════╝██║╚██╗██║██╔══╝     ██║   ██║███╗██║██║   ██║██╔══██╗██╔═██╗
██║  ██║      ██║ ╚████║███████╗   ██║   ╚███╔███╔╝╚██████╔╝██║  ██║██║  ██╗
╚═╝  ╚═╝      ╚═╝  ╚═══╝╚══════╝   ╚═╝    ╚══╝╚══╝ ╚═════╝ ╚═╝  ╚═╝╚═╝  ╚═╝
ART
printf '\n                               %sgithub.com/h-network/h-agent%s' "$white" "$reset"
sleep 2
