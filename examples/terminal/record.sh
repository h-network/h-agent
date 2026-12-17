#!/usr/bin/env bash
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
# Record live turns without inheriting office credentials or an existing session.
set -euo pipefail
umask 077
here=$(cd "$(dirname "$0")" && pwd)
root=$(cd "$here/../.." && pwd)
: "${AGENT_PROVIDER_URL:?Set your local inference URL}"
: "${AGENT_PROVIDER_MODEL:?Set the served model ID}"
for tool in asciinema bash git tar make jq python3 claude codex grok; do
    command -v "$tool" >/dev/null || { echo "Missing $tool" >&2; exit 1; }
done
out=${1:-"$PWD"}
mkdir -p "$out"
out=$(cd "$out" && pwd)
if [[ -e "$out/poc.cast" || -L "$out/poc.cast" ]]; then
    echo 'Choose a new directory to keep the existing poc.cast.' >&2
    exit 1
fi
tmp=$(mktemp -d)
tmp=$(cd "$tmp" && pwd)
trap 'rm -rf "$tmp"' EXIT
mkdir "$tmp/home" "$tmp/project"
touch "$tmp/.demo"
git -C "$root" archive HEAD Makefile h-app | tar -xf - -C "$tmp/project"
git init -q "$tmp/project"
cp "$here/present.sh" "$here/art.sh" "$here"/incident/*-incident.txt "$tmp/project/"
cd "$tmp/project"
# Keep the endpoint and the disposable home out of the asciicast metadata.
env -i HOME="$PWD/../home" PATH="$PWD/../home/.local/bin:$PATH" \
    SHELL=/bin/bash TERM=xterm-256color LANG=C.UTF-8 LC_ALL=C.UTF-8 \
    AGENT_PROVIDER_URL="$AGENT_PROVIDER_URL" AGENT_PROVIDER_MODEL="$AGENT_PROVIDER_MODEL" \
    AGENT_CAPTURE=0 AGENT_MCP=0 AGENT_SKIP_PERMISSIONS=0 AGENT_CLAUDE_TOOLS=none \
    AGENT_EFFORT='' DISABLE_AUTOUPDATER=1 GROK_DISABLE_AUTOUPDATER=1 \
    asciinema rec --headless --window-size 68x19 --return \
    --title 'h-agent | Two specialists, one incident' \
    --command 'bash present.sh' "$out/poc.cast" || {
        [[ ! -f ../diagnostics ]] || cat ../diagnostics >&2
        exit 1
    }
