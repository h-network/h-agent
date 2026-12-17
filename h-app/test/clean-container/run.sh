#!/usr/bin/env bash
# Run the clean-container test. Uses docker or podman when a daemon is
# available (with --network none), otherwise falls back to the host shell
# with an isolated HOME and temporary prefix.
#   run.sh            auto-detect
#   run.sh --host     force the shell fallback
#   run.sh --docker   require a container engine
set -euo pipefail
here=$(CDPATH='' cd -- "$(dirname -- "$0")" && pwd)
root=$(CDPATH='' cd -- "$here/../../.." && pwd)
mode=${1:-auto}
engine=''
if [ "$mode" != --host ]; then
    for e in docker podman; do
        if command -v "$e" >/dev/null 2>&1 && "$e" info >/dev/null 2>&1; then engine=$e; break; fi
    done
fi
if [ -n "$engine" ]; then
    echo "using $engine"
    "$engine" build -q -f "$here/Dockerfile" -t h-agent-clean "$root" >/dev/null
    exec "$engine" run --rm --network none h-agent-clean
fi
if [ "$mode" = --docker ]; then echo 'no container engine with a running daemon' >&2; exit 2; fi
echo 'no container engine available; running the shell fallback on the host (isolated HOME and prefix)'
exec env H_AGENT_CHECKOUT="$root" "$here/clean-container-test"
