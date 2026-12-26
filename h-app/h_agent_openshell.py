# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Direct workspace-scoped gRPC calls using NVIDIA OpenShell's Python bindings."""

from collections.abc import Sequence
from contextlib import contextmanager
import ipaddress
import os
from pathlib import Path
import re
import stat
import time

try:
    import grpc
    from openshell._proto import datamodel_pb2, openshell_pb2 as pb, sandbox_pb2 as policy_pb
    from openshell._proto.openshell_pb2_grpc import OpenShellStub
except ImportError:
    OpenShellStub = None  # optional dependency for remote commands only


class GatewayError(RuntimeError):
    """Only expose local diagnostics and gRPC codes. Remote details may contain secrets."""

    def __init__(self, message, code=None):
        self.code = code
        super().__init__(message if not code else f"{message} ({code})")


@contextmanager
def _operation(action):
    try:
        yield
    except grpc.RpcError as exc:
        raise GatewayError(f"OpenShell {action} failed", exc.code().name) from None
    except GatewayError:
        raise
    except (OSError, ValueError, TypeError, OverflowError, RuntimeError):
        raise GatewayError(f"OpenShell {action} failed") from None


def _loopback(endpoint):
    match = re.fullmatch(r"(\[[a-fA-F0-9:.]+\]|[a-zA-Z0-9.-]{1,253}):([0-9]{1,5})", endpoint)
    if not match or not 1 <= int(match[2]) <= 65535:
        raise GatewayError("expected OpenShell host:port or [IPv6]:port")
    host = match[1]
    if host.startswith("["):
        return ipaddress.IPv6Address(host[1:-1]).is_loopback
    if host.replace(".", "").isdigit():
        return ipaddress.IPv4Address(host).is_loopback
    if not all(re.fullmatch(r"[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?", part)
               for part in host.split(".")):
        raise GatewayError("invalid OpenShell hostname")
    return False


def _pem(filename, *, private=False):
    """Open each component without following links and read the checked file."""
    path = Path(filename)
    if not path.is_absolute() or ".." in path.parts or not path.name:
        raise GatewayError("expected an absolute OpenShell TLS file path")
    directory = os.O_DIRECTORY | os.O_RDONLY | os.O_NOFOLLOW
    fd = os.open(path.anchor, directory)
    try:
        for part in path.parts[1:-1]:
            child = os.open(part, directory, dir_fd=fd)
            os.close(fd)
            fd = child
        file_fd = os.open(path.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
    finally:
        os.close(fd)
    with os.fdopen(file_fd, "rb") as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode):
            raise GatewayError("expected a regular OpenShell TLS file")
        if private and (info.st_uid != os.geteuid() or info.st_mode & 0o077):
            raise GatewayError("OpenShell client key must be private and user-owned")
        data = stream.read(1024 * 1024 + 1)
        if not data or len(data) > 1024 * 1024:
            raise GatewayError("invalid OpenShell TLS file size")
        return data


def _channel(endpoint, ca_file, cert_file, key_file):
    local = _loopback(endpoint)
    if (cert_file is None) != (key_file is None):
        raise GatewayError("OpenShell client certificate and key must be supplied together")
    options = (("grpc.enable_retries", 0), ("grpc.enable_http_proxy", 0))
    target = "dns:///" + endpoint
    if ca_file is None:
        if not local or cert_file is not None:
            raise GatewayError("OpenShell TLS requires a CA file outside plaintext loopback")
        return grpc.insecure_channel(target, options=options)
    credentials = grpc.ssl_channel_credentials(
        root_certificates=_pem(ca_file),
        private_key=_pem(key_file, private=True) if key_file is not None else None,
        certificate_chain=_pem(cert_file) if cert_file is not None else None,
    )
    return grpc.secure_channel(target, credentials, options=options)


def _text(value):
    if not isinstance(value, str) or not value.strip() or not value.isprintable():
        raise GatewayError("expected non-empty printable OpenShell text")
    return value


def _paths(values):
    if not isinstance(values, list) or not all(_text(v).startswith("/") for v in values):
        raise GatewayError("expected a list of absolute OpenShell paths")
    return values


