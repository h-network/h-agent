# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Local operator control and TLS-only native device enrollment."""
import argparse
from collections import deque
from contextlib import contextmanager, suppress
import fcntl
import hashlib
import hmac
import ipaddress
import json
import os
import re
import secrets
import socket
import socketserver
import stat
import subprocess
import sys
import threading
import time
from urllib.parse import urlsplit

from h_agent_account import private_config_dir, read_private, write_private
from h_agent_context import _validate_name

ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
CODE = re.compile(r"[A-HJ-NP-Z2-9]{5}-?[A-HJ-NP-Z2-9]{5}", re.ASCII | re.I)
DEVICE = re.compile(r"[0-9a-f]{16}")
TTL = 120
LIMIT = 128
CONTROL = "operator.sock"
STORE = "devices.json"


def digest(value):
    return hashlib.sha256(value.encode("ascii")).hexdigest()


def valid_name(value):
    return isinstance(value, str) and value == value.strip() and re.fullmatch(r"[ -~]{1,64}", value)


def origin(url):
    parsed = urlsplit(url)
    host = parsed.hostname or ""
    if (not re.fullmatch(r"https://[a-zA-Z0-9.-]{1,253}(?::[1-9][0-9]{0,4})?", url)
            or not all(re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", label)
                       for label in host.split("."))):
        raise ValueError("use an HTTPS origin such as https://agent.lan:8765")
    if all(c in "0123456789." for c in host):
        ip = ipaddress.IPv4Address(host)
        if ip.is_unspecified or ip.is_multicast or ip.is_reserved:
            raise ValueError("give a reachable host with --url")
    # Accessing port also checks its range.
    return "https://" + host + (f":{parsed.port}" if parsed.port else "")


def load_devices(fd):
    try:
        devices = json.loads(read_private(fd, STORE, 65536))
    except FileNotFoundError:
        return {}
    if (not isinstance(devices, dict) or len(devices) > LIMIT
            or any(not DEVICE.fullmatch(key) or not isinstance(d, dict)
                   or d.keys() != {"name", "digest"} or not valid_name(d["name"])
                   or not isinstance(d["digest"], str) or not re.fullmatch("[0-9a-f]{64}", d["digest"])
                   for key, d in devices.items())):
        raise ValueError("invalid device registry")
    return devices


class Pairing:
    """Serialize admission, consumption and socket ownership under one lock."""

    def __init__(self, fd, server, fingerprint):
        self.fd = fd
        self.lock = server.changed
        self.address = server.server_address
        self.fingerprint = fingerprint
        self.devices = load_devices(fd)
        self.connections = {}
        self.pending = None
        self.spent = deque(maxlen=32)
        self.failures = deque()
        self.blocked_until = 0

    def retire(self, now):
        if self.pending:
            self.spent.append((self.pending[0], now + TTL))
            self.pending = None

    def issue(self, url):
        host, port = self.address
        if not url and host == "0.0.0.0":
            raise ValueError("wildcard listener requires --url https://HOST:PORT")
        url = origin(url or f"https://{host}:{port}")
        with self.lock:
            now = time.monotonic()
            if now < self.blocked_until:
                raise ValueError("pairing throttled, wait one minute")
            self.retire(now)
            code = "".join(secrets.choice(ALPHABET) for _ in range(10))
            self.pending = (digest(code), now + TTL)
            return dict(v=1, url=url, cert_sha256=self.fingerprint, code=code)

    def publish(self, updated):
        write_private(self.fd, STORE, json.dumps(updated) + "\n", replace=True)
        self.devices = updated

    def redeem(self, data):
        code, name = data.get("code"), data.get("name")
        if (data.keys() != {"code", "name"} or not valid_name(name)
                or not isinstance(code, str) or not CODE.fullmatch(code)):
            return 400, "invalid_request"
        submitted = digest(code.upper().replace("-", ""))
        with self.lock:
            now = time.monotonic()
            if now < self.blocked_until:
                return 429, "pairing_throttled"
            if self.fd is None:
                return 503, "pairing_unavailable"
            if self.pending and now >= self.pending[1]:
                self.retire(now)
            if not self.pending or not hmac.compare_digest(self.pending[0], submitted):
                if any(now < until and hmac.compare_digest(old, submitted) for old, until in self.spent):
                    return 410, "code_spent"
                while self.failures and self.failures[0] <= now - 60:
                    self.failures.popleft()
                self.failures.append(now)
                if len(self.failures) >= 5:
                    self.retire(now)
                    self.blocked_until = now + 60
                    return 429, "pairing_throttled"
                return 401, "invalid_code"
            self.retire(now)
            if len(self.devices) >= LIMIT:
                return 503, "pairing_unavailable"
            names = {d["name"].lower() for d in self.devices.values()}
            base, suffix = name, 1
            while name.lower() in names:
                suffix += 1
                end = f" ({suffix})"
                name = base[:64 - len(end)].rstrip() + end
            ident, token = secrets.token_hex(8), secrets.token_urlsafe(32)
            try:
                self.publish({**self.devices, ident: dict(name=name, digest=digest(token))})
            except OSError:
                return 503, "pairing_unavailable"
            return 201, dict(device_id=ident, name=name, token=token)

    def attach(self, authorization, conn):
        if not re.fullmatch(r"Bearer [A-Za-z0-9_-]{43}", authorization):
            return None
        supplied = digest(authorization[7:])
        with self.lock:
            for ident, record in self.devices.items():
                if hmac.compare_digest(supplied, record["digest"]):
                    self.connections[conn] = ident
                    return ident
        return None

    def detach(self, conn):
        with self.lock:
            self.connections.pop(conn, None)

    def revoke(self, ident):
        with self.lock:
            if ident not in self.devices:
                raise ValueError("unknown device ID")
            self.publish({k: v for k, v in self.devices.items() if k != ident})
            for conn, owner in list(self.connections.items()):
                if owner == ident:
                    with suppress(OSError):
                        socket.socket.shutdown(conn, socket.SHUT_RDWR)
                    del self.connections[conn]
            self.lock.notify_all()

    def control(self, request):
        if request == "devices":
            with self.lock:
                return {"devices": [{"device_id": k, "name": d["name"]} for k, d in self.devices.items()]}
        if request.startswith("revoke ") and DEVICE.fullmatch(request[7:]):
            self.revoke(request[7:])
            return {"revoked": request[7:]}
        if request.startswith("pair "):
            return self.issue(request[5:])
        raise ValueError("invalid local request")


