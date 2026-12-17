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

cue() { printf '\033]2;lunch/%s\007' "$1"; }
chapter() {
    cue "$1"
    printf '\033[H\033[2J\n   %s%s  %s/  %s%-40s%s● %slocal model\n   %s' \
        "$white" 'h-agent' "$muted" "$white" "$2" "$mint" "$muted" "$rule"
    printf '─%.0s' {1..76}
    printf '%s\n\n' "$reset"
}

# shellcheck source=examples/terminal/art.sh
source ./art.sh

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
    bash -eo pipefail -c "$command" 2>>../diagnostics | fold -s -w 71 | sed 's/^/     /'
    printf '%s\n' "$reset"
    sleep 2
}

chapter install 'Get started in the terminal'
agent_logo
printf '\n\n'
# The displayed command expands HOME when it runs.
# shellcheck disable=SC2016
step 'Install h-agent from the checkout. The three CLIs are already here.' \
    'make -s install PREFIX="$HOME/.local"'
[[ $(command -v h-agent) == "$HOME/.local/bin/h-agent" ]]
sleep 1.5

chapter quotes 'Start with a text file'
step 'Put the prices and your first question in one file.' 'cat quotes.txt'
cue claude
step 'Name this conversation lunch. Give the file to Claude Code.' \
    'h-agent run claude --session lunch < quotes.txt'
sleep 2

chapter change 'Switch tools, keep the conversation'
step 'Codex gets the earlier prices and budget. Only send the change.' \
    'h-agent run codex --session lunch "And for 45 people?"'
sleep 1
cue grok
step 'Grok Build can follow up without seeing the file again.' \
    'h-agent run grok --session lunch "How much over budget is that?"'
sleep 2

chapter forget 'You decide what to keep'
step 'See your saved conversations.' 'h-agent session list'
step 'Finished? Remove the local copy of this chat.' 'h-agent session forget lunch'
[[ -z $(h-agent session list) ]]
cue endcard
printf '\n'
network_logo
printf '\n                           %sgithub.com/h-network/h-agent%s' "$white" "$reset"
sleep 5
