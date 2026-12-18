# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Operator grants, discovery and per-job selection. No CLI or network is used."""

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from h_agent import policy, worker
from h_agent.jobs import Problem

SECRET = "fixture-secret-9c1d"
GRANTS = {"scopes": {
    "demo": {
        "claude": {"accounts": ["work"], "profiles": ["quick", "gone"], "models": ["sonnet", "opus"],
                   "efforts": ["low", "high"]},
        "codex": {"profiles": ["quick"]},
        "grok": {"accounts": ["default", "lab"]},
        "agy": {"accounts": ["default"]},
    },
    "other": {"claude": {"profiles": ["quick"]}},
    "*": {"codex": {"accounts": ["work"]}},
}}
PROFILES = {
    "vendors": {"claude": [{"model": "sonnet", "effort": "high"}, {"model": "opus"}]},
    "profiles": {"quick": {"history_turns": 1, "history_age": "2h", "history_budget_bytes": 16384}},
}


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name) / "home"
        self.bin = Path(tmp.name) / "bin"
        self.home.mkdir()
        self.bin.mkdir()
        for name in policy.PROVIDERS:
            (self.bin / name).write_text("#!/bin/sh\n")
            (self.bin / name).chmod(0o755)
        for name in (".claude-work", ".grok", ".grok-lab", ".codex-work"):
            (self.home / name).mkdir()
        profiles = Path(tmp.name) / "profiles.json"
        profiles.write_text(json.dumps(PROFILES))
        self.env = {"HOME": str(self.home), "PATH": str(self.bin), "AGENT_PROFILE_FILE": str(profiles)}
        self.policy = policy.Policy(policy.parse_grants(json.dumps(GRANTS)), self.env)

    def check(self, scope, params, status=None, code=None, **kw):
        params = {"provider": "claude", **params}
        if status is None:
            return self.policy.authorize(scope, params, **kw)
        with self.assertRaises(Problem) as caught:
            self.policy.authorize(scope, params, **kw)
        self.assertEqual((caught.exception.status, caught.exception.code), (status, code))


class GrantParsing(Base):
    def test_valid_document_and_lookup(self):
        grants = policy.parse_grants(json.dumps(GRANTS))
        self.assertEqual(grants["demo"]["claude"]["accounts"], ("work",))
        self.assertEqual(policy.Policy(grants, {})._grant("nobody", "codex"), {"accounts": ("work",)})
        self.assertEqual(policy.Policy(grants, {})._grant("nobody", "claude"), {})

    def test_invalid_documents(self):
        bad = ['{}', '[]', '{"scopes":[]}', '{"scopes":{},"x":1}', '{"scopes":{"bad scope":{}}}',
               '{"scopes":{"a":{"nope":{}}}}', '{"scopes":{"a":{"claude":{"keys":[]}}}}',
               '{"scopes":{"a":{"claude":{"accounts":["a","a"]}}}}',
               '{"scopes":{"a":{"claude":{"accounts":["..","x"]}}}}',
               '{"scopes":{"a":{"claude":{"accounts":["a/b"]}}}}',
               '{"scopes":{"a":{"claude":{"accounts":"work"}}}}',
               '{"scopes":{"a":{"claude":{"profiles":[""]}}}}',
               '{"scopes":{"a":{"claude":{"efforts":["turbo"]}}}}',
               '{"scopes":{"a":{"claude":{"efforts":["ultra"]}}}}',
               '{"scopes":{"a":{"claude":{"models":["-x"]}}}}',
               '{"scopes":{"a":{"agy":{"accounts":["work"]}}}}',
               '{"scopes":{"a":{}},"scopes":{}}', '{"scopes":{"a":{"claude":{"accounts":[1]}}}}']
        for raw in bad:
            with self.subTest(raw=raw), self.assertRaises(ValueError):
                policy.parse_grants(raw)

    def test_sources(self):
        self.assertEqual(policy.Policy.load({}).grants, {})
        raw = json.dumps(GRANTS)
        self.assertIn("demo", policy.Policy.load({policy.GRANTS_ENV: raw}).grants)
        path = self.home / "grants.json"
        path.write_text(raw)
        self.assertIn("demo", policy.Policy.load({policy.GRANTS_FILE_ENV: str(path)}).grants)
        for env in ({policy.GRANTS_ENV: raw, policy.GRANTS_FILE_ENV: str(path)},
                    {policy.GRANTS_FILE_ENV: str(self.home / "missing")},
                    {policy.GRANTS_ENV: "{"}, {policy.GRANTS_ENV: '{"scopes":{"a":{}}'}):
            with self.subTest(env=sorted(env)), self.assertRaises((ValueError, OSError)):
                policy.Policy.load(env)
        path.write_text(" " * (policy.MAX_GRANTS_BYTES + 1))
        with self.assertRaises(ValueError):
            policy.Policy.load({policy.GRANTS_FILE_ENV: str(path)})

    def test_selector_syntax(self):
        for good in ("work", "a.b-c_d", "default", "x" * 64, "..a"[1:]):
            self.assertTrue(policy.ACCOUNT.fullmatch(good), good)
        for bad in ("", ".", "..", "a..b", "a/b", "a b", "x" * 65, "é", "a\n"):
            self.assertFalse(policy.ACCOUNT.fullmatch(bad), repr(bad))
        for good in ("quick", "_x", "a.b-c", "9"):
            self.assertTrue(policy.PROFILE.fullmatch(good), good)
        for bad in ("", ".x", "-x", "a/b", "x" * 65, "a b"):
            self.assertFalse(policy.PROFILE.fullmatch(bad), repr(bad))


