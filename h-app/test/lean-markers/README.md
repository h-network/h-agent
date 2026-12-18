# lean-markers

Opt-in manual check that the lean defaults keep skills, agents, commands and plugins out of the model request. It runs the **real** `claude` and `codex` binaries against a loopback mock that logs the first main request and answers "OK". No hosted call, account or inference.

```
LEAN_MARKERS=1 python3 h-app/test/lean-markers/lean-markers [--checkout DIR] [--vendors claude codex] [--modes headless pty] [--codex-models gpt-5.4 gpt-5.5] [--json]
```

Without `LEAN_MARKERS=1` it exits 2. It is not part of `make test` or CI. `--checkout` points at another h-agent tree (for example a `git worktree` of a branch under review). A full run takes about 10 minutes.

## What each case does
Fresh temporary HOME and git repo with markers planted in user/project skills, agents/roles, commands, instructions and, with `plugin=1`, an offline local-marketplace plugin. Then it compares:

- **native** is the positive control. The vendor CLI runs directly, and the markers must show up in the request. If they don't (the native row fails), no control is recorded and every lean case for that vendor/mode/plugin/model is reported `control_failed`, never a pass.
- **default** is `h-agent run|<vendor>`. No skill, agent, command or plugin marker may appear. Instructions must still appear. Delegation and skill tools must be absent.
- **full** is `AGENT_PROFILE=full`. Claude must still not leak markers. Codex must show the native markers again.
- **restore** is Codex gpt-5.5 only. It runs default plus `--enable multi_agent_v2 --disable skip_host_skill_discovery -c skills.include_instructions=true --enable plugins`, and those markers must return.

Headless uses `h-agent run <vendor> --json`; PTY drives the TUI through a python `pty`. Codex PTY cases pre-trust the project, because otherwise the TUI waits at the trust prompt and makes no request.

Codex model names go to the mock only. gpt-5.4 gives `multi_agent_v1`; gpt-5.5 enables `multi_agent_v2` in the native control.

## Results
`extra_tools=` lines are information, not failures: lean Codex PTY offers 6 tools (MCP resource tools and `mcp__codex_worktrees` on top of the exec tools), and lean gpt-5.5 headless adds `apply_patch`.

Reference runs (claude 2.1.311, codex-cli 0.166.0): c4ace28 and b1feec4 (MCP isolation) pass every case that runs. On b1feec4 that is 31/31.

## Known gaps
- Codex PTY with gpt-5.5 makes no request under the mock. The TUI reports that the session requires `multi_agent_v2` and a background server, and `--no-daemon` did not clear it. Those cases are skipped unless `--gpt55-pty` is given.
- This harness covers only Claude and Codex. agy has separate tests, and Grok is not covered.
- Claude lists skills and commands by name only, so the marker is the name token; agents are matched by their description marker.
