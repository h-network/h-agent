# Switch assistants and keep your chat

[Download the narrated film](../../assets/demo/poc.mp4?raw=true) · [English captions](../../assets/demo/poc.vtt) · [Terminal GIF](../../assets/demo/poc.gif) · [Original terminal recording](../../assets/demo/poc.cast)

The lunch quotes are fictional. All six replies came from live calls through
Claude Code, Codex and Grok Build, each using the same 35B model on a local
vLLM server. The browser and terminal show two separate conversations.
Both use the same prices. Each sends them only with its first question.

## Transcript

| Time | What happens |
| --- | --- |
| 0:00 | Tell Claude once. Switch to Codex without starting over. |
| 0:06 | The example app shares three quotes and a $650 budget with Claude Code. For 30 people, Maple Deli costs $500, Olive Kitchen $510 and Bento Bar $540. |
| 0:18 | “Now it’s 40. Who still fits our budget?” Codex uses the first exchange. Only Olive Kitchen fits at $650. Maple Deli would cost $660 and Bento Bar $720. |
| 0:30 | Grok Build drafts a booking request for 40 people at $650 including delivery. The app saves the reply as a text file. Nothing is sent to a caterer. |
| 0:44 | A fresh terminal installs h-agent from the checkout. The three vendor CLIs are already installed. |
| 0:49 | Claude Code receives [the quotes](lunch/quotes.txt) in a new local session called `lunch`. |
| 0:58 | “And for 45 people?” Codex prices the cheapest option at $720. Grok Build works out that it is $70 over budget. |
| 1:10 | List the saved chat and delete the local copy with `h-agent session forget lunch`. |

### Try it in a terminal

After [installing h-agent](../../README.md#install) and configuring your CLIs,
run these commands from the repository root. Choose a fresh session name if
you already have a conversation called `lunch`.

```sh
h-agent run claude --session lunch < examples/terminal/lunch/quotes.txt
h-agent run codex --session lunch "And for 45 people?"
h-agent run grok --session lunch "How much over budget is that?"
h-agent session list
```

To remove this example's local history, run `h-agent session forget lunch`.
To watch the actual recording without making any model calls, run
`asciinema play assets/demo/poc.cast`.

## Try the lunch planner

This is a small example of an app you can build with the [TypeScript SDK](../../sdk/README.md).
The [browser client](lunch/lunch.js) sends only the new question when you switch
tools. The service supplies recent conversation history. The reply badges
show how many previous exchanges the service included.

Start [h-agent serve](../../docs/middleware.md#start-the-service) in a disposable
workspace with a fresh token and scope. Keep the token private. A bearer can
authorize real CLI launches. Use a trusted environment. In another terminal,
from the repository root, build the SDK with Node.js 20+ and start the example.

```sh
(cd sdk && npm ci && npm run build)
public=$(mktemp -d)
cp -R sdk/dist/. "$public/"
cp examples/terminal/lunch/{index.html,lunch.css,lunch.js} "$public/"
python3 examples/web/serve.py --sdk "$public"
```

Open [the planner](http://127.0.0.1:8080/sdk/index.html) and enter your
temporary service token. Ask who is cheapest for 30 people, change the
headcount and save a reply. **Forget chat** removes the service conversation
from that scope. Stop the local servers with Ctrl+C.

## Record your own

Use a trusted local vLLM server that accepts requests without a token and
supports [all three API routes](../../README.md#local-inference-with-vllm-or-ollama).
The scripts use temporary homes and workspaces. The CLIs still run as your
OS user. Use a disposable environment. Review your recordings before sharing.

The terminal take used Bash, Git, Make, jq, Python 3.12, Claude Code 2.1.311,
Codex 0.166.0, Grok Build 1.0.112 and [asciinema](https://github.com/asciinema/asciinema)
3.2.1. The [presentation](present.sh) prints blue explanations and yellow
commands, runs them, wraps long lines and pauses two seconds after each step.
The recorder installs the version of h-agent committed at `HEAD`.

```sh
export AGENT_PROVIDER_URL=http://127.0.0.1:8000
AGENT_PROVIDER_MODEL=$(curl -fsS "$AGENT_PROVIDER_URL/v1/models" | jq -er '.data[0].id')
export AGENT_PROVIDER_MODEL
out=$(mktemp -d)
./examples/terminal/record.sh "$out"
asciinema play "$out/poc.cast"
./examples/terminal/render.sh "$out"
```

The [renderer](render.sh) produces `poc.gif` and a silent `terminal.mp4` from
the terminal alone. It uses [agg](https://github.com/asciinema/agg) 1.9.0,
[JetBrains Mono](https://www.jetbrains.com/lp/mono/) and [FFmpeg](https://ffmpeg.org/)
with libx264. Set `FONT_DIR` to an absolute font directory if needed.

For the browser take, build the SDK as above, put Chromium on the machine,
then set `CHROMIUM_PATH` to its executable. The recorder starts and stops its
own isolated service and browser. It saves PNG frames and their timing in
`$out/frames`. It checks the three answers, the downloaded file, reopening
and forgetting the chat. A different model may answer differently.

```sh
npm install --prefix "$out" --ignore-scripts playwright-core@1.55.0
NODE_PATH="$out/node_modules" ./examples/terminal/lunch/record-browser.sh "$out"
```

The full film combines the browser capture and terminal GIF with an animated
title, chapter labels, captions, original music and synthetic narration from
[Kokoro](https://huggingface.co/hexgrad/Kokoro-82M). The README preview is a
short selection of scenes. The capture scripts reproduce the live workflow.
