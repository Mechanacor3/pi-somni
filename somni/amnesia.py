"""Amnesia: erase something from memory for good, because the user says so.

Forgetting keeps the start of an old message and the hash of the rest. Retracting keeps the claim's text in the log. This
removes the text from every log. Only a person can do it: `somni amnesia` needs a terminal, and no tool, skill or dream calls
this module.

**Why the logs are rewritten.** Each log is a chain: an entry holds the hash of the one before it. Leaving the old hash
in place of an erased entry would let anyone with a guess at a short text check it, and so would every later hash, since
each is built on the last. So the whole store gets new chains, the way `git filter-repo` rewrites a repository, and no hash
made from the erased text is left. IDs stay as they were: an erased record or claim leaves an empty entry in its place.

**One step.** The new logs are written beside the old ones and loaded as a store, which checks everything a load checks. Then one rename
decides it: before it nothing has changed, and after it any load finishes the swap (``finish``).

**Other copies.** The rewritten hashes no longer match a fork's, so a merge that involves such a store compares entries by
what they say (``same_record``, ``same_event``), and what either side erased is erased on both (see merge.py).
"""
from __future__ import annotations

import datetime as dt
import json
import os
import pathlib
import re
import secrets
import shutil
import signal

from somni import trace as T
from somni.memory.errors import SomniError

STAGE = ".amnesia"
LOGS = ("transcript.jsonl", "notes.jsonl", "dreams.jsonl", "wiki.jsonl", "journal.jsonl")
CACHES = ("dream-cache.json", "dream-failures.jsonl")
GROUPS = ("says", "built", "might")
MAX_MIGHT = 20


class AmnesiaError(SomniError):
    pass


def _S():
    from somni import store
    return store


def rewritten(memory):
    return any(dream.get("author") == "amnesia" for dream in memory.dreams)


def soft_key(ref, at):
    """Names a record of another copy without its text: for imported records, whose hash there can't be kept."""
    return _S().sha(["record", ref, at])


# --- Finding it ---

def _words(text):
    """A text's words, stemmed, without the likes of "the". Unlike search, it keeps single digits and letters: BK-2 isn't BK-1."""
    S = _S()
    return {S._stem(w) for w in re.findall(r"[^\W_]+", text.casefold()) if w not in S._STOP}


def _claim_texts(memory):
    """{claim id: everything the logs say about it}, so a word in a gist or a retraction's reason is found too.
    Not its quotes: the record they are from holds them, and a claim that cites it counts as built on it."""
    out = {}
    for event in memory.note_log:
        claim = event.get("claim")
        cid = claim["id"] if claim else event.get("claim_id")
        parts = out.setdefault(cid, [])
        if claim:
            parts += [claim["text"], claim.get("gist", ""), (event.get("check") or {}).get("reason", "")]
        parts += [event.get("reason", "")]
    return {cid: "\n".join(filter(None, parts)) for cid, parts in out.items()}


def _texts(memory):
    """{node: text} for everything that can be erased and hasn't been."""
    out = {r["id"]: r["text"] for r in memory.transcript if not _S()._is_erased(r)}
    out.update((cid, text) for cid, text in _claim_texts(memory).items() if not _S()._is_erased(memory.claims[cid]))
    out.update((f"page:{slug}", f"{slug}\n{page['title']}\n{page['body']}") for slug, page in memory.pages.items())
    out.update((f"journal:{day}", entry["body"]) for day, entry in memory.journal.items())
    out.update((f"word:{name}", _S().canonical(word)) for name, word in memory.action_words().items())
    return out


def _row(memory, node, why):
    S, described = _S(), T._describe(memory, node)
    kind, _, name = node.partition(":")
    if kind == "page":
        described["text"] = f"{memory.pages[name]['title']}: {memory.pages[name]['body']}"
    elif kind == "journal":
        described["text"] = memory.journal[name]["body"]
    elif kind == "word":
        described["text"] = memory.action_words()[name]["source"]
    if node in memory._records_by_id and memory._records_by_id[node].get("images"):
        why += f", with {len(memory._records_by_id[node]['images'])} picture(s)"
    return {"id": node, "why": why, "kind": described["kind"], "text": described["text"],
            **({"day": S._local_day(described["at"])} if described.get("at") else {}),
            **({"state": described["state"]} if described.get("state") else {})}


