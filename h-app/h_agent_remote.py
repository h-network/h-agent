# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Client-only h-agent. Local session, one remote process per turn over gRPC."""

import argparse
from contextlib import closing
import json
import os
from pathlib import Path
import re
import secrets
import sys
from urllib.parse import urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parent))
from h_agent_account import PROVIDERS, private_config_dir, read_private, write_private
from h_agent_context import _unique, list_sessions, prepare_context
from h_agent_openshell import Gateway, GatewayError

CONFIG = "openshell-grpc.json"
MAX_LINE = 16 * 1024 * 1024
TERMINAL = ("run.completed", "run.cancelled", "run.failed")


class ClientError(Exception):
    pass


def connect(config):
    token = None
    if config["bearer"]:
        token = os.environ.get("OPENSHELL_GATEWAY_BEARER_TOKEN")
        if not token:
            raise ClientError("set OPENSHELL_GATEWAY_BEARER_TOKEN for this gateway")
    return Gateway(config["endpoint"], config["workspace"], ca_file=config["ca_file"],
                   cert_file=config["cert_file"], key_file=config["key_file"], token=token)


def configured():
    try:
        with private_config_dir("resolve", "remote") as (_, fd):
            return json.loads(read_private(fd, CONFIG, 16384), object_pairs_hook=_unique)
    except FileNotFoundError:
        raise ClientError("first run h-agent setup openshell --help") from None


def setup(args):
    if args.create != bool(args.image) or (args.policy and not args.create):
        raise ClientError("use --create and --image together, optionally with --policy")
    if bool(args.provider_url) != bool(args.provider_model):
        raise ClientError("give both --provider-url and --provider-model")
    if args.provider_url:
        if (not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._:/@+-]{0,255}", args.provider_model)
                or not args.provider_url.isprintable() or " " in args.provider_url):
            raise ClientError("invalid inference URL or model")
        url = urlsplit(args.provider_url)
        if (url.scheme not in ("http", "https") or not url.hostname or url.username is not None
                or url.query or url.fragment or url.port == 0):
            raise ClientError("expected an inference URL without credentials, query or fragment")
    config = {k: vars(args)[k] for k in ("endpoint", "workspace", "sandbox", "bearer",
                                        "provider_url", "provider_model")}
    for key in ("ca_file", "cert_file", "key_file"):
        config[key] = str(vars(args)[key].absolute()) if vars(args)[key] else None
    serialized = json.dumps(config) + "\n"
    if len(serialized) > 16384:
        raise ClientError("connection settings too large")
    policy = None
    if args.policy:
        if not args.policy.is_file():
            raise ClientError("expected a regular policy file")
        with args.policy.open("rb") as source:
            data = source.read(65537)
        if len(data) > 65536:
            raise ClientError("policy exceeds 64 KiB")
        policy = json.loads(data, object_pairs_hook=_unique)
        if not isinstance(policy, dict):
            raise ClientError("expected an OpenShell policy object")
    with connect(config) as gateway, private_config_dir("prepare", "remote") as (_, fd):
        if args.create:
            gateway.create_workspace()
            gateway.create(args.sandbox, args.image, policy)
        phase = gateway.status(args.sandbox)
        if phase != "READY":
            raise ClientError(f"sandbox is {phase}, connection not saved")
        write_private(fd, CONFIG, serialized, replace=True)
    print(f"Connected to {args.endpoint} / {args.workspace} / {args.sandbox} ({phase})")


def invocation(cli, args, config):
    # No host environment inheritance. Provider settings refer to the sandbox.
    env = {"AGENT_MCP": "0", "AGENT_CAPTURE": "0", "AGENT_SKIP_PERMISSIONS": "0"}
    if config["provider_url"]:
        if args.model is not None or args.account not in (None, "default"):
            raise ClientError("the configured inference endpoint fixes the model and account")
        env.update(AGENT_PROVIDER_URL=config["provider_url"], AGENT_PROVIDER_MODEL=config["provider_model"])
    if args.profile is not None:
        env["AGENT_LAUNCH_PROFILE"] = args.profile
    argv = ["h-agent", "run", cli, "--input-format", "json"]
    for key in ("account", "model", "effort"):
        value = vars(args)[key]
        if value is not None:
            if (not value and key != "effort") or value.startswith("-"):
                raise ClientError(f"invalid --{key}")
            argv.extend(["--" + key, value])
    return argv + ["--stream", "-"], env


