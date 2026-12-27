<div align="center">
<img src="assets/banner.png" alt="h-agent" width="640">

[![CI](https://github.com/h-network/h-agent/actions/workflows/ci.yml/badge.svg)](https://github.com/h-network/h-agent/actions/workflows/ci.yml)
[![License: PolyForm Noncommercial 1.0.0](assets/badges/license.svg)](LICENSE)
![Agents: Claude, Codex, agy and Grok](assets/badges/agents.svg)
![Runtime: Bash 4+](assets/badges/bash.svg)

</div>

# h-agent

Run **Claude Code**, **Codex**, **Grok Build** and **agy** from one command line. Keep the conversation when you switch CLIs, open Telegram or move to the browser.

<a name="demo"></a>

[![Two runs of the same question in Bash. Adding --session ospf lets Claude recall CHG-418 from the Codex conversation.](assets/demo/handoff.gif)](assets/demo/handoff.mp4?raw=true)

[Watch the terminal walkthrough (2:16)](assets/demo/handoff.mp4?raw=true) · [Copy the commands](docs/demo.md) · [CLI reference](docs/cli.md) · [REST API](docs/serve.md) · [OpenAPI](api/v1/openapi.yaml)

## Install

Use Bash 4+, curl and Python 3.8+ in an isolated environment. **Agents run as your OS user with unattended permissions by default.** [Review permissions](docs/cli.md#permissions) before using a shared workspace.

```bash
installer=$(curl -fsSL https://raw.githubusercontent.com/h-network/h-agent/develop/install.sh) &&
  H_AGENT_VERSION=develop bash -c "$installer"
```

This installs `develop` and the four CLIs. Telegram and the web UI require Python 3.10+. [Use existing CLIs, add the web UI or fix your PATH](docs/install.md) · [Install main](https://github.com/h-network/h-agent/blob/main/README.md#install)

## Use

In a trusted Git checkout, sign in once and start a named session. You can also [use a local model](docs/local-inference.md).

```bash
h-agent account login codex
h-agent run codex --session ospf "For this chat only, remember R1 is in OSPF area 10. Just acknowledge."
```

Switch CLIs by keeping the same session name.

```bash
h-agent account login claude
h-agent run claude --session ospf "Which OSPF area is R1 in? Just the number."
```

h-agent saves successful exchanges locally and sends recent history to the next provider. Omit `--session` for a one-off run. Opening a native terminal with `h-agent codex` uses that CLI’s own history.

## Continue the conversation

`serve` starts with Claude by default. To start with Codex, prefix the command with `AGENT_CLI=codex`.

| Interface | Start with the same `ospf` session |
| --- | --- |
| [Telegram](docs/serve.md#pair-and-launch) | Pair once with `h-agent setup telegram`, then run `h-agent serve --client telegram ospf`. [Enable voice replies](docs/serve.md#spoken-replies). |
| [Browser](docs/serve.md#local-web-ui) | [Add the web UI](docs/install.md#choose-an-interface), run `h-agent serve --client web ospf` and open the private link. |
| [REST and streaming](docs/serve.md#first-turn) | Run `h-agent serve ospf` and use the printed address and a bearer token. |
| [Mac, iPhone or iPad](docs/pairing.md) | Start an [HTTPS listener](docs/serve.md#https-and-persistent-credentials), then run `h-agent pair ospf` in a second terminal. |

<a name="why-h-agent"></a>
<a name="vendor-accounts"></a>
<a name="launch-profiles"></a>
<a name="named-profiles"></a>
<a name="mcp-servers"></a>
<a name="develop"></a>

## Documentation

- [How h-agent runs a turn](docs/architecture.md) · [Source files and tests](docs/architecture.md#12-find-the-code-and-tests)
- [Choose an account or profile](docs/profiles.md) · [Inspect context usage](docs/cli.md#check-interactive-context) · [Connect MCP tools](docs/tools.md)
- [Fork a conversation](docs/cli.md#fork-a-saved-conversation) · [Export native chat history](docs/cli.md#export-interactive-dialogue) · [Send files](docs/serve.md#send-and-receive-files)
- [Bash completion](docs/cli.md#bash-completion) · [Test and contribute](docs/install.md#develop) · [Hands-on tour](https://github.com/h-network/h-agent/wiki/Feature-tour)

## License

[PolyForm Noncommercial 1.0.0](LICENSE) · [Third-party notices](NOTICE) · [Trademarks](TRADEMARKS.md)
