# One session, three CLIs

[Watch the 90-second video](../assets/demo/handoff.mp4?raw=true) · [Try a two-CLI handoff](../README.md#use)

A network operator wants router R1 in OSPF area 10. The lab inventory says area 0.
Follow the same `ospf` conversation from the first instruction to the change ticket.

## 00:06 · Set the target in Codex

```bash
h-agent run codex --session ospf \
  "Remember this plan only. Move R1 to OSPF area 10. Acknowledge in one line."
```

> Got it — I'll remember the plan: move R1 to OSPF area 10.

## 00:16 · Switch to Grok

```bash
h-agent run grok --session ospf "Which area are we aiming for? Just the number."
```

> 10

The second prompt never mentions R1 or area 10. h-agent includes recent successful
exchanges from the [named session](cli.md#named-sessions) in the next prompt.

## 00:26 · Check the inventory with Claude Code

This turn uses a read-only [MCP tool](tools.md#mcp-servers) registered as
`lab`. It returns one sample row, `R1 | OSPF area 0`. The command needs that
tool to be available. No router was contacted or changed.

```bash
AGENT_SKIP_PERMISSIONS=0 AGENT_CLAUDE_TOOLS='' ENABLE_TOOL_SEARCH=false \
  h-agent run claude --session ospf --stream \
    --tools '' --permission-mode dontAsk \
    --allowedTools mcp__lab__inventory \
    "Check the lab inventory. Compare R1 with our target in one short sentence."
```

The [stream](cli.md#output-and-conversation-history) reports `tool.started` and
`tool.completed` for `mcp__lab__inventory`.

> R1 is currently in OSPF area 0; our target is area 10, so it needs to be moved there.

## 00:46 · Name the ticket in Telegram

With [Telegram and voice configured](serve.md#spoken-replies), start the bot against the same session.

```bash
AGENT_CLI=codex h-agent serve --client telegram --voice ospf
```

**Operator**<br>
Call this CHG-104. What needs to change? One short line.

**Bot**<br>
**CHG-104** — R1's OSPF area changes from 0 to 10.

The operator sends `/voice full` to enable consecutive voice notes for future
replies. The bot confirms the setting and explains which speech engine sends
text to Microsoft. Stop the server with Ctrl+C before switching clients.

## 01:01 · Write the title in the browser

```bash
AGENT_CLI=codex h-agent serve --client web ospf
```

Open the [private browser link](serve.md#local-web-ui) and ask for the title
without repeating the ticket ID or either area.

**Operator**<br>
Write the ticket title with its ID and both areas. One line.

**Codex**<br>
CHG-104: Move R1 from OSPF area 0 to area 10

## 01:16 · Return to the terminal

```bash
h-agent run codex --session ospf "What was the ticket ID? Reply with just the ID."
```

> CHG-104

## How the demo was made

All six turns ran through h-agent with [local Qwen 35B inference](local-inference.md).
The video replays the captured prompts, responses and selected stream events
with edited timing. The Telegram client used a simulated Bot API on loopback.
The browser footage shows the h-ui web client. The video is silent.

The lab used Codex CLI 0.166.0, Grok Build 1.0.112 and Claude Code 2.1.311.
You can try the conversation with one signed-in CLI by reusing its name on each
turn. If you switch to a hosted provider, it receives the recalled history.