def find(memory, query="", *, since=None, until=None, copies=()):
    """What to erase, in three groups. ``says``: it matches the words, the days or the IDs asked for. ``built``: a memory that
    cites it. ``might``: related some other way, for the user to judge. ``copies`` are records known to hold it, such as
    the personal store's copies of erased ones."""
    S = _S()
    texts, query, graph = _texts(memory), " ".join(query.split()), T.Graph(memory, "likely")
    ids = _ids(query)
    says, partial = {ref: "a copy of it" for ref in copies if ref in texts}, {}
    if ids:
        for node in ids:
            if node not in texts:
                raise AmnesiaError(f"{node} is not in this memory, or is already erased")
            says[node] = "you named it"
            if node in memory.claims:
                for item in memory.claims[node]["evidence"]:
                    if item["ref"] in texts:
                        says.setdefault(item["ref"], f"{node} comes from it")
    elif query:
        wanted, phrase = _words(query), query.casefold()
        whole = re.compile(rf"(?<![^\W_]){re.escape(phrase)}(?![^\W_])")
        for node, text in texts.items():
            flat = " ".join(text.split()).casefold()
            held = wanted & _words(text)
            if whole.search(flat):
                says[node] = "says it"
            elif wanted and held == wanted:
                says[node] = "has all the words"
            elif phrase in flat:
                partial[node] = len(wanted)
            elif len(held) * 2 >= len(wanted) and held:
                partial[node] = len(held)
    if since or until:
        low, high = since or "0000-00-00", until or "9999-99-99"
        days = {r["id"]: S._local_day(r["at"]) for r in memory.transcript}
        inside = lambda node: low <= (days.get(node) or node.partition(":")[2]) <= high  # noqa: E731
        dated = {node for node in texts if (node in days or node.startswith("journal:")) and inside(node)}
        says = {node: why for node, why in says.items() if node in dated} if query else {node: "from those days" for node in dated}
        partial = {node: n for node, n in partial.items() if node in dated}
    pictures = {d["sha256"] for node in says if node in memory._records_by_id for d in memory._records_by_id[node].get("images", ())}
    for record in memory.transcript:
        if record["id"] not in says and pictures & {d["sha256"] for d in record.get("images", ())}:
            says[record["id"]] = "has the same picture"
    built, might = {}, {}
    if says:
        seeds = [node for node in says if node in graph.parents or node in graph.children]
        for row in T.affected(memory, seeds, "likely", graph) if seeds else ():
            if row["id"] in texts and row["id"] not in says:
                path = row["path"][-1]
                why = f"{path.get('why', 'built on')} {row['path'][-2]['id']}"
                if row["width"] == "cited":
                    built[row["id"]] = why + {"part": ", and other things", "all": ""}.get(row.get("rests"), "")
                else:
                    might[row["id"]] = why
        words = memory.action_words()
        for name in [n[5:] for n in (*says, *built) if n.startswith("word:")]:
            for other in _S()._action_module().dependencies(name, words)[1]:
                if f"word:{other}" not in says:
                    built.setdefault(f"word:{other}", f"uses {name}")
        for node in says:
            for item in memory.claims[node]["evidence"] if node in memory.claims else ():
                if item["ref"] in texts and item["ref"] not in says:
                    might.setdefault(item["ref"], f"{node} comes from it")
    for node in sorted(partial, key=partial.get, reverse=True):
        might.setdefault(node, "has some of it")
    for node, why in says.items():
        if node in memory.claims and why in ("says it", "has all the words") and not _words(query) <= _words(memory.claims[node]["text"]):
            says[node] = "a note about it says it"  # its gist, or why it was retracted or doubted
    might = [(node, why) for node, why in might.items() if node not in built and node not in says]
    return {"says": [_row(memory, n, why) for n, why in sorted(says.items())],
            "built": [_row(memory, n, why) for n, why in sorted(built.items())],
            "might": [_row(memory, n, why) for n, why in might[:MAX_MIGHT]], "more": max(0, len(might) - MAX_MIGHT)}