# The file body travels on separate ExecSandbox calls. The v0.1.12 gateway
# caps a request, including command and metadata, at 1 MiB. Check the offset
# before appending each chunk. Never replay a write on an ambiguous outcome.
CHUNK_SIZE = 512 * 1024
_UPLOAD = """import os, sys
directory, name, offset, length = sys.argv[1:]
data = sys.stdin.buffer.read()
if len(data) != int(length):
    sys.exit(1)
if offset == "0":
    os.mkdir(directory, 0o700)
root = os.open(directory, os.O_DIRECTORY | os.O_NOFOLLOW)
flags = os.O_WRONLY | os.O_APPEND | os.O_NOFOLLOW | os.O_NONBLOCK
if offset == "0":
    flags |= os.O_CREAT | os.O_EXCL
with os.fdopen(os.open(name, flags, 0o600, dir_fd=root), "ab") as target:
    if os.fstat(target.fileno()).st_size != int(offset):
        sys.exit(1)
    target.write(data)
print(os.path.abspath(os.path.join(directory, name)))
"""


def upload(gateway, name, path):
    if not path.is_file() or not re.fullmatch(r"[a-zA-Z0-9_][a-zA-Z0-9._ -]{0,159}", path.name):
        raise ClientError("attachments need a regular file with a simple basename")
    with path.open("rb") as source:
        data = source.read(10485761)
    if not 1 <= len(data) <= 10485760:
        raise ClientError("expected 1 byte to 10 MiB per attachment")
    directory = "h-agent-" + secrets.token_hex(12)
    suffix = "/" + directory + "/" + path.name
    stored = None
    for offset in range(0, len(data), CHUNK_SIZE):
        chunk = data[offset:offset + CHUNK_SIZE]
        argv = ["python3", "-I", "-c", _UPLOAD, directory, path.name, str(offset), str(len(chunk))]
        result = bytearray()
        with closing(gateway.stream(name, argv, chunk, {}, timeout_seconds=60)) as stream:
            for kind, value in stream:
                if kind == "stdout":
                    result.extend(value)
                    if len(result) > 1024:
                        raise ClientError("invalid upload response")
                if kind == "exit" and value != 0:
                    raise ClientError("sandbox attachment upload failed")
        location = result.decode().rstrip("\n")
        if (not location.startswith("/") or not location.endswith(suffix)
                or not location.isprintable() or (stored is not None and location != stored)):
            raise ClientError("unexpected sandbox attachment path")
        stored = location
    return f"Attached file ({len(data)} bytes): {stored}"


def events(stream, cli):
    """Check JSONL framing and hold back the terminal event until a clean exit."""
    pending = bytearray()
    sequence = 0
    run_id = terminal = exit_code = None
    for kind, chunk in stream:
        if exit_code is not None:
            raise ClientError("data after remote exit")
        if kind == "exit":
            exit_code = chunk
            continue
        if kind == "stderr":
            # Never mix arbitrary sandbox diagnostics with the client protocol.
            continue
        if kind != "stdout":
            raise ClientError("invalid remote channel")
        pending.extend(chunk)
        offset = 0
        while (end := pending.find(b"\n", offset)) >= 0:
            if end - offset > MAX_LINE or terminal is not None:
                raise ClientError("oversized or trailing remote event")
            event = json.loads(pending[offset:end].decode(), object_pairs_hook=_unique)
            offset = end + 1
            sequence += 1
            if not isinstance(event, dict) or not isinstance(event.get("type"), str):
                raise ClientError("invalid remote event")
            if sequence == 1:
                run_id = event.get("run_id")
                if not isinstance(run_id, str) or not re.fullmatch("[0-9a-f]{32}", run_id):
                    raise ClientError("invalid remote run ID")
            if (event.get("provider") != cli or event.get("run_id") != run_id
                    or type(event.get("sequence")) is not int or event["sequence"] != sequence
                    or (event["type"] == "run.started") != (sequence == 1)):
                raise ClientError("inconsistent remote event stream")
            if event["type"] in TERMINAL:
                terminal = event
            elif event["type"] in ("run.started", "assistant.delta", "assistant.message",
                                    "tool.started", "tool.completed"):
                yield event
            else:
                raise ClientError("unrecognized remote event")
        del pending[:offset]
        if len(pending) > MAX_LINE:
            raise ClientError("oversized remote event")
    if (pending or terminal is None or type(exit_code) is not int
            or terminal.get("status") != terminal["type"][4:]):
        raise ClientError("incomplete remote result")
    status = terminal["status"]
    if status == "completed":
        response = terminal.get("response")
        if (exit_code or not isinstance(response, str) or not response.strip()
                or "\0" in response or "error" in terminal):
            raise ClientError("invalid remote completion")
        response.encode("utf-8")
    elif not exit_code or "response" in terminal:
        raise ClientError("invalid remote failure")
    yield terminal