class Operator(socketserver.StreamRequestHandler):
    timeout = 2

    def handle(self):
        try:
            request = self.rfile.readline(512).decode("ascii")
            if not request.endswith("\n"):
                return
            result = self.server.pairing.control(request[:-1])
        except ValueError as exc:
            result = {"error": str(exc)}
        except OSError:
            result = {"error": "cannot access private device registry"}
        self.wfile.write(json.dumps(result).encode() + b"\n")


def control_path(folder, fd):
    # Keep Linux socket names short even with 200-character session names.
    base = f"/proc/self/fd/{fd}"
    return os.path.join(base if os.path.isdir(base) else folder, CONTROL)


@contextmanager
def control_server(server, fingerprint):
    """Only one pairing owner per user's session. Never expose control on TCP."""
    with private_config_dir("prepare", "serve", "pair", server.session) as (folder, fd):
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        state = Pairing(fd, server, fingerprint)
        path = control_path(folder, fd)
        with suppress(FileNotFoundError):
            if not stat.S_ISSOCK(os.stat(CONTROL, dir_fd=fd, follow_symlinks=False).st_mode):
                raise PermissionError("unsafe control path")
            os.unlink(CONTROL, dir_fd=fd)
        with socketserver.UnixStreamServer(path, Operator) as listener:
            listener.pairing = server.pairing = state
            thread = threading.Thread(target=listener.serve_forever, args=(.1,), daemon=True)
            thread.start()
            try:
                yield
            finally:
                listener.shutdown()
                thread.join()
                # Late HTTP workers must never write through a reused descriptor.
                with state.lock:
                    state.fd = None
                    state.devices.clear()
                with suppress(FileNotFoundError):
                    os.unlink(CONTROL, dir_fd=fd)


def local_request(session, command):
    with private_config_dir("resolve", "serve", "pair", session) as (folder, fd):
        with socket.socket(socket.AF_UNIX) as conn:
            conn.settimeout(4)
            conn.connect(control_path(folder, fd))
            conn.sendall(command.encode("ascii") + b"\n")
            with conn.makefile("rb") as source:
                result = json.loads(source.readline(65536))
    if "error" in result:
        raise ValueError(result["error"])
    return result


def display(invite):
    payload = json.dumps(invite, separators=(",", ":")).encode("ascii")
    try:
        subprocess.run(["qrencode", "-t", "ANSIUTF8", "-m", "4", "-o", "-"],
                       input=payload, check=True, timeout=5)
    except (OSError, subprocess.SubprocessError):
        print("Install qrencode to scan a QR. Manual pairing details follow.", file=sys.stderr)
    print("URL", invite["url"])
    print("TLS leaf certificate SHA-256", invite["cert_sha256"])
    print("Single-use code", invite["code"][:5] + "-" + invite["code"][5:], "(expires in 120 seconds)")


def main(args):
    parser = argparse.ArgumentParser(prog="h-agent pair", description="Pair a device with a running HTTPS server.",
                                     epilog="Try h-agent pair mobile")
    parser.add_argument("session")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--url", help="client-facing HTTPS origin")
    group.add_argument("--devices", action="store_true", help="list device IDs and names")
    group.add_argument("--revoke", metavar="ID", help="immediately revoke a device")
    opts = parser.parse_args(args)
    try:
        _validate_name(opts.session)
        if opts.revoke is not None:
            if not DEVICE.fullmatch(opts.revoke):
                parser.error("use the device ID from --devices")
            result = local_request(opts.session, "revoke " + opts.revoke)
            print("Revoked", result["revoked"])
        elif opts.devices:
            result = local_request(opts.session, "devices")
            for row in result["devices"]:
                print(row["device_id"], row["name"], sep="\t")
            if not result["devices"]:
                print("No paired devices.")
        else:
            if not sys.stdout.isatty():
                parser.error("display pairing codes only on a private terminal")
            url = origin(opts.url) if opts.url is not None else ""
            display(local_request(opts.session, "pair " + url))
        return 0
    except ValueError as exc:
        print(f"h-agent pair: {exc}", file=sys.stderr)
    except OSError:
        print("h-agent pair: no pairing service. Check the session, TLS and private directory.", file=sys.stderr)
    return 1
