# Two specialists. One incident.

[Download the film](../../assets/demo/poc.mp4?raw=true) · [Full GIF](../../assets/demo/walkthrough.gif) · [English captions](../../assets/demo/poc.vtt) · [Terminal replay](../../assets/demo/poc.gif) · [Original recording](../../assets/demo/poc.cast)

The branch cannot reach its ERP application after maintenance. Two assistants
investigate different parts of the network. A third turns the diagnosis into
a management update. All five replies came from live CLI calls to the same
35B model on a local vLLM server. The Junos snapshots are fictional. No
router was contacted or changed.

## Transcript

| Time | What happens |
| --- | --- |
| 0:00 | The branch cannot reach ERP. What should two specialists share? |
| 0:06 | Install h-agent from the checkout. The four vendor CLIs are already installed. |
| 0:10 | Launch the native Claude Code, Codex, agy and Grok Build interfaces. The agy shot shows its sign-in screen. |
| 0:23 | BGP is established and the OSPF neighbors are full, yet the branch cannot reach the application. |
| 0:33 | Codex finds the hidden ERP route. The branch cannot resolve its next hop, `10.255.0.7`. |
| 0:43 | Claude Code examines the OSPF change in a separate chat. EDGE-07 stopped advertising its loopback, `10.255.0.7/32`. |
| 0:56 | Save a one-sentence explanation and inspect it with `cat finding.txt`. |
| 1:11 | The animation shows exactly which information moves between the sessions. |
| 1:20 | Codex receives the finding and recommends restoring the OSPF announcement. A BGP reset is unnecessary in this scenario. |
| 1:31 | Grok Build uses the same BGP session to summarize the impact. The repair is still pending. |
| 1:42 | List both conversations, forget the local OSPF chat and confirm that BGP remains. |
| 1:52 | Choose your assistant. Control your context. Keep your knowledge. |

The [caption file](../../assets/demo/poc.vtt) contains the full narration.
The [terminal cast](../../assets/demo/poc.cast) preserves the actual response times.
The edited film shortens two waits for inference.

## Try the incident

Start in the repository root with [h-agent installed](../../README.md#install)
and your CLIs configured. Check `h-agent session list` first. Use fresh names
if you already have sessions called `bgp` or `ospf`. Run each block separately.

### 1. Give each specialist its own evidence

The [BGP snapshot](incident/bgp-incident.txt) includes the route to ERP.
The [OSPF snapshot](incident/ospf-incident.txt) includes the maintenance
change. The role instructions are in the files. The session name tells h-agent
which history to include.

```sh
h-agent run codex --session bgp < examples/terminal/incident/bgp-incident.txt
h-agent run claude --session ospf < examples/terminal/incident/ospf-incident.txt
```

### 2. Inspect the handoff

Use a fresh file for the summary. Read it and decide whether to share it.

```sh
finding=$(mktemp)
h-agent run claude --session ospf \
  "Which OSPF advertisement stopped, and why? One sentence." > "$finding"
cat "$finding"
```

### 3. Send that sentence to the BGP chat

If the finding looks right, pass it on. The shell reads it from the file,
called `finding.txt` in the film. The BGP conversation receives that text
alongside its own recent history. h-agent does not merge the two transcripts.

```sh
h-agent run codex --session bgp < "$finding"
h-agent run grok --session bgp \
  "Brief managers on ERP. No jargon. Fix pending. 25 words."
```

The route reflector has an independent path to EDGE-07. It can still send
the ERP route to BRANCH-01, which has lost the internal route to the next
hop. Removing a passive loopback from OSPF can withdraw its address while
the physical interfaces keep their neighbors. See Juniper’s guidance on
[hidden BGP routes](https://www.juniper.net/documentation/us/en/software/junos/bgp/topics/topic-map/troubleshooting-bgp-sessions.html)
and [passive OSPF interfaces](https://www.juniper.net/documentation/us/en/software/junos/cli-reference/topics/ref/statement/passive-edit-protocols-ospf.html).

### 4. Decide what to keep

```sh
h-agent session list
h-agent session forget ospf
h-agent session list
```

This deletes the named OSPF transcript. The sentence already shared remains
in `bgp`. The temporary file, source snapshots and vendor logs have separate
lifetimes. Remove the temporary file with `rm -- "$finding"` when finished.

[Session history](../../docs/sessions.md) controls which text h-agent sends
with a prompt. Sessions share the privileges of the user running the CLIs.
A tool with filesystem access may independently read other files. Use an
isolated workspace for confidential data.

To replay the example without any model calls, run
`asciinema play assets/demo/poc.cast`. For a separate browser example,
try the [SDK lunch planner](lunch/README.md).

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

The automated take runs only the bundled fictional scenario and passes
the generated finding to the next CLI automatically. For your own data,
use the manual review steps above. The film pairs the recorded terminal
with captures of the four interactive menus, network diagrams, English
captions, original music and synthetic narration from
[Kokoro](https://huggingface.co/hexgrad/Kokoro-82M). The GIF shows the same
two minutes with captions.
