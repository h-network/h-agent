<div align="center">
<img src="assets/banner.png" alt="h-agent" width="640">

[![CI](https://github.com/h-network/h-agent/actions/workflows/ci.yml/badge.svg)](https://github.com/h-network/h-agent/actions/workflows/ci.yml)
[![License: PolyForm Noncommercial 1.0.0](assets/badges/license.svg)](LICENSE)
![Agents: Claude, Codex, agy and Grok](assets/badges/agents.svg)
![Runtime: Bash 4+](assets/badges/bash.svg)

</div>

# h-agent

Run **Claude Code, Codex, Grok Build or agy** from one command line. Start a conversation in the terminal, switch assistants between turns and pick it up in Telegram or your own app.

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
- **Connect other clients.** Stream replies over REST with server-sent events, or pair a Telegram bot. The API listens on loopback by default.

## Install

Install **develop** in a trusted working directory with Bash 4+, curl and Python 3.8+. Use Python 3.10+ for Telegram or the web UI and jq for provider probes and MCP.

```bash
installer=$(curl -fsSL https://raw.githubusercontent.com/h-network/h-agent/develop/install.sh) &&
  H_AGENT_VERSION=develop bash -c "$installer"
export PATH="$HOME/.local/bin:$PATH"
```

The installer sets up h-agent and the four CLIs for your user account. It also tries to install h-ui for Telegram. [Already have the CLIs?](docs/install.md#install)

**Agents run as your OS user with unattended permissions by default.** Use an isolated environment. The seeded Codex configuration allows full access. [Check permissions](docs/cli.md#permissions)

## Use

In a trusted Git repository, sign in with a device code and use Codex for this shell. For API keys or multiple logins, use `h-agent setup codex`.

```bash
h-agent account login codex default
export AGENT_CLI=codex
h-agent run "What does OSPF stand for?"
```

Run these independently. Use `h-agent setup claude` or `h-agent setup grok` before switching to that CLI.

```bash
h-agent claude                                      # Open the native interface
h-agent run codex --json "Summarize this project"   # One result for a script
h-agent run grok --session ospf --stream "Recap"    # Continue the demo
h-agent session list                                # List saved conversations
h-agent session info codex --json                    # Inspect the current workspace's native context
h-agent profile list                               # Show saved launch profiles
h-agent profile check                              # Validate them without calling a provider
h-agent probeProvider http://127.0.0.1:8000          # Test a local model server
h-agent serve ospf                                  # First free port on 127.0.0.1, starting at 8765
```

Use `--port N` to fix the port or `--port 0` for an OS-assigned port. For [remote access or Docker port publishing](docs/serve.md#listening-address-and-port), run `h-agent setup serve ospf` once and supply a TLS certificate and key when starting the API.

To [pair a native device](docs/pairing.md), run `h-agent pair ospf --url https://agent.lan:8765` while the HTTPS service is running. Use the address reachable from the device. Install `qrencode` for terminal QR display.

For Telegram, stop the API with Ctrl-C, run `h-agent setup telegram work`, then `h-agent serve --client telegram:work ospf`. The paired chat can use the agent’s tools.

For a [local browser](docs/serve.md#local-web-ui), install with `H_AGENT_INSTALL_UI=web` and run `h-agent serve --client web ospf`. Open the single-use link from the private file named at startup.

## Documentation

| Guide | What it covers |
| --- | --- |
| [Install and upgrade](docs/install.md) | Existing CLIs, pinned installs, private defaults and packaging |
| [CLI reference](docs/cli.md) | Interactive launches, [dialogue export](docs/cli.md#export-interactive-dialogue), scripts, history limits and streaming |
| <a name="vendor-accounts"></a><a name="launch-profiles"></a><a name="named-profiles"></a>[Accounts and profiles](docs/profiles.md) | Separate logins, model selection, effort and launch settings |
| [Local inference](docs/local-inference.md) | Probe an endpoint, save a profile and use a local model |
| <a name="mcp-servers"></a>[MCP and logs](docs/tools.md) | Stdio, HTTPS, provider connectors and command capture |
| [REST and SSE](docs/serve.md) · [Feature index](docs/serve.md#cli-coverage) · [OpenAPI](api/v1/openapi.yaml) | Submit, follow and cancel runs, check profiles and manage sessions |
| [Telegram](docs/serve.md#telegram-setup) | Pair a bot, switch CLIs, run multiple bots and try [offline Bryce or online Ryan](docs/serve.md#spoken-replies) |
| <a name="develop"></a>[Development](docs/install.md#develop) | Test dependencies, CI and offline lab checks |

## License

[PolyForm Noncommercial 1.0.0](LICENSE). Third-party CLIs retain their own licenses. See [NOTICE](NOTICE) and [trademarks](TRADEMARKS.md).