def _endpoint(data):
    if (not isinstance(data, dict) or data.keys() - {"host", "port", "protocol", "access", "tls", "allowed_ips"}
            or type(data.get("port")) is not int or not 1 <= data["port"] <= 65535):
        raise GatewayError("invalid OpenShell network endpoint or port")
    _text(data.get("host"))
    if "protocol" in data or "access" in data:
        _text(data.get("protocol"))
        if data.get("access") not in ("NETWORK_ACCESS_PRESET_READ_ONLY", "NETWORK_ACCESS_PRESET_READ_WRITE",
                                      "NETWORK_ACCESS_PRESET_FULL"):
            raise GatewayError("an application protocol requires an explicit network access preset")
    if "tls" in data and data["tls"] not in policy_pb.NetworkTlsMode.keys():
        raise GatewayError("invalid OpenShell network TLS mode")
    if "allowed_ips" in data:
        if not isinstance(data["allowed_ips"], list):
            raise GatewayError("expected a list of OpenShell IP addresses or CIDRs")
        for value in data["allowed_ips"]:
            ipaddress.ip_network(_text(value))
    return policy_pb.NetworkEndpoint(**data)


def _policy(data):
    """A custom policy replaces all image defaults, so require explicit egress rules."""
    filesystem = {"filesystem_read_only", "filesystem_read_write", "include_workdir"}
    process = {"run_as_user", "run_as_group"}
    if not isinstance(data, dict) or data.keys() - filesystem - process - {"network_allow"}:
        raise GatewayError("invalid or unsupported OpenShell policy fields")
    rules = data.get("network_allow")
    if not isinstance(rules, dict) or not rules:
        raise GatewayError("OpenShell policy requires network_allow")
    policy = policy_pb.SandboxPolicy()
    for name, rule in rules.items():
        if (not isinstance(rule, dict) or rule.keys() != {"endpoints", "binaries"}
                or not isinstance(rule["endpoints"], list) or not rule["endpoints"]
                or not rule["binaries"]):
            raise GatewayError("each OpenShell rule requires endpoints and binaries")
        entry = policy.network_policies[_text(name)]
        entry.endpoints.extend(_endpoint(item) for item in rule["endpoints"])
        for path in _paths(rule["binaries"]):
            entry.binaries.add(path=path)
    if filesystem & data.keys():
        include = data.get("include_workdir", True)
        if type(include) is not bool:
            raise GatewayError("OpenShell include_workdir must be boolean")
        policy.filesystem.include_workdir = include
        policy.filesystem.read_only.extend(_paths(data.get("filesystem_read_only", [])))
        policy.filesystem.read_write.extend(_paths(data.get("filesystem_read_write", [])))
    for field in process & data.keys():
        setattr(policy.process, field, _text(data[field]))
    if policy.ByteSize() > 65536:
        raise GatewayError("OpenShell policy exceeds 64 KiB")
    return policy


