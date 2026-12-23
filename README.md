<div align="center">
<img src="assets/banner.png" alt="h-agent" width="640">

[![CI](https://github.com/h-network/h-agent/actions/workflows/ci.yml/badge.svg)](https://github.com/h-network/h-agent/actions/workflows/ci.yml)
[![License: PolyForm Noncommercial 1.0.0](assets/badges/license.svg)](LICENSE)
![Agents: Claude, Codex, agy and Grok](assets/badges/agents.svg)
![Runtime: Bash 4+](assets/badges/bash.svg)

</div>

# h-agent

Run **Claude Code, Codex, Grok Build or agy** from one command line. Start a named conversation, switch assistants between turns and pick it up in Telegram, a browser or your own app.

## Demo

```console
$ h-agent run codex --session ospf "Remember R1 has router ID 10.0.0.1. Just acknowledge."
Got it. R1 has router ID 10.0.0.1.

$ h-agent run claude --session ospf "What is our router name and ID?"
Your router is R1, and its router ID is 10.0.0.1.
```

Both commands use `--session ospf`. h-agent saves successful exchanges locally and sends recent history to the next provider. Omit `--session` for a one-off question.

**[Try the hands-on tour](https://github.com/h-network/h-agent/wiki/Feature-tour)** · [Watch a three-CLI handoff](https://github.com/h-network/h-agent/wiki#watch-a-handoff)

## Why h-agent

- **Choose a login or a local model.** Keep separate work and personal accounts, or probe a local endpoint and save it as a launch profile.
- **Automate the same workflow.** Ask for plain text, one JSON result or a stream of progress and tool events.
- **Bring your tools.** Register a local MCP command or an HTTPS server once for Claude, Codex and Grok.
- **Connect other clients.** Stream replies over REST with server-sent events, run a local web UI or pair a native device over HTTPS.

## Install

Install **develop** in a trusted working directory with Bash 4+, curl and Python 3.8+. Use Python 3.10+ for Telegram or the web UI and jq for provider probes and MCP.

```bash
installer=$(curl -fsSL https://raw.githubusercontent.com/h-network/h-agent/develop/install.sh) &&
  H_AGENT_VERSION=develop bash -c "$installer"
```

The installer sets up h-agent and the four CLIs for your user account and tries to install Telegram support. If Bash can't find `h-agent`, add `~/.local/bin` to [your PATH](docs/install.md#install). [Already have the CLIs or want the web UI?](docs/install.md#choose-an-interface)

**Agents run as your OS user with unattended permissions by default.** Use an isolated environment. The seeded Codex configuration allows full access. [Check permissions](docs/cli.md#permissions)

## Use

In a trusted Git repository, sign in once with a device code, then ask a question. For API keys or multiple logins, use `h-agent setup codex`.

```bash
h-agent account login codex default
h-agent run codex "What does OSPF stand for?"
```

Pick an interface. Each server command selects Codex for that launch. Stop the server with Ctrl+C.

| Interface | Command |
| --- | --- |
| Native terminal | `h-agent codex` |
| [Telegram](docs/serve.md#pair-and-launch) | Pair once with `h-agent setup telegram work`, then run `AGENT_CLI=codex h-agent serve --client telegram:work ospf` |
| [Local web UI](docs/serve.md#local-web-ui) | `AGENT_CLI=codex h-agent serve --client web ospf` · Open the link in the announced file |
| [Local REST API](docs/serve.md#first-turn) | `AGENT_CLI=codex h-agent serve ospf` · First free loopback port starting at 8765 |
| [Mac, iPhone or iPad](docs/pairing.md) | Start an [HTTPS listener](docs/serve.md#https-and-persistent-credentials), then run `h-agent pair ospf` in a second terminal |

Continue the server's default conversation with `h-agent run codex --session ospf "Recap our discussion"`. The interactive terminal has its own native history.

Run `h-agent --help` for copyable steps. Press [Tab](docs/cli.md#bash-completion) to complete commands and saved names.

## Documentation

| Guide | What it covers |
| --- | --- |
| [Install and upgrade](docs/install.md) | Existing CLIs, pinned installs, private defaults and packaging |
| [CLI reference](docs/cli.md) | [Interactive context](docs/cli.md#check-interactive-context), [dialogue export](docs/cli.md#export-interactive-dialogue), scripts, history limits and streaming |
| <a name="vendor-accounts"></a><a name="launch-profiles"></a><a name="named-profiles"></a>[Accounts and profiles](docs/profiles.md) | Separate logins, model selection, effort and launch settings |
| [Local inference](docs/local-inference.md) | Probe an endpoint, save a profile and use a local model |
| <a name="mcp-servers"></a>[MCP and logs](docs/tools.md) | Stdio, HTTPS, provider connectors and command capture |
| [REST and SSE](docs/serve.md) · [Feature index](docs/serve.md#cli-coverage) · [OpenAPI](api/v1/openapi.yaml) | Submit, follow and cancel runs, check profiles and manage sessions |
| [Telegram](docs/serve.md#telegram-setup) | Pair a bot, switch CLIs, run multiple bots and try [offline Bryce or online Ryan](docs/serve.md#spoken-replies) |
| [Web UI](docs/serve.md#local-web-ui) · [Device pairing](docs/pairing.md) | Private browser links, [Docker ports](docs/serve.md#containers-and-managed-clients), QR codes and device revocation |
| <a name="develop"></a>[Development](docs/install.md#develop) | Test dependencies, CI and offline lab checks |

## License

[PolyForm Noncommercial 1.0.0](LICENSE). Third-party CLIs retain their own licenses. See [NOTICE](NOTICE) and [trademarks](TRADEMARKS.md).
