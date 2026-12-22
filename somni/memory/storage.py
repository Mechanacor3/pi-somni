"""The store itself: create, lock, load, verify, hash chains, segments, transactions and commits."""

import fcntl
import os
import pathlib
import re
import stat
import tempfile
from copy import deepcopy
from dataclasses import dataclass
from time import monotonic

from .constants import (
    AMNESIA_READY, FILES, FINGERPRINT_BYTES, LIMIT_KEYS, LOG_STATE, MAX_CLAIMS, MAX_DREAM_PASSES, MAX_LOG_BYTES,
    MAX_RECORD_BYTES, MAX_TRANSCRIPT_RECORDS, SAFE_ID, SCHEMA, SEGMENTED_LOGS, SEGMENT_BYTES, SEGMENT_DIR,
    STORE_DIR, VERIFIED_FILES, VERIFY_AFTER_ACCESSES, VERIFY_AFTER_SECONDS, ZERO_HASH,
)
from .errors import SomniError, StoreDamage
from .files import (
    _append_encoded, _atomic_json, _no_symlink, _preflight_append, _read_json, _read_log, _read_regular,
    _seeded_only, _sync_directory,
)
from .hashing import _record_hash, sha
from .siblings import _amnesia_module


@dataclass
class _VerifiedStore:
    files: dict
    checked_at: float
    accesses: int = 0


def _validate_limits(limits):
    if not isinstance(limits, dict) or set(limits) - set(LIMIT_KEYS):
        raise SomniError(f"limits may only set {sorted(LIMIT_KEYS)}")
    for key, value in limits.items():
        if type(value) is not int or not 1 <= value <= LIMIT_KEYS[key]:
            raise SomniError(f"limit {key} must be an integer in 1..{LIMIT_KEYS[key]}")
    return dict(sorted(limits.items()))


def _safe_id(value, label):
    if not isinstance(value, str) or not SAFE_ID.fullmatch(value):
        raise SomniError(f"invalid {label}")
    return value


