# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Read one native interactive session. No vendor processes or hook changes."""

import argparse
from contextlib import closing, contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import sqlite3
import stat
import sys
from urllib.parse import quote

from h_agent_account import account_dir


ROOT_ENV = {"claude": "CLAUDE_CONFIG_DIR", "codex": "CODEX_HOME", "grok": "GROK_HOME"}
UUID = re.compile(r"[a-fA-F0-9]{8}(?:-[a-fA-F0-9]{4}){3}-[a-fA-F0-9]{12}")
LIMIT = 4 * 1024 * 1024


@dataclass
class Session:
    sid: str
    path: Path
    pid: int = 0


def _regular(path):
    if path.resolve() != path or not stat.S_ISREG(path.lstat().st_mode):
        raise ValueError("unsafe data file")
    return path


@contextmanager
def _open(path):
    fd = os.open(_regular(path), os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as f:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise ValueError("not a file")
        yield f


def _json(path):
    with _open(path) as f:
        raw = f.read(LIMIT + 1)
    if len(raw) > LIMIT:
        raise ValueError("metadata too large")
    return json.loads(raw)


def _recent(path):
    """Read only complete JSONL records, newest first, from a bounded tail."""
    with _open(path) as f:
        size = os.fstat(f.fileno()).st_size
        start = max(0, size - LIMIT - 1)
        f.seek(start)
        records = f.read(size - start).split(b"\n")
    for line in reversed(records[int(bool(start)):-1]):
        if not line:
            continue
        row = json.loads(line)
        if isinstance(row, dict):
            yield row


@contextmanager
def _db(path):
    # Use the WAL for a live DB. Avoid creating SQLite sidecars on a cold DB.
    url = _regular(path).as_uri() + "?mode=ro"
    if Path(str(path) + "-wal").exists():
        for suffix in ("-wal", "-shm"):
            _regular(Path(str(path) + suffix))
    else:
        url += "&immutable=1"
    with closing(sqlite3.connect(url, uri=True, timeout=0.1)) as db:
        db.execute("PRAGMA query_only=ON")
        db.execute("PRAGMA trusted_schema=OFF")
        yield db


def _live(pid, started=None):
    if type(pid) is not int or not 0 < pid < 2**31:
        return 0
    try:
        os.kill(pid, 0)
        if started is not None and Path("/proc/self/stat").exists():
            ticks = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[19]
            if str(started) != ticks:
                return 0
    except (OSError, IndexError):
        return 0
    return pid


def _writers():
    """Linux reports the owner of the actual lock, including idle sessions."""
    owners = {}
    try:
        with open("/proc/locks", encoding="ascii") as f:
            for line in f:
                parts = line.split()
                if parts[1:4] != ["FLOCK", "ADVISORY", "WRITE"]:
                    continue
                major, minor, inode = parts[5].split(":")
                owners[os.makedev(int(major, 16), int(minor, 16)), int(inode)] = int(parts[4])
    except OSError:
        pass
    return owners


def _writer(path, owners):
    try:
        info = _regular(path).stat()
    except FileNotFoundError:
        return 0
    return owners.get((info.st_dev, info.st_ino), 0)


def _positive(value):
    return type(value) is int and value > 0


def _sum(usage, *cache):
    values = [usage.get("input_tokens")] + [usage.get(k, 0) for k in cache]
    if all(type(n) is int and n >= 0 for n in values):
        return sum(values) or None
    return None


def _sample(count, when, *, estimated=False, step=None, window=None):
    if not _positive(count) or not isinstance(when, str):
        return None
    # Python 3.8 accepts exactly three or six fractional digits.
    when = re.sub(r"(\.\d{6})\d+", r"\1", when)
    t = datetime.fromisoformat(when.replace("Z", "+00:00"))
    if t.tzinfo is None:
        return None
    result = {"context_tokens": count, "estimated": estimated,
              "observed_at": t.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")}
    if _positive(window):
        result.update(context_window=window, context_pct=round(100 * count / window, 4))
    if type(step) is int and step >= 0:
        result["step_index"] = step
    return result


def _claude(root, cwd, target):
    active = {}
    for path in (root / "sessions").glob("[0-9]*.json"):
        try:
            row = _json(path)
        except (ValueError, OSError):
            continue
        sid = row.get("sessionId")
        if (row.get("cwd") == cwd and row.get("kind") == "interactive"
                and isinstance(sid, str) and UUID.fullmatch(sid)):
            pid = _live(row.get("pid"), row.get("procStart"))
            if pid:
                active[sid] = pid
    # Claude replaces punctuation with dashes. Check the original cwd as
    # well, since two different workspaces can have the same slug.
    slug = re.sub("[^a-zA-Z0-9]", "-", cwd) if cwd is not None else "*"
    # Avoid opening every historical transcript for a live workspace.
    selected = [target] if target else list(active) or ["*"]
    for project in (root / "projects").glob(slug[:200] + ("*" if len(slug) > 200 else "")):
        for path in (p for sid in selected for p in project.glob(sid + ".jsonl")):
            sid = path.stem
            if not UUID.fullmatch(sid) or path.is_symlink():
                continue
            if sid not in active:
                with _open(path) as f:
                    if not any((cwd is None or row.get("cwd") == cwd) and row.get("sessionId") == sid
                               for row in _header(f)):
                        continue
            yield Session(sid, path, active.pop(sid, 0))
    for sid, pid in active.items():
        yield Session(sid, root / "projects" / slug / (sid + ".jsonl"), pid)


def _header(f):
    for line in f.read(256 * 1024).split(b"\n")[:-1]:
        try:
            obj = json.loads(line)
        except ValueError:
            continue
        if isinstance(obj, dict):
            yield obj


def _claude_usage(session, cwd):
    sample = message_id = None
    for row in _recent(session.path):
        if (row.get("sessionId") != session.sid or row.get("isSidechain")
                or row.get("parent_tool_use_id") or row.get("cwd", cwd) != cwd):
            continue
        if row.get("subtype") == "compact_boundary":
            break
        if row.get("type") != "assistant" or row.get("isApiErrorMessage") or row.get("is_api_error_message"):
            continue
        msg = row.get("message") or {}
        if msg.get("model") == "<synthetic>":
            continue
        # A request can have several blocks with the same usage. Preserve
        # its first timestamp so later blocks do not look like new input.
        if message_id is not None and msg.get("id") != message_id:
            break
        message_id = msg.get("id")
        n = _sum(msg.get("usage") or {}, "cache_read_input_tokens", "cache_creation_input_tokens")
        sample = _sample(n, row.get("timestamp"))
        if not message_id or not sample:
            break
    return sample


def _codex(root, cwd, target):
    owners = _writers()
    with _db(root / "state_5.sqlite") as db:
        sql = ("SELECT id, rollout_path FROM threads WHERE source='cli' AND archived=0 "
               "AND (? IS NULL OR cwd=?) AND (? IS NULL OR id=?)")
        for sid, raw in db.execute(sql, (cwd, cwd, target, target)):
            if not UUID.fullmatch(sid):
                continue
            path = Path(raw)
            if (root / "sessions" not in path.parents or ".." in path.parts
                    or not path.name.endswith("-" + sid + ".jsonl") or not path.name.startswith("rollout-")):
                continue
            yield Session(sid, path, _writer(root / "thread-writer-locks" / (sid + ".lock"), owners))


def _codex_header(meta, sid, cwd):
    header = meta.get("payload", {})
    return (meta.get("type") == "session_meta" and header.get("id") == sid
            and header.get("source") == "cli" and (cwd is None or header.get("cwd") == cwd))


def _codex_usage(session, cwd):
    with _open(session.path) as f:
        if not _codex_header(json.loads(f.readline(LIMIT)), session.sid, cwd):
            raise ValueError("inconsistent thread index")
    for row in _recent(session.path):
        payload = row.get("payload") or {}
        if row.get("type") == "compacted":
            return None
        if row.get("type") == "token_usage_record" and payload.get("thread_id") == session.sid:
            return _sample((payload.get("usage") or {}).get("input_tokens"), row.get("timestamp"))
        if row.get("type") == "event_msg" and payload.get("type") == "token_count":
            info = payload.get("info") or {}
            last = info.get("last_token_usage") or {}
            # Cached input is a subset. A zero after compact is a reset.
            return _sample(last.get("input_tokens"), row.get("timestamp"), window=info.get("model_context_window"))


def _agy(root, cwd, target):
    owners = _writers()
    uri = Path(cwd).as_uri() if cwd is not None else None
    with _db(root / "conversation_summaries.db") as db:
        sql = ("SELECT conversation_id, workspace_uris FROM conversation_summaries "
               "WHERE coalesce(parent_conversation_id,'')='' AND (? IS NULL OR conversation_id=?)")
        for sid, raw in db.execute(sql, (target, target)):
            if not UUID.fullmatch(sid) or not raw:
                continue
            try:
                uris = json.loads(raw)
            except ValueError:
                continue
            if isinstance(uris, list) and (uri is None or uri in uris):
                path = root / "brain" / sid / ".system_generated/logs/transcript.jsonl"
                yield Session(sid, path, _writer(root / "presence" / (sid + ".lock"), owners))


def _agy_usage(session, cwd):
    for row in _recent(session.path):
        if row.get("type") == "PLANNER_RESPONSE":
            return _sample(_sum(row, "cache_read_tokens"), row.get("created_at"), step=row.get("step_index"))


def _grok(root, cwd, target):
    active = {}
    try:
        entries = _json(root / "active_sessions.json")
    except FileNotFoundError:
        entries = []
    for row in entries:
        if row.get("cwd") == cwd:
            pid = _live(row.get("pid"), row.get("pid_start"))
            if pid:
                active[row.get("session_id")] = pid
    legacy = root / "sessions"
    modern = root / "agent-host/sessions"
    selected = [target] if target else [s for s in active if isinstance(s, str) and UUID.fullmatch(s)] or ["*"]
    for parent in (legacy, modern):
        prefix = ("*/" if cwd is None else quote(cwd, safe="") + "/") if parent == legacy else ""
        for folder in (p for sid in selected for p in parent.glob(prefix + sid)):
            sid = folder.name
            if not UUID.fullmatch(sid):
                continue
            try:
                if parent == legacy:
                    data = _json(folder / "summary.json")
                    info = data["info"]
                    if (data.get("session_kind") == "headless" or info["id"] != sid
                            or (cwd is not None and info["cwd"] != cwd)
                            or folder.parent.name != quote(info["cwd"], safe="")):
                        continue
                    path = folder / "updates.jsonl"
                else:
                    meta = _json(folder / "meta.json")
                    if (meta["sessionId"] != sid or not isinstance(meta.get("workspacePaths"), list)
                            or (cwd is not None and cwd not in meta["workspacePaths"]) or meta.get("isArchived")):
                        continue
                    path = folder / "usage.json"
            except FileNotFoundError:
                continue
            yield Session(sid, path, active.pop(sid, 0))
    for sid, pid in active.items():
        if isinstance(sid, str) and UUID.fullmatch(sid):
            yield Session(sid, modern / sid / "usage.json", pid)


def _grok_usage(session, cwd):
    if session.path.name == "updates.jsonl":
        log = session.path.parents[3] / "logs/unified.jsonl"
        if not log.exists():
            return None
        for row in _recent(log):
            if row.get("sid") == session.sid and row.get("msg") == "shell.turn.inference_done":
                try:
                    signals = _json(session.path.with_name("signals.json"))
                    models = signals.get("modelsUsed", [])
                    # A session-wide value cannot disambiguate a model switch.
                    window = signals.get("contextWindowTokens") if isinstance(models, list) and len(models) <= 1 else None
                except (OSError, ValueError, AttributeError):
                    window = None
                return _sample(row["ctx"].get("prompt_tokens"), row.get("ts"), window=window)
        return None
    data = _json(session.path)
    if data["sessionId"] != session.sid or not data.get("turns"):
        return None
    last = data["turns"][-1]
    if not _positive(last.get("modelCalls")):
        return None
    try:
        reading = _grok_snapshot(session, last)
    except READ_ERRORS:
        reading = None
    if last["modelCalls"] == 1:
        return _sample(last.get("inputTokens"), last.get("endedAt"), window=reading[1] if reading else None)
    if reading:
        return _sample(reading[0], last.get("endedAt"), estimated=True, window=reading[1])


# Agent-host 2.0.25 stores the latest window reading in a protobuf snapshot.
# Decode only the length-delimited and integer fields this layout uses.
def _fields(raw):
    pos = 0

    def integer():
        nonlocal pos
        value = 0
        for shift in range(0, 70, 7):
            byte = raw[pos]
            pos += 1
            value |= (byte & 127) << shift
            if byte < 128:
                return value
        raise ValueError("invalid integer")

    while pos < len(raw):
        key = integer()
        if key < 8:
            raise ValueError("invalid field")
        if key % 8 == 0:
            val = integer()
        elif key % 8 == 2:
            size = integer()
            if size > len(raw) - pos:
                raise ValueError("truncated field")
            val = raw[pos:pos + size]
            pos += size
        else:
            raise ValueError("unexpected wire type")
        yield key >> 3, val


@contextmanager
def _grok_graph(session):
    """Read the v1 agent-host manifest and its referenced blobs in one snapshot."""
    with _db(session.path.with_name("session.sqlite")) as db:
        db.execute("BEGIN")

        def blob(ref):
            if not isinstance(ref, bytes) or len(ref) != 32:
                raise ValueError("invalid blob reference")
            row = db.execute("SELECT value FROM cursorDiskKV WHERE key=? AND length(value)<=?",
                             ("agentKv:blob:" + ref.hex(), LIMIT)).fetchone()
            if not row:
                raise ValueError("missing blob")
            return list(_fields(row[0]))

        manifest = db.execute("SELECT value FROM ItemTable WHERE key='agentHost:sessionManifest' "
                              "AND length(value)<=?", (LIMIT,)).fetchone()
        meta = json.loads(manifest[0])
        if meta["sessionId"] != session.sid or meta.get("manifestVersion") != 1:
            raise ValueError("unknown session manifest")
        yield blob(bytes.fromhex(meta["latestRootBlobIdHex"])), blob


def _grok_snapshot(session, turn):
    with _grok_graph(session) as (fields, blob):
        root = dict(fields)
        # Repeated field 8 ends with the completed turn. Never combine a
        # stale ledger with a snapshot for a different turn.
        completed = dict(_fields(dict(blob(root[8]))[1]))
        if (4 in root or not UUID.fullmatch(turn["turnId"])
                or completed[3] != turn["turnId"].encode()):
            return None
        usage = dict(_fields(dict(_fields(completed[1000]))[3]))
        if (usage[1], usage[2]) != (turn["inputTokens"], turn["outputTokens"]):
            return None
        reading = dict(_fields(root[5]))
        detail = dict(_fields(reading[3]))
        if (reading[1], reading[2]) != (detail[1], detail[2]):
            return None
        if (_positive(reading[1]) and _positive(reading[2])
                and reading[1] <= turn["totalTokens"] == usage[1] + usage[2]):
            return reading[1], reading[2]  # Includes the last call's output. An upper bound.


READERS = {"claude": (_claude, _claude_usage), "codex": (_codex, _codex_usage),
           "agy": (_agy, _agy_usage), "grok": (_grok, _grok_usage)}


READ_ERRORS = (OSError, ValueError, TypeError, KeyError, AttributeError, IndexError, OverflowError,
               RuntimeError, sqlite3.Error)


def _select(sessions, args):
    matches = [s for s in sessions if (not args.session_id or s.sid == args.session_id)
               and (args.pid is None or s.pid == args.pid)]
    live = [s for s in matches if s.pid]
    if len(live) > 1:
        return None, "ambiguous"
    if live:
        return live[0], None
    if args.session_id and len(matches) == 1:
        return matches[0], None
    # With no active writer, use the most recently updated stored session.
    available = []
    for s in matches:
        try:
            available.append((_regular(s.path).stat().st_mtime_ns, s))
        except FileNotFoundError:
            continue
    available.sort(key=lambda pair: pair[0], reverse=True)
    if not available:
        return None, "not_found"
    if len(available) > 1 and available[0][0] == available[1][0]:
        return None, "ambiguous"
    return available[0][1], None


def main(argv, *, export=False):
    action = "export" if export else "info"
    parser = argparse.ArgumentParser(prog="h-agent session " + action, allow_abbrev=False,
                                     description="Read native interactive " + ("dialogue" if export else "context")
                                     + " as JSON without launching a CLI.")
    parser.add_argument("cli", choices=READERS)
    parser.add_argument("--json", action="store_true", help="JSON is the default")
    parser.add_argument("--account", metavar="NAME", help="select a vendor login")
    parser.add_argument("--cwd", metavar="DIR", default=None if export else os.getcwd(),
                        help="filter by workspace directory")
    if export:
        parser.add_argument("session_id")
    else:
        parser.add_argument("--session-id", metavar="ID", help="select a native session by UUID")
        parser.add_argument("--pid", type=int, help="native process ID (Linux)")
    args = parser.parse_args(argv)
    if args.session_id is not None and not UUID.fullmatch(args.session_id):
        parser.error("expected a native session UUID")
    if not export and args.pid is not None and not 0 < args.pid < 2**31:
        parser.error("invalid process ID")
    cli = args.cli
    account = args.account if args.account is not None else os.environ.get("AGENT_ACCOUNT") or None
    if account == "":
        parser.error("empty account name")
    if cli == "agy" and account not in (None, "default"):
        parser.error("agy only supports the default account")
    result = dict(cli=cli, account=account or "default", session_id=None,
                  transcript_path=None, context_tokens=None, context_window=None, context_pct=None,
                  estimated=None, observed_at=None)
    try:
        cwd = str(Path(args.cwd).resolve()) if args.cwd is not None else None
        if cwd is not None and not Path(cwd).is_dir():
            parser.error("expected a workspace directory")
        if cli == "agy":
            root = Path.home() / ".gemini/antigravity-cli"
        else:
            inherited = os.environ.get(ROOT_ENV[cli])
            if inherited and account is None:
                root = Path(inherited).absolute()
                result["account"] = None
            else:
                try:
                    with account_dir(cli, account or "default", "resolve") as (root, _):
                        if inherited and Path(inherited) != root:
                            parser.error("account conflicts with inherited CLI root")
                except ValueError as exc:
                    parser.error(str(exc))
        if not root.is_dir():
            raise FileNotFoundError
        discover, read = READERS[cli]
        sessions = discover(root, cwd, args.session_id)
        if export:
            from h_agent_dialogue import dialogue
            matches = [s for s in sessions if s.sid == args.session_id]
            if len(matches) != 1:
                raise ValueError("missing or ambiguous session")
            rows = dialogue(cli, matches[0], cwd)
            print(json.dumps(rows, separators=(",", ":"), ensure_ascii=True))
            return 0
        match, reason = _select(sessions, args)
        if match:
            result["session_id"] = match.sid
            sample = read(match, cwd)
            transcript = match.path.with_name("session.sqlite") if match.path.name == "usage.json" else match.path
            if transcript.exists():
                result["transcript_path"] = str(_regular(transcript))
            if sample:
                result.update(sample)
            else:
                reason = "unavailable"
        if reason:
            result["reason"] = reason
    except FileNotFoundError:
        result["reason"] = "unavailable" if result["session_id"] else "not_found"
    except READ_ERRORS:
        result["reason"] = "unavailable"
    if export:
        print("session export: no unique readable transcript in a supported format", file=sys.stderr)
        return 1
    print(json.dumps(result, separators=(",", ":")))
    return 0
