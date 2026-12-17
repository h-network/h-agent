#!/usr/bin/env bash
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
# Run only through record.sh, with disposable files, history and install prefix.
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

chapter routes 'BGP   /   Codex'
step bgp 'Why is the ERP route hidden?' \
    'h-agent run codex --session bgp < bgp-incident.txt'
sleep 5

chapter internal 'OSPF   /   Claude Code'
step ospf 'What changed during maintenance?' \
    'h-agent run claude --session ospf < ospf-incident.txt'
sleep 5

chapter extract 'OSPF   /   Claude Code'
step note 'Save one finding to a file.' \
    'h-agent run claude --session ospf \
    "Which OSPF advertisement stopped, and why? One sentence." \
    > finding.txt'
# Stop the recording if the lab answer resembles a transcript or includes
# the change ID. For real data, review the entire finding before sharing.
[[ -s finding.txt && $(wc -c < finding.txt) -le 350 ]]
! grep -Eq 'CHG-4817|ops@|ge-0/0/0|10\.0\.7\.1' finding.txt || exit 1
step read 'Read exactly what the other agent will receive.' 'cat finding.txt'
sleep 4

chapter connect 'BGP   /   Codex'
step handoff 'Give the BGP conversation only that finding.' \
    'h-agent run codex --session bgp < finding.txt'
sleep 6

chapter report 'BGP   /   Grok Build'
step brief 'Switch assistants. Keep the BGP conversation.' \
    'h-agent run grok --session bgp \
    "Brief managers on ERP. No jargon. Fix pending. 25 words."'
sleep 5

chapter memory 'Choose what to keep'
step list 'Two named conversations.' 'h-agent session list'
step forget 'Remove the local OSPF chat.' 'h-agent session forget ospf'
step kept 'The BGP conversation still holds the shared finding.' 'h-agent session list'
[[ $(h-agent session list) == bgp ]]
cue end
sleep 1