def copies_of(memory, origin, refs):
    """The records here that were copied from ``refs`` of the store at ``origin``."""
    refs = set(refs)
    return [r["id"] for r in memory.transcript if (r.get("imported") or {}).get("from") == origin
            and r["imported"]["ref"] in refs and not _S()._is_erased(r)]


# --- Erasing it ---

class _Rewrite:
    """The store's logs without ``nodes``, with new chains. ``moved`` maps hashes of another store's records, kept here
    with their copies, to that store's new ones."""

    def __init__(self, memory, nodes, moved=None):
        S = _S()
        self.S, self.memory = S, memory
        self.now = S._stamp(S._now())
        named = {kind: {n.partition(":")[2] for n in nodes if n.startswith(kind + ":")} for kind in ("page", "journal", "word")}
        self.pages, self.days, self.words = named["page"], named["journal"], named["word"]
        self.records = {n for n in nodes if n in memory._records_by_id}
        self.claims = {n for n in nodes if n in memory.claims}
        unknown = set(nodes) - self.records - self.claims - {f"{k}:{n}" for k, names in named.items() for n in names}
        if unknown or self.pages - set(memory.pages) or self.days - set(memory.journal) or self.words - set(memory.action_words()):
            raise AmnesiaError("something to erase is not in this memory")
        self.moved = dict(moved or {})
        self.origins = {r["imported"]["origin_id"] for r in memory.transcript if r.get("imported", {}).get("origin_id")}
        self.hashes = {}  # this store's record hashes, old to new
        self.state = {**memory.state, "phase": "closed"}
        self.transcript = self._transcript()
        self.by_id = {r["id"]: r for r in self.transcript}
        self.stubs = {str(r["seq"]): S.sha(r) for r in self.transcript if "forgotten" in r}
        self.notes = self._notes()
        self.dreams = self._dreams()
        self.wiki = self._wiki()
        self.journal = self._chain([{**e, "entry": memory.journal[e["entry"]["date"]]} for e in self._latest(
            memory.journal_log, lambda e: e["entry"]["date"]) if e["entry"]["date"] not in self.days])

    def _chain(self, events):
        head, out = self.S.ZERO_HASH, []
        for seq, event in enumerate(events, 1):
            out.append({**event, "seq": seq, "prev_sha256": head})
            head = self.S._record_hash(out[-1])
        return out

    @staticmethod
    def _latest(events, name):
        """Only the newest version of each page or entry: the old ones may say what is being erased."""
        newest = {name(e): e for e in events}
        return [e for e in events if newest[name(e)] is e]

    def _transcript(self):
        S, head, out = self.S, self.S.ZERO_HASH, []
        blank = f"{S.FORGOTTEN_PREFIX}{self.now[:10]}] {_S().ERASED_STUB}"
        for old in self.memory.transcript:
            new = {**old, "prev_sha256": head}
            if old["id"] in self.records:
                new = {key: new[key] for key in ("schema", "seq", "id", "source", "at", "prev_sha256", "imported") if key in new}
                new.update(**S._without_salt(old), text=blank, forgotten={"at": self.now, "bytes": len(blank.encode("utf-8"))})
            if "forgotten" in new:  # its link is not made from any text
                new["forgotten"] = {**new["forgotten"], "sha256": secrets.token_hex(32)}
            if "imported" in new:
                digest = new["imported"]["sha256"]
                if digest not in self.moved and new["imported"]["from"] == "merge":
                    self.moved[digest] = new["imported"].get("origin_id") or soft_key(new["imported"]["ref"], new.get("at"))
                if old["id"] in self.records:
                    self.moved.setdefault(digest, soft_key(new["imported"]["ref"], new.get("at")))
                new["imported"] = {**new["imported"], "sha256": self.moved.get(digest, digest)}
            head = S._record_hash(new)
            self.hashes[S._record_hash(old)] = head
            out.append(new)
        return out

    def _bare(self, evidence):
        """Citations without what they quoted from an erased record. (evidence, whether anything was lost)"""
        out = [{"ref": item["ref"]} if item["ref"] in self.records else item for item in evidence]
        return out, out != list(evidence)

    def _notes(self):
        S, M = self.S, self.S.SomniMemory
        claims, out, head = {}, [], S.ZERO_HASH
        limit = self.memory._limit("max_claims")

        def push(event):
            nonlocal head
            event = {**event, "seq": len(out) + 1, "prev_sha256": head}
            M._replay_note(claims, event, self.by_id, limit)
            head = S.sha(event)
            out.append(event)

        for old in self.memory.note_log:
            if old["op"] == "add":
                push(self._claim_event(old, claims))
            elif old["op"] == "retract":
                evidence, lost = self._bare(old["evidence"])
                if old["claim_id"] in self.claims:
                    push({**self._plain(old), "evidence": [{"ref": i["ref"]} for i in evidence], "reason": S.ERASED_STUB})
                else:
                    push({**old, "evidence": evidence, **({"reason": "the reason rested on something you erased"} if lost else {})})
            else:
                push(old)
        for cid in sorted(self.claims):
            if claims[cid]["state"] == "active":
                push({"schema": S.SCHEMA, "op": "retract", "at": self.now, "claim_id": cid, "reason": S.ERASED_STUB,
                      "evidence": [{"ref": i["ref"]} for i in claims[cid]["evidence"]], **S._salt()})
        self.retracted = len(out) - len(self.memory.note_log)
        return out

    @staticmethod
    def _plain(event):
        return {**{key: value for key, value in event.items() if key not in ("salt", "check", "insisted")},
                **_S()._without_salt(event)}

    def _claim_event(self, old, claims):
        S, M, claim = self.S, self.S.SomniMemory, old["claim"]
        if claim["id"] in self.claims:
            new = {"id": claim["id"], "text": f"[{self.now[:10]}] {_S().ERASED_STUB}", "status": "uncertain", "salience": 1, "links": [],
                   "evidence": [{"ref": item["ref"]} for item in claim["evidence"]],
                   **{key: claim[key] for key in ("replaces", "change") if key in claim}}
            return {**self._plain(old), "claim": {**new, **M._claim_context(new["evidence"], self.by_id)}}
        new = {key: value for key, value in claim.items() if key not in ("run_labels", "tags")}
        if "merged_from" in claim:
            new["evidence"] = M._merge_evidence(claim["merged_from"], claims)
            lost = new["evidence"] != claim["evidence"]
        else:
            new["evidence"], lost = self._bare(claim["evidence"])
        event = dict(old)
        if lost:
            proofs = ["quote" in item or "image_sha256" in item for item in new["evidence"]]
            if new["status"] == "verified" and not all(proofs):
                new["status"] = "uncertain"
                event.pop("check", None)
                if any(proofs):
                    event["check"] = {"verdict": "not_checked"}  # the next dream looks at what is left
            elif "check" in event:
                event["check"] = {"verdict": event["check"]["verdict"]}  # its reason may quote what is gone
        new.update(M._claim_context(new["evidence"], self.by_id))
        if "merged_from" in claim:
            new["provenance_sha256"] = M._merge_digest(new, self.by_id, claims)
        return {**event, "claim": new}

    def _word_event(self, event):
        """A word that stays, without the tests that replay an erased record."""
        if event.get("op") == "retire" or not self.records & set(T.REF.findall(self.S.canonical(event))):
            return event
        clean = {key: value for key, value in event.items() if key not in ("dropped_tests", "broken_dependents")}
        clean["tests"] = [case for case in event.get("tests", ()) if not self.records & set(case["refs"])]
        clean["evidence"] = [ref for ref in event.get("evidence", ()) if ref not in self.records]
        return clean

    def _dreams(self):
        S, out = self.S, []
        for old in self.memory.dreams:
            new = {**old, "transcript_head": self._head_at(old["transcript_count"])}
            if "forgot" in old:  # each stub that was written, by its new hash
                new["forgot"] = {seq: self.stubs[seq] for seq, digest in old["forgot"].items()
                                 if seq in self.stubs and digest == S.sha(self.memory.transcript[int(seq) - 1])}
            if "actions" in old:
                new["actions"] = [self._word_event(e) for e in old["actions"] if e["name"] not in self.words]
            for field in ("personal_deferred", "personal_reviewed"):
                if field in old:
                    new[field] = [ref for ref in old[field] if ref not in self.records]
            if "skipped" in old:
                new["skipped"] = [body for body in old["skipped"] if body["ref"] not in self.records]
                if len(new["skipped"]) != len(old["skipped"]):
                    new.pop("skipped_new", None)
            if "rejected" in old:  # a reason can quote the operation it refused
                new["rejected"] = [{"index": r.get("index"), "reason": "removed by amnesia"} for r in old["rejected"]]
            new.pop("image_downgrades", None)
            new.pop("proposal_sha256", None)  # passes from before 0.12: a hash of everything they wrote
            if "merge" in old:
                merge = {key: value for key, value in old["merge"].items() if key != "their_heads"}
                if merge.get("fork") and merge["fork"] not in self.origins:
                    merge["fork"] = self.moved.get(merge["fork"])
                if "conflicts" in merge:
                    merge["conflicts"] = [{**c, "detail": "both sides changed it"} for c in merge["conflicts"]
                                          if c.get("ours") not in self.claims]
                new["merge"] = merge
            out.append({key: value for key, value in new.items() if value not in ([], {}) or key == "shown"})
        reviewed = self.memory.dreams[-1]["transcript_count"] if self.memory.dreams else 0
        out.append({"schema": S.SCHEMA, "author": "amnesia", "at": self.now, "transcript_count": reviewed,
                    "transcript_head": self._head_at(reviewed), "operation_count": self.retracted, "input_bytes": 0,
                    "input_tokens_estimate": 0, "added_count": 0, "merged_count": 0, **S._salt(),
                    "erased": {"records": len(self.records), "claims": len(self.claims), "pages": len(self.pages),
                               "journal_days": len(self.days), "words": len(self.words)},
                    "forgot": {str(int(ref[1:])): self.stubs[str(int(ref[1:]))] for ref in sorted(self.records)}})
        return self._chain(out)

    def _head_at(self, count):
        return self.S._record_hash(self.transcript[count - 1]) if count else self.S.ZERO_HASH

    def _wiki(self):
        out = []
        events = [e for e in self.memory.wiki_log if e["op"] == "page" and e["page"]["slug"] in self.memory.pages]
        for event in self._latest(events, lambda e: e["page"]["slug"]):
            page = event["page"]
            if page["slug"] in self.pages:
                continue
            if self.pages & set(page["links"]):
                page = {**page, "links": [slug for slug in page["links"] if slug not in self.pages],
                        "body": self.S.WIKILINK.sub(lambda m: "(erased page)" if m[1] in self.pages else m[0], page["body"])}
            out.append({**event, "page": page})
        return self._chain(out)

    def write(self, stage):
        """Write the new logs as a store of their own under ``stage``, and load it: that checks all of it."""
        S, memory = self.S, self.memory
        store = stage / S.STORE_DIR
        (store / S.SEGMENT_DIR).mkdir(mode=0o700, parents=True)
        state = {**self.state, "segments": {}}
        keys = {name: S.LOG_STATE[name] for name in LOGS}
        for name, events in zip(LOGS, (self.transcript, self.notes, self.dreams, self.wiki, self.journal)):
            count, head = keys[name]
            if events or count in state:
                state[count], state[head] = len(events), S._record_hash(events[-1]) if events else S.ZERO_HASH
            start, taken = 0, []
            for segment in memory._segments(name):
                part = events[start:start + segment["count"]]
                data = b"".join(map(S._encode_log_record, part))
                file = memory._next_segment_file(name, taken)
                taken.append(file)
                S._write_bytes_durable(store / S.SEGMENT_DIR / file, data)
                state["segments"].setdefault(name, []).append({"file": file, "count": len(part), "head": S._record_hash(part[-1]), "sha256": S.sha(data)})
                start += len(part)
            if events or os.path.lexists(memory.store / name):
                S._write_bytes_durable(store / name, b"".join(map(S._encode_log_record, events[start:])))
        if not state["segments"]:
            del state["segments"]
        S._write_bytes_durable(store / "state.json", S.canonical(state).encode("utf-8"))
        shutil.copyfile(memory.store / "manifest.json", store / "manifest.json")
        (store / "memory.lock").touch(mode=0o600)
        S._write_bytes_durable(stage / "words.json", json.dumps(sorted(self.words)).encode("utf-8"))
        # The committed logs no longer name the discarded images. Leave their names for crash recovery.
        kept = {memory._image_path(d).name for r in self.transcript for d in r.get("images", ())}
        removed = {memory._image_path(d).name for r in memory.transcript for d in r.get("images", ())} - kept
        S._write_bytes_durable(stage / "images.json", json.dumps(sorted(removed)).encode("utf-8"))
        S.SomniMemory(stage, memory.subject_id).load()


