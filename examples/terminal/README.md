# One incident. Three assistants.

[Download the film](../../assets/demo/poc.mp4?raw=true) · [Full GIF](../../assets/demo/walkthrough.gif) · [English captions](../../assets/demo/poc.vtt) · [Terminal replay](../../assets/demo/poc.gif) · [Original recording](../../assets/demo/poc.cast)

After maintenance, a branch office loses access to its ERP application.
Claude Code reads the incident report once. Codex picks up the investigation
and Grok Build recommends a repair. The only thing you carry between commands
is the session name, `erp`.

All six replies came from real CLI calls to the same 35B model on a local
vLLM server. The Junos snapshots are fictional. No router was contacted or
changed. To watch the original terminal session without calling a model,
run `asciinema play assets/demo/poc.cast` from the repository root.

## Transcript

| Time | What happens |
| --- | --- |
| 0:00 | One incident. Three assistants. You decide how much they remember. |
| 0:06 | Install h-agent from the checkout alongside four existing CLIs. |
| 0:10 | Open Claude Code, Codex, agy and Grok Build in their own interfaces. The agy shot shows its sign-in screen. |
| 0:23 | The branch cannot reach ERP, even though its BGP and OSPF neighbors look healthy. |
| 0:32 | Claude Code reads the report and connects change `CHG-4817` to the missing route. |
| 0:44 | Ask Claude for the prefix alone. The most recent exchange now contains `10.255.0.7/32` and leaves out the change ID. |
| 0:53 | Switch to Codex with one exchange. It finds the prefix but has no change ID. |
| 1:04 | Ask the same question with zero history. Both details are unknown. |
| 1:14 | Include the four previous exchanges. Codex recovers both details from the original report. |
| 1:25 | Compare the three replies. Skipping history for one request left the chat intact. |
| 1:33 | Grok Build uses all five exchanges and recommends restoring the OSPF announcement. |
| 1:43 | List the single saved chat, forget it and check the list again. |
| 1:53 | Choose your assistant. Control your context. Keep your knowledge with h-agent. |

The [English captions](../../assets/demo/poc.vtt) contain the full narration.
The [original recording](../../assets/demo/poc.cast) preserves the terminal timing.

## Try the incident

Start in the repository root with [h-agent installed](../../README.md#install)
and Claude Code, Codex and Grok Build configured. You can use
[local inference](../../README.md#local-inference-with-vllm-or-ollama) or
each CLI’s own provider. Each provider sees the history you include.
Answers will vary by model.

Use a trusted workspace. The launcher skips approval prompts by default.
Run the blocks in order in the same shell.

```sh
export AGENT_SKIP_PERMISSIONS=0
h-agent session list
```

Choose an unused name and substitute it throughout if `erp` already exists.
If you just ran the first three turns in the [README](../../README.md),
keep that session, set `question` below and continue at **turn 4**.

### Turns 1 and 2 · Give Claude the report once

The [incident report](incident/incident.txt) contains the routing snapshots
and asks for a diagnosis. The first command supplies it as standard input.
The second asks Claude to narrow the answer to one piece of evidence.

```sh
h-agent run claude --session erp < examples/terminal/incident/incident.txt
h-agent run claude --session erp "Give only the missing prefix in CIDR format."
```

In the recording, the script removes its disposable copy of the report
immediately after the first command. All later requests use the saved
conversation. No assistant has to write a summary file for another to read.

### Turns 3 to 5 · Ask Codex the same question three times

One exchange is a prompt and its final reply. Set the question once.

```sh
question="From this chat only, give the missing IPv4 prefix
    and change ID. Use UNKNOWN for each missing value.
    One line. No tools."
```

**Turn 3** gives Codex only the last exchange with Claude. The recorded
answer was `10.255.0.7/32 UNKNOWN`. Skip this command if you ran it in the README.

```sh
h-agent run codex --session erp --history-turns 1 "$question"
```

**Turn 4** withholds earlier exchanges for this request. Codex marked
both values unknown. The successful exchange still joins the saved chat.

```sh
h-agent run codex --session erp --history-turns 0 "$question"
```

**Turn 5** includes all four previous exchanges, reaching back to the
original report. Codex returned `10.255.0.7/32 CHG-4817`.

```sh
h-agent run codex --session erp --history-turns 4 "$question"
```

By default, h-agent includes up to three recent exchanges. You can also
[limit history by age or size](../../docs/sessions.md#limit-the-context).
These settings control the prompt. A CLI with tool access can also read
files available to your OS user. Use an isolated workspace for sensitive data.

### Turn 6 · Ask Grok Build to recommend a repair

```sh
h-agent run grok --session erp --history-turns 5 \
    "Based on this chat, how do we restore ERP?
    Reset BGP? 25 words, no tools."
```

Grok recommended restoring the passive OSPF interface `lo0.0` on EDGE-07
so the branch can reach `10.255.0.7/32` again. The BGP session was already
established, so a reset would leave the underlying problem in place.

<details>
<summary>Why healthy neighbors can still leave ERP unreachable</summary>

The route reflector has an independent path to EDGE-07. It can still send
the ERP route to BRANCH-01, which has lost the internal route to the next
hop. Removing a passive loopback from OSPF can withdraw its address while
the physical interfaces keep their neighbors. See Juniper’s guidance on
[hidden BGP routes](https://www.juniper.net/documentation/us/en/software/junos/bgp/topics/topic-map/troubleshooting-bgp-sessions.html)
and [passive OSPF interfaces](https://www.juniper.net/documentation/us/en/software/junos/cli-reference/topics/ref/statement/passive-edit-protocols-ospf.html).

</details>

### Keep or forget the chat

Run `h-agent session list` to see the one local conversation shared by all
three CLIs. To delete the demo conversation, use its name.

```sh
h-agent session forget erp
h-agent session list
```

This removes [h-agent’s local transcript](../../docs/sessions.md). Vendor
logs and other copies have separate lifetimes. To see the same idea in a
browser, try the [SDK lunch planner](lunch/README.md).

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

The edited film adds captures of the four interactive menus, network diagrams,
English captions, original music and synthetic narration from
[Kokoro](https://huggingface.co/hexgrad/Kokoro-82M). The [README GIF](../../assets/demo/walkthrough.gif)
shows the same two minutes with captions.
