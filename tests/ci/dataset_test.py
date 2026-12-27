# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Synthetic labs only. Exercise the real session locks, Unix processes and installed CLI."""

import errno
import fcntl
import json
import multiprocessing
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "h-app"))
import h_agent_context as sessions
import h_agent_dataset as data

DENIED = (data.Denied, OSError)
SECRET = "EXAMPLE_SECRET_DO_NOT_DISPLAY"


def generated_lab(case):
    lab = data.Lab.create()
    case.addCleanup(shutil.rmtree, lab.home)
    return lab


def fail_on_path(operation, target, error):
    original = getattr(os, operation)

    def fail(path, *args, **kwargs):
        if path == target:
            raise OSError(error, "injected recovery failure")
        return original(path, *args, **kwargs)

    return patch.object(os, operation, fail)


class DatasetTests(unittest.TestCase):
    def setUp(self):
        self.lab = generated_lab(self)
        self.folder = self.lab.home / ".h-agent/sessions"
        self.path = self.folder / "demo.jsonl"
        self.marker = self.folder / ".demo.enrollment"
        self.out = self.lab.exports / "one"

    def snapshot(self, name="demo"):
        with self.lab.session(name) as directory:
            return data.snapshot(directory, name, self.lab.scope)

    def fork(self, source, target, **kwargs):
        sessions._transfer(source, target, copy=True, home=self.lab.home,
                           turn=kwargs.get("turn"), run_id=None)

    def approve(self, name="demo"):
        self.lab.enroll(name)
        return self.lab.review(name, "train", lambda pair: True)

    def test_normalization_copy_and_busy_lock(self):
        raw = self.path.read_bytes()
        source = self.snapshot()
        self.assertEqual(source.context_fidelity, "dialogue_only")
        first, second, *_, last = source.exchanges
        self.assertEqual(first.turns[0]["blocks"], last.turns[0]["blocks"])
        self.assertNotEqual(first.origin, last.origin)
        self.assertEqual(second.turns[1]["blocks"][0]["text"], "CAFÉ")
        self.assertEqual(second.turns[1]["seq"], 3)
        self.assertEqual(self.path.read_bytes(), raw)
        self.assertFalse(self.marker.exists())
        self.fork("demo", "branch", turn=2)
        self.assertEqual(self.snapshot("branch").exchanges, (first, second))
        with self.lab.session("demo"), self.assertRaises(BlockingIOError):
            self.lab.enroll("demo")
        with self.assertRaises(FileNotFoundError):
            self.lab.enroll("missing")

    def test_no_targets_from_uncommitted_turns(self):
        raw = self.path.read_bytes()
        with patch.dict(os.environ, HOME=str(self.lab.home), _H_AGENT_SESSION_SCOPE=""):
            os.environ.pop("_H_AGENT_SESSION_SCOPE")
            for error in (RuntimeError, KeyboardInterrupt):
                with self.assertRaises(error), sessions.prepare_context("skip", session="demo"):
                    raise error
        self.assertEqual(raw, self.path.read_bytes())

    def test_reject_corruption_links_size_and_catalog_substitution(self):
        raw = self.path.read_bytes()
        first = json.loads(raw.splitlines()[0])
        for bad in (raw[:-1], raw + raw, raw + b'{}\n', b"x" * (data.LIMIT + 1),
                    raw.replace(first["run_id"].encode(), b"b" * 32),
                    raw.replace(b"5,400 seconds.", b"An edited answer."),
                    raw.replace(b"00:00:00Z", b"00:02:00Z")):
            self.path.write_bytes(bad)
            with self.assertRaises(DENIED):
                self.lab.enroll("demo")
            self.assertFalse(self.marker.exists())
        self.path.write_bytes(raw)
        self.path.chmod(0o644)
        with self.assertRaises(PermissionError):
            self.lab.enroll("demo")
        self.path.chmod(0o600)
        other = self.folder / "copy"
        os.link(self.path, other)
        with self.assertRaises(PermissionError):
            self.lab.enroll("demo")
        self.path.unlink()
        self.path.symlink_to(other)
        with self.assertRaises(OSError):
            self.lab.enroll("demo")

    def test_permissions_preview_review_race_and_conflicting_identity(self):
        with self.assertRaises(data.Denied):
            self.lab.review("demo", "train", lambda pair: True)
        self.lab.enroll("demo")
        with self.assertRaises(data.Denied):
            self.lab.review("demo", "search", lambda pair: True)
        with self.assertRaises(data.Denied):
            self.lab.review("demo", "train", lambda pair: False)
        seen = []

        def decide(pair):
            if not seen:
                # The human owns no lock. A managed deletion invalidates the pending review.
                sessions.forget_session("demo", home=self.lab.home)
            seen.append(pair)
            return True

        with self.assertRaises(DENIED):
            self.lab.review("demo", "train", decide)
        self.assertEqual(len(seen), 4)
        for hidden in (SECRET, "[attachment]", "Change it", "lab@example.invalid"):
            self.assertNotIn(hidden, str(seen))
        self.assertIn("[REDACTED]", str(seen))
        with self.lab.registry() as state:
            self.assertFalse(state["reviews"])

    def test_identical_recreation_does_not_inherit_grant(self):
        rid = self.approve()
        old = self.marker.read_bytes()
        original = self.snapshot()
        lock = self.folder / ".demo.lock"
        inode = lock.stat().st_ino
        raw = self.path.read_bytes()
        self.fork("demo", "copy")
        sessions.forget_session("demo", home=self.lab.home)
        self.fork("copy", "demo")
        self.assertEqual(self.path.read_bytes(), raw)
        self.assertEqual(self.snapshot(), original)
        self.assertEqual(lock.stat().st_ino, inode)
        self.assertFalse(self.marker.exists())
        with self.assertRaises(DENIED):
            self.lab.build(rid, "one")
        self.lab.enroll("demo")
        self.assertNotEqual(old, self.marker.read_bytes())
        with self.assertRaises(DENIED):
            self.lab.build(rid, "one")

    def test_rename_orphan_marker_first_create_and_served_deletion(self):
        rid = self.approve()
        served = sessions.ServedSessions(self.lab.home, "demo")
        stale = self.folder / ".copy.enrollment"
        stale.touch(mode=0o600)
        self.fork("demo", "copy")
        self.assertFalse(stale.exists())
        self.assertTrue(self.marker.exists())
        served.transfer("demo", "renamed", copy=False)
        served.transfer("renamed", "demo", copy=False)
        self.assertFalse(self.marker.exists())
        with self.assertRaises(DENIED):
            self.lab.build(rid, "one")
        self.lab.enroll("demo")
        served.forget("demo")
        self.assertFalse(self.marker.exists())
        self.marker.touch(mode=0o600)
        with sessions._locked("demo", home=self.lab.home) as directory:
            sessions._append(directory, "demo.jsonl", next(data.fixtures(self.lab.scope))[0])
        self.assertFalse(self.marker.exists())
        with self.assertRaises(DENIED):
            self.lab.build(rid, "one")

    def test_ordinary_lifecycle_creates_no_registry(self):
        with tempfile.TemporaryDirectory() as home:
            with sessions._locked("head", home=home) as directory:
                sessions._append(directory, "head.jsonl", next(data.fixtures("other"))[0])
            self.assertFalse((Path(home) / ".h-agent/sessions/.head.enrollment").exists())
            sessions.forget_session("head", home=home)
            self.assertFalse((Path(home) / ".local").exists())

    def test_failed_marker_sync_preserves_transcript(self):
        rid = self.approve()
        old = self.path.read_bytes()
        with patch.object(sessions.os, "fsync", side_effect=OSError), self.assertRaises(OSError):
            sessions.forget_session("demo", home=self.lab.home)
        self.assertEqual(self.path.read_bytes(), old)
        with self.assertRaises(DENIED):
            self.lab.build(rid, "one")

    def test_registry_marker_and_scope_substitutions(self):
        other = generated_lab(self)
        rid = self.approve()
        other.enroll("demo")
        with self.assertRaises(DENIED):
            other.build(rid, "one")
        with self.assertRaises(DENIED):
            other.withdraw(origin=self.snapshot().exchanges[0].origin)
        temp = self.folder / ".swap"
        shutil.copy(self.marker, temp)
        os.replace(temp, self.marker)
        with self.assertRaises(DENIED):
            self.lab.build(rid, "one")
        self.lab.enroll("demo")
        shutil.copy(other.state / "registry", self.lab.state / "registry")
        with self.assertRaises(DENIED):
            self.lab.review("demo", "train", lambda pair: True)
        with self.assertRaises(DENIED):
            data.Lab(self.folder)
        self.assertFalse(self.out.exists())

    @unittest.skipUnless(sys.platform == "linux", "publication requires Linux")
    def test_determinism_manifest_permissions_and_tampering(self):
        rid = self.approve()
        self.lab.build(rid, "one")
        self.lab.build(rid, "two")
        self.assertEqual(self.lab.verify("one"), 4)
        self.assertEqual(stat.S_IMODE(self.out.stat().st_mode), 0o700)
        for file in self.out.iterdir():
            self.assertEqual(stat.S_IMODE(file.stat().st_mode), 0o600)
            self.assertEqual(file.read_bytes(), (self.lab.exports / "two" / file.name).read_bytes())
            self.assertNotIn(SECRET, file.read_text())
        manifest = json.loads((self.out / "manifest.json").read_bytes())
        self.assertEqual(manifest["counts"], dict(included=4, redacted=1, needs_context=1, secret=1, attachment=1))
        self.assertEqual([row["row"] for row in manifest["rows"]], [1, 2, 3, 4])
        self.assertNotIn("Convert 90", (self.lab.state / "registry").read_text())
        with self.assertRaises(DENIED):
            self.lab.build(rid, "one")
        with self.assertRaises(ValueError):
            self.lab.build(rid, "../escape")
        with patch.object(data, "POLICY", "changed"), self.assertRaises(DENIED):
            self.lab.verify("one")
        with patch.object(data, "POLICY", "changed"), self.assertRaises(DENIED):
            self.lab.build(rid, "three")
        target = self.out / "messages.jsonl"
        raw = target.read_bytes()
        target.write_bytes(b"{}\n")
        with self.assertRaises(DENIED):
            self.lab.verify("one")
        target.write_bytes(raw)
        os.replace(self.lab.exports / "two/messages.jsonl", target)
        with self.assertRaises(DENIED):
            self.lab.verify("one")

    @unittest.skipUnless(sys.platform == "linux", "publication requires Linux")
    def test_issued_prefix_survives_append_new_build_needs_fresh_review(self):
        self.fork("demo", "short", turn=2)
        rid = self.approve("short")
        self.lab.build(rid, "one")
        with self.lab.session("short") as directory:
            sessions._append(directory, "short.jsonl", list(data.fixtures(self.lab.scope))[2][0])
        self.assertEqual(self.lab.verify("one"), 2)
        with self.assertRaises(DENIED):
            self.lab.build(rid, "two")
        fresh = self.lab.review("short", "train", lambda pair: True)
        self.lab.build(fresh, "two")
        self.assertEqual(self.lab.verify("two"), 3)
        sessions.forget_session("short", home=self.lab.home)
        with self.assertRaises(DENIED):
            self.lab.verify("one")
        self.assertEqual(self.lab.audit(), {"one": "withdrawn", "two": "withdrawn"})

    @unittest.skipUnless(sys.platform == "linux", "publication requires Linux")
    def test_withdraw_origin_covers_authorized_forks(self):
        self.fork("demo", "copy")
        rid = self.approve()
        self.lab.build(rid, "one")
        self.lab.build(self.approve("copy"), "two")
        origin = self.snapshot().exchanges[0].origin
        self.assertEqual(set(self.lab.withdraw(origin=origin)), {"one", "two"})
        for out in ("one", "two"):
            with self.assertRaises(DENIED):
                self.lab.verify(out)
        self.lab.build(self.approve("copy"), "three")
        self.assertEqual(self.lab.verify("three"), 3)
        self.assertEqual(self.lab.audit(), dict(one="withdrawn", two="withdrawn", three="issued"))

    def test_full_registry_does_not_leave_empty_stages(self):
        rid = self.approve()
        registry = self.lab.state / "registry"
        original = registry.read_bytes()
        with patch.object(data, "LIMIT", len(original)):
            for _ in range(2):
                with self.assertRaisesRegex(data.Denied, "lab registry full"):
                    self.lab.build(rid, "one")
                self.assertEqual(registry.read_bytes(), original)
                self.assertFalse(list(self.lab.exports.iterdir()))

    def test_partial_stage_creation_checks_ownership_on_failure(self):
        rid = self.approve()
        private = data._private

        def fail_second(path, *, create=False):
            if create and path.name == "manifest.json":
                if replace:
                    sentinel = path.with_name("messages.jsonl")
                    sentinel.unlink()
                    sentinel.touch(mode=0o600)
                    sentinel.write_text("unrelated")
                raise OSError("second file failed")
            return private(path, create=create)

        with patch.object(data, "_private", fail_second):
            replace = False
            with self.assertRaisesRegex(OSError, "second file failed"):
                self.lab.build(rid, "one")
            self.assertFalse(list(self.lab.exports.iterdir()))
            replace = True
            with self.assertRaisesRegex(data.Denied, "replaced stage"):
                self.lab.build(rid, "one")
        stage, = self.lab.exports.iterdir()
        self.assertEqual((stage / "messages.jsonl").read_text(), "unrelated")
        with self.lab.registry() as state:
            self.assertFalse(state["stages"])

    @unittest.skipUnless(sys.platform == "linux", "publication requires Linux")
    def test_inconclusive_audit_preserves_valid_version(self):
        self.lab.build(self.approve(), "one")
        registry = self.lab.state / "registry"
        original = registry.read_bytes()
        for error in (errno.EMFILE, errno.EIO):
            with patch.object(data, "_fingerprint", side_effect=OSError(error, "read failed")):
                self.assertEqual(self.lab.audit(), {"one": "retry"})
            self.assertEqual(registry.read_bytes(), original)
            self.assertEqual(self.lab.verify("one"), 4)
        self.path.chmod(0o644)
        self.assertEqual(self.lab.audit(), {"one": "withdrawn"})
        self.path.chmod(0o600)
        with self.assertRaises(DENIED):
            self.lab.verify("one")

    @unittest.skipUnless(sys.platform == "linux", "publication requires Linux")
    def test_audit_withdraws_on_confirmed_session_corruption(self):
        self.lab.build(self.approve(), "one")
        self.path.write_bytes(b"{}\n")
        self.assertEqual(self.lab.audit(), {"one": "withdrawn"})
        self.assertFalse(self.out.exists())

    def test_no_overwrite_or_unsupported_publication(self):
        rid = self.approve()
        with patch.object(sys, "platform", "unsupported"), self.assertRaises(data.Denied):
            self.lab.build(rid, "one")
        self.assertFalse(self.out.exists())
        if sys.platform == "linux":
            self.out.mkdir()
            stage = self.lab.exports / "stage"
            stage.mkdir()
            with self.assertRaises(FileExistsError):
                data._rename_new(stage, self.out)
            self.assertTrue(stage.is_dir())


