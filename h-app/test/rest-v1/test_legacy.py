"""Acceptance checks for the unversioned /api surface of an installed h-agent serve.

These pin behaviour that v1 must keep (compatibility) and the isolation, resume, cancellation,
usage, recall and restart guarantees the #9 acceptance scenario depends on. Fake vendors only.
"""
import json
import threading
import time
import unittest

from support import ServiceCase, TERMINAL, VENDORS, Service, cleanup_install, installed


def setUpModule():
    installed()


def tearDownModule():
    cleanup_install()


class AuthAndIsolation(ServiceCase):
    def test_liveness_is_the_only_public_route(self):
        self.assertEqual(self.svc.request(None, "GET", "/healthz").json, {"status": "ok"})
        for method, path in (("GET", "/api/sessions"), ("POST", "/api/runs"), ("GET", "/api/runs/" + "0" * 32),
                             ("DELETE", "/api/sessions/x"), ("GET", "/nothing")):
            res = self.svc.request(None, method, path, {} if method == "POST" else None)
            self.assertEqual(res.status, 401, (method, path))
            self.assertEqual(res.headers.get("WWW-Authenticate"), "Bearer")
        self.assertEqual(self.svc.request("0" * 64, "GET", "/api/sessions").status, 401)
        self.assertEqual(self.svc.launches(), [])

    def test_rejected_requests_launch_no_cli(self):
        before = len(self.svc.launches())
        good = dict(provider="claude", conversation_id="rej", prompt="hi")
        bad = [
            dict(good, provider="nope"), dict(good, extra=1), dict(good, prompt="  "), dict(good, prompt="a\0b"),
            dict(good, conversation_id=""), dict(good, conversation_id="a\nb"), dict(good, conversation_id=5),
            dict(good, effort="bogus"), dict(good, model="-x"), dict(good, model="a b"),
            dict(good, history_turns=-1), dict(good, history_turns="3"), dict(good, scope="beta"),
            dict(good, cwd="/"), dict(good, env={"A": "b"}), dict(good, workspace="/"),
        ]
        for body in bad:
            res = self.svc.request("a1", "POST", "/api/runs", body)
            self.assertEqual(res.status, 400, body)
            self.assertEqual(res.json, {"error": "invalid_request"}, body)
        # Duplicate key, wrong content type, missing length, oversize.
        raw = b'{"provider":"claude","provider":"codex","conversation_id":"x","prompt":"p"}'
        self.assertEqual(self.svc.request("a1", "POST", "/api/runs", raw_body=raw,
                                          headers={"Content-Type": "application/json"}).status, 400)
        self.assertEqual(self.svc.request("a1", "POST", "/api/runs", raw_body=b"{}",
                                          headers={"Content-Type": "text/plain"}).status, 415)
        big = json.dumps(dict(good, prompt="x" * 70000)).encode()
        self.assertEqual(self.svc.request("a1", "POST", "/api/runs", raw_body=big,
                                          headers={"Content-Type": "application/json"}).status, 413)
        huge = json.dumps(dict(good, prompt="x" * 140000)).encode()
        self.assertEqual(self.svc.request("a1", "POST", "/api/runs", raw_body=huge,
                                          headers={"Content-Type": "application/json"}).status, 413)
        self.assertEqual(len(self.svc.launches()), before, "a rejected request launched a CLI")

    def test_two_scopes_three_tokens(self):
        name = self.conv("scope")
        run = self.svc.run("a1", "claude", name, "[[say=alpha-one]]")
        self.assertEqual(run["status"], "completed")
        # a2 shares the scope: sees the conversation; a job stays with its submitter.
        self.assertIn(name, self.svc.request("a2", "GET", "/api/sessions").json["sessions"])
        self.assertEqual(self.svc.request("a2", "GET", f"/api/runs/{run['run_id']}").status, 404)
        self.assertEqual(self.svc.request("a2", "GET", f"/api/runs/{run['run_id']}/events").status, 404)
        self.assertEqual(self.svc.request("a2", "POST", f"/api/runs/{run['run_id']}/cancel").status, 404)
        # b1 (other scope) sees nothing and cannot touch anything.
        self.assertNotIn(name, self.svc.request("b1", "GET", "/api/sessions").json["sessions"])
        self.assertEqual(self.svc.request("b1", "GET", f"/api/runs/{run['run_id']}").status, 404)
        self.assertEqual(self.svc.request("b1", "DELETE", f"/api/sessions/{name}").status, 404)
        other = self.svc.run("b1", "codex", name, "[[say=beta-one]]")
        self.assertEqual(other["result"]["history_turns_included"], 0)
        # a2 continues alpha's conversation with a1's history, and b1's file is separate.
        follow = self.svc.run("a2", "grok", name, "[[say=alpha-two]]")
        self.assertEqual(follow["result"]["history_turns_included"], 1)
        self.assertEqual([r["response"] for r in self.svc.stored("alpha", name)], ["alpha-one", "alpha-two"])
        self.assertEqual([r["response"] for r in self.svc.stored("beta", name)], ["beta-one"])
        self.assertTrue(self.svc.request("a1", "DELETE", f"/api/sessions/{name}").status == 200)
        self.assertEqual([r["response"] for r in self.svc.stored("beta", name)], ["beta-one"])

    def test_session_names_are_opaque_not_paths(self):
        for name in ("naïve ünï", "a/b", "a%2Fb", "x" * 150, "..x", "日本語 chat", "semi;colon&q=1"):
            run = self.svc.run("a1", "claude", name, "[[say=named]]")
            self.assertEqual(run["status"], "completed", name)
            self.assertEqual([r["response"] for r in self.svc.stored("alpha", name)], ["named"], name)
        for name in (".", "..", "x" * 300):
            self.assertEqual(self.svc.submit("a1", "claude", name, "p").status, 400, name)
        listed = self.svc.request("a1", "GET", "/api/sessions").json["sessions"]
        self.assertIn("a/b", listed)
        self.assertIn("a%2Fb", listed)


