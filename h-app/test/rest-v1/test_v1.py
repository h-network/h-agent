"""Acceptance checks for the versioned /api/v1 surface of an installed h-agent serve.

Every lifecycle check in test_legacy runs again against /api/v1, so the two surfaces must agree.
Then come the v1-only contracts: capabilities, history pages, scoped forget, grants and strict
requests. A missing /api/v1 skips locally but FAILS with REST_V1_REQUIRED=1 (use it in CI).
"""
import json
import os
import subprocess
import threading
import time
import unittest

import test_legacy
from support import (ServiceCase, Service, V1Gate, VENDORS, cleanup_install, installed)

V1 = "/api/v1"


def setUpModule():
    installed()


def tearDownModule():
    cleanup_install()


# --- the legacy contract again, on /api/v1 ---------------------------------
class V1AuthAndIsolation(V1Gate, test_legacy.AuthAndIsolation):
    base = V1


class V1RunLifecycle(V1Gate, test_legacy.RunLifecycle):
    base = V1


class V1CancellationAndOrdering(V1Gate, test_legacy.CancellationAndOrdering):
    base = V1

    # v1 refuses the delete while a job is queued; the legacy variant above accepts it.
    def test_forget_with_a_queued_job(self):
        self.assertEqual(self.forget_while_queued(), (409, ["kept", "queued"]))


class V1RestartBoundary(V1Gate, test_legacy.RestartBoundary):
    base = V1


# --- strict requests --------------------------------------------------------
class V1StrictRequests(V1Gate, ServiceCase):
    base = V1

    def test_nulls_unknown_and_duplicate_fields_launch_nothing(self):
        before = len(self.svc.launches())
        good = dict(provider="claude", conversation_id="strict", prompt="hi")
        for extra in ({"model": None}, {"effort": None}, {"history_turns": None}, {"account": None},
                      {"profile": None}, {"unknown": 1}, {"idempotency_key": "x"}):
            res = self.svc.request("a1", "POST", "/api/runs", dict(good, **extra))
            self.assertEqual((res.status, res.json), (400, {"error": "invalid_request"}), extra)
        raw = b'{"provider":"claude","conversation_id":"x","prompt":"p","prompt":"q"}'
        self.assertEqual(self.svc.request("a1", "POST", "/api/runs", raw_body=raw,
                                          headers={"Content-Type": "application/json"}).status, 400)
        # The client cannot choose a scope, path, command or environment.
        for field in ("scope", "cwd", "workspace", "env", "command", "executable", "flags", "mcp", "endpoint",
                      "token", "permissions", "history"):
            self.assertEqual(self.svc.request("a1", "POST", "/api/runs", dict(good, **{field: "x"})).status, 400, field)
        self.assertEqual(len(self.svc.launches()), before)

    def test_unversioned_and_versioned_share_runs_and_sessions(self):
        name = self.conv("share")
        run = self.svc.run("a1", "claude", name, "[[say=via-v1]]")
        legacy = self.svc.request("a1", "GET", f"/api/runs/{run['run_id']}")
        self.assertEqual(legacy.status, 200)
        self.assertEqual(legacy.json, run)
        self.assertIn(name, self.svc.request("a1", "GET", "/api/sessions").json["sessions"])
        # And the other way: a legacy submission is visible on v1.
        res = self.svc.request("a1", "POST", "/api/runs", dict(provider="codex", conversation_id=name, prompt="[[say=via-legacy]]"))
        self.assertEqual(res.status, 202)
        self.svc.wait("a1", res.json["run_id"])
        self.assertEqual([r["response"] for r in self.svc.stored("alpha", name)], ["via-v1", "via-legacy"])