class Authorization(Base):
    def test_no_grant_keeps_defaults_and_refuses_selectors(self):
        none = policy.Policy({}, self.env)
        none.authorize("demo", {"provider": "claude", "model": "any-model", "effort": "max"})
        for field, value in (("account", "work"), ("profile", "quick")):
            with self.assertRaises(Problem) as caught:
                none.authorize("demo", {"provider": "claude", field: value})
            self.assertEqual((caught.exception.status, caught.exception.code), (403, "selector_not_granted"))

    def test_grants_are_per_scope_and_provider(self):
        self.check("demo", {"account": "work", "profile": "quick", "model": "sonnet", "effort": "low"})
        self.check("other", {"account": "work"}, 403, "selector_not_granted")
        self.check("other", {"profile": "quick"})
        self.check("nobody", {"profile": "quick"}, 403, "selector_not_granted")
        self.check("demo", {"provider": "codex", "account": "work"}, 403, "selector_not_granted")
        self.check("nobody", {"provider": "codex", "account": "work"})  # "*" fallback
        # A scope with its own entry does not also inherit the wildcard.
        self.check("other", {"provider": "codex", "account": "work"}, 403, "selector_not_granted")

    def test_legacy_cannot_select_even_when_granted(self):
        for field, value in (("account", "work"), ("profile", "quick")):
            self.check("demo", {field: value}, 400, "invalid_request", legacy=True)
        self.check("demo", {"account": "work", "profile": "quick"}, launch=True)

    def test_allow_lists_apply_to_legacy_too(self):
        for legacy in (False, True):
            self.check("demo", {"model": "haiku"}, 403, "selector_not_granted", legacy=legacy)
            self.check("demo", {"effort": "max"}, 403, "selector_not_granted", legacy=legacy)
            self.check("demo", {"effort": ""}, 403, "selector_not_granted", legacy=legacy)
            self.check("demo", {"model": "opus", "effort": "high"}, legacy=legacy)
            self.check("demo", {"provider": "codex", "model": "anything", "effort": "ultra"}, legacy=legacy)

    def test_ungranted_answers_do_not_reveal_existence(self):
        for name in ("lab", "no-such", "work"):
            self.check("other", {"account": name}, 403, "selector_not_granted")
        for name in ("broken", "no-such"):
            self.check("demo", {"profile": name}, 403, "selector_not_granted")

    def test_granted_but_unavailable(self):
        self.check("demo", {"profile": "gone"}, 409, "selector_unavailable")
        shutil_target = self.home / ".claude-work"
        shutil_target.rmdir()
        self.check("demo", {"account": "work"}, 409, "selector_unavailable")
        shutil_target.symlink_to(self.home)
        self.check("demo", {"account": "work"}, 409, "selector_unavailable")
        self.check("demo", {"provider": "grok", "account": "default"})
        self.check("demo", {"provider": "agy", "account": "default"})

    def test_invalid_profile_file_or_history_is_unavailable(self):
        grants = policy.parse_grants(json.dumps(
            {"scopes": {"demo": {"claude": {"profiles": ["broken", "quick"]}}}}))
        guarded = policy.Policy(grants, self.env)
        Path(self.env["AGENT_PROFILE_FILE"]).write_text(json.dumps(
            {"profiles": {"broken": {"history_turns": 999}, "quick": {}}}))
        with self.assertRaises(Problem) as caught:
            guarded.authorize("demo", {"provider": "claude", "profile": "broken"})
        self.assertEqual(caught.exception.code, "selector_unavailable")
        Path(self.env["AGENT_PROFILE_FILE"]).write_text("{")
        with self.assertRaises(Problem) as caught:
            guarded.authorize("demo", {"provider": "claude", "profile": "quick"})
        self.assertEqual(caught.exception.code, "selector_unavailable")

    def test_missing_cli_rejects_v1_only(self):
        (self.bin / "codex").unlink()
        self.check("demo", {"provider": "codex"}, 409, "selector_unavailable")
        self.check("demo", {"provider": "codex"}, legacy=True)

    def test_local_inference_conflicts(self):
        self.env.update(AGENT_PROVIDER_URL="http://" + SECRET + ".invalid:1", AGENT_PROVIDER_MODEL="served")
        self.check("demo", {"provider": "agy"}, 409, "provider_unavailable")
        self.check("demo", {"model": "sonnet"}, 409, "selector_conflict")
        self.check("demo", {"account": "work"}, 409, "selector_conflict")
        self.check("demo", {"profile": "quick", "effort": "low"})
        self.check("demo", {"provider": "grok"})
        # Grants still win over conflicts, and legacy keeps its old late failure.
        self.check("other", {"account": "work"}, 403, "selector_not_granted")
        self.check("demo", {"provider": "agy"}, legacy=True)
        self.check("demo", {"model": "sonnet"}, legacy=True)

    def test_provider_matrix(self):
        for local in (False, True):
            self.env.pop("AGENT_PROVIDER_URL", None)
            if local:
                self.env.update(AGENT_PROVIDER_URL="http://127.0.0.1:1", AGENT_PROVIDER_MODEL="m")
            caps = self.policy.capabilities("demo")["providers"]
            for provider in policy.PROVIDERS:
                with self.subTest(provider=provider, local=local):
                    expected = provider != "agy" or not local
                    self.assertEqual(caps[provider]["available"], expected)
                    if expected:
                        self.check("demo", {"provider": provider})
                    else:
                        self.check("demo", {"provider": provider}, 409, "provider_unavailable")
                    self.assertEqual("fixed" in caps[provider]["model"], local and provider != "agy")

    def test_unknown_provider_is_a_syntax_error(self):
        self.check("demo", {"provider": "nope"}, 400, "invalid_request")