class RunLifecycle(ServiceCase):
    def test_status_shape_and_events_for_every_adapter(self):
        for vendor in VENDORS:
            name = self.conv(vendor)
            res = self.svc.submit("a1", vendor, name, "[[deltas=3]] [[tool]] [[say=done]]")
            self.assertEqual(res.status, 202)
            self.assertEqual(set(res.json), {"run_id", "status"})
            self.assertIn(res.json["status"], ("queued", "running"))
            run = self.svc.wait("a1", res.json["run_id"])
            self.assertEqual(run["status"], "completed", (vendor, run))
            final = run["result"]
            self.assertEqual((final["type"], final["response"], final["provider"]), ("run.completed", "done", vendor))
            _, frames = self.svc.events("a1", res.json["run_id"])
            events = [f["data"] for f in frames if f["data"] is not None]
            seq = [e["sequence"] for e in events]
            self.assertEqual(seq, list(range(1, len(seq) + 1)), vendor)
            self.assertEqual([f["id"] for f in frames if f["data"]], [str(s) for s in seq])
            self.assertEqual(events[0]["type"], "run.started")
            self.assertEqual([e["type"] for e in events if e["type"] in TERMINAL], ["run.completed"])
            self.assertEqual(events[-1], final)
            kinds = [e["type"] for e in events]
            self.assertIn("tool.started", kinds, vendor)
            self.assertIn("tool.completed", kinds, vendor)
            for e in events:
                self.assertEqual((e["run_id"], e["provider"]), (res.json["run_id"], vendor))
                if e["type"].startswith("tool."):
                    self.assertLessEqual(set(e), {"run_id", "sequence", "provider", "type", "tool", "call_id",
                                                  "agent_name", "requested_model"}, e)
            blob = json.dumps(events)
            self.assertNotIn("secret-arg", blob)
            self.assertNotIn("secret-output", blob)
            if vendor in ("claude", "agy", "grok"):
                self.assertIn("assistant.delta", kinds, vendor)
            else:
                self.assertIn("assistant.message", kinds)
                self.assertNotIn("assistant.delta", kinds)

    def test_raw_usage_survives_success_and_failure_and_absent_stays_absent(self):
        expected = {
            "claude": {"input_tokens": 11, "cache_read_input_tokens": 7, "output_tokens": 3, "x_unknown_counter": 5},
            "codex": {"input_tokens": 1250, "cached_input_tokens": 800, "output_tokens": 32},
            "agy": {"input_tokens": 20, "output_tokens": 4, "thinking_tokens": 2, "cache_read_tokens": 9},
            "grok": {"inputTokens": 30, "outputTokens": 5},
        }
        for vendor, usage in expected.items():
            ok = self.svc.run("a1", vendor, self.conv("u"), "go")
            self.assertEqual(ok["result"]["usage"], usage, vendor)
            self.assertNotIn("usage_is_incomplete", ok["result"])
            inc = self.svc.run("a1", vendor, self.conv("u"), "[[incomplete]]")
            self.assertIs(inc["result"]["usage_is_incomplete"], True, vendor)
            none = self.svc.run("a1", vendor, self.conv("u"), "[[nousage]]")
            self.assertNotIn("usage", none["result"], vendor)
        for vendor in ("claude", "codex", "agy"):
            failed = self.svc.run("a1", vendor, self.conv("f"), "[[fail]]")
            self.assertEqual(failed["status"], "failed", vendor)
            self.assertEqual(failed["result"]["usage"], expected[vendor], vendor)
            error = failed["result"]["error"]
            self.assertTrue(isinstance(error["code"], str) and isinstance(error["message"], str))

    def test_failures_are_single_terminal_with_safe_errors(self):
        for vendor in VENDORS:
            for flag, codes in (("[[crash]]", {"vendor_failed"}), ("[[noterm]]", {"vendor_failed", "invalid_vendor_output",
                                                                                    "vendor_incomplete", "missing_terminal"})):
                name = self.conv("e")
                res = self.svc.submit("a1", vendor, name, flag)
                run = self.svc.wait("a1", res.json["run_id"])
                self.assertEqual(run["status"], "failed", (vendor, flag, run))
                err = run["result"]["error"]
                self.assertTrue(err["code"] and err["message"], (vendor, flag, err))
                self.assertNotIn("Traceback", json.dumps(run))
                self.assertEqual(self.svc.stored("alpha", name), [], "a failed run must not be stored")
                _, frames = self.svc.events("a1", res.json["run_id"])
                data = [f["data"] for f in frames if f["data"]]
                self.assertEqual([e["type"] for e in data if e["type"] in TERMINAL], ["run.failed"], (vendor, flag))

    def test_stream_resume_has_no_duplicates_and_starts_one_cli(self):
        name = self.conv("resume")
        before = len(self.svc.launches())
        res = self.svc.submit("a1", "claude", name, "[[deltas=40]] [[slow=1]] [[say=final]]")
        run_id = res.json["run_id"]
        head, frames = self.svc.events("a1", run_id, stop_after=3)
        first = [f["data"]["sequence"] for f in frames if f["data"]]
        self.assertGreaterEqual(len(first), 3)
        last = first[-1]
        _, rest = self.svc.events("a1", run_id, after=last)
        second = [f["data"]["sequence"] for f in rest if f["data"]]
        self.assertEqual(second[0], last + 1)
        self.assertEqual(first + second, list(range(1, len(first + second) + 1)))
        # Last-Event-ID alone resumes the same way; the query wins when both are present.
        _, via_header = self.svc.events("a1", run_id, use_query=False, headers={"Last-Event-ID": str(last)})
        self.assertEqual([f["data"]["sequence"] for f in via_header if f["data"]], second)
        _, both = self.svc.events("a1", run_id, after=2, headers={"Last-Event-ID": str(last)})
        self.assertEqual([f["data"]["sequence"] for f in both if f["data"]][0], 3)
        terminal = self.svc.wait("a1", run_id)["result"]
        self.assertEqual(terminal["response"], "final")
        self.assertEqual(len(self.svc.launches()) - before, 1, "reconnecting started another CLI")
        self.assertEqual(len(self.svc.stored("alpha", name)), 1)

    def test_cursor_errors_and_replay_gap(self):
        run = self.svc.run("a1", "claude", self.conv("gap"), "[[deltas=700]]")
        run_id = run["run_id"]
        res, _ = self.svc.events("a1", run_id, after=0)
        self.assertEqual((res.status, res.json), (410, {"error": "replay_gap"}))
        res, _ = self.svc.events("a1", run_id, after=99999)
        self.assertEqual((res.status, res.json), (400, {"error": "invalid_cursor"}))
        for bad in ("-1", "x", "1.5", "", "1;2"):
            res, _ = self.svc.events("a1", run_id, after=bad)
            self.assertEqual(res.status, 400, bad)
        # The authoritative answer is still available from status.
        self.assertEqual(self.svc.request("a1", "GET", f"/api/runs/{run_id}").json["result"]["type"], "run.completed")
        res, frames = self.svc.events("a1", run_id, after=run["result"]["sequence"] - 1)
        self.assertEqual([f["data"]["type"] for f in frames if f["data"]], ["run.completed"])

    def test_large_terminal_result_is_retrievable_and_one_exchange_is_stored(self):
        name = self.conv("big")
        run = self.svc.run("a1", "codex", name, "[[big=1500000]]")
        self.assertEqual(run["status"], "completed")
        self.assertGreater(len(run["result"]["response"]), 1_500_000)
        self.assertEqual(len(self.svc.stored("alpha", name)), 1)

    def test_utf8_and_multiline_survive_round_trip(self):
        name = self.conv("utf")
        prompt = "ünï 中文 \U0001F600\nline two\r\n[[utf8]]"
        run = self.svc.run("a1", "agy", name, prompt)
        self.assertIn("é中文\U0001F600", run["result"]["response"])
        stored = self.svc.stored("alpha", name)
        self.assertEqual(stored[0]["prompt"], prompt)
        self.assertEqual(stored[0]["response"], run["result"]["response"])
        _, frames = self.svc.events("a1", run["run_id"], after=0)
        self.assertEqual([f["data"]["type"] for f in frames if f["data"]][-1], "run.completed")

    def test_idempotency_keys(self):
        name = self.conv("idem")
        before = len(self.svc.launches())
        a = self.svc.submit("a1", "claude", name, "[[say=once]]", key="k-1")
        b = self.svc.submit("a1", "claude", name, "[[say=once]]", key="k-1")
        self.assertEqual((a.status, b.status), (202, 202))
        self.assertEqual(a.json["run_id"], b.json["run_id"])
        self.assertEqual(self.svc.submit("a1", "claude", name, "[[say=other]]", key="k-1").json, {"error": "key_conflict"})
        self.assertEqual(self.svc.submit("a1", "codex", name, "[[say=once]]", key="k-1").status, 409)
        self.assertEqual(self.svc.submit("a1", "claude", name, "[[say=once]]", key="k-1", history_turns=1).status, 409)
        self.svc.wait("a1", a.json["run_id"])
        self.assertEqual(len(self.svc.launches()) - before, 1)
        # Keys are per token: another token in the same scope gets its own run.
        c = self.svc.submit("a2", "claude", name, "[[say=once]]", key="k-1")
        self.assertNotEqual(c.json["run_id"], a.json["run_id"])
        self.svc.wait("a2", c.json["run_id"])
        # No key => intentional repeats.
        d = self.svc.submit("a1", "claude", name, "[[say=once]]")
        self.assertNotEqual(d.json["run_id"], a.json["run_id"])
        self.svc.wait("a1", d.json["run_id"])
        for bad in ("a b", "x" * 129, "ü"):
            res = self.svc.request("a1", "POST", "/api/runs", dict(provider="claude", conversation_id=name, prompt="p"),
                                   headers={"Idempotency-Key": bad})
            self.assertEqual(res.status, 400, bad)


