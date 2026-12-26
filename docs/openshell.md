# Run h-agent through a remote OpenShell gateway

Install the client on your machine. It uses NVIDIA's Python bindings to create
a sandbox, execute turns and delete the sandbox over gRPC. The gateway must
already exist. Its operator supplies an address, credentials and an image that
contains h-agent and the desired vendor CLIs.

```text
Client machine                              OpenShell host
h-agent + local session files  ──gRPC/TLS──► gateway
                                                └─ sandbox with its own workspace
                                                   └─ h-agent run → vendor CLI → model
```

The client needs no Docker, SSH, OpenShell command, local vendor CLI or forwarded
HTTP port. Nothing starts `h-agent serve`. The client is for headless turns.
Native TUIs, interactive login and gateway installation remain separate.

## Install the client

From this checkout, use Bash, curl or wget, and Python 3.11+ with venv and pip.
The installer downloads the pinned OpenShell SDK and dependencies into a private
virtual environment. A separate prefix keeps an existing full install available.

```bash
H_AGENT_INSTALL_MODE=client PREFIX="$HOME/.local/h-agent-client" \
  H_AGENT_INSTALL_URL="file://$PWD/h-app/h-agent" bash install.sh
export PATH="$HOME/.local/h-agent-client/bin:$PATH"
```

Without a separate prefix, installation replaces `~/.local/bin/h-agent`.
The default installer mode is still `full`.

## Connect to an existing sandbox

Replace the address and certificate paths with the ones from your gateway operator.
The server certificate must cover the host or IP you dial. Use absolute paths
without symlinks. Keep the private key user-owned and mode 0600.

```bash
h-agent setup openshell gateway.example.org:17670 \
  --ca-file "$HOME/openshell/ca.pem" \
  --cert-file "$HOME/openshell/client.pem" --key-file "$HOME/openshell/client.key" \
  --workspace lab --sandbox engineer
h-agent status
```

Use a bare `host:port` or `[IPv6]:port`. Remote connections require a CA.
The client certificate and key go together for mTLS. If the gateway requires
bearer authentication, add `--bearer` and supply `OPENSHELL_GATEWAY_BEARER_TOKEN`
in the client's environment for setup and subsequent gateway commands. Only
literal loopback IPs can use plaintext without a CA.

Setup checks the sandbox is READY before replacing the one saved connection at
`${XDG_CONFIG_HOME:-~/.config}/h-agent/remote/openshell-grpc.json` (0600).
It stores certificate paths and the bearer requirement. Private key material
and bearer values stay out of this file, sandbox environment and prompt.
Gateway credentials can authorize other operations on that workspace. Use a
dedicated identity with the minimum permissions required.

## Create a sandbox instead

Supply `--create --image IMAGE` to ensure the workspace exists and request a
**new** sandbox. The gateway must be able to resolve the image. A custom
`--policy` replaces its default policy. The following example uses a
token-free local inference server reachable from the sandbox. Change both
occurrences of the example IP in the policy to the actual model host.

```bash
sed 's/192[.]0[.]2[.]10/192.0.2.20/g' examples/openshell/qwen-policy.json > lab-policy.json
h-agent setup openshell gateway.example.org:17670 \
  --ca-file "$HOME/openshell/ca.pem" \
  --cert-file "$HOME/openshell/client.pem" --key-file "$HOME/openshell/client.key" \
  --workspace lab --sandbox engineer --create --image registry.example.org/h-agent:lab \
  --policy lab-policy.json \
  --provider-url http://192.0.2.20:8000 --provider-model my-model
```

The inference hop in this example is plaintext HTTP. Use it only on a trusted
network. Omit the provider pair for a sandbox with its own configured vendor
access. Local accounts and environment secrets are never copied. The client
sets `AGENT_SKIP_PERMISSIONS=0`, `AGENT_CAPTURE=0` and `AGENT_MCP=0` for runs.
Review native CLI tools, credentials and egress separately.

For gateway operators, the example [Dockerfile](../examples/openshell/Dockerfile)
builds a Linux amd64 sandbox image from a pinned h-network base plus this checkout.
Build it on your image builder from the repository root and make the result
available to the gateway. The [example policy](../examples/openshell/qwen-policy.json)
allows the pinned Claude and Codex binaries to reach one model endpoint.
Update the binary paths if you change the base. Policy input is bounded at 64 KiB.
Plain network forwarding needs no protocol field. An application protocol requires
an explicit access preset.

## Run a turn

```bash
h-agent run codex --session ospf "Remember R1 is in area 10. Just acknowledge."
h-agent run claude --session ospf --stream "Which area is R1 in? Just the number."
h-agent session list
printf 'Change ticket CHG-418\n' > ticket.txt
h-agent run claude --attach ticket.txt --json "Read the attached file and return the ticket ID."
```

- `--session ospf` uses the client's `~/.h-agent/sessions/ospf.jsonl`, shared
  with a full installation under that home. Selecting a session sends recent
  exchanges to the configured remote target. Check `h-agent status` before
  switching trust boundaries. Omit the name for a one-off turn.
- Local selection defaults to three exchanges and a 30 KiB rendered history
  budget. `--history-turns`, `--history-bytes` and `--history-age` work like
  [local runs](cli.md). Use `--input-format json -` for caller-owned history.
- The client passes selected pairs and the prompt as JSON stdin to one
  `h-agent run CLI --input-format json --stream -` via `ExecSandbox`.
  It streams validated JSON Lines with `--stream`, returns the terminal
  result with `--json`, or prints the final answer. Only a valid completion
  followed by exit zero and a clean RPC end commits a local exchange.
- `--profile`, `--account`, `--model` and `--effort` select sandbox settings.
  A configured inference URL fixes the model and precludes named accounts.
- `--attach` sends raw bytes through a separate RPC. Only a sandbox path and
  size accompany the prompt. Up to four regular files, each 1 byte to 10 MiB,
  with simple ASCII basenames are accepted. File uploads use 512 KiB chunks. The prompt, selected history and invocation metadata together must fit in one 1 MiB RPC.
  Uploads stay in private directories in the sandbox workspace until cleaned up
  or the sandbox is removed. An agent may quote contents in its reply.
- Interrupting cancels the RPC. The remote process may continue. A connection
  loss can leave execution uncertain. The client never replays a run or
  falls back to local execution. Check for remote side effects before retrying.

## Remove the sandbox and verify continuity

Only delete a disposable sandbox you own. Deletion destroys its workspace.
The command requires the configured sandbox name. It waits up to 30 seconds
for an asynchronous deletion and reports a pending outcome if still unconfirmed.

```bash
h-agent sandbox delete engineer
h-agent status
h-agent session list
```

After deletion, status should fail with `NOT_FOUND`, and `ospf` should still
be listed. Create a differently named sandbox using the same gateway and
model settings. Run the Claude question again with `--session ospf` and
check `history_turns_included`. The new sandbox gets the selected dialogue.
Files and native CLI state from the old sandbox do not follow it.

The workspace on the gateway remains available. A failed create or a lost
setup response may leave a sandbox there. Check it with the operator or
reconnect by name before attempting another create.
