# Installation and testing

[Home](../README.md) · [Install](#install) · [Pin](#pin-a-snapshot) · [Upgrades](#upgrades-and-private-defaults) · [Packaging](#packaging) · [Tests](#develop)

## Install

From a trusted working directory, install the `main` release in `~/.local/bin`.
Use Bash 4+, curl and Python 3.8+. Telegram needs Python 3.10+ and h-ui.
Install jq for provider probes and the MCP registry.

```bash
installer=$(curl -fsSL https://raw.githubusercontent.com/h-network/h-agent/main/install.sh) &&
  H_AGENT_VERSION=main bash -c "$installer"
export PATH="$HOME/.local/bin:$PATH"
h-agent --help
```

The URL selects the installer. `H_AGENT_VERSION` selects the files it downloads
and defaults to `main` in this script. When installing h-ui, `main` follows
h-ui `main` and `develop` follows h-ui `develop`. Each install records the
resolved commit. Launching a client uses that local copy without checking
GitHub. Rerun the same installer to pick up later changes.
Other refs and offline archives use the installer’s fixed h-ui package checksum.
To try unreleased changes, follow the [instructions on develop](https://github.com/h-network/h-agent/blob/develop/README.md#install).
To keep your own CLIs and require Telegram support, use
`H_AGENT_INSTALL_CLIS=0 H_AGENT_INSTALL_UI=1 H_AGENT_VERSION=main bash -c "$installer"`
after downloading the script.

### Pin a snapshot

To pin the installer and its h-agent files to one commit, use the
default sources with no `H_AGENT_REPOSITORY` or URL overrides. This example
uses a tested snapshot, not an official release.

```sh
sha=ad687d6795845616874663d590be2ac4ddae9c8c
installer=$(curl -fsSL "https://raw.githubusercontent.com/h-network/h-agent/$sha/install.sh") &&
  H_AGENT_VERSION="$sha" bash -c "$installer"
```

The shell runs the installer only after the download succeeds.
`H_AGENT_VERSION` on `bash` selects the same commit for the payload.
Vendor CLI versions are separate from this pin. This historical snapshot
predates `serve` and Telegram setup. For those features, use a checkout
containing them and follow the [Telegram guide](serve.md#telegram-setup).

## Vendor CLIs

The installer includes Claude Code `2.1.311`, Codex CLI `0.166.0`,
Grok Build `1.0.112` and the latest agy available from its official installer.
Claude Code, Codex CLI and Grok Build are
left untouched when the exact versions are already installed. Installation does
not require `sudo`.

Set `GROK_VERSION` to select another Grok release. The installer uses the
[official Grok installer](https://x.ai/cli/install.sh) and links only
`grok` into `~/.local/bin`. The vendor's extra aliases stay in `~/.grok/bin`.
An existing, separately managed `~/.local/bin/grok` at a different version
is left in place and reported in the install summary. If you already manage
your own CLIs, use `H_AGENT_INSTALL_CLIS=0` and put the official `grok`
executable on `PATH`.

If a CLI download or install fails, the installer reports the error and
continues with the other CLIs. Check the final summary. Any CLI failure
gives the installer a nonzero exit status.

## Upgrades and private defaults

Sign in separately for the private default, for example with
`h-agent account login codex default`. Running `codex` directly still uses
its native configuration. h-agent leaves earlier settings and hooks in place,
including any global agy hooks. It never migrates credentials or history.

`install.sh` uses Python 3.8+ to create missing files under
`${XDG_CONFIG_HOME:-$HOME/.config}/h-agent/accounts/<cli>/default/` only.

- Claude gets `.claude.json` with onboarding complete and trust for the
  installer's working directory, `settings.json` with a 500k auto-compact
  window for the default Sonnet/Opus models, and `statusline.pl` (Perl with
  `JSON::PP`).
- Codex gets `config.toml` with update checks off and the unattended
  [permission settings](cli.md#permissions).
- Grok gets `hooks/h-agent-capture.json`. agy gets no global hooks.

Seeding runs before vendor installers. An unsafe configuration directory
stops installation before any vendor installer runs. Reinstalling preserves
existing configuration files in full. Seeding ignores inherited
vendor directories and named accounts. Vendor binary installers and the
CLIs themselves can still create their own files or run first-time setup.

## Packaging

Choose a different h-agent prefix or stage a package by setting the same
variables supported by the Makefile:

```sh
installer=$(curl -fsSL https://raw.githubusercontent.com/h-network/h-agent/main/install.sh) &&
  PREFIX=/opt/h-agent DESTDIR=/tmp/package-root H_AGENT_VERSION=main bash -c "$installer"
```

`H_AGENT_VERSION` and `H_AGENT_REPOSITORY` select the Git ref and repository
for the payload only. `H_AGENT_INSTALL_URL` overrides the launcher URL and
sets the base for sibling downloads.
`seedProfile`, `setupConfigDir`, their shared library,
`h-agent-launch-profile.sh`, and `h-agent-capture`
download as siblings of that URL by default (same directory, their own
filenames). Override them individually with `H_AGENT_SEEDPROFILE_URL`,
`H_AGENT_SETUPCONFIGDIR_URL`, `H_AGENT_PROFILELIB_URL`, `H_AGENT_LAUNCHPROFILE_URL`, and
`H_AGENT_CAPTURE_URL` if they live elsewhere.
Keep all the `h_agent_*.py` modules from `h-app/` at the same download
location. Both installation methods place them beside the launcher.
Set `H_AGENT_INSTALL_CLIS=0` to install only the h-agent scripts, without any
CLI. When `DESTDIR` is set, the installer stages only those scripts and never
changes the invoking user's CLI installations or configuration. Set
`H_AGENT_SEED_CONFIG=0` to skip seeding independently of CLI installation.
With that option or `make install`, the first private default launch creates
the directory if needed and leaves initial configuration to the CLI.

A normal online `install.sh` run also tries to install
the matching h-ui package for Telegram. Set `H_AGENT_INSTALL_UI=1` to require
it or `H_AGENT_INSTALL_UI=0` to skip it. The default skips h-ui with
`H_AGENT_INSTALL_CLIS=0`, a `file:` launcher source or `DESTDIR`. For an
offline h-ui archive, see [Telegram setup](serve.md#telegram-setup).

System-wide (typically requires elevated permissions):

```sh
make install
```

For one user, choose a prefix inside that user's home directory:

```sh
make install PREFIX="$HOME/.local"
export PATH="$HOME/.local/bin:$PATH"
```

Packagers can set `DESTDIR`, `PREFIX`, or `bindir` independently. To stage a
package, for example:

```sh
make install DESTDIR=/tmp/package-root PREFIX=/usr
```

A Makefile installation requires Bash 4+ and a supported CLI on `PATH`.
Use the [online installer](#install) to install the vendor CLIs too.

## Develop

Run `make test` from the repository root for the fast regression suite in
`tests/ci/`. It uses Bash, Make, GNU coreutils, curl, jq, Perl with
`JSON::PP`, and Python 3 for the local HTTP server and headless tests. No vendor downloads or
credentials are needed. [GitHub Actions](../.github/workflows/ci.yml) runs
the same command and checks the launcher and CI scripts with ShellCheck.

Run `make test-offline` only in a disposable lab VM. “Offline” means
`tests/offline/lab-test` runs outside CI. By default it downloads and runs
vendor installers. Set `H_AGENT_INSTALL_CLIS=0` to use preinstalled CLIs
on `PATH`.

The command checks `--version` and `--help` for Claude, Codex, agy, and Grok,
then switches Claude and Codex profiles and verifies that changes persist.
Only Claude runs live inference. It calls a real MCP tool and the lab checks
the session start and end hooks. No cloud login is needed. Replace both
placeholders with an Anthropic-compatible lab endpoint and a model it serves.

```sh
AGENT_PROVIDER_URL='https://lab.example.invalid' \
AGENT_PROVIDER_MODEL='your-lab-model' \
make test-offline
```