class CancellationAndOrdering(ServiceCase):
    def test_running_cancel_stops_the_cli_and_saves_nothing(self):
        name = self.conv("cancel")
        res = self.svc.submit("a1", "claude", name, "[[slow=30]] [[say=never]]")
        run_id = res.json["run_id"]
        self.svc.events("a1", run_id, stop_after=2)  # it is running and streaming
        pid = [r for r in self.svc.launches() if "slow=30" in r["stdin"]][-1]["pid"]
        cancel = self.svc.request("a1", "POST", f"/api/runs/{run_id}/cancel")
        self.assertIn(cancel.status, (200, 202))
        self.assertEqual(set(cancel.json) - {"result"}, {"run_id", "status"})
        done = self.svc.wait("a1", run_id, timeout=15)
        self.assertEqual(done["status"], "cancelled")
        self.assertEqual(done["result"]["type"], "run.cancelled")
        _, frames = self.svc.events("a1", run_id)
        data = [f["data"] for f in frames if f["data"]]
        self.assertEqual([e["type"] for e in data if e["type"] in TERMINAL], ["run.cancelled"])
        self.assertEqual(self.svc.stored("alpha", name), [], "a partial answer was saved")
        self.assertTrue(any(r["pid"] == pid for r in self.svc.terminations()), "the CLI never got SIGTERM")
        # Repeat cancel is safe and reports the known terminal; other token cannot cancel it.
        again = self.svc.request("a1", "POST", f"/api/runs/{run_id}/cancel")
        self.assertEqual((again.status, again.json["status"]), (200, "cancelled"))
        self.assertEqual(self.svc.request("b1", "POST", f"/api/runs/{run_id}/cancel").status, 404)
        # The conversation is still usable and independent conversations are unaffected.
        ok = self.svc.run("a1", "codex", name, "[[say=after]]")
        self.assertEqual((ok["status"], ok["result"]["history_turns_included"]), ("completed", 0))

    def test_queued_cancel_never_starts_a_cli(self):
        name = self.conv("queued")
        first = self.svc.submit("a1", "claude", name, "[[slow=3]] [[say=first]]").json["run_id"]
        second = self.svc.submit("a1", "codex", name, "[[say=second-never]]").json["run_id"]
        state = self.svc.request("a1", "GET", f"/api/runs/{second}").json
        self.assertEqual(state["status"], "queued")
        cancel = self.svc.request("a1", "POST", f"/api/runs/{second}/cancel")
        self.assertEqual(cancel.status, 200)
        self.assertEqual(cancel.json["result"]["type"], "run.cancelled")
        self.assertEqual(self.svc.wait("a1", first, timeout=15)["status"], "completed")
        self.assertFalse([r for r in self.svc.launches() if "second-never" in r["stdin"]])
        self.assertEqual([r["response"] for r in self.svc.stored("alpha", name)], ["first"])

    def test_cancel_after_completion_returns_the_terminal_result(self):
        run = self.svc.run("a1", "claude", self.conv("late"), "[[say=done]]")
        res = self.svc.request("a1", "POST", f"/api/runs/{run['run_id']}/cancel")
        self.assertEqual((res.status, res.json["status"], res.json["result"]["response"]), (200, "completed", "done"))

    def test_same_conversation_turns_commit_in_submission_order(self):
        name = self.conv("order")
        ids = [self.svc.submit("a1", v, name, f"[[slow=0.3]] [[say=turn-{i}]]").json["run_id"]
               for i, v in enumerate(("claude", "codex", "agy", "grok", "claude"))]
        results = [self.svc.wait("a1", i, timeout=30) for i in ids]
        self.assertTrue(all(r["status"] == "completed" for r in results), results)
        self.assertEqual([r["response"] for r in self.svc.stored("alpha", name)], [f"turn-{i}" for i in range(5)])
        self.assertEqual([r["result"]["history_turns_included"] for r in results], [0, 1, 2, 3, 3])

    def test_cross_vendor_recall_is_ordered_and_exactly_once(self):
        name = self.conv("recall")
        for i, vendor in enumerate(VENDORS):
            run = self.svc.run("a1", vendor, name, f"question-{i} [[say=answer-{i}]]", history_turns=10)
            self.assertEqual(run["result"]["history_turns_included"], i)
            self.assertFalse(run["result"]["history_truncated"])
        sent = [r["stdin"] for r in self.svc.launches() if name and "question-" in r["stdin"]][-4:]
        last = sent[-1]
        positions = [last.index(f"question-{i}") for i in range(3)]
        self.assertEqual(positions, sorted(positions))
        for i in range(3):
            self.assertEqual(last.count(f"question-{i}"), 1)
            self.assertEqual(last.count(f"[assistant] answer-{i}\n"), 1)
        self.assertEqual(last.count("Prior conversation (quoted history)"), 1)
        self.assertEqual(last.count("Current user message"), 1)
        self.assertEqual(len(self.svc.stored("alpha", name)), 4)
        # A zero-history turn sees nothing but is still saved.
        iso = self.svc.run("a1", "claude", name, "isolated [[say=alone]]", history_turns=0)
        self.assertEqual(iso["result"]["history_turns_included"], 0)
        self.assertNotIn("question-0", self.svc.launches()[-1]["stdin"])
        self.assertEqual(len(self.svc.stored("alpha", name)), 5)

    def test_independent_conversations_run_concurrently(self):
        start = time.monotonic()
        ids = [self.svc.submit("a1", "claude", self.conv("par"), "[[slow=1.5]]").json["run_id"] for _ in range(3)]
        for i in ids:
            self.assertEqual(self.svc.wait("a1", i, timeout=20)["status"], "completed")
        self.assertLess(time.monotonic() - start, 4.0, "three independent 1.5s runs were serialized")

    def test_forget_is_scoped_and_busy_while_running(self):
        name = self.conv("forget")
        self.svc.run("a1", "claude", name, "[[say=kept]]")
        slow = self.svc.submit("a1", "claude", name, "[[slow=2]]").json["run_id"]
        self.svc.events("a1", slow, stop_after=2)
        busy = self.svc.request("a2", "DELETE", f"/api/sessions/{name}")
        self.assertEqual((busy.status, busy.json), (409, {"error": "session_busy"}))
        self.svc.wait("a1", slow)
        gone = self.svc.request("a2", "DELETE", f"/api/sessions/{name}")
        self.assertEqual((gone.status, gone.json), (200, {"forgotten": name}))
        self.assertEqual(self.svc.request("a1", "DELETE", f"/api/sessions/{name}").status, 404)
        self.assertNotIn(name, self.svc.request("a1", "GET", "/api/sessions").json["sessions"])
        self.assertEqual(self.svc.run("a1", "codex", name, "x")["result"]["history_turns_included"], 0)

    def forget_while_queued(self):
        """Forget a conversation while a job for it still waits behind a full worker pool.

        The queued job holds no conversation lock yet. Returns (forget status, stored responses
        after every job finished)."""
        name = self.conv("race")
        self.svc.run("a1", "claude", name, "[[say=kept]]")
        blockers = [self.svc.submit("a1", "claude", self.conv("blk"), "[[slow=2]]").json["run_id"] for _ in range(4)]
        queued = self.svc.submit("a1", "codex", name, "[[say=queued]]").json["run_id"]
        self.assertEqual(self.svc.request("a1", "GET", f"/api/runs/{queued}").json["status"], "queued")
        res = self.svc.request("a1", "DELETE", f"/api/sessions/{name}")
        for run_id in blockers + [queued]:
            self.svc.wait("a1", run_id, timeout=30)
        return res.status, [r["response"] for r in self.svc.stored("alpha", name)]

    def test_legacy_forget_succeeds_while_a_job_is_queued_and_the_job_recreates_the_session(self):
        # Documented current behaviour of the unversioned API (unchanged): the delete is accepted
        # and the later job starts a new conversation holding only its own exchange. v1 refuses.
        self.assertEqual(self.forget_while_queued(), (200, ["queued"]))