def finish(store):
    """Put a checked rewrite in place and delete what the erased text left elsewhere. Every step can be repeated, so a load
    that finds an interrupted swap completes it. Called with the store's lock held."""
    S = _S()
    ready = store / S.AMNESIA_READY
    S._no_symlink(ready)
    new = ready / S.STORE_DIR
    (store / ".transaction.json").unlink(missing_ok=True)
    if (new / S.SEGMENT_DIR).is_dir():
        for path in sorted((new / S.SEGMENT_DIR).iterdir()):
            (store / S.SEGMENT_DIR).mkdir(mode=0o700, exist_ok=True)
            os.replace(path, store / S.SEGMENT_DIR / path.name)
    for name in (*LOGS, "state.json"):
        if (new / name).exists():
            os.replace(new / name, store / name)
    S._sync_directory(store)
    state = S._read_json(store / "state.json")
    listed = {segment["file"] for segments in (state.get("segments") or {}).values() for segment in segments}
    if (store / S.SEGMENT_DIR).is_dir():
        for path in (store / S.SEGMENT_DIR).iterdir():
            if path.name not in listed:
                path.unlink()
    for name in CACHES:
        (store / name).unlink(missing_ok=True)
    for name in ("forks", S.VAULT_DIR):  # copies of sessions; notes rendered from the old logs
        shutil.rmtree(store / name, ignore_errors=True)
    if (ready / "words.json").exists():
        for word in json.loads((ready / "words.json").read_text()):
            (store / S.ACTIONS_DIR / f"{word}.py").unlink(missing_ok=True)
    if (ready / "images.json").exists():
        folder = store / "images"
        S._no_symlink(folder)
        for name in json.loads((ready / "images.json").read_text()):
            digest, _, suffix = name.partition(".")
            if not S.SHA256.fullmatch(digest) or suffix not in S.IMAGE_SUFFIX.values():
                raise AmnesiaError("invalid image name in pending erasure")
            (folder / name).unlink(missing_ok=True)
        if folder.is_dir():
            S._sync_directory(folder)
    S._sync_directory(store)
    shutil.rmtree(ready)