def run(argv):
    parser = argparse.ArgumentParser(prog="h-agent run", usage="%(prog)s [CLI] [options] PROMPT|-",
                                     allow_abbrev=False)
    parser.add_argument("words", nargs="+", metavar="PROMPT")
    for option in ("session", "profile", "account", "model", "effort", "history-turns",
                   "history-bytes", "history-age"):
        parser.add_argument("--" + option)
    parser.add_argument("--input-format", choices=("text", "json"), default="text")
    parser.add_argument("--attach", type=Path, action="append", default=[], metavar="FILE")
    output = parser.add_mutually_exclusive_group()
    output.add_argument("--stream", action="store_true")
    output.add_argument("--json", action="store_true")
    args = parser.parse_intermixed_args(argv)
    cli = args.words.pop(0) if len(args.words) == 2 else os.getenv("AGENT_CLI", "claude")
    if cli not in PROVIDERS or len(args.words) != 1:
        parser.error("give one prompt and optionally a CLI (claude, codex, grok, agy)")
    if args.input_format == "json" and args.words[0] != "-":
        parser.error("use - with --input-format json")
    prompt = sys.stdin.buffer.read().decode() if args.words[0] == "-" else args.words[0]
    if not prompt.strip() or len(args.attach) > 4:
        parser.error("supply a nonblank prompt and at most four attachments")
    config = configured()
    name = config["sandbox"]
    command, env = invocation(cli, args, config)
    with prepare_context(prompt, session=args.session, input_format=args.input_format,
                         history_turns=args.history_turns, history_bytes=args.history_bytes,
                         history_age=args.history_age) as ctx, connect(config) as gateway:
        request = ctx.external_input()
        if gateway.status(name) != "READY":
            raise ClientError("sandbox is not ready")
        for path in args.attach:
            request["prompt"] += "\n\n" + upload(gateway, name, path)
        stdin = json.dumps(request, ensure_ascii=False, separators=(",", ":")).encode()
        with closing(gateway.stream(name, command, stdin, env)) as stream:
            for event in events(stream, cli):
                if event["type"] in TERMINAL:
                    if event["status"] == "completed":
                        ctx.commit(event["response"], event["run_id"])
                    if ctx.history_truncated is not None:
                        event["history_truncated"] = ctx.history_truncated
                    if args.json:
                        print(json.dumps({k: v for k, v in event.items() if k not in ("type", "sequence")}))
                    elif not args.stream:
                        if event["status"] == "completed":
                            text = event["response"]
                            print(text, end="" if text.endswith("\n") else "\n")
                        else:
                            print("h-agent:", event["type"], file=sys.stderr)
                if args.stream:
                    print(json.dumps(event), flush=True)
    return {"completed": 0, "cancelled": 130, "failed": 1}[event["status"]]


def main(argv):
    if argv[:1] == ["run"]:
        return run(argv[1:])
    parser = argparse.ArgumentParser(prog="h-agent", description="OpenShell gRPC client. Sessions stay local.",
                                     allow_abbrev=False)
    commands = parser.add_subparsers(dest="command", required=True)
    configure = commands.add_parser("setup", help="connect to a remote OpenShell gateway", allow_abbrev=False)
    configure.add_argument("backend", choices=["openshell"])
    configure.add_argument("endpoint", metavar="HOST:PORT")
    configure.add_argument("--workspace", required=True)
    configure.add_argument("--sandbox", required=True)
    for option in ("ca-file", "cert-file", "key-file", "policy"):
        configure.add_argument("--" + option, type=Path)
    configure.add_argument("--bearer", action="store_true", help="require OPENSHELL_GATEWAY_BEARER_TOKEN")
    configure.add_argument("--create", action="store_true", help="ensure workspace and create a new sandbox")
    configure.add_argument("--image", help="sandbox image with h-agent and vendor CLIs")
    configure.add_argument("--provider-url", help="inference origin reachable inside the sandbox")
    configure.add_argument("--provider-model")
    commands.add_parser("run", help="run [CLI] [--session NAME] [--stream | --json] PROMPT|-")
    commands.add_parser("status", help="check the configured sandbox")
    commands.add_parser("session", help="list local sessions").add_argument("action", choices=["list"])
    sandbox = commands.add_parser("sandbox", help="delete the configured sandbox by name")
    sandbox.add_argument("action", choices=["delete"])
    sandbox.add_argument("name")
    args = parser.parse_args(argv)
    if args.command == "setup":
        setup(args)
    elif args.command == "session":
        for name in list_sessions():
            print(name)
    else:
        config = configured()
        name = config["sandbox"]
        with connect(config) as gateway:
            if args.command == "status":
                print(config["endpoint"], config["workspace"], name, gateway.status(name))
            else:
                if args.name != name:
                    raise ClientError("name must match the configured sandbox")
                gateway.delete(name)
                print(f"Deleted {name}. Local sessions retained.")


if __name__ == "__main__":
    try:
        sys.exit(main(sys.argv[1:]))
    except KeyboardInterrupt:
        print("h-agent: interrupted. The remote process may still be running.", file=sys.stderr)
        sys.exit(130)
    except (ClientError, GatewayError) as error:
        if isinstance(error, GatewayError) and sys.argv[1:2] == ["run"]:
            print("h-agent: check remote work before retrying. No automatic replay.", file=sys.stderr)
        sys.exit("h-agent: " + str(error))
    except (OSError, ValueError, KeyError, TypeError, RecursionError):
        sys.exit("h-agent: check input, gateway settings and local storage")
