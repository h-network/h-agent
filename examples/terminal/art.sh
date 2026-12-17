#!/usr/bin/env bash
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
# Draw the lettering in the terminal itself. The cast contains every frame.
wordmark() {
    local lines=() line i
    while IFS= read -r line; do lines+=("$line"); done
    for i in "${!lines[@]}"; do
        printf '\033[38;2;%s;%s;255m%*s%s\n' "$((98-6*i))" "$((225-19*i))" "$1" '' "${lines[i]}"
    done
    printf '\033[0m'
}

agent_logo() {
    wordmark 5 <<'ART'
██╗  ██╗       █████╗  ██████╗ ███████╗███╗   ██╗████████╗
██║  ██║      ██╔══██╗██╔════╝ ██╔════╝████╗  ██║╚══██╔══╝
███████║█████╗███████║██║  ███╗█████╗  ██╔██╗ ██║   ██║
██╔══██║╚════╝██╔══██║██║   ██║██╔══╝  ██║╚██╗██║   ██║
██║  ██║      ██║  ██║╚██████╔╝███████╗██║ ╚████║   ██║
╚═╝  ╚═╝      ╚═╝  ╚═╝ ╚═════╝ ╚══════╝╚═╝  ╚═══╝   ╚═╝
ART
}