def erase(memory, nodes, *, moved=None):
    """Erase ``nodes`` from ``memory``'s store for good. Returns {old record hash: new one}, for a store that holds copies."""
    S = _S()
    with memory._locked():
        memory._load_locked(force=True)
        gone = [memory._records_by_id[n] for n in nodes if n in memory._records_by_id]
        stage = memory.store / STAGE
        shutil.rmtree(stage, ignore_errors=True)
        try:
            new = _Rewrite(memory, set(nodes), moved)
            new.write(stage)
            # These vectors are rebuildable. Drop them before committing, while the old text still gives
            # us their keys. Recovery then needs neither a copy of the text nor a hash of it.
            if gone:
                _drop_search(memory, gone)
                _drop_exact(memory, gone)
            os.rename(stage, memory.store / S.AMNESIA_READY)
        except BaseException:
            shutil.rmtree(stage, ignore_errors=True)
            raise
        S._sync_directory(memory.store)
        memory._verified = None
        memory.__dict__.pop("_segment_cache", None)
        vault = (memory.store / S.VAULT_DIR).is_dir()
        memory._load_locked(force=True)  # finishes the swap
        memory._image_store_bytes = None
        if vault:
            memory.write_vault()
        if (memory.store / S.ACTIONS_DIR).is_dir():
            memory.write_action_files()
        return new.hashes


