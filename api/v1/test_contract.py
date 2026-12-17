# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Check the published packets and an installed server against the same schema."""
import json
from pathlib import Path
import sys
import unittest

from jsonschema import Draft202012Validator, FormatChecker
from openapi_spec_validator import validate
import yaml

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[1] / "h-app/test/rest-v1"))
from support import Service, cleanup_install, parse_frames

SPEC = yaml.safe_load((HERE / "openapi.yaml").read_text())
EXAMPLES = json.loads((HERE / "fixtures/examples.json").read_text())


def schema(name):
    return Draft202012Validator(
        {"$ref": "#/components/schemas/" + name, "components": SPEC["components"]},
        format_checker=FormatChecker(),
    )


class Contract(unittest.TestCase):
    def test_description_and_examples(self):
        validate(SPEC)
        for name, packet in EXAMPLES.items():
            with self.subTest(schema=name):
                schema(name).validate(packet)

    def test_event_examples(self):
        for path in (HERE / "fixtures").glob("*.sse"):
            with self.subTest(path=path.name):
                packets = [f for f in parse_frames(path.read_text()) if f["data"]]
                self.assertTrue(packets)
                if path.name == "gap.sse":
                    self.assertEqual(packets[0]["event"], "gap")
                    self.assertIsNone(packets[0]["id"])
                    schema("RequestError").validate(packets[0]["data"])
                    continue
                for i, frame in enumerate(packets, 1):
                    event = frame["data"]
                    schema("Event").validate(event)
                    self.assertEqual((frame["id"], event["sequence"]), (str(i), i))
                    self.assertEqual("status" in event, i == len(packets))
                if path.name == "claude.sse":
                    self.assertEqual(packets[-1]["data"], EXAMPLES["Job"]["result"])

    def test_invalid_examples(self):
        for fields in ({"account": None}, {"scope": "override"}, {"effort": "ultra"},
                       {"prompt": "  "}, {"conversation_id": ".."}, {"history_turns": True}):
            self.assertFalse(schema("RunRequest").is_valid({**EXAMPLES["RunRequest"], **fields}))
        tool = dict(run_id="a" * 32, sequence=1, provider="codex", type="tool.started")
        self.assertTrue(schema("Event").is_valid(tool))
        self.assertFalse(schema("Event").is_valid(dict(tool, arguments="private")))

    def test_installed_server(self):
        self.addCleanup(cleanup_install)
        service = Service()
        self.addCleanup(service.close)
        service.start()
        service.base = "/api/v1"

        def request(method, path, status, name, body=None):
            response = service.request("a1", method, "/api/" + path, body)
            self.assertEqual(response.status, status)
            schema(name).validate(response.json)
            return response.json

        request("GET", "capabilities", 200, "Capabilities")
        request("POST", "runs", 400, "RequestError", {"prompt": "incomplete"})
        self.assertEqual(service.launches(), [])
        for provider in ("claude", "codex", "agy", "grok"):
            body = {**EXAMPLES["RunRequest"], "provider": provider}
            job = request("POST", "runs", 202, "Job", body)
            rid = job["run_id"]
            response, frames = service.events("a1", rid)
            self.assertEqual(response.status, 200)
            events = [f["data"] for f in frames if f["data"]]
            for event in events:
                schema("Event").validate(event)
            status = request("GET", "runs/" + rid, 200, "Job")
            self.assertEqual(status["status"], "completed")
            self.assertEqual(status["result"], events[-1])
            self.assertEqual(request("POST", "runs/" + rid + "/cancel", 200, "Job"), status)
        request("GET", "sessions", 200, "SessionList")
        page = request("GET", "sessions/research/history?limit=2", 200, "HistoryPage")
        self.assertTrue(page["has_more"])
        request("DELETE", "sessions/research", 200, "Forgotten")
        request("GET", "sessions/research/history", 404, "RequestError")


if __name__ == "__main__":
    unittest.main()