class Gateway:
    """One explicit endpoint and workspace. Closing the channel leaves sandboxes intact."""

    def __init__(self, endpoint, workspace, *, ca_file=None, cert_file=None, key_file=None, token=None):
        if OpenShellStub is None:
            raise GatewayError("install the NVIDIA openshell 0.1.x Python SDK for gRPC support")
        with _operation("connection setup"):
            self._scope = datamodel_pb2.WorkspaceSelector(workspace=_text(workspace))
            if token is not None and not re.fullmatch(r"[!-~]+", token):
                raise GatewayError("invalid OpenShell bearer token")
            self._metadata = (("authorization", "Bearer " + token),) if token else ()
            self._channel = _channel(endpoint, ca_file, cert_file, key_file)
            self._stub = OpenShellStub(self._channel)

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self._channel.close()

    def create_workspace(self):
        """Create only on NOT_FOUND. A concurrent creator can win the race."""
        with _operation("workspace lookup"):
            request = pb.GetWorkspaceRequest(name=self._scope.workspace)
            try:
                self._stub.GetWorkspace(request, metadata=self._metadata, timeout=30)
                return
            except grpc.RpcError as exc:
                if exc.code() != grpc.StatusCode.NOT_FOUND:
                    raise
        with _operation("workspace creation"):
            try:
                self._stub.CreateWorkspace(pb.CreateWorkspaceRequest(name=request.name),
                                           metadata=self._metadata, timeout=30)
            except grpc.RpcError as exc:
                if exc.code() != grpc.StatusCode.ALREADY_EXISTS:
                    raise

    def _get(self, name, timeout=30):
        request = pb.GetSandboxRequest(workspace_scope=self._scope, name=_text(name))
        response = self._stub.GetSandbox(request, metadata=self._metadata, timeout=timeout)
        if not response.HasField("sandbox"):
            raise GatewayError("OpenShell returned no sandbox")
        return response.sandbox

    def status(self, name):
        with _operation("sandbox lookup"):
            return pb.SandboxPhase.Name(self._get(name).status.phase).removeprefix("SANDBOX_PHASE_")

    def create(self, name, image, policy=None):
        with _operation("sandbox creation"):
            spec = pb.SandboxSpec(template=pb.SandboxTemplate(image=_text(image)))
            if policy is not None:
                spec.policy.CopyFrom(_policy(policy))
            request = pb.CreateSandboxRequest(workspace_scope=self._scope, name=_text(name), spec=spec)
            created = self._stub.CreateSandbox(request, metadata=self._metadata, timeout=30).sandbox
            if not created.metadata.id:
                raise GatewayError("OpenShell returned no sandbox ID")
        with _operation("sandbox readiness"):
            deadline = time.monotonic() + 120
            while (remaining := deadline - time.monotonic()) > 0:
                current = self._get(name, min(30, remaining))
                if current.metadata.id != created.metadata.id:
                    raise GatewayError("OpenShell sandbox changed while waiting for readiness")
                phase = current.status.phase
                if phase == pb.SANDBOX_PHASE_READY:
                    return
                if phase not in (pb.SANDBOX_PHASE_PROVISIONING, pb.SANDBOX_PHASE_STARTING,
                                 pb.SANDBOX_PHASE_UNSPECIFIED, pb.SANDBOX_PHASE_UNKNOWN):
                    raise GatewayError("OpenShell sandbox did not reach READY", pb.SandboxPhase.Name(phase))
                time.sleep(min(1, remaining))
            raise GatewayError("OpenShell sandbox readiness timed out")

    def delete(self, name):
        with _operation("sandbox deletion"):
            request = pb.DeleteSandboxRequest(workspace_scope=self._scope, name=_text(name))
            result = self._stub.DeleteSandbox(request, metadata=self._metadata, timeout=30)
            if result.outcome == pb.DELETION_OUTCOME_ACCEPTED:
                # The Docker driver can acknowledge deletion before the final
                # container is gone. Observe the result without sending it twice.
                deadline = time.monotonic() + 30
                while (remaining := deadline - time.monotonic()) > 0:
                    try:
                        self._get(name, min(5, remaining))
                    except grpc.RpcError as exc:
                        if exc.code() == grpc.StatusCode.NOT_FOUND:
                            return
                        raise
                    time.sleep(min(0.5, remaining))
                raise GatewayError("OpenShell sandbox deletion is pending")
            if result.outcome not in (pb.DELETION_OUTCOME_COMPLETED, pb.DELETION_OUTCOME_ALREADY_ABSENT):
                raise GatewayError("OpenShell sandbox deletion outcome is unknown")

    def stream(self, name, argv, stdin, env, timeout_seconds=600):
        """Submit once. Only publish an exit after clean EOF and final gRPC status."""
        if (not isinstance(argv, Sequence) or isinstance(argv, str) or not argv or not argv[0]
                or not all(isinstance(arg, str) and "\0" not in arg for arg in argv)
                or not isinstance(stdin, bytes) or type(timeout_seconds) is not int or timeout_seconds <= 0):
            raise GatewayError("invalid OpenShell command, stdin or timeout")
        with _operation("execution"):
            request = pb.ExecSandboxRequest(workspace_scope=self._scope, sandbox=_text(name),
                                            command=argv, environment=env, stdin=stdin)
            request.execution_timeout.seconds = timeout_seconds
            if request.ByteSize() > 1024 * 1024:
                raise GatewayError("OpenShell exec exceeds 1 MiB. Reduce the prompt or history budget.")
            # The SDK's exec_stream buffers output and may reissue the RPC.
            call = self._stub.ExecSandbox(request, metadata=self._metadata, timeout=timeout_seconds + 10)
            code = None
            try:
                for event in call:
                    kind = event.WhichOneof("payload")
                    if code is not None:
                        raise GatewayError("OpenShell sent data after exit")
                    if kind == "exit":
                        code = event.exit.exit_code
                    elif kind in ("stdout", "stderr"):
                        data = getattr(event, kind).data
                        if data:
                            yield kind, data
                    else:
                        raise GatewayError("invalid OpenShell execution event")
                if code is None:
                    raise GatewayError("OpenShell execution ended without exit")
            finally:
                call.cancel()
            yield "exit", code
