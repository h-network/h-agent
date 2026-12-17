#!/usr/bin/env bash
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
# Run only through record.sh, with disposable files, history and install prefix.
set -euo pipefail
[[ -f ../.demo && "$HOME" == "$PWD/../home" && ! -e "$HOME/.h-agent" && "$PWD" == */project ]] || {
    echo 'Start the isolated demo with examples/terminal/record.sh.' >&2
    exit 1
}

reset=$'\e[0m'
white=$'\e[38;2;232;241;255m'
blue=$'\e[38;2;114;183;255m'
gold=$'\e[38;2;255;218;99m'
mint=$'\e[38;2;82;224;183m'
muted=$'\e[38;2;144;164;186m'
rule=$'\e[38;2;50;71;91m'
trap 'printf "\033[0m\033[?25h"' EXIT
printf '\033[?25l'

cue() { printf '\033]2;incident/%s\007' "$1"; }
chapter() {
    cue "$1"
    printf '\033[H\033[2J\n  %s%s  %s/  %s%-33s%s● %slocal model\n  %s' \
        "$white" h-agent "$muted" "$white" "$2" "$mint" "$muted" "$rule"
    printf '─%.0s' {1..64}
    printf '%s\n\n' "$reset"
}

# Only script literals are commands. Model output is data, never shell input.
step() {
    local id=$1 explanation=$2 command=$3 line i
    cue "$id"
    printf '  %s# %s%s\n' "$blue" "$explanation" "$reset"
    sleep 0.4
    printf '  %s$ %s' "$mint" "$gold"
    while IFS= read -r line; do
        for ((i=0; i<${#line}; i+=2)); do
            printf '%s' "${line:i:2}"
            sleep 0.04
        done
        printf '\n'
    done <<< "$command"
    cue "$id-start"
    printf '%s' "$white"
    bash -eo pipefail -c "$command" 2>>../diagnostics | fold -s -w 60 | sed 's/^/    /'
    cue "$id-done"
    printf '%s\n' "$reset"
    sleep 2
}

# shellcheck source=examples/terminal/art.sh
source ./art.sh
chapter setup 'Get started'
agent_logo
printf '\n\n'
# shellcheck disable=SC2016
step install 'Install from the checkout. The CLIs are already here.' \
    'make -s install PREFIX="$HOME/.local"'
[[ $(command -v h-agent) == "$HOME/.local/bin/h-agent" ]]
sleep 1

chapter incident 'erp   /   Claude Code'
step diagnose 'Start one investigation with the router snapshots.' \
    'h-agent run claude --session erp < incident.txt'
sleep 5

# The only copy of the input in the disposable project goes away here.
# Follow-up prompts never attach the incident or read another CLI's output.
rm -- incident.txt
chapter prefix 'erp   /   Claude Code'
step prefix 'Make the most recent exchange just about the prefix.' \
    'h-agent run claude --session erp \
    "Give only the missing prefix in CIDR format."'
sleep 4

# Keep the CLI, session and question identical. Only the recall limit changes.
recall() {
    local turns=$1 question
    question='From this chat only, give the missing IPv4 prefix
    and change ID. Use UNKNOWN for each missing value.
    One line. No tools.'
    chapter "recall-$turns" 'erp   /   Codex'
    step "ask-$turns" "$2" \
        "h-agent run codex --session erp --history-turns $turns \\
    \"$question\""
    sleep 4
}
recall 1 'Give Codex the last exchange with Claude.'
recall 0 'Ask the same question with no prior exchanges.'
recall 4 'Include all four exchanges, back to the original report.'

chapter repair 'erp   /   Grok Build'
step fix 'Ask a third assistant to use the whole investigation.' \
    'h-agent run grok --session erp --history-turns 5 \
    "Based on this chat, how do we restore ERP?
    Reset BGP? 25 words, no tools."'
sleep 5

chapter memory 'Local history'
step list 'One saved chat across all three assistants.' 'h-agent session list'
[[ $(h-agent session list) == erp ]]
step forget 'Remove this local conversation when you are done.' \
    'h-agent session forget erp'
step verify 'Check that the list is empty.' 'h-agent session list'
[[ -z $(h-agent session list) ]]
cue end
sleep 1
