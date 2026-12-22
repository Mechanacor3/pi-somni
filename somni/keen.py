#!/usr/bin/env python3
"""Keen Mind: exact recall beside Somni's forgetting. Off unless ``keen_mind.enabled`` is set.

Somni forgets on purpose: after ``forget.after_days`` an old record becomes a stub that keeps its start, the quotes claims
cite and the hash of the original. Keen Mind keeps the original words in an archive beside the store, so a stub can be
opened again on request. It changes nothing about what Somni remembers or forgets.

**What goes in.** A sync copies records a night dream has reviewed (so the privacy verdicts exist) that are still whole and
that dreams didn't leave out as sensitive. A record left out joins once the user allows it (a re-dream lets it in), and one
left out later is dropped. Records are archived as Somni stored them, secrets masked per ``privacy.secrets``.

**What goes out.** Amnesia drops the records it erases in the same command (``drop``). A sync also drops what the store no
longer holds whole: erased records, entries gone from it, and, with ``keen_mind.keep_days``, archived originals older than
that. The database uses ``secure_delete`` and no write-ahead log, and is vacuumed after a drop, so erased text doesn't stay
in free pages.

**Identity.** Rows are keyed by Somni's entry ID (``store._entry_identity``), which a record keeps when it is forgotten and
when amnesia rewrites the logs, and they hold the SHA-256 of the original, which a forgotten record's stub names.

Stdlib only. CLI: ``somni keen sync | stats | get ID | search QUERY | erase``.
"""
from __future__ import annotations

import contextlib
import datetime as dt
import os
import pathlib
import re
import sqlite3

from somni import store as S
from somni.memory.errors import ArchiveError

DIR = "keen-mind"
DB = "archive.sqlite"
MAX_TEXT_CHARS = 4000  # what one recall returns of a record; the archive keeps it whole
SCHEMA = """
CREATE TABLE IF NOT EXISTS records (
    entry_id TEXT PRIMARY KEY, id TEXT NOT NULL, seq INTEGER NOT NULL, at TEXT, source TEXT, sha256 TEXT NOT NULL,
    text TEXT NOT NULL, archived_at TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS records_seq ON records(seq);
CREATE VIRTUAL TABLE IF NOT EXISTS words USING fts5(entry_id UNINDEXED, text, tokenize='unicode61');
"""


class KeenError(S.SomniError):
    pass


def enabled(env=None):
    return (env if env is not None else os.environ).get("SOMNI_KEEN_MIND", "0").strip().lower() in ("1", "true", "yes", "on")


def archive_path(workspace):
    return pathlib.Path(workspace) / DIR / DB


def _now():
    return dt.datetime.now(dt.timezone.utc)


@contextlib.contextmanager
def archive(workspace, create=True):
    """The archive of the store at ``workspace``, closed again at the end; None when there is none and ``create`` is False.
    Whatever goes wrong with the database, here or in the block, is raised as an ArchiveError that says what to do."""
    path = archive_path(workspace)
    db = None
    try:
        if not path.exists():
            if not create:
                yield None
                return
            path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            os.close(os.open(path, os.O_CREAT | os.O_WRONLY, 0o600))
        db = sqlite3.connect(path, timeout=30)
        db.execute("PRAGMA secure_delete=ON")
        db.execute("PRAGMA journal_mode=DELETE")  # no WAL file to hold erased text
        db.executescript(SCHEMA)
        yield db
    except sqlite3.OperationalError as exc:  # locked, a full disk, no FTS5 in this Python
        raise ArchiveError(f"Keen Mind's archive {path} can't be used right now: {exc}") from exc
    except sqlite3.Error as exc:
        raise ArchiveError(f"Keen Mind's archive {path} is damaged: {exc}. `somni keen erase` deletes it and the next sync "
                           "starts a new one from the records Somni still holds whole; the original words of forgotten "
                           "records were only in the old one") from exc
    finally:
        if db is not None:
            db.close()