# --- capabilities -----------------------------------------------------------
class V1Capabilities(V1Gate, ServiceCase):
    base = V1
    PROVIDER = {"installed", "available", "streaming", "efforts", "model", "accounts", "profiles"}

    def test_shape_limits_and_no_inference(self):
        before = len(self.svc.launches())
        res = self.svc.request("a1", "GET", "/api/capabilities")
        self.assertEqual(res.status, 200)
        caps = res.json
        self.assertEqual(caps["mode"], "hosted")
        self.assertEqual(caps["limits"]["prompt_bytes"], 65536)
        history = caps["limits"]["history"]
        self.assertEqual(history["turns"], {"default": 3, "max": 64})
        self.assertEqual(history["budget_bytes"], {"default": 30720, "max": 1048576})
        self.assertEqual(set(history["age_seconds"]), {"default", "max"})
        self.assertEqual(set(caps["providers"]), set(VENDORS))
        for name, provider in caps["providers"].items():
            self.assertLessEqual(self.PROVIDER, set(provider), name)
            self.assertIs(provider["installed"], True, name)
            self.assertIn(provider["streaming"], ("delta+message", "delta", "message"), name)
            self.assertIsInstance(provider["efforts"], list)
            self.assertTrue(set(provider["model"]) <= {"allowed", "preferences", "entitlement", "fixed"})
            self.assertEqual(provider["model"].get("entitlement"), "unverified")
        self.assertEqual(caps["providers"]["codex"]["streaming"], "message")
        self.assertEqual(len(self.svc.launches()), before, "capabilities must not start a CLI")
        # Same view for a token in the same scope; no private data anywhere.
        self.assertEqual(self.svc.request("a2", "GET", "/api/capabilities").json, caps)
        blob = json.dumps(caps)
        for private in (str(self.svc.home), str(self.svc.prefix), str(self.svc.work), "127.0.0.1",
                        self.svc.tokens["a1"], self.svc.tokens["b1"], "H_AGENT", "Bearer"):
            self.assertNotIn(private, blob)
        self.assertEqual(self.svc.request(None, "GET", "/api/capabilities").status, 401)

    def test_missing_cli_is_reported_not_guessed(self):
        # A service whose PATH lacks agy: installed false, unavailable, reason not_installed.
        (self.svc.fakebin / "agy").rename(self.svc.fakebin / "agy.off")
        try:
            agy = self.svc.request("a1", "GET", "/api/capabilities").json["providers"]["agy"]
        finally:
            (self.svc.fakebin / "agy.off").rename(self.svc.fakebin / "agy")
        self.assertEqual((agy["installed"], agy["available"], agy.get("reason")), (False, False, "not_installed"))
        # A submission for it is refused before launch (409 selector_unavailable) and starts nothing.
        (self.svc.fakebin / "agy").rename(self.svc.fakebin / "agy.off")
        try:
            before = len(self.svc.launches())
            res = self.svc.submit("a1", "agy", self.conv("noagy"), "hi")
            self.assertEqual((res.status, res.json), (409, {"error": "selector_unavailable"}))
            self.assertEqual(len(self.svc.launches()), before)
            self.assertEqual(self.svc.request("a1", "GET", "/api/capabilities").json["providers"]["claude"]["installed"], True)
        finally:
            (self.svc.fakebin / "agy.off").rename(self.svc.fakebin / "agy")


