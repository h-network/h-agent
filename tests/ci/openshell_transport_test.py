# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Exercise the real NVIDIA SDK bindings on a disposable loopback gRPC server."""

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "h-app"))
from h_agent_openshell import Gateway, GatewayError

try:
    import grpc
    from openshell._proto import openshell_pb2 as pb, openshell_pb2_grpc as rpc, sandbox_pb2
except ModuleNotFoundError as exc:
    if exc.name not in ("openshell", "grpc"):
        raise
    if __name__ == "__main__":
        sys.exit("OpenShell transport tests require the openshell Python SDK")
    raise unittest.SkipTest("optional OpenShell SDK is unavailable") from None


class Fixture(rpc.OpenShellServicer):
    def __init__(self):
        self.calls = []
        self.workspace = False
        self.phase = pb.SANDBOX_PHASE_READY
        self.provisioning = False
        self.outcome = pb.DELETION_OUTCOME_COMPLETED
        self.events = [{"stdout": {"data": b"a\x00"}}, {"stderr": {"data": b"\xff"}},
                       {"exit": {"exit_code": 7}}]
        self.error = None
        self.block = False
        self.cancelled = threading.Event()

    def record(self, request, context):
        auth = dict(context.invocation_metadata()).get("authorization")
        self.calls.append((request, auth, context.time_remaining()))

    def GetWorkspace(self, request, context):
        self.record(request, context)
        if self.error:
            context.abort(self.error, "sensitive gateway detail")
        if not self.workspace:
            context.abort(grpc.StatusCode.NOT_FOUND, "missing")
        return pb.GetWorkspaceResponse(workspace={"metadata": {"name": request.name}})

    def CreateWorkspace(self, request, context):
        self.record(request, context)
        self.workspace = True
        return pb.CreateWorkspaceResponse(workspace={"metadata": {"name": request.name}})

    def CreateSandbox(self, request, context):
        self.record(request, context)
        return pb.SandboxResponse(sandbox={"metadata": {"id": "id-1", "name": request.name},
                                           "status": {"phase": pb.SANDBOX_PHASE_PROVISIONING}})

    def GetSandbox(self, request, context):
        self.record(request, context)
        if self.error:
            context.abort(self.error, "sensitive gateway detail")
        phase = pb.SANDBOX_PHASE_PROVISIONING if self.provisioning else self.phase
        self.provisioning = False
        return pb.SandboxResponse(sandbox={"metadata": {"id": "id-1", "name": request.name},
                                           "status": {"phase": phase}})

    def DeleteSandbox(self, request, context):
        self.record(request, context)
        return pb.DeleteSandboxResponse(outcome=self.outcome)

    def ExecSandbox(self, request, context):
        self.record(request, context)
        context.add_callback(self.cancelled.set)
        for event in self.events:
            yield pb.ExecSandboxEvent(**event)
            if self.block:
                self.cancelled.wait(5)
                return
        if self.error:
            context.abort(self.error, "sensitive gateway detail")


