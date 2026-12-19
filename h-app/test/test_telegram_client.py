# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Exercise the failure paths that ordinary short streams don't reach."""
from contextlib import contextmanager
import io
import json
import unittest
from unittest.mock import patch

from h_agent.jobs import Problem
from h_agent.telegram_client import Client


class StreamTests(unittest.TestCase):
    def setUp(self):
        self.client = Client("http://127.0.0.1:8765", "test-token")
        self.final = {"run_id": "id", "type": "run.completed", "sequence": 3, "response": "OK"}
        self.status = json.dumps({"run_id": "id", "result": self.final}).encode()

    def test_external_url(self):
        for url in ("http://remote.example", "https://user:pass@example.com", "http://localhost@evil.example"):
            with self.assertRaises(ValueError):
                Client(url, "test-token")
        with self.assertRaises(ValueError):
            Client("https://example.com", "bad\ntoken")

    @patch("h_agent.telegram_client.time.sleep")
    def test_dropped_stream_reattaches_without_resubmitting(self, _sleep):
        paths = []

        @contextmanager
        def request(method, path):
            self.assertEqual(method, "GET")
            paths.append(path)
            if path.endswith("after=0"):
                yield io.BytesIO(b': heartbeat\n\nid: 1\ndata: {"run_id":"id","sequence":1,"type":"run.started"}\n\n')
            elif path.endswith("after=1"):
                yield io.BytesIO(b'data: {"run_id":"id","sequence":2,"type":"future.progress"}\n\n'
                                 b'data: ' + json.dumps(self.final).encode() + b'\n\n')
            else:
                yield io.BytesIO(b'{"run_id":"id","status":"running"}')

        self.client.request = request
        self.assertEqual([e["sequence"] for e in self.client.events("id")], [1, 2, 3])
        self.assertEqual(paths, ["/runs/id/events?after=0", "/runs/id", "/runs/id/events?after=1"])

    def test_gap_recovers_authoritative_result(self):
        for gap in (b'event: gap\ndata: {"error":"replay_gap"}\n\n', None):
            @contextmanager
            def request(method, path):
                self.assertEqual(method, "GET")
                if "events" in path and gap is None:
                    raise Problem(410, "replay_gap")
                yield io.BytesIO(gap if "events" in path else self.status)

            self.client.request = request
            self.assertEqual(list(self.client.events("id")), [self.final])