def _reviewed(memory):
    """How far night dreams have reviewed the transcript: records up to here have their privacy verdicts."""
    nights = [d["transcript_count"] for d in memory.dreams
              if not d.get("live") and d.get("author", "dream") == "dream" and not d.get("redreamed")]
    return max(nights, default=0)


def _wanted(memory):
    """{entry ID: record} for every record the archive should hold now, and the entry IDs it must not."""
    skipped = set(memory.skips())
    bound = _reviewed(memory)
    keep, drop = {}, set()
    for record in memory.transcript:
        identity = S._entry_identity(record)
        if identity is None:
            continue
        if S._is_erased(record) or record["id"] in skipped:
            drop.add(identity)
        elif "forgotten" not in record and record["seq"] <= bound:
            keep[identity] = record
    return keep, drop


def _delete(db, identities):
    identities = list(identities)
    for start in range(0, len(identities), 500):
        chunk = identities[start:start + 500]
        marks = ",".join("?" * len(chunk))
        db.execute(f"DELETE FROM records WHERE entry_id IN ({marks})", chunk)
        db.execute(f"DELETE FROM words WHERE entry_id IN ({marks})", chunk)


def _compact(db):
    """After a delete: merge the search index's segments (a deleted row's words can linger in old ones) and vacuum."""
    db.execute("INSERT INTO words(words) VALUES ('optimize')")
    db.commit()
    db.execute("VACUUM")


def sync(memory, keep_days=0, now=None):
    """Bring the archive of ``memory``'s store up to date. Returns {"added", "dropped", "held"}."""
    memory.load()
    keep, drop = _wanted(memory)
    present = {identity for identity in (S._entry_identity(r) for r in memory.transcript) if identity}
    with archive(memory.workspace) as db:
        held = {row[0] for row in db.execute("SELECT entry_id FROM records")}
        gone = (held & drop) | (held - present)
        cutoff = None
        if keep_days and keep_days > 0:
            cutoff = S._stamp((now or _now()) - dt.timedelta(days=keep_days))
            gone |= {row[0] for row in db.execute("SELECT entry_id FROM records WHERE at IS NOT NULL AND at < ?", (cutoff,))}
        stamp = S._stamp(now or _now())
        added = 0
        with db:
            _delete(db, gone)
            for identity, record in keep.items():
                if identity in held or identity in gone or cutoff and record.get("at") and record["at"] < cutoff:
                    continue
                db.execute("INSERT INTO records VALUES (?,?,?,?,?,?,?,?)",
                           (identity, record["id"], record["seq"], record.get("at"), record.get("source"), S.sha(record),
                            record["text"], stamp))
                db.execute("INSERT INTO words VALUES (?,?)", (identity, S.search_text(record)))
                added += 1
        if gone:
            _compact(db)
        count = db.execute("SELECT count(*) FROM records").fetchone()[0]
    return {"added": added, "dropped": len(gone), "held": count}


def drop(memory):
    """After amnesia: remove from the archive every record the store no longer holds whole. Nothing to do without one."""
    with archive(memory.workspace, create=False) as db:
        if db is None:
            return 0
        memory.load()
        _, unwanted = _wanted(memory)
        present = {identity for identity in (S._entry_identity(r) for r in memory.transcript) if identity}
        held = {row[0] for row in db.execute("SELECT entry_id FROM records")}
        gone = (held & unwanted) | (held - present)
        with db:
            _delete(db, gone)
        _compact(db)
        return len(gone)


def erase(workspace):
    """Delete the whole archive (after turning Keen Mind off). Returns whether there was one."""
    path = archive_path(workspace)
    if not path.exists():
        return False
    for leftover in (path, path.with_name(DB + "-journal")):
        if leftover.exists():
            leftover.unlink()
    try:
        path.parent.rmdir()
    except OSError:
        pass
    return True


def forget_entries(workspace, identities):
    """Amnesia: remove these entries from the archive now, before its rewrite commits. Nothing to do without an archive."""
    identities = [i for i in identities if i]
    with archive(workspace, create=False) as db:
        if db is None or not identities:
            return 0
        with db:
            _delete(db, identities)
        _compact(db)
        return len(identities)