# --- history ----------------------------------------------------------------
class V1History(V1Gate, ServiceCase):
    base = V1

    def history(self, who, name, **query):
        from urllib.parse import quote, urlencode
        qs = ("?" + urlencode(query)) if query else ""
        return self.svc.request(who, "GET", f"/api/sessions/{quote(name, safe='')}/history{qs}")

    def fill(self, name, count, vendor="claude"):
        for i in range(count):
            self.assertEqual(self.svc.run("a1", vendor, name, f"q{i:03} [[say=a{i:03}]]")["status"], "completed")

    def walk(self, who, name, limit):
        pages, cursor = [], None
        while True:
            query = {"limit": limit}
            if cursor:
                query["before"] = cursor
            res = self.history(who, name, **query)
            self.assertEqual(res.status, 200, res.raw[:200])
            pages.append(res.json)
            if not res.json["has_more"]:
                self.assertIsNone(res.json["next_cursor"])
                return pages
            self.assertIsInstance(res.json["next_cursor"], str)
            cursor = res.json["next_cursor"]

    def test_pages_are_chronological_complete_and_cover_every_exchange_once(self):
        name = self.conv("hist")
        self.fill(name, 7)
        newest = self.history("a2", name, limit=3)
        self.assertEqual(set(newest.json), {"conversation_id", "exchanges", "has_more", "next_cursor"})
        self.assertEqual(newest.json["conversation_id"], name)
        self.assertEqual([e["response"] for e in newest.json["exchanges"]], ["a004", "a005", "a006"])
        for exchange in newest.json["exchanges"]:
            self.assertEqual(set(exchange), {"run_id", "prompt", "response", "completed_at"})
        self.assertTrue(newest.json["has_more"])
        pages = self.walk("a1", name, 3)
        flat = [e["response"] for page in reversed(pages) for e in page["exchanges"]]
        self.assertEqual(flat, [f"a{i:03}" for i in range(7)])
        self.assertEqual([len(p["exchanges"]) for p in pages], [3, 3, 1])
        default = self.history("a1", name).json
        self.assertEqual(len(default["exchanges"]), 7)
        self.assertFalse(default["has_more"])

    def test_cursor_is_append_stable(self):
        name = self.conv("append")
        self.fill(name, 5)
        first = self.history("a1", name, limit=2).json
        self.assertEqual([e["response"] for e in first["exchanges"]], ["a003", "a004"])
        self.fill(name + "-x", 1)  # unrelated conversation
        self.svc.run("a1", "codex", name, "late [[say=late]]")
        older = self.history("a1", name, limit=2, before=first["next_cursor"]).json
        self.assertEqual([e["response"] for e in older["exchanges"]], ["a001", "a002"])
        newest = self.history("a1", name, limit=2).json
        self.assertEqual([e["response"] for e in newest["exchanges"]], ["a004", "late"])

    def test_limits_and_invalid_cursors(self):
        name = self.conv("lim")
        self.fill(name, 3)
        for bad in (0, 101, -1, "x", "1.5", ""):
            res = self.history("a1", name, limit=bad)
            self.assertEqual(res.status, 400, bad)
        self.assertEqual(len(self.history("a1", name, limit=100).json["exchanges"]), 3)
        self.assertEqual(len(self.history("a1", name, limit=1).json["exchanges"]), 1)
        for bad in ("junk", "0", "x" * 5000, "%00", "a b"):
            res = self.history("a1", name, before=bad)
            self.assertEqual((res.status, res.json), (400, {"error": "invalid_cursor"}), bad)
        cursor = self.history("a1", name, limit=1).json["next_cursor"]
        # Bound to the conversation and scope.
        other = self.conv("other")
        self.fill(other, 2)
        self.assertEqual(self.history("a1", other, before=cursor).status, 400)
        self.svc.run("b1", "claude", name, "beta [[say=b]]")
        self.assertEqual(self.history("b1", name, before=cursor).status, 400)
        # Stale after forget and recreate.
        self.assertEqual(self.svc.request("a1", "DELETE", f"/api/sessions/{name}").status, 200)
        self.fill(name, 3)
        stale = self.history("a1", name, before=cursor)
        self.assertEqual((stale.status, stale.json), (400, {"error": "invalid_cursor"}))

    def test_absent_foreign_and_unauthenticated(self):
        name = self.conv("scoped")
        self.fill(name, 1)
        self.assertEqual(self.history(None, name).status, 401)
        for who, target in (("a1", "never-created"), ("b1", name)):
            res = self.history(who, target)
            self.assertEqual((res.status, res.json), (404, {"error": "not_found"}), (who, target))
        self.assertEqual(self.svc.request("a1", "GET", "/api/sessions/%00/history").status in (400, 404), True)
        self.assertEqual(self.history("a1", "..").status in (400, 404), True)

    def test_special_names_round_trip(self):
        for name in ("naïve ünï", "a/b", "a%2Fb", "日本語 chat", "semi;colon&q=1", "x" * 150):
            self.svc.run("a1", "claude", name, f"{name[:10]} [[say=ok]]")
            res = self.history("a1", name)
            self.assertEqual(res.status, 200, name)
            self.assertEqual(res.json["conversation_id"], name)
            self.assertEqual(len(res.json["exchanges"]), 1, name)
        self.assertEqual(self.history("a1", "a/b").json["exchanges"][0]["prompt"], "a/b [[say=ok]]")

    def test_committed_pairs_only(self):
        name = self.conv("commit")
        self.svc.run("a1", "claude", name, "good [[say=good]]")
        self.svc.run("a1", "codex", name, "[[fail]] bad")
        self.svc.run("a1", "grok", name, "[[crash]]")
        slow = self.svc.submit("a1", "claude", name, "[[slow=30]]").json["run_id"]
        self.svc.events("a1", slow, stop_after=2)
        self.svc.request("a1", "POST", f"/api/runs/{slow}/cancel")
        self.svc.wait("a1", slow, timeout=15)
        res = self.history("a1", name).json
        self.assertEqual([e["response"] for e in res["exchanges"]], ["good"])

    def test_large_exchange_and_oversized_exchange(self):
        name = self.conv("large")
        self.svc.run("a1", "claude", name, "[[say=small]]")
        self.svc.run("a1", "codex", name, "[[big=3000000]]")
        res = self.history("a1", name, limit=100)
        self.assertEqual(res.status, 200)
        pages = self.walk("a1", name, 100)
        flat = [e for page in reversed(pages) for e in page["exchanges"]]
        self.assertEqual(len(flat), 2)
        self.assertGreater(len(flat[1]["response"]), 3_000_000)
        huge = self.conv("huge")
        self.svc.run("a1", "codex", huge, "[[big=4500000]]")
        res = self.history("a1", huge)
        self.assertEqual((res.status, res.json), (413, {"error": "exchange_too_large"}))

    def test_corrupt_storage_is_unavailable_not_partial(self):
        name = self.conv("corrupt")
        self.fill(name, 2)
        path = self.svc.session_file("alpha", name)
        path.write_text(path.read_text() + "{not json\n")
        res = self.history("a1", name)
        self.assertEqual((res.status, res.json), (503, {"error": "history_unavailable"}))
        self.assertNotIn("Traceback", res.raw.decode())

    def test_reads_during_writes_see_consistent_prefixes(self):
        name = self.conv("live")
        self.fill(name, 1)
        stop, seen, errors = threading.Event(), [], []

        def reader():
            while not stop.is_set():
                res = self.history("a2", name, limit=100)
                if res.status != 200:
                    errors.append((res.status, res.raw[:100]))
                    return
                seen.append([e["response"] for e in res.json["exchanges"]])

        thread = threading.Thread(target=reader)
        thread.start()
        try:
            for i in range(1, 6):
                self.svc.run("a1", "claude", name, f"w{i} [[say=w{i}]]")
        finally:
            stop.set()
            thread.join()
        self.assertEqual(errors, [])
        expected = ["a000", "w1", "w2", "w3", "w4", "w5"]
        for snapshot in seen:
            self.assertEqual(snapshot, expected[:len(snapshot)])
        self.assertEqual(self.history("a1", name).json["exchanges"][-1]["response"], "w5")

    def test_history_reads_after_restart_and_handoff(self):
        name = self.conv("handoff")
        for vendor in VENDORS:
            self.svc.run("a1", vendor, name, f"{vendor}-q [[say={vendor}-a]]")
        self.svc.restart()
        res = self.history("a2", name)
        self.assertEqual([e["response"] for e in res.json["exchanges"]], [f"{v}-a" for v in VENDORS])
        self.assertEqual(self.svc.request("a1", "DELETE", f"/api/sessions/{name}").status, 200)
        self.assertEqual(self.history("a1", name).status, 404)


