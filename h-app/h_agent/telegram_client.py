# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""The subset of h-agent REST v1 and its event stream used by Telegram."""

from contextlib import contextmanager
import http.client
import json
import re
import time
from urllib.parse import urlsplit

from .jobs import Problem, TERMINALS


class Client:
    def __init__(self, base_url, token):
        url = urlsplit(base_url)
        if (not url.hostname or url.username is not None or url.query or url.fragment
                or not (url.scheme == "https" or (url.scheme == "http" and
                        url.hostname in ("localhost", "127.0.0.1", "::1")))):
            raise ValueError("H_AGENT_URL requires loopback HTTP or trusted HTTPS.")
        if not token or not token.isascii() or not token.isprintable() or not token.strip():
            raise ValueError("Check H_AGENT_TOKEN.")
        self.url = url
        self.token = token

    @contextmanager
    def request(self, method, path, data=None, key=None):
        # Each stream, control or cancellation gets its own connection.
        # Do not follow redirects with the service bearer.
        cls = http.client.HTTPSConnection if self.url.scheme == "https" else http.client.HTTPConnection
        conn = cls(self.url.hostname, self.url.port, timeout=25 if "/events?" in path else 10)
        headers = {"Authorization": "Bearer " + self.token}
        if key:
            headers["Idempotency-Key"] = key
        body = None
        if data is not None:
            headers["Content-Type"] = "application/json"
            body = json.dumps(data, ensure_ascii=False).encode()
        try:
            conn.request(method, self.url.path.rstrip("/") + "/api/v1" + path, body, headers)
            with conn.getresponse() as response:
                if response.status not in (200, 202):
                    try:
                        code = json.loads(response.read(4096)).get("error")
                    except (ValueError, AttributeError):
                        code = None
                    if not isinstance(code, str) or not re.fullmatch("[a-z_]{1,64}", code):
                        code = "http_error"
                    raise Problem(response.status, code)
                yield response
        finally:
            conn.close()

    def capabilities(self):
        with self.request("GET", "/capabilities") as response:
            return json.load(response)

    def forget(self, session):
        # Only bot-generated handles from this chat's private index are accepted.
        if not re.fullmatch(r"tg-[a-zA-Z0-9_-]+", session):
            raise ValueError("Invalid Telegram session.")
        try:
            with self.request("DELETE", "/sessions/" + session) as response:
                response.read()
        except Problem as exc:
            if exc.status != 404:  # An empty chat has no transcript yet.
                raise

    def submit(self, turn, key):
        with self.request("POST", "/runs", turn, key) as response:
            run_id = json.load(response)["run_id"]
            if not re.fullmatch("[a-f0-9]{32}", run_id):
                raise ValueError("Invalid run ID.")
            return run_id

    def cancel(self, run_id):
        with self.request("POST", f"/runs/{run_id}/cancel") as response:
            response.read()

    def events(self, run_id):
        """Resume at the last sequence, falling back to status on a replay gap."""
        path = "/runs/" + run_id
        after = retries = 0
        gap = False
        while True:
            try:
                if not gap:
                    with self.request("GET", f"{path}/events?after={after}") as stream:
                        for line in stream:
                            if not line.startswith(b"data:"):
                                continue  # IDs, heartbeats and blank lines
                            event = json.loads(line[5:])
                            if event.get("error") == "replay_gap":
                                gap = True
                                break
                            if event["run_id"] != run_id or event["sequence"] != after + 1:
                                raise ValueError("Invalid event sequence.")
                            after, retries = event["sequence"], 0
                            yield event
                            if event["type"] in TERMINALS:
                                return
            except Problem as exc:
                if exc.status != 410:
                    raise
                gap = True
            except (OSError, http.client.HTTPException):
                pass
            # Reconnect only to the same run. Never resubmit the prompt.
            try:
                with self.request("GET", path) as response:
                    snapshot = json.load(response)
                if snapshot["run_id"] != run_id:
                    raise ValueError("Unexpected job.")
                if snapshot.get("result"):
                    yield snapshot["result"]
                    return
                if gap:
                    retries = 0
            except (OSError, http.client.HTTPException):
                pass
            if retries >= 4:
                raise OSError("Run unavailable.")
            time.sleep(0.25 * 2 ** retries)
            retries += 1