class ReviewRegressions(Base):
    def test_empty_exact_scope_has_no_grants_and_ignores_wildcard(self):
        grants = policy.parse_grants(json.dumps({"scopes": {
            "empty": {}, "bare": {"claude": {}}, "*": {"codex": {"accounts": ["work"]}}}}))
        guarded = policy.Policy(grants, self.env)
        for scope in ("empty", "bare"):
            with self.subTest(scope=scope):
                with self.assertRaises(Problem) as caught:
                    guarded.authorize(scope, {"provider": "codex", "account": "work"})
                self.assertEqual(caught.exception.code, "selector_not_granted")
                self.assertEqual(guarded.capabilities(scope)["providers"]["codex"]["accounts"], [])
        guarded.authorize("unlisted", {"provider": "codex", "account": "work"})
        self.assertEqual(guarded.capabilities("unlisted")["providers"]["codex"]["accounts"],
                         [{"name": "work", "state": "prepared"}])

    def test_local_url_without_a_model_is_an_invalid_service(self):
        for model in (None, "", "  ", "bad\nid", "x" * 257):
            env = {**self.env, "AGENT_PROVIDER_URL": "http://127.0.0.1:1"}
            if model is not None:
                env["AGENT_PROVIDER_MODEL"] = model
            with self.subTest(model=model):
                with self.assertRaises(ValueError):
                    policy.Policy.load(env)
                with self.assertRaises(ValueError):
                    policy.Policy({}, env)

    def test_invalid_sibling_prevents_advertising_or_using_a_profile(self):
        self.env["AGENT_PROFILE"] = "quick"
        self.assertEqual(self.policy.capabilities("demo")["limits"]["history"]["turns"]["default"], 1)
        path = Path(self.env["AGENT_PROFILE_FILE"])
        path.write_text('{"profiles":{"quick":{},"bad":{"toolset":"typo"}}}')
        with self.assertRaises(Problem) as caught:
            self.policy.capabilities("demo")
        self.assertEqual((caught.exception.status, caught.exception.code), (503, "service_misconfigured"))
        del self.env["AGENT_PROFILE"]
        self.assertEqual(self.policy.capabilities("demo")["providers"]["claude"]["profiles"], [])
        self.check("demo", {"profile": "quick"}, 409, "selector_unavailable")

    def test_environment_that_turns_invalid_gets_a_fixed_error(self):
        self.env.update(AGENT_PROVIDER_URL="http://" + SECRET + ".invalid:1", AGENT_PROVIDER_MODEL="m")
        self.policy.capabilities("demo")
        self.env["AGENT_PROVIDER_MODEL"] = ""
        calls = (lambda: self.policy.capabilities("demo"),
                 lambda: self.policy.authorize("demo", {"provider": "claude"}),
                 lambda: self.policy.authorize("demo", {"provider": "claude", "profile": "quick"}))
        for call in calls:
            with self.assertRaises(Problem) as caught:
                call()
            self.assertEqual((caught.exception.status, caught.exception.code), (503, "service_misconfigured"))
            self.assertNotIn(SECRET, repr(caught.exception.__dict__))
        # The unversioned API keeps its old late failure.
        self.policy.authorize("demo", {"provider": "claude"}, legacy=True)

    def test_preference_efforts_must_be_valid_for_the_provider(self):
        profiles = {"vendors": {
            "claude": [{"model": "a", "effort": "ultra"}, {"model": "b", "effort": "low"},
                       {"model": "c", "effort": ""}, {"model": "d", "effort": 3},
                       {"model": "e", "effort": None}, {"model": "f", "effort": ["low"]},
                       {"model": "g", "effort": "HIGH"}, {"model": "h"}, {"model": 5}, {"effort": "low"},
                       None, "x", 7, [], {"model": "bad model"}],
            "codex": [{"model": "a", "effort": "ultra"}, {"model": "b", "effort": "minimal"}],
            "agy": "nope", "grok": {"model": "m"}}}
        Path(self.env["AGENT_PROFILE_FILE"]).write_text(json.dumps(profiles))
        # No preferences from a file the launcher would reject.
        providers = policy.Policy({}, self.env).capabilities("demo")["providers"]
        for provider in providers.values():
            self.assertEqual(provider["model"]["preferences"], [])
        # Exercise the preference filter itself independently of file loading.
        def preferences(name):
            return policy.Policy._preferences(profiles["vendors"][name], {}, name)

        self.assertEqual(preferences("claude"),
                         [{"model": "b", "effort": "low"}, {"model": "c", "effort": ""},
                          {"model": "e"}, {"model": "h"}])
        self.assertEqual(preferences("codex"),
                         [{"model": "a", "effort": "ultra"}, {"model": "b", "effort": "minimal"}])
        self.assertEqual(preferences("agy"), [])
        self.assertEqual(preferences("grok"), [])
        for bad in ('{"vendors": []}', '{"vendors": {"claude": {"0": 1}}}', '[]', "{"):
            Path(self.env["AGENT_PROFILE_FILE"]).write_text(bad)
            self.assertEqual(policy.Policy({}, self.env).capabilities("demo")["providers"]["claude"]
                             ["model"]["preferences"], [], bad)