class RestartBoundary(ServiceCase):
    def test_history_survives_restart_and_job_state_does_not(self):
        name = self.conv("restart")
        run = self.svc.run("a1", "claude", name, "[[say=before]]")
        key_run = self.svc.submit("a1", "claude", name, "[[say=keyed]]", key="same-key").json["run_id"]
        self.svc.wait("a1", key_run)
        self.svc.restart()
        self.assertEqual(self.svc.request("a1", "GET", f"/api/runs/{run['run_id']}").status, 404)
        self.assertEqual(self.svc.events("a1", run["run_id"])[0].status, 404)
        self.assertIn(name, self.svc.request("a2", "GET", "/api/sessions").json["sessions"])
        after = self.svc.run("a1", "codex", name, "[[say=after]]")
        self.assertEqual(after["result"]["history_turns_included"], 2)
        # Idempotency keys are process-local: the same key may now launch again.
        again = self.svc.submit("a1", "claude", name, "[[say=keyed]]", key="same-key")
        self.assertNotEqual(again.json["run_id"], key_run)
        self.svc.wait("a1", again.json["run_id"])
        self.assertEqual([r["response"] for r in self.svc.stored("alpha", name)], ["before", "keyed", "after", "keyed"])

    def test_restart_during_a_run_cancels_it_and_saves_nothing(self):
        name = self.conv("midrun")
        run_id = self.svc.submit("a1", "claude", name, "[[slow=30]]").json["run_id"]
        self.svc.events("a1", run_id, stop_after=2)
        pid = self.svc.launches()[-1]["pid"]
        self.svc.restart()
        time.sleep(0.5)
        self.assertEqual(self.svc.stored("alpha", name), [])
        self.assertTrue(any(r["pid"] == pid for r in self.svc.terminations()), "the CLI outlived the service")
        self.assertEqual(self.svc.run("a1", "claude", name, "again")["result"]["history_turns_included"], 0)


if __name__ == "__main__":
    unittest.main()
