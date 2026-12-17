#!/usr/bin/env bash
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
# Render the real-time cast. No model connection required.
set -euo pipefail
cd "${1:-.}"
for file in poc.gif terminal.mp4; do
    if [[ -e "$file" || -L "$file" ]]; then
        echo "Choose a new directory to keep the existing $file." >&2
        exit 1
    fi
done
fonts=()
if [[ -n ${FONT_DIR:-} ]]; then fonts+=(--font-dir "$FONT_DIR"); fi
agg --theme github-dark --font-family 'JetBrains Mono' "${fonts[@]}" \
    --font-size 33 --line-height 1.15 --idle-time-limit 120 --last-frame-duration 0.12 \
    poc.cast poc.gif
ffmpeg -v error -n -i poc.gif -an \
    -vf 'fps=25,pad=ceil(iw/2)*2:ceil(ih/2)*2' -pix_fmt yuv420p \
    -c:v libx264 -preset slow -crf 16 -movflags +faststart terminal.mp4