class Discovery(Base):
    def test_shape_matches_the_approved_contract(self):
        caps = self.policy.capabilities("demo")
        self.assertEqual(set(caps), {"mode", "limits", "providers"})
        self.assertEqual(caps["mode"], "hosted")
        self.assertEqual(caps["limits"], {"prompt_bytes": 65536, "history": {
            "turns": {"default": 3, "max": 64}, "budget_bytes": {"default": 30720, "max": 1048576},
            "age_seconds": {"default": None, "max": None}}})
        self.assertEqual(list(caps["providers"]), ["claude", "codex", "agy", "grok"])
        claude = caps["providers"]["claude"]
        self.assertEqual(claude, {
            "installed": True, "available": True, "streaming": "delta+message",
            "efforts": ["low", "high"],
            "model": {"allowed": ["sonnet", "opus"], "entitlement": "unverified",
                      "preferences": [{"model": "sonnet", "effort": "high"}, {"model": "opus"}]},
            "accounts": [{"name": "work", "state": "prepared"}],
            "profiles": [{"name": "quick",
                          "history": {"turns": 1, "budget_bytes": 16384, "age_seconds": 7200}}]})
        self.assertEqual({p: v["streaming"] for p, v in caps["providers"].items()},
                         {"claude": "delta+message", "codex": "message", "agy": "delta", "grok": "delta+message"})
        grok = caps["providers"]["grok"]
        self.assertEqual(grok["accounts"], [{"name": "default", "state": "prepared"},
                                            {"name": "lab", "state": "prepared"}])
        self.assertIsNone(grok["model"]["allowed"])
        self.assertEqual(grok["profiles"], [])
        self.assertEqual(caps["providers"]["agy"]["accounts"], [{"name": "default", "state": "prepared"}])
        json.dumps(caps, allow_nan=False)

    def test_each_scope_sees_only_its_own_grants(self):
        other = self.policy.capabilities("other")["providers"]
        self.assertEqual(other["claude"]["accounts"], [])
        self.assertEqual([p["name"] for p in other["claude"]["profiles"]], ["quick"])
        self.assertEqual(other["claude"]["efforts"], ["", "low", "medium", "high", "xhigh", "max"])
        nobody = self.policy.capabilities("nobody")["providers"]
        self.assertEqual(nobody["codex"]["accounts"], [{"name": "work", "state": "prepared"}])
        self.assertEqual(nobody["claude"]["accounts"] + nobody["claude"]["profiles"], [])
        self.assertNotIn('"lab"', json.dumps(nobody))

    def test_preferences_are_limited_to_what_the_scope_may_select(self):
        wide = policy.parse_grants(json.dumps({"scopes": {
            "a": {"claude": {"models": ["opus"]}}, "b": {"claude": {"efforts": ["low"]}},
            "c": {"claude": {"models": ["sonnet"], "efforts": ["high"]}}}}))
        guarded = policy.Policy(wide, self.env)

        def prefs(scope):
            return guarded.capabilities(scope)["providers"]["claude"]["model"]["preferences"]

        self.assertEqual(prefs("a"), [{"model": "opus"}])
        self.assertEqual(prefs("b"), [{"model": "opus"}])
        self.assertEqual(prefs("c"), [{"model": "sonnet", "effort": "high"}])
        self.assertEqual(prefs("none"), [{"model": "sonnet", "effort": "high"}, {"model": "opus"}])

    def test_availability_states(self):
        (self.bin / "codex").unlink()
        (self.home / ".grok-lab").rmdir()
        caps = self.policy.capabilities("demo")["providers"]
        self.assertEqual(caps["codex"]["installed"], False)
        self.assertEqual((caps["codex"]["available"], caps["codex"]["reason"]), (False, "not_installed"))
        self.assertNotIn("reason", caps["claude"])
        self.assertIn({"name": "lab", "state": "missing"}, caps["grok"]["accounts"])

    def test_local_mode_shows_only_the_fixed_model(self):
        self.env.update(AGENT_PROVIDER_URL="http://" + SECRET + ".invalid:1/v1",
                        AGENT_PROVIDER_MODEL="served-8b", AGENT_PROVIDER_TOKEN=SECRET)
        caps = self.policy.capabilities("demo")
        self.assertEqual(caps["mode"], "local")
        self.assertEqual(caps["providers"]["claude"]["model"], {"fixed": "served-8b"})
        self.assertEqual(caps["providers"]["claude"]["accounts"], [])
        agy = caps["providers"]["agy"]
        self.assertEqual((agy["available"], agy["reason"]), (False, "local_unsupported"))
        self.assertEqual([p["name"] for p in caps["providers"]["claude"]["profiles"]], ["quick"])
        self.assertNotIn(SECRET, json.dumps(caps))

    def test_operator_caps_change_limits(self):
        self.env.update(H_AGENT_HISTORY_TURNS="2", H_AGENT_HISTORY_BYTES="8K", H_AGENT_HISTORY_AGE="1d")
        limits = self.policy.capabilities("demo")["limits"]["history"]
        self.assertEqual(limits["turns"], {"default": 2, "max": 2})
        self.assertEqual(limits["budget_bytes"], {"default": 8192, "max": 8192})
        self.assertEqual(limits["age_seconds"], {"default": 86400, "max": 86400})
        quick = self.policy.capabilities("demo")["providers"]["claude"]["profiles"][0]["history"]
        # The profile asks for 16 KiB, the operator cap of 8 KiB wins.
        self.assertEqual(quick, {"turns": 1, "budget_bytes": 8192, "age_seconds": 7200})

    def test_no_secrets_paths_or_probes(self):
        self.env.update(AGENT_PROVIDER_URL="http://" + SECRET + ".invalid", AGENT_PROVIDER_MODEL="m",
                        AGENT_PROVIDER_TOKEN=SECRET, XAI_API_KEY=SECRET, ANTHROPIC_API_KEY=SECRET)
        (self.home / ".claude-work" / "credentials.json").write_text(SECRET)
        with patch.object(subprocess, "Popen", side_effect=AssertionError("spawned a process")):
            blob = json.dumps([self.policy.capabilities(s) for s in ("demo", "other", "nobody", "x")])
        for private in (SECRET, str(self.home), str(self.bin), "profiles.json", "credentials"):
            self.assertNotIn(private, blob)