# --- grants and selectors ----------------------------------------------------
GRANTS = {"scopes": {
    "alpha": {"claude": {"accounts": ["work"], "profiles": ["quick"], "models": ["m1", "m2"], "efforts": ["low", "high"]},
              "codex": {"models": ["c1"]}},
    "beta": {}}}


class V1Grants(V1Gate, ServiceCase):
    base = V1
    env = {"H_AGENT_SERVE_GRANTS": json.dumps(GRANTS)}

    def launched_env(self, marker):
        return [r["env"] for r in self.svc.launches() if marker in r["stdin"]]

    def test_ungranted_selectors_are_rejected_before_launch(self):
        before = len(self.svc.launches())
        cases = [
            ("a1", "claude", dict(model="other")), ("a1", "claude", dict(effort="max")),
            ("a1", "claude", dict(account="home")), ("a1", "claude", dict(profile="full")),
            ("a1", "claude", dict(effort="")), ("a1", "codex", dict(model="c2")),
            ("a1", "grok", dict(account="x")), ("b1", "claude", dict(account="work")),
            ("b1", "claude", dict(profile="quick")),
        ]
        for who, provider, extra in cases:
            res = self.svc.submit(who, provider, self.conv("g"), "hi", **extra)
            self.assertEqual((res.status, res.json), (403, {"error": "selector_not_granted"}), (who, provider, extra))
        self.assertEqual(len(self.svc.launches()), before)

    def test_granted_but_unprepared_account_or_profile_is_unavailable(self):
        before = len(self.svc.launches())
        for extra in (dict(account="work"), dict(profile="quick")):
            res = self.svc.submit("a1", "claude", self.conv("g"), "hi", **extra)
            self.assertEqual((res.status, res.json), (409, {"error": "selector_unavailable"}), extra)
        self.assertEqual(len(self.svc.launches()), before)

    def test_legacy_never_accepts_account_or_profile(self):
        before = len(self.svc.launches())
        self.svc.base = "/api"  # unversioned routes, no rewrite to v1
        try:
            for extra in (dict(account="work"), dict(profile="quick")):
                res = self.svc.request("a1", "POST", "/api/runs", dict(provider="claude", conversation_id="x", prompt="p", **extra))
                self.assertEqual((res.status, res.json), (400, {"error": "invalid_request"}), extra)
        finally:
            self.svc.base = V1
        self.assertEqual(len(self.svc.launches()), before)

    def test_providers_or_scopes_without_a_grant_keep_service_defaults(self):
        # Observed contract: a scope's allowlists restrict only the providers they name.
        for who, provider in (("a1", "grok"), ("a1", "agy"), ("b1", "claude")):
            res = self.svc.submit(who, provider, self.conv("g"), "hi", model="any-model")
            self.assertEqual(res.status, 202, (who, provider))
            self.svc.wait(who, res.json["run_id"])

    def test_granted_selectors_reach_only_their_own_job(self):
        a = self.svc.submit("a1", "claude", self.conv("g"), "[[slow=1]] mark-a", model="m1", effort="low")
        b = self.svc.submit("a2", "claude", self.conv("g"), "[[slow=1]] mark-b", model="m2", effort="high")
        c = self.svc.submit("a1", "claude", self.conv("g"), "[[slow=1]] mark-c")
        for res in (a, b, c):
            self.assertEqual(res.status, 202, res.raw)
            self.svc.wait("a1" if res is not b else "a2", res.json["run_id"], timeout=20)
        env_a, env_b, env_c = (self.launched_env(m)[0] for m in ("mark-a", "mark-b", "mark-c"))
        self.assertEqual((env_a.get("AGENT_MODEL"), env_a.get("AGENT_EFFORT")), ("m1", "low"))
        self.assertEqual((env_b.get("AGENT_MODEL"), env_b.get("AGENT_EFFORT")), ("m2", "high"))
        self.assertNotIn("AGENT_MODEL", env_c)

    def test_legacy_routes_enforce_the_same_allowlists(self):
        before = len(self.svc.launches())
        body = dict(provider="claude", conversation_id="leg", prompt="x", model="other")
        for path in ("/api/v1/runs", "/api/runs"):
            self.svc.base = "/api"  # request() would rewrite /api/... to v1; use explicit paths
            res = self.svc.request("a1", "POST", path, body)
            self.assertEqual((res.status, res.json), (403, {"error": "selector_not_granted"}), path)
            self.svc.base = V1
        self.assertEqual(len(self.svc.launches()), before)

    def test_capabilities_show_only_the_callers_grants(self):
        alpha = self.svc.request("a1", "GET", "/api/capabilities").json["providers"]["claude"]
        beta = self.svc.request("b1", "GET", "/api/capabilities").json["providers"]["claude"]
        self.assertEqual(alpha["model"].get("allowed"), ["m1", "m2"])
        self.assertEqual(sorted(a["name"] for a in alpha["accounts"]), ["work"])
        self.assertEqual(beta["accounts"], [])
        self.assertNotEqual(beta["model"].get("allowed"), ["m1", "m2"])
        self.assertNotIn("home", json.dumps(alpha["accounts"]))


