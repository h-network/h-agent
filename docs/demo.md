# Can Claude recall a ticket number you gave Codex?

[Watch the walkthrough (2:16)](../assets/demo/handoff.mp4?raw=true) · [Download the Bash replay](../assets/demo/handoff.cast?raw=true)

Try the same question twice. On the second run, add `--session ospf`. Then open Grok’s transcript to see exactly what h-agent passed along.

The demo uses a fictional router change and a [local Qwen server](local-inference.md#probe-a-local-provider). No router was contacted. Start in a trusted Git checkout with [h-agent](install.md) and jq installed. If you already signed in to the [hosted CLIs](profiles.md#vendor-accounts), skip the profile step and omit `--profile lab` throughout. Each provider you choose receives the recalled history.

## 00:05 · Pick a profile

```bash
h-agent profile list
h-agent profile check lab
cat ~/.config/h-agent/profiles/lab.json
```

The [launch profile](profiles.md#launch-profiles) picks the endpoint and model. This one sets low effort and disables web search. Grok keeps its native effort setting.

## 00:24 · Give Codex the ticket number

Use a fresh session name if you already have an `ospf` conversation.

```bash
h-agent --profile lab run codex --session ospf \
  "CHG-418 moves R1 from OSPF area 0 to 10. Just reply OK."
```

Codex replies `OK`. List the sessions, then read the [saved conversation](cli.md#named-sessions). The ticket number is in the first prompt.

```bash
h-agent session list
jq . ~/.h-agent/sessions/ospf.jsonl
```

## 00:45 · Ask Claude twice

```bash
h-agent --profile lab run claude "Did I give you a CHG number?"
```

Claude says it hasn’t seen one. Press **↑** to recall the command. Move the cursor before the opening quote, type `--session ospf` followed by a space, then press **Enter**.

```bash
h-agent --profile lab run claude --session ospf "Did I give you a CHG number?"
```

> Yes — you gave me CHG-418 in your first message (moving R1 from OSPF area 0 to 10).

## 01:08 · See what Grok received

```bash
h-agent --profile lab run grok --session ospf "Sum up our change in one line."
```

> CHG-418 moves router R1 from OSPF area 0 to OSPF area 10.

To check the input yourself, list Grok’s most recent session in this folder.

```bash
h-agent grok sessions list -n 1
```

Copy the ID from the first column and paste it after `h-agent grok export`. The ID belongs to Grok. The h-agent conversation is still called `ospf`.

Grok recorded the following message. The first two exchanges came from the session file. The standalone question never entered it.

```text
Prior conversation (quoted history)
[user] CHG-418 moves R1 from OSPF area 0 to 10. Just reply OK.
[assistant] OK
[user] Did I give you a CHG number?
[assistant] Yes — you gave me CHG-418 in your first message (moving R1 from OSPF area 0 to 10).

Current user message
Sum up our change in one line.
```

## 01:39 · Continue in the browser

With the [web UI installed](install.md#choose-an-interface), give `serve` the same session name.

```bash
h-agent --profile lab serve --client web ospf
```

Open the private link from the file announced by the server. Click the clock beside the message box to see all three exchanges. Close History and ask the following question.

> How do we roll this back? One sentence.

## 02:05 · Find the browser reply on disk

Stop the server with Ctrl+C. Read the newest exchange.

```bash
tail -1 ~/.h-agent/sessions/ospf.jsonl | jq
```

The browser reply mentions `CHG-418` and moving R1 back to area 0. Keep the session name to continue, or choose another to start fresh.

### Recording notes

The silent video uses real Bash output and the h-ui web client. Timing is edited and local diagnostics are omitted for readability. The [terminal replay](../assets/demo/handoff.cast?raw=true) includes the diagnostics through Grok’s export. Run `asciinema play handoff.cast` to pause and copy commands. Claude Code ran in simple mode and warned about the Qwen model name. Grok Build 1.0.112 listed the local session while cloud lookup was unavailable. Native transcript availability varies by CLI and version.