class WorkerSelection(Base):
    def setUp(self):
        super().setUp()
        self.env_patch = patch.dict(os.environ, {
            **self.env, "AGENT_ACCOUNT": "operator-default", "H_AGENT_SERVE_TOKENS": SECRET,
            "H_AGENT_SERVE_GRANTS": json.dumps(GRANTS), "REDIS_URL": SECRET}, clear=True)
        self.env_patch.start()
        self.addCleanup(self.env_patch.stop)
        self.policy = policy.Policy(policy.parse_grants(json.dumps(GRANTS)), os.environ)
        self.calls, self.events = [], []
        self.lock = threading.Lock()

    def invoke(self, run, prompt, *, env, cwd, cancel):
        with self.lock:
            self.calls.append((prompt, env))
        return {"status": "completed", "response": "answer %d" % len(self.calls)}

    def execute(self, scope="demo", **kw):
        events = []
        params = dict(run_id="r%d" % len(self.events), scope=scope, provider="claude", prompt="hello",
                      conversation_id="chat", model=None, effort=None, cwd=str(self.home),
                      emit=events.append, cancel=threading.Event(), policy=self.policy)
        params.update(kw)
        with patch.object(worker, "invoke", self.invoke):
            result = worker.execute(**params)
        self.events.append(events)
        return result

    def test_selection_reaches_only_this_jobs_environment(self):
        before = dict(os.environ)
        self.execute(account="work", profile="quick", model="sonnet", effort="low")
        env = self.calls[0][1]
        self.assertEqual((env["AGENT_ACCOUNT"], env["AGENT_PROFILE"], env["AGENT_MODEL"], env["AGENT_EFFORT"]),
                         ("work", "quick", "sonnet", "low"))
        for name in ("H_AGENT_SERVE_TOKENS", "H_AGENT_SERVE_GRANTS", "REDIS_URL"):
            self.assertNotIn(name, env)
        self.assertEqual(dict(os.environ), before)
        self.assertEqual(self.events[0][-1]["type"], "run.completed")

    def test_service_defaults_survive_when_nothing_is_selected(self):
        self.execute(conversation_id=None)
        env = self.calls[0][1]
        self.assertEqual(env["AGENT_ACCOUNT"], "operator-default")
        self.assertNotIn("AGENT_PROFILE", env)

    def test_simultaneous_jobs_do_not_share_configuration(self):
        gate = threading.Barrier(2)
        seen = {}

        def invoke(run, prompt, *, env, cwd, cancel):
            gate.wait(5)
            seen[run.base["run_id"]] = (env.get("AGENT_ACCOUNT"), env.get("AGENT_PROFILE"))
            gate.wait(5)
            return {"status": "completed", "response": "ok"}

        def job(run_id, scope, **kw):
            worker.execute(run_id=run_id, scope=scope, provider="claude", prompt="p",
                           conversation_id=run_id, model=None, effort=None, cwd=str(self.home),
                           emit=lambda event: None, cancel=threading.Event(), policy=self.policy, **kw)

        with patch.object(worker, "invoke", invoke):
            threads = [threading.Thread(target=job, args=("a", "demo"), kwargs={"account": "work", "profile": "quick"}),
                       threading.Thread(target=job, args=("b", "other"), kwargs={"profile": "quick"})]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join(10)
        self.assertEqual(seen, {"a": ("work", "quick"), "b": ("operator-default", "quick")})
        self.assertEqual(os.environ["AGENT_ACCOUNT"], "operator-default")
        self.assertNotIn("AGENT_PROFILE", os.environ)

    def test_profile_limits_apply_to_history_and_operator_caps_win(self):
        for _ in range(3):
            self.execute(profile="quick")
        self.assertNotIn("Prior conversation", self.calls[0][0])
        self.assertEqual(self.calls[2][0].count("[user] hello"), 1)  # quick keeps one exchange
        self.execute()  # no profile: service default of three exchanges
        self.assertEqual(self.calls[3][0].count("[user] hello"), 3)
        self.execute(profile="quick", history_turns=3)  # request beats profile, within caps
        self.assertEqual(self.calls[4][0].count("[user] hello"), 3)
        os.environ["H_AGENT_HISTORY_TURNS"] = "2"
        self.execute(profile="quick", history_turns=3)
        self.assertEqual(self.calls[5][0].count("[user] hello"), 2)

    def test_rejections_launch_nothing(self):
        cases = (
            ({"account": "work"}, {"scope": "other"}, "selector_not_granted"),
            ({"profile": "quick"}, {"scope": "nobody"}, "selector_not_granted"),
            ({"model": "haiku"}, {}, "selector_not_granted"),
            ({"profile": "gone"}, {}, "selector_unavailable"),
        )
        for selection, extra, code in cases:
            with self.subTest(code=code, selection=selection):
                before = len(self.calls)
                result = self.execute(conversation_id=None, **selection, **extra)
                self.assertEqual(len(self.calls), before)
                self.assertEqual((result["type"], result["error"]["code"]), ("run.failed", code))

    def test_selector_without_a_policy_is_refused(self):
        result = self.execute(conversation_id=None, policy=None, profile="quick")
        self.assertEqual(result["error"]["code"], "invalid_configuration")
        self.assertEqual(self.calls, [])
        # Plain requests keep working without a policy, as before.
        self.assertEqual(self.execute(conversation_id=None, policy=None)["type"], "run.completed")

    def test_failures_carry_no_secrets(self):
        os.environ.update(AGENT_PROVIDER_URL="http://" + SECRET + ".invalid", AGENT_PROVIDER_MODEL="m")
        result = self.execute(conversation_id=None, account="work")
        self.assertEqual(result["error"]["code"], "selector_conflict")
        del os.environ["AGENT_PROVIDER_MODEL"]
        result = self.execute(conversation_id=None, profile="quick")
        self.assertEqual(result["error"]["code"], "service_misconfigured")
        self.assertEqual(self.calls, [])
        self.assertNotIn(SECRET, json.dumps(self.events))


if __name__ == "__main__":
    unittest.main()