class TransportTest(unittest.TestCase):
    def connect(self, *, tls=False):
        self.service = Fixture()
        executor = ThreadPoolExecutor(max_workers=2)
        self.addCleanup(executor.shutdown)
        server = grpc.server(executor)
        rpc.add_OpenShellServicer_to_server(self.service, server)
        options = {}
        if tls:
            tmp = tempfile.TemporaryDirectory()
            self.addCleanup(tmp.cleanup)
            cert, key = Path(tmp.name) / "cert.pem", Path(tmp.name) / "key.pem"
            subprocess.run(["openssl", "req", "-x509", "-nodes", "-newkey", "rsa:2048",
                            "-days", "1", "-subj", "/CN=localhost", "-addext",
                            "subjectAltName=IP:127.0.0.1", "-out", cert, "-keyout", key],
                           check=True, stderr=subprocess.DEVNULL, timeout=15)
            key.chmod(0o600)
            creds = grpc.ssl_server_credentials([(key.read_bytes(), cert.read_bytes())],
                                                 root_certificates=cert.read_bytes(),
                                                 require_client_auth=True)
            port = server.add_secure_port("127.0.0.1:0", creds)
            options.update(ca_file=cert, cert_file=cert, key_file=key)
        else:
            port = server.add_insecure_port("127.0.0.1:0")
        server.start()
        self.addCleanup(lambda: server.stop(0).wait(5))
        return Gateway(f"127.0.0.1:{port}", "team", token="dummy-token", **options)

    def test_scoped_lifecycle_and_exec_over_mutual_tls(self):
        with self.connect(tls=True) as gateway:
            gateway.create_workspace()
            gateway.create_workspace()
            gateway.create("box", "example/image:v1")
            self.assertEqual(gateway.status("box"), "READY")
            argv = ["app", "a b", "$literal"]
            env = {"VALUE": "two words"}
            self.assertEqual(list(gateway.stream("box", argv, b"\x00\xff", env, 42)),
                             [("stdout", b"a\x00"), ("stderr", b"\xff"), ("exit", 7)])
            gateway.delete("box")
        requests = [r for r, _, _ in self.service.calls]
        self.assertEqual([r.DESCRIPTOR.name for r in requests],
                         ["GetWorkspaceRequest", "CreateWorkspaceRequest", "GetWorkspaceRequest",
                          "CreateSandboxRequest", "GetSandboxRequest", "GetSandboxRequest",
                          "ExecSandboxRequest", "DeleteSandboxRequest"])
        for request, auth, remaining in self.service.calls:
            self.assertEqual(auth, "Bearer dummy-token")
            self.assertTrue(0 < remaining < 55)
            if hasattr(request, "workspace_scope"):
                self.assertEqual(request.workspace_scope.workspace, "team")
                self.assertEqual(request.sandbox if hasattr(request, "sandbox") else request.name, "box")
            else:
                self.assertEqual(request.name, "team")
        spec = requests[3].spec
        self.assertEqual(spec.template.image, "example/image:v1")
        self.assertFalse(spec.HasField("policy"))
        self.assertFalse(spec.environment)
        run = requests[6]
        self.assertEqual(list(run.command), argv)
        self.assertEqual(run.stdin, b"\x00\xff")
        self.assertEqual(dict(run.environment), env)
        self.assertEqual(run.execution_timeout.seconds, 42)

    def test_oversize_exec_rejected_before_submission(self):
        with self.connect() as gateway:
            with self.assertRaisesRegex(GatewayError, "exceeds 1 MiB"):
                list(gateway.stream("box", ["app"], bytes(1024 * 1024), {}))
            self.assertFalse(self.service.calls)

    def test_workspace_lookup_errors_do_not_create(self):
        with self.connect() as gateway:
            self.service.error = grpc.StatusCode.PERMISSION_DENIED
            with self.assertRaisesRegex(GatewayError, "PERMISSION_DENIED") as error:
                gateway.create_workspace()
            self.assertNotIn("sensitive", str(error.exception))
            self.service.error = grpc.StatusCode.NOT_FOUND
            with self.assertRaises(GatewayError) as error:
                gateway.status("box")
            self.assertEqual(error.exception.code, "NOT_FOUND")
            self.assertEqual(len(self.service.calls), 2)

    def test_create_polls_until_ready_without_implicit_workspace_creation(self):
        with self.connect() as gateway:
            self.service.provisioning = True
            gateway.create("box", "image")
            self.assertEqual([type(r) for r, _, _ in self.service.calls],
                             [pb.CreateSandboxRequest, pb.GetSandboxRequest, pb.GetSandboxRequest])

    def test_terminal_phase_and_pending_delete_are_not_success(self):
        with self.connect() as gateway:
            self.service.phase = pb.SANDBOX_PHASE_COMPLETED
            with self.assertRaisesRegex(GatewayError, "COMPLETED"):
                gateway.create("box", "image")
            self.service.outcome = pb.DELETION_OUTCOME_ACCEPTED
            with patch("h_agent_openshell.time.monotonic", side_effect=[0, 31]):
                with self.assertRaisesRegex(GatewayError, "pending"):
                    gateway.delete("box")
            self.service.outcome = pb.DELETION_OUTCOME_UNSPECIFIED
            with self.assertRaisesRegex(GatewayError, "unknown"):
                gateway.delete("box")

    def test_async_delete_polls_without_resending(self):
        with self.connect() as gateway:
            self.service.outcome = pb.DELETION_OUTCOME_ACCEPTED
            self.service.error = grpc.StatusCode.NOT_FOUND
            gateway.delete("box")
        self.assertEqual([type(r) for r, _, _ in self.service.calls],
                         [pb.DeleteSandboxRequest, pb.GetSandboxRequest])

    def test_network_policy(self):
        endpoint = dict(host="local-llm", port=8000, protocol="rest", access="NETWORK_ACCESS_PRESET_READ_WRITE",
                        tls="NETWORK_TLS_MODE_SKIP", allowed_ips=["172.16.0.11"])
        rule = dict(endpoints=[endpoint], binaries=["/usr/bin/app"])
        policy = dict(network_allow={"llm": rule}, filesystem_read_only=["/usr"],
                      filesystem_read_write=["/sandbox"], include_workdir=False,
                      run_as_user="sandbox", run_as_group="users")
        with self.connect() as gateway:
            gateway.create("box", "image", policy)
        spec = self.service.calls[0][0].spec
        entry = spec.policy.network_policies["llm"]
        self.assertEqual(entry.endpoints[0], sandbox_pb2.NetworkEndpoint(**endpoint))
        self.assertEqual(entry.binaries[0].path, "/usr/bin/app")
        self.assertEqual(list(spec.policy.filesystem.read_write), ["/sandbox"])
        self.assertFalse(spec.policy.filesystem.include_workdir)
        self.assertEqual(spec.policy.process.run_as_user, "sandbox")

    def test_invalid_policy_never_reaches_gateway(self):
        endpoint = dict(host="local-llm", port=8000)
        rule = dict(endpoints=[endpoint], binaries=["/bin/app"])
        invalid = [{}, {"run_as_user": "sandbox"}, {"network_allow": []},
                   dict(network_allow={"llm": rule}, include_workdir="true"),
                   dict(network_allow={"llm": rule}, unsupported=True)]
        for change in (dict(port=True), dict(port=65536), dict(tls="invalid"), dict(protocol="rest"),
                       dict(allowed_ips="bad"), dict(unknown=1), dict(host="x" * 65537)):
            invalid.append(dict(network_allow={"llm": dict(rule, endpoints=[dict(endpoint, **change)])}))
        for binaries in ([], "app", ["relative"]):
            invalid.append(dict(network_allow={"llm": dict(rule, binaries=binaries)}))
        with self.connect() as gateway:
            for policy in invalid:
                with self.assertRaises(GatewayError):
                    gateway.create("box", "image", policy)
            self.assertFalse(self.service.calls)

    def test_close_and_interrupt_cancel_blocked_rpc(self):
        for interrupt in (False, True):
            with self.subTest(interrupt=interrupt), self.connect() as gateway:
                self.service.block = True
                stream = gateway.stream("box", ["app"], b"", {})
                self.assertEqual(next(stream), ("stdout", b"a\x00"))
                if interrupt:
                    with self.assertRaises(KeyboardInterrupt):
                        stream.throw(KeyboardInterrupt)
                else:
                    stream.close()
                self.assertTrue(self.service.cancelled.wait(2))
                self.assertEqual(len(self.service.calls), 1)

    def test_reject_ambiguous_streams_without_replay(self):
        exit_event = {"exit": {"exit_code": 0}}
        output = {"stdout": {"data": b"partial"}}
        with self.connect() as gateway:
            for events, error in (([], None), ([output], None), ([{}], None),
                                  ([exit_event, exit_event], None), ([exit_event, output], None),
                                  ([], grpc.StatusCode.UNAVAILABLE),
                                  ([output, exit_event], grpc.StatusCode.UNAVAILABLE)):
                with self.subTest(events=events, error=error):
                    self.service.calls.clear()
                    self.service.events = events
                    self.service.error = error
                    seen = []
                    with self.assertRaises(GatewayError) as caught:
                        seen.extend(gateway.stream("box", ["app"], b"private", {}))
                    self.assertNotIn("sensitive", str(caught.exception))
                    self.assertNotIn(("exit", 0), seen)
                    self.assertEqual(len(self.service.calls), 1)

    def test_reject_symlinks_and_exposed_key(self):
        with tempfile.TemporaryDirectory() as tmp:
            pem = Path(tmp) / "material"
            pem.write_bytes(b"fixture")
            pem.chmod(0o644)
            link = Path(tmp) / "link"
            link.symlink_to(pem)
            with self.assertRaises(GatewayError):
                Gateway("127.0.0.1:1", "team", ca_file=link)
            with self.assertRaisesRegex(GatewayError, "private"):
                Gateway("127.0.0.1:1", "team", ca_file=pem, cert_file=pem, key_file=pem)

    def test_refuse_unsafe_connection_before_rpc(self):
        for endpoint in ("host.example:443", "127.0.0.1.example:123", "[2001:db8::1]:443",
                         "http://127.0.0.1:1", "127.0.0.1:65536", "127.0.0.1:1/path",
                         "user@127.0.0.1:1", "127.0.0.1:1\n", "unix:///somewhere"):
            with self.subTest(endpoint=endpoint), self.assertRaises(GatewayError):
                Gateway(endpoint, "team")
        for options in (dict(token="bad\nvalue"), dict(cert_file="cert"), dict(key_file="key"),
                        dict(ca_file="/nonexistent/secret.pem")):
            with self.assertRaises(GatewayError) as caught:
                Gateway("127.0.0.1:1", "team", **options)
            self.assertNotIn("secret", str(caught.exception))


if __name__ == "__main__":
    unittest.main()