class Storage:
    def __init__(self, workspace, subject_id, *, scheduled_verification=False):
        raw = pathlib.Path(workspace)
        _no_symlink(raw)
        self.workspace = raw.resolve(strict=True)
        self.store = self.workspace / STORE_DIR
        _no_symlink(self.store)
        self.subject_id = _safe_id(subject_id, "subject id")
        self._scheduled_verification = scheduled_verification
        self._verified = None

    @classmethod
    def create(cls, workspace, subject_id, lineage_id, attempt_id, limits=None):
        memory = cls(workspace, subject_id)
        limits = _validate_limits(limits) if limits else None
        if _seeded_only(memory.store):
            pass  # a human seeded action word files before the first session
        elif memory.store.exists() or os.path.lexists(memory.store):
            raise SomniError(f"create-only store already exists: {memory.store}")
        else:
            memory.store.mkdir(mode=0o700)
        manifest = {
            "schema": SCHEMA,
            "condition": "somni-v1",
            "subject_id": _safe_id(subject_id, "subject id"),
            "lineage_id": _safe_id(lineage_id, "lineage id"),
            "attempt_id": _safe_id(attempt_id, "attempt id"),
        }
        if limits:
            manifest["limits"] = limits
        state = {
            "schema": SCHEMA, "phase": "closed", "transcript_count": 0,
            "transcript_head": ZERO_HASH, "note_events": 0, "notes_head": ZERO_HASH,
            "next_claim": 1, "dream_count": 0, "dreams_head": ZERO_HASH,
        }
        _atomic_json(memory.store / "manifest.json", manifest, create=True)
        _atomic_json(memory.store / "state.json", state, create=True)
        for name in ("transcript.jsonl", "notes.jsonl", "dreams.jsonl", "memory.lock"):
            fd = os.open(memory.store / name, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            os.close(fd)
        memory.load()
        return memory

    def _locked(self):
        class Lock:
            def __enter__(inner):
                path = self.store / "memory.lock"
                if path.is_symlink():
                    raise SomniError("unsafe store file: memory.lock is a link")
                if not path.is_file():
                    raise SomniError(f"{self.store} has no memory.lock: was it copied file by file? Copy tools "
                                      "often skip empty files. Move stores with `somni snapshot` and "
                                      "`somni restore`, or create an empty memory.lock there.")
                fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | getattr(os, "O_NOFOLLOW", 0))
                try:
                    if not stat.S_ISREG(os.fstat(fd).st_mode):
                        raise SomniError("unsafe store file: memory.lock")
                    fcntl.flock(fd, fcntl.LOCK_EX)
                except (OSError, SomniError):
                    os.close(fd)
                    raise
                inner.fd = fd
                return inner

            def __exit__(inner, *_):
                fcntl.flock(inner.fd, fcntl.LOCK_UN)
                os.close(inner.fd)
        return Lock()

    def _limit(self, key):
        limits = (getattr(self, "manifest", None) or {}).get("limits") or {}
        if key in limits:
            return limits[key]
        return {"max_transcript_records": MAX_TRANSCRIPT_RECORDS, "max_claims": MAX_CLAIMS,
                "max_record_bytes": MAX_RECORD_BYTES, "max_dream_passes": MAX_DREAM_PASSES}[key]

    def load(self):
        if not self.store.is_dir():
            raise SomniError("somni memory is not initialized")
        _no_symlink(self.store)
        with self._locked():
            return self._load_locked()

    def _fingerprints(self, names):
        _no_symlink(self.store)
        files = {}
        for name in names:
            try:
                info = (self.store / name).lstat()
            except FileNotFoundError:
                files[name] = None
            else:
                # Two same-size writes in one filesystem tick can have identical metadata, especially
                # on tmpfs. Check short live logs by content too. Large logs still get scheduled audits.
                digest = None
                if name in LOG_STATE and stat.S_ISREG(info.st_mode) and 0 < info.st_size <= FINGERPRINT_BYTES:
                    digest = sha(_read_regular(self.store / name, FINGERPRINT_BYTES))
                files[name] = (info.st_dev, info.st_ino, info.st_mode, info.st_size, info.st_mtime_ns, info.st_ctime_ns, digest)
        return files

    def _load_locked(self, *, force=False):
        if not self._scheduled_verification:
            return self._verify_locked()
        current = self._fingerprints(VERIFIED_FILES)
        snapshot = self._verified
        if (not force and snapshot is not None and current == snapshot.files
                and snapshot.accesses < VERIFY_AFTER_ACCESSES
                and monotonic() - snapshot.checked_at < VERIFY_AFTER_SECONDS):
            snapshot.accesses += 1
            return self

        self._verified = None
        self._verify_locked()
        # Recovery can truncate logs and clear the journal. The next access takes
        # a fresh snapshot of the recovered files.
        if current[".transaction.json"] is None and current[AMNESIA_READY] is None:
            if self._fingerprints(VERIFIED_FILES) != current:
                raise SomniError("store changed during verification")
            self._verified = _VerifiedStore(current, monotonic())
        return self

    def _verify_locked(self):
        for name in FILES:
            path = self.store / name
            if not os.path.lexists(path) or path.is_symlink() or not path.is_file():
                raise SomniError(f"missing or unsafe store file: {name}")
        manifest = _read_json(self.store / "manifest.json")
        if manifest.get("schema") != SCHEMA or manifest.get("subject_id") != self.subject_id:
            raise SomniError("subject identity does not match this memory store")
        _validate_limits(manifest.get("limits") or {})
        self.manifest = manifest
        if os.path.lexists(self.store / AMNESIA_READY):
            self.__dict__.pop("_segment_cache", None)
            self._image_store_bytes = None
            _amnesia_module().finish(self.store)  # erasing was interrupted after it was decided
        state = _read_json(self.store / "state.json")
        journal = self.store / ".transaction.json"
        if os.path.lexists(journal):
            self._recover_transaction(journal, state)
        transcript = self._read_chain("transcript.jsonl", state)
        notes = self._read_chain("notes.jsonl", state)
        dreams = self._read_chain("dreams.jsonl", state)
        self._check_chain(transcript, "transcript", state["transcript_count"], state["transcript_head"])
        self._check_chain(notes, "notes", state["note_events"], state["notes_head"])
        self._check_chain(dreams, "dreams", state["dream_count"], state["dreams_head"])
        self._check_forgotten(transcript, dreams)
        wiki_path = self.store / "wiki.jsonl"
        wiki = _read_log(wiki_path) if os.path.lexists(wiki_path) else []
        self._check_chain(wiki, "wiki", state.get("wiki_events", 0), state.get("wiki_head", ZERO_HASH))
        diary_path = self.store / "journal.jsonl"
        diary = _read_log(diary_path) if os.path.lexists(diary_path) else []
        self._check_chain(diary, "journal", state.get("journal_events", 0), state.get("journal_head", ZERO_HASH))
        records = {record["id"]: record for record in transcript}
        claims = self._replay_notes(notes, records, self._limit("max_claims"))
        expected_next = max([int(key[1:]) for key in claims] + [0]) + 1
        if state.get("next_claim") != expected_next or state.get("phase") not in {"open", "closed"}:
            raise SomniError("state counters are inconsistent")
        self.manifest, self.state = manifest, state
        self.transcript, self.note_log, self.dreams, self.claims = transcript, notes, dreams, claims
        self._records_by_id = records
        self._image_store_bytes = None
        self.wiki_log = wiki
        self.pages = self._replay_wiki(wiki, claims)
        self.journal_log = diary
        self.journal = self._replay_journal(diary, records)
        if os.path.lexists(journal):
            self._clear_transaction(journal)
        return self

    # --- Segments: long logs are sealed into immutable, hash-checked files; the chain runs across them. ---

    def _segments(self, name, state=None):
        segments = ((state or self.state).get("segments") or {}).get(name, [])
        if not isinstance(segments, list):
            raise SomniError("invalid segment list in state")
        return segments

    def _sealed_records(self, name, state):
        cache = self.__dict__.setdefault("_segment_cache", {})
        records = []
        for segment in self._segments(name, state):
            if not (isinstance(segment, dict) and isinstance(segment.get("file"), str)
                    and re.fullmatch(r"[a-z]+-[0-9]{6}\.jsonl", segment["file"])):
                raise SomniError("invalid segment entry in state")
            path = self.store / SEGMENT_DIR / segment["file"]
            _no_symlink(path)
            try:
                info = path.lstat()
            except FileNotFoundError:
                raise SomniError(f"missing sealed segment {segment['file']}") from None
            key = (segment["file"], info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns, segment["sha256"])
            if cache.get(segment["file"], (None,))[0] != key:
                data = _read_regular(path, MAX_LOG_BYTES)
                if sha(data) != segment["sha256"]:
                    raise SomniError(f"sealed segment {segment['file']} does not match its recorded hash")
                part = _read_log(path)
                if len(part) != segment["count"] or (part and _record_hash(part[-1]) != segment["head"]):
                    raise SomniError(f"sealed segment {segment['file']} does not match state")
                cache[segment["file"]] = (key, part)
            records.extend(cache[segment["file"]][1])
        return records

    def _read_chain(self, name, state):
        sealed = self._sealed_records(name, state)
        live_path = self.store / name
        live = _read_log(live_path)
        segments = self._segments(name, state)
        count_key, _ = LOG_STATE[name]
        if segments and len(sealed) == state[count_key] and live and len(live) == segments[-1]["count"] \
                and sha(_read_regular(live_path, MAX_LOG_BYTES)) == segments[-1]["sha256"]:
            # A seal was interrupted after state recorded the segment: finish truncating the live log.
            fd = os.open(live_path, os.O_WRONLY | getattr(os, "O_NOFOLLOW", 0))
            try:
                os.ftruncate(fd, 0)
                os.fsync(fd)
            finally:
                os.close(fd)
            live = []
        return sealed + live

    def _seal(self, name):
        """Move the live log into segments/ and start an empty live log, without breaking the chain."""
        live_path = self.store / name
        data = _read_regular(live_path, MAX_LOG_BYTES)
        if not data:
            return
        folder = self.store / SEGMENT_DIR
        _no_symlink(folder)
        folder.mkdir(mode=0o700, exist_ok=True)
        segments = self._segments(name)
        count_key, head_key = LOG_STATE[name]
        file = self._next_segment_file(name)
        fd, temporary = tempfile.mkstemp(prefix=".tmp-", dir=folder)
        try:
            with os.fdopen(fd, "wb") as handle:
                handle.write(data)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temporary, folder / file)
        finally:
            if os.path.exists(temporary):
                os.unlink(temporary)
        _sync_directory(folder)
        snapshot, self._verified = self._verified, None
        live_count = self.state[count_key] - sum(segment["count"] for segment in segments)
        state = deepcopy(self.state)
        state.setdefault("segments", {}).setdefault(name, []).append(
            {"file": file, "count": live_count, "head": self.state[head_key], "sha256": sha(data)})
        self.state = state
        self._save_state()
        fd = os.open(live_path, os.O_WRONLY | getattr(os, "O_NOFOLLOW", 0))
        try:
            os.ftruncate(fd, 0)
            os.fsync(fd)
        finally:
            os.close(fd)
        self._accept_local_write(snapshot, ("state.json", name))

    def _next_segment_file(self, name, taken=()):
        prefix = name.split(".")[0]
        folder = self.store / SEGMENT_DIR
        names = [*(segment["file"] for segment in self._segments(name)), *taken,
                 *(os.listdir(folder) if folder.is_dir() else [])]
        numbers = [int(match[1]) for file in names if (match := re.fullmatch(rf"{prefix}-([0-9]{{6}})\.jsonl", file))]
        return f"{prefix}-{max(numbers, default=0) + 1:06d}.jsonl"

    def _recover_transaction(self, journal, state):
        pending = _read_json(journal)
        if not isinstance(pending, dict) or set(pending) != {"before", "after", "offsets"}:
            raise SomniError("invalid memory transaction")
        offsets = pending["offsets"]
        if not isinstance(offsets, dict) or not offsets or any(
            name not in LOG_STATE or type(size) is not int or not 0 <= size <= MAX_LOG_BYTES
            for name, size in offsets.items()
        ):
            raise SomniError("invalid memory transaction offsets")
        if state == pending["after"]:
            return  # state commit succeeded; load verifies the new logs before cleanup
        if state != pending["before"]:
            raise SomniError("memory transaction does not match state")
        # Verify all committed prefixes before removing any interrupted append.
        for name, size in offsets.items():
            count, head = LOG_STATE[name]
            prefix = self._sealed_records(name, state) + _read_log(self.store / name, size)
            self._check_chain(prefix, name, state.get(count, 0), state.get(head, ZERO_HASH))
        for name, size in offsets.items():
            fd = os.open(self.store / name, os.O_WRONLY | getattr(os, "O_NOFOLLOW", 0))
            try:
                os.ftruncate(fd, size)
                os.fsync(fd)
            finally:
                os.close(fd)

    def _clear_transaction(self, journal):
        journal.unlink()
        _sync_directory(self.store)

    @staticmethod
    def _check_chain(records, label, count, head):
        if len(records) != count:
            raise StoreDamage(f"{label} length does not match state")
        previous = ZERO_HASH
        for index, record in enumerate(records, 1):
            if record.get("seq") != index or record.get("prev_sha256") != previous:
                raise StoreDamage(f"broken {label} chain at record {index}")
            previous = _record_hash(record)
        if previous != head:
            raise StoreDamage(f"{label} head does not match state")

    def _save_state(self):
        _atomic_json(self.store / "state.json", self.state)

    def _accept_local_write(self, snapshot, names):
        if snapshot is not None:
            snapshot.files.update(self._fingerprints(names))
            self._verified = snapshot

    def _commit_logs(self, entries, next_state):
        for name, values in entries.items():
            if name in SEGMENTED_LOGS and (self.store / name).stat().st_size + sum(map(len, values)) > SEGMENT_BYTES:
                self._seal(name)
                next_state = {**next_state, "segments": self.state["segments"]}
        journal = self.store / ".transaction.json"
        offsets = {name: _preflight_append(self.store / name, values) for name, values in entries.items()}
        snapshot, self._verified = self._verified, None
        _atomic_json(journal, {"before": self.state, "after": next_state, "offsets": offsets})
        for name, values in entries.items():
            _append_encoded(self.store / name, b"".join(values))
        self.state = next_state
        self._save_state()
        self._clear_transaction(journal)
        self._accept_local_write(snapshot, ("state.json", *entries))

    def set_phase(self, phase, *, allow_same=False):
        if not isinstance(phase, str) or phase not in {"open", "closed"}:
            raise SomniError("phase must be open or closed")
        with self._locked():
            self._load_locked()
            if self.state["phase"] == phase:
                if allow_same:
                    return
                raise SomniError(f"session is already {phase}")
            snapshot, self._verified = self._verified, None
            self.state["phase"] = phase
            self._save_state()
            self._accept_local_write(snapshot, ("state.json",))