def _row(row, forgotten):
    entry_id, ref, seq, at, source, digest, text = row
    clipped = text if len(text) <= MAX_TEXT_CHARS else text[:MAX_TEXT_CHARS] + " [truncated]"
    return {"id": ref, "seq": seq, "at": at, "source": source, "sha256": digest, "text": clipped,
            "forgotten_by_somni": forgotten}


def get(memory, ref, around=0):
    """The original words of record ``ref`` (and ``around`` records either side), from the store while it holds them
    whole, else from the archive. A record neither has whole is listed with its stub and ``"original": false``."""
    memory.load()
    record = memory._records_by_id.get(ref)
    if record is None:
        raise KeenError(f"no record {ref}")
    if type(around) is not int or not 0 <= around <= 5:
        raise KeenError("around must be 0-5")
    with archive(memory.workspace, create=False) as db:
        out = []
        for seq in range(max(1, record["seq"] - around), min(len(memory.transcript), record["seq"] + around) + 1):
            current = memory.transcript[seq - 1]
            if S._is_erased(current):
                continue
            if "forgotten" not in current:
                out.append(_row((None, current["id"], seq, current.get("at"), current.get("source"), S.sha(current),
                                 current["text"]), False))
                continue
            row = db.execute("SELECT entry_id, id, seq, at, source, sha256, text FROM records WHERE entry_id = ?",
                             (S._entry_identity(current),)).fetchone() if db is not None else None
            if row is not None:  # matched by entry ID, which survives amnesia's rewrite of the hashes
                out.append(_row(row, True))
            else:
                out.append({"id": current["id"], "seq": seq, "at": current.get("at"), "source": current.get("source"),
                            "text": current["text"], "forgotten_by_somni": True, "original": False})
        return out


def _match(query):
    """An FTS5 query from free text: a quoted phrase stays a phrase; otherwise any of the words, ranked."""
    query = query.strip()
    if len(query) > 1 and query[0] == query[-1] == '"':
        phrase = query[1:-1].replace('"', " ").strip()
        return f'"{phrase}"' if phrase else None
    words = re.findall(r"\w+", query.lower())
    return " OR ".join(f'"{w}"' for w in words[:24]) or None


def search(memory, query, limit=10, since=None, until=None, source=None):
    """Ranked search of the archive: the original words of records, forgotten by Somni or not."""
    if not isinstance(query, str) or not query.strip():
        raise KeenError("query is required")
    match = _match(query[:256])
    if match is None:
        return []
    if type(limit) is not int or not 1 <= limit <= 20:
        raise KeenError("limit must be 1-20")
    memory.load()
    with archive(memory.workspace, create=False) as db:
        if db is None:
            return []
        sql = ("SELECT r.entry_id, r.id, r.seq, r.at, r.source, r.sha256, r.text FROM words w JOIN records r "
               "ON r.entry_id = w.entry_id WHERE words MATCH ?")
        params = [match]
        for clause, value in (("r.at >= ?", since), ("r.at < ?", until), ("r.source = ?", source)):
            if value:
                sql += f" AND {clause}"
                params.append(value)
        sql += " ORDER BY bm25(words), r.seq DESC LIMIT ?"
        params.append(limit)
        rows = db.execute(sql, params).fetchall()
    out = []
    for row in rows:
        current = memory._records_by_id.get(row[1])
        out.append(_row(row, bool(current and "forgotten" in current)))
    return out


def stats(memory):
    """How many records the archive holds, how many of them Somni has forgotten, and how many wait for a sync."""
    memory.load()
    keep, _ = _wanted(memory)
    with archive(memory.workspace, create=False) as db:
        if db is None:
            return {"archive": False, "held": 0, "forgotten_held": 0, "waiting": len(keep)}
        held = {row[0] for row in db.execute("SELECT entry_id FROM records")}
    forgotten = {S._entry_identity(r) for r in memory.transcript if "forgotten" in r}
    return {"archive": True, "held": len(held), "forgotten_held": len(held & forgotten), "waiting": len(set(keep) - held),
            "bytes": archive_path(memory.workspace).stat().st_size}
