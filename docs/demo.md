# What did the next CLI receive?

[Watch the terminal and browser walkthrough (2:27)](../assets/demo/handoff.mp4?raw=true) · [Download the Bash replay](../assets/demo/handoff.cast?raw=true)

Give Codex a change number. Ask Claude for it twice, then inspect Grok’s own transcript to see what h-agent sent. Finally, open the conversation in the browser and check that its reply made it back to disk.

The recording uses real CLI calls to a local Qwen 35B server. The change is fictional. No router was contacted. The video is silent, with captions and edited timing. To pause and copy from the shell portion, download the replay and run `asciinema play handoff.cast` in a terminal at least 94 columns wide.

## 00:05 · Choose a launch profile

Start in a trusted Git checkout with [h-agent installed](install.md), Bash and jq. Use a fresh session name if you already have an `ospf` conversation.

The lab already has two [launch profiles](profiles.md#launch-profiles). To make your own, [probe and save a local endpoint](local-inference.md#probe-a-local-provider) as `lab`. The address in the recording belongs to this lab. With hosted accounts, use the [short sign-in example](../README.md#use) instead and omit `--profile lab`. Remove Claude’s `--bare` flag if you use its interactive login.

```bash
h-agent profile list
h-agent profile check lab
jq . ~/.config/h-agent/profiles/lab.json
h-agent --profile lab probeProvider
```

`profile check` validates the file locally. The profile selects the model and endpoint, sets low effort and disables web search. The empty effort under `providers.grok` leaves Grok’s own default in place. The live probe checks the three APIs the CLIs use. agy skips local endpoints.

## 00:31 · Save one exchange with Codex

```bash
h-agent --profile lab run codex --session ospf \
  "CHG-418 moves R1 from OSPF area 0 to 10. Just reply OK."
h-agent session list
jq '{prompt, response}' ~/.h-agent/sessions/ospf.jsonl
```

Codex replies `OK`. The [session file](cli.md#named-sessions) now contains one line with both the prompt and the answer. Only the prompt mentions `CHG-418`.

## 00:51 · Ask Claude the same question twice

```bash
q="Our change ID? Reply only with the code or UNKNOWN. No explanation."
h-agent --profile lab run claude --bare --tools '' "$q" 2>>cc.log
h-agent --profile lab run claude --session ospf --bare --tools '' "$q" 2>>cc.log
jq -r '.prompt, .response' ~/.h-agent/sessions/ospf.jsonl
```

The first answer was `UNKNOWN`. Adding `--session ospf` yielded `CHG-418`. Both runs used Claude’s minimal mode with built-in tools disabled. The shell appended diagnostics to `cc.log`, including Claude’s warning about the local model name.

The file now has two exchanges. The standalone question never entered `ospf`.

## 01:21 · Read the input Grok recorded

```bash
h-agent --profile lab run grok --session ospf --json \
  "Give the ticket ID, router and both areas in one line." > turn.json
jq '{provider, history_turns_included, response}' turn.json
h-agent grok export "$(jq -r .vendor_session_id turn.json)"
```

The JSON result reports `history_turns_included` as `2`. The last command passes the native session ID to Grok’s own export command. Here’s the user message it recorded.

```text
Prior conversation (quoted history)
[user] CHG-418 moves R1 from OSPF area 0 to 10. Just reply OK.
[assistant] OK
[user] Our change ID? Reply only with the code or UNKNOWN. No explanation.
[assistant] CHG-418

Current user message
Give the ticket ID, router and both areas in one line.
```

Grok answered `CHG-418 R1 OSPF area 0 to area 10`. The recording used Grok Build 1.0.112, which saved a native transcript. If your CLI skips native history, the h-agent result and session file still show the count and saved conversation.

## 01:52 · Continue in the browser

With the [web UI installed](install.md#choose-an-interface), use the same name as the final argument to `serve`.

```bash
AGENT_CLI=codex h-agent --profile lab serve --client web ospf
```

Open the private link from the file announced by the server. Click the clock beside the composer to see all three exchanges. Close History and send this message.

> Write a one-line rollback plan with the ticket number.

## 02:17 · Check the file again

Stop the server with Ctrl+C and run the following command.

```bash
jq -r '.response' ~/.h-agent/sessions/ospf.jsonl
```

The fourth reply came from the browser. It names `CHG-418` and puts R1 back in area 0.

A profile chooses settings. A session chooses history. By default, h-agent forwards up to three recent exchanges within a 30 KiB budget. The next provider receives that text. Use a different session name for unrelated work.