def _drop_search(memory, gone):
    E = _S()._embed_module()
    if E.settings() is not None:
        E.drop(memory, [_S().search_text(record) for record in gone], strict=True)
    else:  # a cache from when search by meaning was on: it can be built again
        for suffix in ("", "-wal", "-shm"):
            pathlib.Path(f"{memory.workspace}/embeddings.sqlite{suffix}").unlink(missing_ok=True)


def _drop_exact(memory, gone):
    """Keen Mind's archive of original words (somni/keen.py) loses these records too, before the rewrite commits."""
    from somni import keen as K
    K.forget_entries(memory.workspace, [_S()._entry_identity(record) for record in gone])


def erase_layers(memory, personal, nodes):
    """Erase from the project's memory (plain IDs) and the personal one (p: IDs). The personal store also holds hashes of the
    project records it copied, so its chains are rewritten whenever it has any."""
    S = _S()
    mine = [n for n in nodes if not n.startswith(S.PERSONAL)]
    theirs = [n[len(S.PERSONAL):] for n in nodes if n.startswith(S.PERSONAL)]
    moved = erase(memory, mine) if mine else {}
    if personal is not None:
        personal.load()
        if theirs or (moved and any(r["imported"]["sha256"] in moved for r in personal.transcript if "imported" in r)):
            erase(personal, theirs, moved=moved)


