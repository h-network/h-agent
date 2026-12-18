#!/usr/bin/env bash
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
# Capture a real SDK conversation with a fresh service, token, home and workspace.
set -euo pipefail
umask 077
here=$(cd "$(dirname "$0")" && pwd)
root=$(cd "$here/../../.." && pwd)
: "${AGENT_PROVIDER_URL:?Set your local inference URL}"
: "${AGENT_PROVIDER_MODEL:?Set the local model ID}"
: "${CHROMIUM_PATH:?Set the Chromium executable path}"
[[ -x $CHROMIUM_PATH && -r $root/sdk/dist/index.js ]] || {
    echo 'Check Chromium and build sdk/dist first.' >&2; exit 1;
}
node -e 'require("playwright-core")'
mkdir -p "${1:?Pass a new recording directory}"
out=$(cd "$1" && pwd)
mkdir "$out/frames"
tmp=$(mktemp -d)
tmp=$(cd "$tmp" && pwd)
cleanup() {
    local pid
    for pid in "${web:-}" "${api:-}"; do
        [[ -n $pid ]] || continue
        kill "$pid" 2>/dev/null || :
        wait "$pid" || :
    done
    rm -rf "$tmp"
}
trap cleanup EXIT
mkdir "$tmp"/{home,work,public}
git init -q "$tmp/work"
make -s -C "$root" install PREFIX="$tmp/home/.local"
cp -R "$root/sdk/dist/." "$here"/{index.html,lunch.js,lunch.css} "$tmp/public/"
read -r port front < <(python3 - <<'PY'
import socket
sockets = [socket.socket() for _ in range(2)]
for sock in sockets:
    sock.bind(("127.0.0.1", 0))
print(*(s.getsockname()[1] for s in sockets))
PY
)
key=$(python3 -c 'import secrets; print(secrets.token_hex(32))')
env -i HOME="$tmp/home" PATH="$tmp/home/.local/bin:$PATH" LANG=C.UTF-8 SHELL=/bin/bash \
    AGENT_PROVIDER_URL="$AGENT_PROVIDER_URL" AGENT_PROVIDER_MODEL="$AGENT_PROVIDER_MODEL" \
    AGENT_CAPTURE=0 AGENT_MCP=0 AGENT_EFFORT='' AGENT_SKIP_PERMISSIONS=0 AGENT_CLAUDE_TOOLS=none \
    DISABLE_AUTOUPDATER=1 GROK_DISABLE_AUTOUPDATER=1 H_AGENT_SERVE_TOKENS="{\"$key\":\"lunch\"}" \
    h-agent serve --workspace "$tmp/work" --allow-launch --port "$port" >"$tmp/api.log" 2>&1 &
api=$!
python3 "$root/examples/web/serve.py" --sdk "$tmp/public" --port "$front" \
    --service "127.0.0.1:$port" >"$tmp/web.log" 2>&1 &
web=$!
for _ in {1..100}; do
    kill -0 "$web" "$api"
    if curl --noproxy '*' -fs "http://127.0.0.1:$front/healthz" >/dev/null; then break; fi
    sleep .1
done
kill -0 "$web" "$api"
env -i HOME="$tmp/home" PATH="$PATH" LANG=C.UTF-8 NODE_PATH="${NODE_PATH:-}" \
    CHROMIUM_PATH="$CHROMIUM_PATH" LD_LIBRARY_PATH="${LD_LIBRARY_PATH:-}" \
    FONTCONFIG_PATH="${FONTCONFIG_PATH:-}" KEY="$key" FRAMES="$out/frames" \
    DESK="http://127.0.0.1:$front" node "$here/capture.cjs"