@unittest.skipUnless(sys.platform == "linux", "publication requires Linux")
class ProcessTests(unittest.TestCase):
    def setUp(self):
        self.lab = generated_lab(self)
        self.lab.enroll("demo")
        self.rid = self.lab.review("demo", "train", lambda pair: True)
        self.processes = multiprocessing.get_context("fork")

    def start(self, target):
        child = self.processes.Process(target=target)
        child.start()

        def cleanup():
            if child.is_alive():
                child.kill()
            child.join(5)
            child.close()

        self.addCleanup(cleanup)
        return child

    def finished(self, child, code=0):
        child.join(10)
        self.assertEqual(child.exitcode, code)

    def test_interrupted_forget(self):
        folder = self.lab.home / ".h-agent/sessions"
        raw = (folder / "demo.jsonl").read_bytes()
        clear = sessions._clear_enrollment

        def forget():
            def stop(directory, path):
                clear(directory, path)
                os._exit(42)
            with patch.object(sessions, "_clear_enrollment", stop):
                sessions.forget_session("demo", home=self.lab.home)

        self.finished(self.start(forget), 42)
        self.assertEqual((folder / "demo.jsonl").read_bytes(), raw)
        fresh = data.Lab(self.lab.home)
        history = sessions.ServedSessions(fresh.home, "demo").history("demo", 20, None)
        self.assertEqual(len(history["exchanges"]), 7)
        with self.assertRaises(DENIED):
            fresh.build(self.rid, "one")
        self.assertFalse((folder / ".demo.enrollment").exists())

    def test_withdrawal_first(self):
        staged, resume = self.processes.Event(), self.processes.Event()
        publish = self.lab._publish

        def build():
            def pause(*args):
                staged.set()
                if not resume.wait(10):
                    raise AssertionError("withdrawal blocked on session")
                publish(*args)
            with patch.object(self.lab, "_publish", pause):
                with self.assertRaisesRegex(data.Denied, "withdrawn"):
                    self.lab.build(self.rid, "one")

        builder = self.start(build)
        self.assertTrue(staged.wait(10))
        with self.assertRaises(BlockingIOError), self.lab.session("demo"):
            pass
        self.finished(self.start(lambda: self.lab.withdraw(review_id=self.rid)))
        resume.set()
        self.finished(builder)
        with self.lab.registry() as state:
            self.assertFalse(state["versions"])
        self.assertFalse(list(self.lab.exports.iterdir()))

    def test_issuance_first(self):
        locked, resume, contended = (self.processes.Event() for _ in range(3))
        rename = data._rename_new

        def build():
            def pause(*args):
                locked.set()
                if not resume.wait(10):
                    raise AssertionError("no concurrent withdrawal")
                rename(*args)
            with patch.object(data, "_rename_new", pause):
                self.lab.build(self.rid, "one")

        def withdraw():
            # Observe the actual lock conflict before asking the writer to proceed.
            with (self.lab.state / "lock").open("rb") as handle:
                with self.assertRaises(BlockingIOError):
                    fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            contended.set()
            self.assertEqual(self.lab.withdraw(review_id=self.rid), ["one"])

        builder = self.start(build)
        self.assertTrue(locked.wait(10))
        revoker = self.start(withdraw)
        self.assertTrue(contended.wait(10))
        resume.set()
        self.finished(builder)
        self.finished(revoker)
        self.assertTrue((self.lab.exports / "one").is_dir())
        with self.assertRaises(DENIED):
            self.lab.verify("one")
        self.assertEqual(self.lab.audit(), {"one": "withdrawn"})
        self.assertFalse((self.lab.exports / "one").exists())

    def test_crash_after_stage_sync_and_audit_while_live(self):
        staged, stop = self.processes.Event(), self.processes.Event()

        def crash():
            def pause(*args):
                staged.set()
                if stop.wait(10):
                    os._exit(44)
            with patch.object(self.lab, "_publish", pause):
                self.lab.build(self.rid, "one")

        unrelated = self.lab.exports / ".stage-stranger"
        unrelated.mkdir(mode=0o700)
        sentinel = unrelated / "messages.jsonl"
        sentinel.write_text("unrelated")
        child = self.start(crash)
        self.assertTrue(staged.wait(10))
        self.assertEqual(self.lab.audit(), {"one": "busy"})
        with self.lab.registry() as state:
            path = self.lab.exports / next(iter(state["stages"]))
        self.assertTrue((path / "messages.jsonl").read_bytes())
        stop.set()
        self.finished(child, 44)
        restarted = data.Lab(self.lab.home)
        self.assertEqual(restarted.withdraw(review_id=self.rid), ["one"])
        self.assertIn("reconciled", restarted.audit()["one"])
        self.assertFalse(path.exists())
        self.assertEqual(sentinel.read_text(), "unrelated")

    def test_full_registry_preserves_withdrawal_capacity(self):
        self.lab.build(self.rid, "one")
        size = (self.lab.state / "registry").stat().st_size
        with self.lab.registry() as state:
            origins = state["versions"]["one"]["origins"]
        with patch.object(data, "LIMIT", size):
            self.assertEqual(self.lab.withdraw(review_id=self.rid), ["one"])
            for origin in origins:
                self.assertEqual(self.lab.withdraw(origin=origin), ["one"])
            with self.assertRaises(DENIED):
                self.lab.verify("one")
            self.assertEqual(self.lab.audit(), {"one": "withdrawn"})
            with self.lab.registry() as state:
                self.assertTrue(all(state["revoked"][key] for key in origins))
                self.assertTrue(state["reviews"][self.rid]["withdrawn"])

    def interrupted_stage(self):
        def crash():
            with patch.object(self.lab, "_publish", lambda *args: os._exit(44)):
                self.lab.build(self.rid, "interrupted")

        other = self.lab.review("demo", "train", lambda pair: True)
        self.lab.build(other, "other")
        self.finished(self.start(crash), 44)
        self.lab.withdraw(review_id=other)
        with self.lab.registry() as state:
            leaf, = state["stages"]
        return self.lab.exports / leaf

    def check_stage_recovery(self, stage, expected):
        self.assertEqual(self.lab.audit(), {"interrupted": expected, "other": "withdrawn"})
        self.assertFalse((self.lab.exports / "other").exists())
        self.assertTrue((stage / "messages.jsonl").read_bytes())
        with self.lab.registry() as state:
            self.assertIn(stage.name, state["stages"])

    def test_stage_stat_failure_keeps_tracking(self):
        stage = self.interrupted_stage()
        with fail_on_path("lstat", stage, errno.EIO):
            self.check_stage_recovery(stage, "retry")
        self.assertIn("reconciled", data.Lab(self.lab.home).audit()["interrupted"])
        self.assertFalse(stage.exists())

    def test_stage_list_failure_does_not_block_withdrawal(self):
        stage = self.interrupted_stage()
        with fail_on_path("listdir", stage, errno.EMFILE):
            self.check_stage_recovery(stage, "retry")
        self.assertIn("reconciled", self.lab.audit()["interrupted"])
        self.assertFalse(stage.exists())

    def test_partial_stage_removal_retries_only_remaining_file(self):
        stage = self.interrupted_stage()
        unlink = os.unlink
        removed = []

        def fail_second(path, *args, **kwargs):
            if isinstance(path, Path) and path.parent == stage:
                if removed:
                    raise OSError(errno.EIO, "second unlink failed")
                removed.append(path)
            return unlink(path, *args, **kwargs)

        with patch.object(os, "unlink", fail_second):
            self.assertEqual(self.lab.audit(), {"interrupted": "retry", "other": "withdrawn"})
        self.assertFalse((self.lab.exports / "other").exists())
        self.assertEqual(len(list(stage.iterdir())), 1)
        self.assertFalse(removed[0].exists())
        self.assertIn("reconciled", data.Lab(self.lab.home).audit()["interrupted"])
        self.assertFalse(stage.exists())

    def test_foreign_stage_file_requires_manual_cleanup(self):
        stage = self.interrupted_stage()
        sentinel = stage / "foreign"
        sentinel.write_text("unrelated")
        self.check_stage_recovery(stage, "manual cleanup required")
        self.assertEqual(sentinel.read_text(), "unrelated")
        saved = self.lab.exports / "saved"
        sentinel.rename(saved)
        self.assertIn("reconciled", self.lab.audit()["interrupted"])
        self.assertFalse(stage.exists())
        self.assertEqual(saved.read_text(), "unrelated")

    def test_withdrawn_quarantine_stat_error_is_retryable(self):
        for out in ("first", "other"):
            self.lab.build(self.rid, out)
        self.lab.withdraw(review_id=self.rid)
        first = self.lab.exports / "first"
        with fail_on_path("lstat", first, errno.EIO):
            self.assertEqual(self.lab.audit(), {"first": "retry", "other": "withdrawn"})
        self.assertTrue(first.is_dir())
        self.assertFalse((self.lab.exports / "other").exists())
        self.assertEqual(self.lab.audit()["first"], "withdrawn")
        self.assertFalse(first.exists())

    def test_descriptor_exhaustion_during_stage_creation(self):
        import resource

        def build(replace):
            private = data._private
            limits = resource.getrlimit(resource.RLIMIT_NOFILE)

            def exhaust(path, *, create=False):
                if create and path.name == "manifest.json":
                    if replace == "directory":
                        path.parent.rename(self.lab.exports / "moved")
                        path.parent.mkdir(mode=0o700)
                    if replace:
                        sentinel = path.with_name("messages.jsonl")
                        sentinel.unlink(missing_ok=True)
                        sentinel.touch(mode=0o600)
                        sentinel.write_text("unrelated")
                    # Exhaust this child's descriptors regardless of the test runner's FDs.
                    probe = os.open(os.devnull, os.O_RDONLY)
                    os.close(probe)
                    resource.setrlimit(resource.RLIMIT_NOFILE, (probe, limits[1]))
                return private(path, create=create)

            try:
                with patch.object(data, "_private", exhaust):
                    if replace:
                        with self.assertRaisesRegex(data.Denied, "replaced stage"):
                            self.lab.build(self.rid, "one")
                    else:
                        with self.assertRaises(OSError) as failure:
                            self.lab.build(self.rid, "one")
                        self.assertEqual(failure.exception.errno, errno.EMFILE)
            finally:
                resource.setrlimit(resource.RLIMIT_NOFILE, limits)

        for replace in (None, "file", "directory"):
            with self.subTest(replace=replace):
                before = set(self.lab.exports.glob(".stage-*"))
                self.finished(self.start(lambda: build(replace)))
                added = set(self.lab.exports.glob(".stage-*")) - before
                if replace:
                    stage, = added
                    self.assertEqual((stage / "messages.jsonl").read_text(), "unrelated")
                else:
                    self.assertFalse(added)

    def test_crash_before_and_after_rename(self):
        rename = data._rename_new
        for after in (False, True):
            with self.subTest(after=after):
                out = "after" if after else "before"

                def crash():
                    def stop(*args):
                        if after:
                            rename(*args)
                        os._exit(43)
                    with patch.object(data, "_rename_new", stop):
                        self.lab.build(self.rid, out)

                self.finished(self.start(crash), 43)
                lab = data.Lab(self.lab.home)
                self.assertEqual((lab.exports / out).exists(), after)
                with lab.registry() as state:
                    self.assertEqual(state["versions"][out]["status"], "pending")
                    path = lab.exports / (out if after else state["versions"][out]["stage"])
                with fail_on_path("lstat", path, errno.EIO):
                    self.assertEqual(lab.audit()[out], "retry")
                with lab.registry() as state:
                    self.assertEqual(state["versions"][out]["status"], "pending")
                self.assertTrue((path / "messages.jsonl").read_bytes())
                with self.assertRaises(DENIED):
                    lab.verify(out)
                with self.assertRaisesRegex(data.Denied, "audit"):
                    lab.build(self.rid, "retry")
                with patch.object(data, "LIMIT", (lab.state / "registry").stat().st_size):
                    self.assertEqual(lab.audit()[out], "withdrawn")
                self.assertFalse((lab.exports / out).exists())
                self.assertFalse(list(lab.exports.glob(".stage-*")))
        lab.build(self.rid, "retry")
        self.assertEqual(lab.verify("retry"), 4)


class InstalledTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.home = self.root / "ambient"
        self.home.mkdir()
        self.env = dict(PATH=os.environ["PATH"], HOME=str(self.home), XDG_STATE_HOME=str(self.home),
                        _H_AGENT_SESSION_SCOPE="forbidden")
        subprocess.run(["make", "-s", "install", "PREFIX=" + tmp.name], cwd=ROOT, env=self.env,
                       check=True, timeout=15)

    def cli(self, *args, answers="", code=0):
        result = subprocess.run([self.root / "bin/h-agent", "dataset", *args], env=self.env,
                                cwd=self.root, capture_output=True, input=answers, text=True, timeout=10)
        self.assertEqual(result.returncode, code, result.stderr)
        self.assertNotIn(SECRET, result.stderr + result.stdout)
        self.assertNotIn("lab@example.invalid", result.stderr + result.stdout)
        self.assertNotIn("Traceback", result.stderr)
        return result.stdout.strip()

    @unittest.skipUnless(sys.platform == "linux", "publication requires Linux")
    def test_busy_version_does_not_block_unrelated_withdrawal(self):
        lab = generated_lab(self)
        sessions._transfer("demo", "copy", copy=True, home=lab.home, turn=None, run_id=None)
        for name, out in (("demo", "a-valid"), ("copy", "b-withdrawn")):
            lab.enroll(name)
            rid = lab.review(name, "train", lambda pair: True)
            lab.build(rid, out)
        lab.withdraw(review_id=rid)
        with lab.session("demo"):
            report = json.loads(self.cli("audit", "--lab", lab.home))
            self.assertEqual(report, {"a-valid": "busy", "b-withdrawn": "withdrawn"})
            self.assertFalse((lab.exports / "b-withdrawn").exists())
        self.assertEqual(lab.verify("a-valid"), 4)
        self.assertEqual(lab.audit(), {"a-valid": "issued", "b-withdrawn": "withdrawn"})

    def test_missing_lab_and_ambient_home(self):
        self.cli("--help")
        self.cli("enroll", "--session", "demo", code=2)
        self.cli("review", "--lab", self.home, "--session", "demo", "--purpose", "train", code=1)
        self.assertFalse(list(self.home.iterdir()))

    @unittest.skipUnless(sys.platform == "linux", "publication requires Linux")
    def test_explicit_approval_build_verify_and_withdraw(self):
        lab = Path(self.cli("init"))
        self.addCleanup(shutil.rmtree, lab)
        args = ["--lab", lab, "--session", "demo"]
        self.cli("enroll", *args)
        self.cli("review", *args, "--purpose", "train", answers="\n", code=1)
        rid = self.cli("review", *args, "--purpose", "train", answers="y\nn\ny\n\n")
        dest = self.cli("build", "--lab", lab, "--review", rid, "--out", "demo-v1")
        self.assertEqual(Path(dest), lab / "exports/demo-v1")
        self.assertIn("verified 2", self.cli("verify", "--lab", lab, "demo-v1"))
        lines = (Path(dest) / "messages.jsonl").read_text().splitlines()
        self.assertEqual(len(lines), 2)
        self.assertIn("[REDACTED]", lines[1])
        self.assertIn("demo-v1", self.cli("withdraw", "--lab", lab, "--review", rid))
        self.cli("verify", "--lab", lab, "demo-v1", code=1)
        self.assertIn("withdrawn", self.cli("audit", "--lab", lab))
        self.assertFalse(Path(dest).exists())
        self.assertFalse(list(self.home.iterdir()))


if __name__ == "__main__":
    unittest.main()