# --- Two copies, one of them rewritten ---

def same_record(a, b):
    S = _S()
    if S._record_hash(a) == S._record_hash(b):
        return True
    if a.get("at") != b.get("at") or a["source"] != b["source"]:
        return False
    left, right = S._entry_identity(a), S._entry_identity(b)
    if left and right:
        return left == right
    # Older stubs have no surviving identifier.
    return "forgotten" in a or "forgotten" in b or (a["text"] == b["text"] and a.get("salt") == b.get("salt"))


def same_event(a, b):
    """The same note event or pass in two copies, whatever amnesia changed in it."""
    S = _S()
    if S.sha(a) == S.sha(b):
        return True
    subject = lambda e: (e.get("op"), e.get("at"), e.get("author"), e.get("claim_id") or (e.get("claim") or {}).get("id"))  # noqa: E731
    if subject(a) != subject(b):
        return False
    left, right = S._entry_identity(a), S._entry_identity(b)
    if left and right:
        return left == right
    if "claim" in a:
        return _S()._is_erased(a["claim"]) or _S()._is_erased(b["claim"]) or a["claim"]["text"] == b["claim"]["text"]
    return True


# --- The conversation in the terminal ---

def _ids(query):
    """The IDs a query lists, or [] when it is words."""
    S, parts = _S(), query.replace(",", " ").split()
    return parts if all(T.NODE.fullmatch(p.removeprefix(S.PERSONAL)) for p in parts) else []


def _pick(text, last):
    """'2 5-7' as {2, 5, 6, 7}, or None."""
    picked = set()
    for part in text.replace(",", " ").split():
        low, dash, high = part.partition("-")
        if not low.isdigit() or (dash and not high.isdigit()):
            return None
        picked.update(range(int(low), int(high or low) + 1) if int(high or low) <= last else [last + 1])
    return picked if picked and all(1 <= n <= last for n in picked) else None


HEADINGS = {"says": "Says it", "built": "Built on it", "might": "Might be related (not ticked: you decide)"}
HELP = "Numbers tick or untick (2 5-7), 'show 3' prints one in full, 'done' goes on, 'quit' changes nothing."


def _line(number, ticked, row, chars=100):
    text = " ".join(row["text"].split())
    text = text if len(text) <= chars else text[:chars].rstrip() + " …"
    notes = ", ".join(filter(None, (row.get("day"), row["kind"], row.get("state") if row.get("state") != "active" else "", row["why"])))
    return f"  [{'x' if ticked else ' '}] {number}. {row['id']} ({notes})\n         {text}"