ACCOUNT_GRANTS = {"scopes": {
    "alpha": {"claude": {"accounts": ["work", "spare"], "profiles": ["quick", "undefined"]},
              "codex": {"accounts": ["work"]}}}}


class V1AccountsAndProfiles(V1Gate, ServiceCase):
    """Granted account and profile selection against the installed launcher (fake claude login check)."""
    base = V1
    env = {"H_AGENT_SERVE_GRANTS": json.dumps(ACCOUNT_GRANTS)}

    @classmethod
    def prepare(cls, svc):
        (svc.home / ".claude-work").mkdir(mode=0o700)
        (svc.home / ".codex-work").mkdir(mode=0o700)
        config = svc.home / ".config/h-agent"
        config.mkdir(parents=True)
        (config / "profiles.json").write_text(json.dumps(
            {"profiles": {"quick": {"history_turns": 0, "effort": "medium", "mcp_servers": []}}}))

    def launch(self, marker):
        rows = [r for r in self.svc.launches() if marker in r["stdin"]]
        self.assertEqual(len(rows), 1, f"{marker}: {len(rows)} launches")
        return rows[0]

    def test_capabilities_list_granted_accounts_and_profiles_with_state(self):
        claude = self.svc.request("a1", "GET", "/api/capabilities").json["providers"]["claude"]
        self.assertEqual({a["name"]: a["state"] for a in claude["accounts"]}, {"work": "prepared", "spare": "missing"})
        self.assertEqual([p["name"] for p in claude["profiles"]], ["quick"])
        self.assertEqual(claude["profiles"][0]["history"]["turns"], 0)
        self.assertEqual(self.svc.request("b1", "GET", "/api/capabilities").json["providers"]["claude"]["accounts"], [])
        self.assertNotIn(str(self.svc.home), json.dumps(claude))

    def test_profile_file_agrees_across_check_run_and_service(self):
        path = self.svc.home / ".config/h-agent/profiles.json"
        self.addCleanup(path.write_bytes, path.read_bytes())
        launcher = self.svc.prefix / "bin/h-agent"
        cases = [
            ('{"effort":"typo"}', False), ('{"toolset":"typo"}', False),
            ('{"claude_tools":["BadTool"]}', False), ('{"mcp_servers":["dup","dup"]}', False),
            ('{"vendors":{"claude":[{"model":"x","effort":"ultra"}]}}', False),
            ('{"history_turns":1,"history_turns":2}', False),
            ('{"vendors":{"codex":[{"model":"a"}]},"vendors":{"agy":[{"model":"b"}]}}', False),
            ('{"history_turns":2.0,"history_budget_bytes":512.0}', True),
            ('{"effort":"medium","vendors":{"codex":[{"model":"a","effort":"ultra"}]}}', True),
        ]
        for body, valid in cases:
            with self.subTest(body=body):
                path.write_text('{"profiles":{"quick":' + body + '}}')
                before = len(self.svc.launches())
                for args in (["profile", "check"], ["run", "claude", "--profile", "quick", "--json", "hello"]):
                    proc = subprocess.run([launcher, *args], env=self.svc.environment(), cwd=self.svc.work,
                                          capture_output=True, timeout=10)
                    self.assertEqual(proc.returncode, 0 if valid else 2, proc.stderr)
                caps = self.svc.request("a1", "GET", "/api/capabilities").json
                names = [p["name"] for p in caps["providers"]["claude"]["profiles"]]
                self.assertEqual(names, ["quick"] if valid else [])
                reply = self.svc.submit("a1", "claude", self.conv("profiles"), "hi", profile="quick")
                if valid:
                    self.assertEqual(reply.status, 202)
                    self.assertEqual(self.svc.wait("a1", reply.json["run_id"])["status"], "completed")
                else:
                    self.assertEqual((reply.status, reply.json), (409, {"error": "selector_unavailable"}))
                    self.assertEqual(len(self.svc.launches()), before)

    def test_default_launch_inherits_no_account_or_profile(self):
        self.svc.run("a1", "claude", self.conv("acc"), "mark-default")
        env = self.launch("mark-default")["env"]
        for name in ("AGENT_ACCOUNT", "CLAUDE_CONFIG_DIR", "AGENT_PROFILE"):
            self.assertNotIn(name, env)

    def test_granted_account_and_profile_reach_the_launch(self):
        before = len(self.svc.launches())
        run = self.svc.run("a1", "claude", self.conv("acc"), "mark-granted", account="work", profile="quick")
        self.assertEqual(run["status"], "completed", run)
        row = self.launch("mark-granted")
        self.assertEqual(row["env"]["AGENT_ACCOUNT"], "work")
        self.assertEqual(row["env"]["AGENT_PROFILE"], "quick")
        self.assertTrue(row["env"]["CLAUDE_CONFIG_DIR"].endswith("/.claude-work"))
        self.assertEqual(len(self.svc.launches()) - before, 1, "the login check must not count as inference")
        self.assertIn("medium", row["argv"], "the profile's effort did not reach the CLI")
        # The profile's history limit (0 turns) governs recall for this job only.
        name = self.conv("prof")
        self.svc.run("a1", "claude", name, "first [[say=one]]")
        zero = self.svc.run("a1", "claude", name, "second", profile="quick")
        self.assertEqual(zero["result"]["history_turns_included"], 0)
        full = self.svc.run("a1", "claude", name, "third")
        self.assertEqual(full["result"]["history_turns_included"], 2)
        self.assertEqual(len(self.svc.stored("alpha", name)), 3)

    def test_two_simultaneous_jobs_do_not_share_selection(self):
        name_a, name_b = self.conv("par"), self.conv("par")
        a = self.svc.submit("a1", "claude", name_a, "[[slow=1]] mark-sim-a", account="work", profile="quick")
        b = self.svc.submit("a2", "claude", name_b, "[[slow=1]] mark-sim-b")
        c = self.svc.submit("a1", "codex", self.conv("par"), "[[slow=1]] mark-sim-c", account="work")
        for who, res in (("a1", a), ("a2", b), ("a1", c)):
            self.assertEqual(res.status, 202, res.raw)
            self.assertEqual(self.svc.wait(who, res.json["run_id"], timeout=20)["status"], "completed")
        env_a, env_b, env_c = (self.launch(f"mark-sim-{k}")["env"] for k in "abc")
        self.assertEqual((env_a["AGENT_ACCOUNT"], env_a["AGENT_PROFILE"]), ("work", "quick"))
        self.assertNotIn("AGENT_ACCOUNT", env_b)
        self.assertNotIn("AGENT_PROFILE", env_b)
        self.assertEqual(env_c["AGENT_ACCOUNT"], "work")
        self.assertTrue(env_c["CODEX_HOME"].endswith("/.codex-work") or "CODEX_HOME" not in env_c, env_c)
        self.assertNotIn("AGENT_PROFILE", env_c)

    def test_ungranted_unprepared_and_undefined_selections_launch_nothing(self):
        before = len(self.svc.launches())
        cases = [("a1", "claude", dict(account="other"), 403), ("a1", "claude", dict(profile="other"), 403),
                 ("a1", "claude", dict(account="spare"), 409), ("a1", "claude", dict(profile="undefined"), 409),
                 ("a1", "grok", dict(account="work"), 403), ("a1", "agy", dict(account="work"), 403),
                 ("b1", "claude", dict(account="work"), 403), ("b1", "claude", dict(profile="quick"), 403)]
        for who, provider, extra, status in cases:
            res = self.svc.submit(who, provider, self.conv("no"), "hi", **extra)
            self.assertEqual(res.status, status, (who, provider, extra, res.raw))
        self.assertEqual(len(self.svc.launches()), before)

    def test_explicit_empty_effort_delegates_to_the_cli_but_omitted_uses_the_default(self):
        self.svc.run("a1", "grok", self.conv("eff"), "mark-omitted")
        self.svc.run("a1", "grok", self.conv("eff"), "mark-empty", effort="")
        omitted, empty = self.launch("mark-omitted"), self.launch("mark-empty")
        self.assertIn("--reasoning-effort", omitted["argv"])
        self.assertNotIn("--reasoning-effort", empty["argv"])
        self.assertEqual(empty["env"].get("AGENT_EFFORT"), "")
        self.assertNotEqual(omitted["env"].get("AGENT_EFFORT"), "")


class V1GrantConfiguration(unittest.TestCase):
    def test_both_grant_sources_fail_startup(self):
        svc = Service(extra_env={"H_AGENT_SERVE_GRANTS": json.dumps(GRANTS),
                                 "H_AGENT_SERVE_GRANTS_FILE": "/nonexistent"})
        try:
            process = subprocess.run(
                [str(svc.prefix / "bin/h-agent"), "serve", "--workspace", str(svc.work), "--allow-launch",
                 "--port", "1"], env=svc.environment(), capture_output=True, text=True, timeout=20)
            self.assertEqual(process.returncode, 2)
            self.assertNotIn(svc.tokens["a1"], process.stdout + process.stderr)
        finally:
            svc.close()


if __name__ == "__main__":
    unittest.main()
