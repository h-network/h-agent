# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Read synthetic native records through the launcher with a disposable HOME."""
import fcntl
import json
import os
from pathlib import Path
import re
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from urllib.parse import quote

CLI = Path(__file__).resolve().parents[2] / "h-app/h-agent"
A = "12345678-1000-4000-8000-0123456789ab"
B = "fedcba98-1000-4000-8000-0123456789ab"
T = "2026-12-22T13:51:29Z"
U = "2026-12-22T13:51:30Z"


def write(path, *records):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(row) + "\n" for row in records))
    return path


def database(path, sql, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(path)
    try:
        db.execute(sql)
        db.executemany("INSERT INTO " + sql.split()[2] + " VALUES (" + ",".join("?" * len(rows[0])) + ")", rows)
        db.commit()
    finally:
        db.close()


class Info(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.work = self.home / "repo + example"
        self.work.mkdir()
        self.env = dict(PATH=str(Path(sys.executable).parent) + os.pathsep + os.defpath, LANG="C.UTF-8", HOME=tmp.name)
        self.root = self.home / "vendor"

    def info(self, cli, *args, rc=0):
        proc = subprocess.run([CLI, "session", "info", cli, *args, "--json"],
                              cwd=self.work, env=self.env, capture_output=True, text=True, timeout=5)
        self.assertEqual(proc.returncode, rc, proc.stderr)
        self.assertNotIn("PRIVATE", proc.stderr + proc.stdout)
        if not rc:
            self.assertEqual(proc.stderr, "")
            return json.loads(proc.stdout)

    def test_no_session_no_writes_or_vendor(self):
        for cli in ("claude", "codex", "grok", "agy"):
            r = self.info(cli)
            self.assertEqual(r["reason"], "not_found")
            for key in ("session_id", "context_tokens", "estimated", "observed_at"):
                self.assertIsNone(r[key])
        self.assertEqual(list(self.home.iterdir()), [self.work])
        self.assertEqual(list(self.work.iterdir()), [])

    def test_refuse_invalid_inputs(self):
        for args in [("agy", "--account", "work"), ("codex", "--account", ".."),
                     ("grok", "--pid", "0"), ("claude", "--session-id", "../secret"),
                     ("agy", "--cwd", "absent"), ("unknown",)]:
            self.info(*args, rc=2)

    def claude(self, sid=A, **values):
        entry = dict(type="assistant", cwd=str(self.work), sessionId=sid, timestamp=T,
                     message={"id": "m1", "content": "PRIVATE", "usage": {
                         "input_tokens": 2, "cache_read_input_tokens": 150,
                         "cache_creation_input_tokens": 8, "output_tokens": 5000}})
        return {**entry, **values}

    def project(self, root, sid=A):
        return root / "projects" / re.sub("[^a-zA-Z0-9]", "-", str(self.work)) / (sid + ".jsonl")

    def test_named_account_and_claude_blocks_errors_and_compaction(self):
        for part in (".config", "h-agent", "accounts", "claude", "work"):
            self.root = (self.home if part == ".config" else self.root) / part
            self.root.mkdir(mode=0o700)
        p = write(self.project(self.root), self.claude(), self.claude(timestamp=U),
                  self.claude(timestamp=U, isSidechain=True), self.claude(timestamp=U, isApiErrorMessage=True),
                  self.claude(timestamp=U, message={"model": "<synthetic>", "usage": {"input_tokens": 42}}))
        with p.open("ab") as out:
            out.write(b'{"unfinished":')
        self.assertIsNone(self.info("claude")["context_tokens"])
        r = self.info("claude", "--account", "work")
        self.assertEqual((r["session_id"], r["context_tokens"], r["observed_at"], r["estimated"]),
                         (A, 160, T, False))
        self.env["AGENT_ACCOUNT"] = "work"
        self.assertEqual(self.info("claude"), r)
        write(p, self.claude(), dict(type="system", subtype="compact_boundary", sessionId=A))
        self.assertIsNone(self.info("claude")["context_tokens"])

    def test_shared_cwd_ambiguity_and_pid(self):
        self.env["CLAUDE_CONFIG_DIR"] = str(self.root)
        for sid, pid in [(A, os.getpid()), (B, os.getppid())]:
            write(self.root / "sessions" / (str(pid) + ".json"),
                  dict(sessionId=sid, kind="interactive", pid=pid, cwd=str(self.work)))
            write(self.project(self.root, sid), self.claude(sid))
        self.assertEqual(self.info("claude")["reason"], "ambiguous")
        r = self.info("claude", "--pid", str(os.getpid()))
        self.assertIsNone(r["account"])
        self.assertEqual(r["session_id"], A)
        self.assertEqual(self.info("claude", "--session-id", B)["session_id"], B)
        self.assertIsNone(self.info("claude", "--session-id", B, "--pid", str(os.getpid()))["session_id"])
        self.assertIsNone(self.info("claude", "--cwd", str(self.home))["session_id"])

    def test_codex_active_lock_and_last_call_only(self):
        self.env["CODEX_HOME"] = str(self.root)
        paths = [self.root / "sessions/2026/12/22" / ("rollout-date-" + sid + ".jsonl") for sid in (A, B)]
        db = self.root / "state_5.sqlite"
        database(db, "CREATE TABLE threads (id, rollout_path, source, archived, cwd)",
                 [(sid, str(p), "cli", 0, str(self.work)) for sid, p in zip((A, B), paths)])
        def meta(sid):
            return dict(type="session_meta", payload=dict(source="cli", id=sid, cwd=str(self.work)))
        def event(count):
            return dict(type="event_msg", timestamp=T, payload=dict(type="token_count", info=dict(
                last_token_usage=dict(input_tokens=count, cached_input_tokens=18000, output_tokens=7),
                total_token_usage=dict(input_tokens=46000))))
        write(paths[0], meta(A), event(20000), event(26000))
        write(paths[1], meta(B), event(30000))
        os.utime(paths[0], (100, 100))
        self.assertEqual(self.info("codex")["session_id"], B)
        lock = self.root / "thread-writer-locks" / (A + ".lock")
        lock.parent.mkdir()
        if Path("/proc/locks").is_file():
            with lock.open("w") as f:
                fcntl.flock(f, fcntl.LOCK_EX)
                r = self.info("codex", "--pid", str(os.getpid()))
                self.assertEqual(self.info("codex"), r)
                self.assertEqual((r["session_id"], r["context_tokens"]), (A, 26000))
        for bad in (event(0), event(True), {"type": "compacted"}):
            write(paths[0], meta(A), event(26000), bad)
            self.assertIsNone(self.info("codex", "--session-id", A)["context_tokens"])
        write(paths[0], meta(A), event(26000),
              dict(type="token_usage_record", timestamp=U, payload=dict(
                  thread_id=A, usage=dict(input_tokens=21000, cached_input_tokens=19000))))
        self.assertEqual(self.info("codex", "--session-id", A)["context_tokens"], 21000)
        write(paths[0], meta(B), event(26000))
        self.assertIsNone(self.info("codex", "--session-id", A)["context_tokens"])

    def test_agy_steps_same_second_and_wrong_workspace(self):
        root = self.home / ".gemini/antigravity-cli"
        database(root / "conversation_summaries.db",
                 "CREATE TABLE conversation_summaries (conversation_id,workspace_uris,parent_conversation_id)",
                 [(A, json.dumps([self.work.as_uri()]), ""), (B, json.dumps([self.work.as_uri()]), A)])
        row = dict(type="PLANNER_RESPONSE", step_index=10, created_at=T, input_tokens=2,
                   cache_read_tokens=56000, output_tokens=7, content="PRIVATE")
        p = root / "brain" / A / ".system_generated/logs/transcript.jsonl"
        write(p, row, dict(row, step_index=11, input_tokens=59000, cache_read_tokens=0),
              {"type": "USER_INPUT", "created_at": U})
        r = self.info("agy")
        self.assertEqual((r["step_index"], r["context_tokens"], r["observed_at"]), (11, 59000, T))
        self.assertIsNone(self.info("agy", "--cwd", str(self.home))["session_id"])
        self.assertIsNone(self.info("agy", "--session-id", B)["session_id"])

    def test_grok_matching_inference_and_missing_log(self):
        self.env["GROK_HOME"] = str(self.root)
        folder = self.root / "sessions" / quote(str(self.work), safe="") / A
        write(folder / "summary.json", {"info": {"id": A, "cwd": str(self.work)}})
        write(folder / "updates.jsonl", {"usage": {"inputTokens": 46000}})
        self.assertIsNone(self.info("grok")["context_tokens"])
        event = dict(sid=A, ts=T, msg="shell.turn.inference_done",
                     ctx=dict(prompt_tokens=26000, cached_prompt_tokens=20000, completion_tokens=900))
        write(self.root / "logs/unified.jsonl", event, dict(event, sid=B, ts=U))
        r = self.info("grok")
        self.assertEqual((r["context_tokens"], r["observed_at"], r["estimated"]), (26000, T, False))

    def test_agent_host_ledger_and_snapshot(self):
        self.env["GROK_HOME"] = str(self.root)
        folder = self.root / "agent-host/sessions" / A
        write(folder / "meta.json", {"sessionId": A, "workspacePaths": [str(self.work)]})
        turn = dict(turnId=B, inputTokens=73, outputTokens=3, totalTokens=76, endedAt=T, modelCalls=1)
        usage = write(folder / "usage.json", dict(sessionId=A, turns=[turn]))
        self.assertEqual(self.info("grok")["context_tokens"], 73)
        turn["modelCalls"] = 2
        write(usage, dict(sessionId=A, turns=[turn]))
        self.assertIsNone(self.info("grok")["context_tokens"])
        # Synthetic v1 manifest with two matching window counts, a link
        # to the last completed turn and the same input/output ledger.
        def field(tag, data):
            return bytes([tag, len(data)]) + data
        size = bytes([8, 39, 16, 100])
        snapshot = field(42, size + field(26, size)) + field(66, b"a" * 32)
        counts = field(26, bytes([8, 73, 16, 3]))
        completed = field(10, field(26, B.encode()) + bytes([194, 62, len(counts)]) + counts)
        db = sqlite3.connect(folder / "session.sqlite")
        db.execute("CREATE TABLE ItemTable (key,value)")
        db.execute("CREATE TABLE cursorDiskKV (key,value)")
        db.execute("INSERT INTO ItemTable VALUES ('agentHost:sessionManifest',?)",
                   (json.dumps(dict(sessionId=A, manifestVersion=1, latestRootBlobIdHex="00" * 32)),))
        db.executemany("INSERT INTO cursorDiskKV VALUES (?,?)",
                       [("agentKv:blob:" + "00"*32, snapshot), ("agentKv:blob:" + "61"*32, completed)])
        db.commit()
        db.close()
        r = self.info("grok")
        self.assertEqual((r["context_tokens"], r["estimated"]), (39, True))
        write(usage, dict(sessionId=A, turns=[dict(turn, turnId=A)]))
        self.assertIsNone(self.info("grok")["context_tokens"])

    def test_refuse_symlinks_fifos_and_corruption(self):
        self.env["CLAUDE_CONFIG_DIR"] = str(self.root)
        p = self.project(self.root)
        p.parent.mkdir(parents=True)
        other = write(self.home / "outside", self.claude())
        p.symlink_to(other)
        self.assertIsNone(self.info("claude")["context_tokens"])
        p.unlink()
        os.mkfifo(p)
        self.assertIsNone(self.info("claude")["context_tokens"])
        p.unlink()
        write(p, self.claude())
        with p.open("a") as out:
            out.write("PRIVATE invalid json\n")
        self.assertEqual(self.info("claude")["reason"], "unavailable")


if __name__ == "__main__":
    unittest.main()