def choose(found, ask, say):
    """Let the user tick what goes. Returns the IDs, or None if they quit."""
    rows = [(group, row) for group in GROUPS for row in found[group]]
    ticked = {n for n, (group, _) in enumerate(rows, 1) if group != "might"}
    show = True
    while True:
        if show:
            for group in GROUPS:
                if found[group]:
                    say(f"\n{HEADINGS[group]}:")
                    for n, (g, row) in enumerate(rows, 1):
                        if g == group:
                            say(_line(n, n in ticked, row))
            if found["more"]:
                say(f"  … and {found['more']} more that might be related. Search for them by other words.")
            say(f"\n{len(ticked)} ticked. {HELP}")
        show = False
        answer = ask("> ").strip().lower()
        if answer in ("quit", "q"):
            return None
        if answer == "done":
            return [row["id"] for n, (_, row) in enumerate(rows, 1) if n in ticked]
        if answer.startswith("show ") and (picked := _pick(answer[5:], len(rows))):
            for n in sorted(picked):
                say(f"\n{rows[n - 1][1]['id']}:\n{rows[n - 1][1]['text']}\n")
        elif picked := _pick(answer, len(rows)):
            ticked ^= picked
            show = True
        else:
            say(HELP)


def out_of_reach(workspaces):
    """What this can't erase, with the copies Somni can see."""
    aside = [str(p) for w in workspaces for p in sorted(pathlib.Path(w).glob("somni-v1.before-restore-*"))]
    return ["Pi's own session files, which hold your conversations in full",
            "snapshots, backups and Git history" + (f", such as {', '.join(aside)}" if aside else ""),
            "other machines' copies of this memory, until you merge this one into them with `somni merge`",
            "other projects' memories, and anything you shared",
            "your model provider, which saw it when it was said or recalled"]


def check_day(text):
    try:
        return dt.date.fromisoformat(text).isoformat()
    except ValueError:
        raise AmnesiaError(f"{text!r} is not a day such as 2026-01-31") from None


def merge_groups(project, personal):
    """Both stores' findings as one list, the personal ones with p: IDs."""
    S = _S()
    mark = lambda row: {**row, "id": S.PERSONAL + row["id"], "why": f"personal memory, {S._personal_ids(row['why'])}"}  # noqa: E731
    return {**{group: [*project[group], *map(mark, personal[group])] for group in GROUPS}, "more": project["more"] + personal["more"]}


def converse(memory, personal, query, *, since=None, until=None, ask=input, say=print):
    """`somni amnesia`, from the search to the erasing. Returns the number of things erased."""
    S = _S()
    empty = {**{group: [] for group in GROUPS}, "more": 0}
    named = _ids(query)
    mine = " ".join(p for p in named if not p.startswith(S.PERSONAL)) if named else query
    theirs = " ".join(p[len(S.PERSONAL):] for p in named if p.startswith(S.PERSONAL)) if named else query
    if theirs and named and personal is None:
        raise AmnesiaError("there is no personal memory here")
    found = find(memory, mine, since=since, until=until) if mine or not named else empty
    if personal is not None:
        personal.load()
        copies = copies_of(personal, str(memory.store), [row["id"] for row in found["says"]])
        if theirs or copies or since or until:
            found = merge_groups(found, find(personal, theirs, since=since, until=until, copies=copies))
    if not any(found[group] for group in GROUPS):
        say("Nothing in memory matches that.")
        return 0
    chosen = choose(found, ask, say)
    if not chosen:
        say("Nothing was erased.")
        return 0
    say(f"\nThis erases {len(chosen)} thing(s) from memory for good: {', '.join(chosen)}.\nThere is no undo. It can't reach:")
    for line in out_of_reach([memory.workspace, *([personal.workspace] if personal is not None else [])]):
        say(f"  - {line}")
    if ask("Type ERASE to go ahead: ").strip() != "ERASE":
        say("Nothing was erased.")
        return 0
    held = signal.signal(signal.SIGINT, signal.SIG_IGN)  # both memories, or neither
    try:
        erase_layers(memory, personal, chosen)
    finally:
        signal.signal(signal.SIGINT, held)
    say(f"Erased {len(chosen)} thing(s).")
    return len(chosen)
