# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Local training-format experiment. Only generated lab records can be reviewed."""

from collections import Counter
from contextlib import ExitStack, contextmanager, suppress
from dataclasses import dataclass
import errno
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import stat
import tempfile

import h_agent_context as sessions


SCHEMA = 1
POLICY = "synthetic-train-v1"
LIMIT = 1024 * 1024
LAB_PREFIX = "h-agent-dataset-"


class Denied(Exception):
    """Only fixed, non-sensitive diagnostics may cross the command boundary."""


def require(condition, message="invalid or unauthorized dataset"):
    if not condition:
        raise Denied(message)


def encode(value):
    return (json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n").encode()


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def identifier(*parts):
    return digest(encode(parts))[:32]


@dataclass(frozen=True)
class Exchange:
    origin: str
    run_id: str
    completed_at: str
    revision: str
    turns: tuple


@dataclass(frozen=True)
class Snapshot:
    scope: str
    revision: str
    exchanges: tuple
    schema: int = SCHEMA
    context_fidelity: str = "dialogue_only"


def snapshot(directory, name, scope, *, prefix=None):
    """Read under the caller's session lock. Validate the entire file even for an issued prefix."""
    revision = hashlib.sha256()
    exchanges = []
    rows = sessions._rows(directory, name + ".jsonl", set(), max_bytes=LIMIT)
    for index, (row, _, raw) in enumerate(rows):
        if prefix is not None and index >= prefix:
            continue
        revision.update(raw)
        origin = identifier(scope, row["run_id"])
        turns = tuple(dict(turn_id=identifier(origin, role), seq=index * 2 + offset, role=role,
                           blocks=[dict(block_type="text", text=row[field])])
                      for offset, (role, field) in enumerate((("user", "prompt"), ("assistant", "response"))))
        exchanges.append(Exchange(origin, row["run_id"], row["completed_at"], digest(raw), turns))
    require(exchanges and (prefix is None or len(exchanges) == prefix), "missing session rows")
    return Snapshot(scope, revision.hexdigest(), tuple(exchanges))


# This closed catalog is the PoC's safety boundary. No user-supplied data or detector
# heuristics can turn an unknown example into an eligible one.
_FIXTURES = (
    ("Convert 90 minutes to seconds.", "5,400 seconds.", "include"),
    ("Spell café in uppercase.", "CAFÉ", "include"),
    ("Repeat lab@example.invalid.", "lab@example.invalid", "redact"),
    ("Change it to area 10.", "Done.", "needs_context"),
    ('[attachment] "/synthetic/inbox" (text/plain, 5 bytes)', "Read.", "attachment"),
    ("Synthetic credential: EXAMPLE_SECRET_DO_NOT_DISPLAY", "Withheld.", "secret"),
    ("Convert 90 minutes to seconds.", "5400 s.", "include"),
)


def fixtures(scope):
    for i, (prompt, response, action) in enumerate(_FIXTURES):
        row = dict(prompt=prompt, response=response, run_id=identifier(scope, "fixture", i),
                   completed_at=f"2026-01-01T00:00:{i:02d}Z")
        yield row, action


def candidates(source):
    """Require the complete original bytes for every row, including withheld rows."""
    catalog = {digest(sessions._row_bytes(row)): action for row, action in fixtures(source.scope)}
    require(all(item.revision in catalog for item in source.exchanges), "unrecognized synthetic source")
    for item in source.exchanges:
        action = catalog[item.revision]
        messages = None
        if action in ("include", "redact"):
            messages = []
            for turn in item.turns:
                text = turn["blocks"][0]["text"]
                if action == "redact":
                    text = text.replace("lab@example.invalid", "[REDACTED]")
                messages.append(dict(role=turn["role"], content=text))
        yield item.origin, action, messages


def _identity(info):
    return [info.st_dev, info.st_ino]


def _directory(path):
    info = path.lstat()
    require(stat.S_ISDIR(info.st_mode) and info.st_uid == os.geteuid()
            and stat.S_IMODE(info.st_mode) == 0o700, "unsafe lab directory")
    return _identity(info)


def _sync(path):
    fd = os.open(path, os.O_DIRECTORY | os.O_NOFOLLOW | os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


@contextmanager
def _private(path, *, create=False):
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL if create else os.O_RDONLY
    with sessions._file(None, path, flags) as fd:
        require(stat.S_IMODE(os.fstat(fd).st_mode) == 0o600, "unsafe lab file")
        with os.fdopen(fd, "wb" if create else "rb", closefd=False) as handle:
            yield handle
            if create:
                handle.flush()
                os.fsync(fd)


def _write(path, data):
    with _private(path, create=True) as handle:
        handle.write(data)


def _read(path):
    with _private(path) as handle:
        data = handle.read(LIMIT + 1)
        require(len(data) <= LIMIT, "oversized lab file")
        return data


def _save(path, value):
    """Bind the registry to its file and lab. Publish each transaction with one rename."""
    tmp = path.with_name(".write-" + secrets.token_hex(16))
    try:
        with _private(tmp, create=True) as handle:
            # Fixed-width identity and preallocated flags keep withdrawal size non-increasing.
            raw = encode(dict(value, file_id=identifier(_identity(os.fstat(handle.fileno()))),
                              checksum=digest(encode(value))))
            require(len(raw) <= LIMIT, "lab registry full")
            handle.write(raw)
        os.replace(tmp, path)
        _sync(path.parent)
    finally:
        with suppress(FileNotFoundError):
            tmp.unlink()


def _load(path):
    value = json.loads(_read(path), object_pairs_hook=sessions._unique)
    require(value.pop("file_id") == identifier(_identity(path.lstat())), "replaced lab file")
    checksum = value.pop("checksum")
    require(checksum == digest(encode(value)), "damaged lab file")
    return value


class Lab:
    """One private disposable home, independent of HOME, XDG and the vendor CLIs."""

    @classmethod
    def create(cls):
        home = Path(tempfile.mkdtemp(prefix=LAB_PREFIX, dir="/tmp"))
        scope = secrets.token_hex(16)
        with sessions._locked("demo", home=home) as directory:
            with sessions._file(directory, "demo.jsonl", os.O_CREAT | os.O_EXCL | os.O_WRONLY) as fd:
                with os.fdopen(fd, "wb", closefd=False) as output:
                    for row, _ in fixtures(scope):
                        output.write(sessions._row_bytes(row))
                    output.flush()
                    os.fsync(fd)
            os.fsync(directory)
        state = home / ".local/state/h-agent/datasets"
        for path in (home / ".local", home / ".local/state", state.parent, state, home / "exports"):
            path.mkdir(mode=0o700)
        _write(state / "lock", b"")
        _save(state / "registry", dict(scope=scope, bindings={}, reviews={}, versions={}, stages={}, revoked={}))
        _save(home / ".synthetic", dict(scope=scope, dirs=cls._dirs(home),
                                        lock=_identity((state / "lock").lstat())))
        return cls(home)

    @staticmethod
    def _dirs(home):
        return [_directory(home / part) for part in (
            ".", ".h-agent", ".h-agent/sessions", ".local", ".local/state",
            ".local/state/h-agent", ".local/state/h-agent/datasets", "exports")]

    def __init__(self, path):
        self.home = Path(path)
        require(self.home.parent == Path("/tmp") and re.fullmatch(LAB_PREFIX + r"[a-z0-9_]{8}", self.home.name),
                "expected a generated dataset lab")
        self.state = self.home / ".local/state/h-agent/datasets"
        self.exports = self.home / "exports"
        dirs = self._dirs(self.home)
        lab = _load(self.home / ".synthetic")
        require(lab["dirs"] == dirs and re.fullmatch("[0-9a-f]{32}", lab["scope"]), "wrong lab")
        self.dirs = dirs
        self.scope = lab["scope"]
        self.lock_id = lab["lock"]

    @contextmanager
    def registry(self):
        require(self._dirs(self.home) == self.dirs, "replaced lab directory")
        with _private(self.state / "lock") as lock:
            require(_identity(os.fstat(lock.fileno())) == self.lock_id, "wrong registry lock")
            fcntl.flock(lock, fcntl.LOCK_EX)
            state = _load(self.state / "registry")
            require(state["scope"] == self.scope, "wrong registry")
            yield state

    def _commit(self, state):
        _save(self.state / "registry", state)

    def session(self, name):
        require(self._dirs(self.home) == self.dirs, "replaced lab directory")
        return sessions._locked(name, home=self.home, blocking=False)

    def enroll(self, name):
        with self.session(name) as directory:
            source = snapshot(directory, name, self.scope)
            list(candidates(source))
            generation = secrets.token_hex(16)
            with self.registry() as state:
                sessions._clear_enrollment(directory, name + ".jsonl")
                with sessions._file(directory, "." + name + ".enrollment",
                                    os.O_CREAT | os.O_WRONLY | os.O_EXCL) as fd:
                    require(os.write(fd, generation.encode()) == len(generation))
                    os.fsync(fd)
                    marker = _identity(os.fstat(fd))
                os.fsync(directory)
                state["bindings"][name] = dict(generation=generation, marker=marker,
                                                branch=secrets.token_hex(16), revision=source.revision)
                self._commit(state)

    @staticmethod
    def _binding(directory, state, name):
        binding = state["bindings"].get(name)
        require(binding, "session needs enrollment")
        with sessions._file(directory, "." + name + ".enrollment") as fd:
            require(_identity(os.fstat(fd)) == binding["marker"]
                    and os.read(fd, 33) == binding["generation"].encode(), "stale enrollment")
        return binding

    def review(self, name, purpose, decide):
        require(purpose == "train", "unsupported purpose")
        with self.session(name) as directory, self.registry() as state:
            binding = self._binding(directory, state, name)
            source = snapshot(directory, name, self.scope)
            revoked = state["revoked"]
        # Human interaction never holds the session or registry lock.
        approved = {}
        for origin, action, messages in candidates(source):
            if messages and not revoked.get(origin) and decide(messages):
                approved[origin] = digest(encode(dict(messages=messages)))
        require(approved, "no examples approved")
        with self.session(name) as directory, self.registry() as state:
            require(binding == self._binding(directory, state, name)
                    and source == snapshot(directory, name, self.scope), "stale review")
            for origin in approved:
                require(not state["revoked"].setdefault(origin, False), "withdrawn example")
            review_id = secrets.token_hex(16)
            state["reviews"][review_id] = dict(
                name=name, generation=binding["generation"], branch=binding["branch"],
                snapshot=source.revision, count=len(source.exchanges), approved=approved,
                purpose=purpose, policy=POLICY, split="train", reviewer=os.geteuid(), withdrawn=False)
            self._commit(state)
            return review_id

    def _grant(self, directory, state, review_id):
        review = state["reviews"].get(review_id)
        require(review and not review["withdrawn"], "unknown or withdrawn review")
        binding = self._binding(directory, state, review["name"])
        require(review["generation"] == binding["generation"] and review["branch"] == binding["branch"],
                "stale enrollment")
        require(review["purpose"] == review["split"] == "train" and review["policy"] == POLICY,
                "stale policy or permission")
        require(review["approved"] and not any(state["revoked"][key] for key in review["approved"]),
                "withdrawn example")
        return review

    def _selection(self, review_id, *, issued=None):
        # Resolve the source name without holding a registry lock while acquiring a session.
        with self.registry() as state:
            if issued is not None:
                version = state["versions"].get(issued)
                require(version and version["status"] == "issued" and not version["withdrawn"], "version is not issued")
                review_id = version["review"]
            review = state["reviews"].get(review_id)
            require(review, "unknown review")
        return review_id, review

    def build(self, review_id, out):
        sessions._validate_name(out)
        _, review = self._selection(review_id)
        name = review["name"]
        with self.session(name) as directory:
            with self.registry() as state:
                require(self._grant(directory, state, review_id) == review)
            source = snapshot(directory, name, self.scope)
            artifacts = render(source, review_id, review)
            with self._stage(directory, review_id, review, out, artifacts) as stage:
                self._publish(directory, source, review_id, review, stage, out, artifacts)

    @contextmanager
    def _stage(self, directory, review_id, review, out, artifacts):
        # Record the private directory and both empty file identities before writing
        # any content. A live builder owns the session lock until cleanup finishes.
        with self.registry() as state:
            require(self._grant(directory, state, review_id) == review)
            require(not any(v["status"] == "pending" for v in state["versions"].values())
                    and not any(s["out"] == out or s["review"] == review_id for s in state["stages"].values()),
                    "audit interrupted issuance first")
            require(out not in state["versions"] and not _present(self.exports / out),
                    "destination already used")
            stage = Path(tempfile.mkdtemp(dir=self.exports, prefix=".stage-"))
            ids = {"directory": _directory(stage)}
            # Release file descriptors before checking ownership on failure.
            # Opening the second file can itself exhaust the descriptor limit.
            with ExitStack() as cleanup, ExitStack() as stack:
                cleanup.callback(_remove_stage, stage, ids)
                files = {}
                for name in artifacts:
                    handle = stack.enter_context(_private(stage / name, create=True))
                    files[name] = handle
                    ids[name] = _identity(os.fstat(handle.fileno()))
                _sync(stage)
                _sync(self.exports)
                require(_stage_ids(stage) == ids, "replaced stage")
                state["stages"][stage.name] = dict(out=out, review=review_id, ids=ids)
                self._commit(state)
                cleanup.pop_all()  # Audit now owns recovery if writing fails.
                for name, handle in files.items():
                    handle.write(artifacts[name])
        try:
            yield stage
        finally:
            if _present(stage):
                with self.registry() as state:
                    if stage.name in state["stages"]:
                        self._recover_stage(state, stage.name)

    def _recover_stage(self, state, leaf):
        entry = state["stages"][leaf]
        require(re.fullmatch(r"\.stage-[a-z0-9_]{8}", leaf))
        _remove_stage(self.exports / leaf, entry["ids"])
        del state["stages"][leaf]
        self._commit(state)

    def _publish(self, directory, source, review_id, review, stage, out, artifacts):
        require(snapshot(directory, review["name"], self.scope) == source, "source changed")
        with self.registry() as state:
            require(self._grant(directory, state, review_id) == review)
            require(not any(v["status"] == "pending" for v in state["versions"].values()),
                    "audit interrupted issuance first")
            require(out not in state["versions"] and not _present(self.exports / out),
                    "destination already used")
            require(state["stages"].pop(stage.name)["ids"] == _stage_ids(stage), "replaced stage")
            version = dict(status="pending", withdrawn=False, review=review_id, stage=stage.name,
                           origins=list(review["approved"]), files=_fingerprint(stage, artifacts))
            state["versions"][out] = version
            self._commit(state)
            _rename_new(stage, self.exports / out)
            _sync(self.exports)
            version["status"] = "issued"
            self._commit(state)

    def verify(self, out):
        sessions._validate_name(out)
        review_id, review = self._selection(None, issued=out)
        with self.session(review["name"]) as directory, self.registry() as state:
            version = state["versions"][out]
            require(version["status"] == "issued" and not version["withdrawn"] and version["review"] == review_id)
            require(review == self._grant(directory, state, review_id))
            source = snapshot(directory, review["name"], self.scope, prefix=review["count"])
            artifacts = render(source, review_id, review)
            require(_fingerprint(self.exports / out, artifacts) == version["files"], "replaced export")
            return len(review["approved"])

    def withdraw(self, *, review_id=None, origin=None):
        require((review_id is None) != (origin is None))
        with self.registry() as state:
            if origin is not None:
                require(any(origin in r["approved"] for r in state["reviews"].values()), "unknown origin")
                state["revoked"][origin] = True
            else:
                require(review_id in state["reviews"], "unknown review")
                state["reviews"][review_id]["withdrawn"] = True
            affected = [entry["out"] for entry in state["stages"].values()
                        if entry["review"] == review_id or origin in state["reviews"][entry["review"]]["approved"]]
            for out, version in state["versions"].items():
                if version["review"] == review_id or origin in version["origins"]:
                    version["withdrawn"] = True
                    affected.append(out)
            self._commit(state)
            return affected

    def audit(self):
        """Reconcile interrupted and stale versions. Never promote a pending issuance."""
        with self.registry() as state:
            names = list(state["versions"])
            stages = [(leaf, entry["out"], state["reviews"][entry["review"]]["name"])
                      for leaf, entry in state["stages"].items()]
        report = {}
        for leaf, out, name in stages:
            try:
                with self.session(name), self.registry() as state:
                    if leaf in state["stages"]:
                        self._recover_stage(state, leaf)
                        report[out] = "interrupted stage reconciled"
            except BlockingIOError:
                report[out] = "busy"
            except (Denied, OSError) as exc:
                report[out] = "retry" if _retryable(exc) else "manual cleanup required"
        for out in names:
            try:
                report[out] = self._audit_version(out)
            except BlockingIOError:
                report[out] = "busy"
            except (Denied, OSError) as exc:
                report[out] = "retry" if _retryable(exc) else "manual cleanup required"
        return report

    def _audit_version(self, out):
        try:
            self.verify(out)
            return "issued"
        except (Denied, OSError) as exc:
            if _retryable(exc):
                raise

        with self.registry() as state:
            version = state["versions"][out]
            if not version["withdrawn"]:
                version["withdrawn"] = True
                self._commit(state)
            require(re.fullmatch(r"\.stage-[a-z0-9_]{8}", version["stage"]))
            result = "withdrawn"
            for leaf in (out, version["stage"]):
                path = self.exports / leaf
                try:
                    if _present(path):
                        require(_fingerprint(path) == version["files"])
                        _quarantine(path)
                except (Denied, OSError) as exc:
                    if _retryable(exc):
                        result = "retry"
                    elif result != "retry":
                        result = "withdrawn, manual cleanup required"
            if version["status"] == "pending" and result == "withdrawn":
                # A previous attempt may have moved the files but failed to sync.
                _sync(self.exports)
                version["status"] = "void"
                self._commit(state)
            return result


def _retryable(exc):
    # Missing or unsafe paths and rejected data invalidate an issuance.
    # Other OS errors provide no evidence about the approved content.
    return (isinstance(exc, OSError) and exc.errno != errno.ELOOP
            and not isinstance(exc, (sessions.InvalidSessionData, FileNotFoundError,
                                     PermissionError, NotADirectoryError, IsADirectoryError)))


def _present(path):
    """Only ENOENT on this exact path establishes absence, including during recovery."""
    try:
        os.lstat(path)
    except FileNotFoundError:
        return False
    return True


def render(source, review_id, review):
    require(source.revision == review["snapshot"] and len(source.exchanges) == review["count"],
            "stale source revision")
    rows, lines = [], []
    counts = Counter(included=0, redacted=0)
    for origin, action, messages in candidates(source):
        if not messages:
            counts[action] += 1
        elif origin not in review["approved"]:
            counts["withheld"] += 1
        else:
            raw = encode(dict(messages=messages))
            require(digest(raw) == review["approved"][origin], "changed reviewed text")
            lines.append(raw)
            rows.append(dict(row=len(lines), origin=origin, digest=digest(raw)))
            counts["included"] += 1
            if action == "redact":
                counts["redacted"] += 1
    require(len(rows) == len(review["approved"]) > 0)
    data = b"".join(lines)
    manifest = dict(schema=source.schema, policy=POLICY, transformation=1, build=1,
                    source=identifier(source.scope, review["name"]), snapshot=source.revision,
                    decision=review_id, branch=review["branch"], family=source.exchanges[0].origin,
                    fidelity=source.context_fidelity, purpose="train", split="train",
                    counts=counts, rows=rows, output_digest=digest(data))
    return {"messages.jsonl": data, "manifest.json": encode(manifest)}


def _quarantine(path):
    _rename_new(path, path.parent / (".quarantine-" + secrets.token_hex(16)))
    _sync(path.parent)


def _stage_ids(path, *, partial=False):
    ids = {"directory": _directory(path)}
    names = set(os.listdir(path))
    expected = {"messages.jsonl", "manifest.json"}
    require(names == expected or (partial and names <= expected), "unexpected dataset files")
    for name in names:
        with _private(path / name) as handle:
            ids[name] = _identity(os.fstat(handle.fileno()))
    return ids


def _remove_stage(path, expected):
    if _present(path):
        # A partial set is possible during both initialization and interrupted cleanup.
        ids = _stage_ids(path, partial=True)
        require(ids.items() <= expected.items(), "replaced stage, manual cleanup required")
        for filename in ids.keys() - {"directory"}:
            (path / filename).unlink()
        path.rmdir()
    # Retry the sync even if a previous attempt already removed the directory.
    _sync(path.parent)


def _fingerprint(path, expected=None):
    """Match both exact approved bytes and the original managed files."""
    files = {"directory": _directory(path)}
    names = {"messages.jsonl", "manifest.json"}
    require(set(os.listdir(path)) == names, "unexpected dataset files")
    for name in names:
        raw = _read(path / name)
        if expected is not None:
            require(raw == expected[name], "dataset verification failed")
        files[name] = [_identity((path / name).lstat()), digest(raw)]
    return files


def _rename_new(source, target):
    """Linux RENAME_NOREPLACE. Never fall back to an overwriting rename."""
    import ctypes
    import sys
    require(sys.platform == "linux", "publication requires Linux renameat2")
    rename = getattr(ctypes.CDLL(None, use_errno=True), "renameat2", None)
    require(rename is not None, "publication requires Linux renameat2")
    if rename(-100, os.fsencode(source), -100, os.fsencode(target), 1):
        error = ctypes.get_errno()
        raise OSError(error, os.strerror(error))
