"""Forgetting old records to stubs, and leaving records out for privacy."""

import datetime as _dt
import json
import re
from copy import deepcopy

from .clock import (
    FORGET_GIST_CHARS, FORGET_KEEP_RECORDS, FORGET_PER_PASS, _env_number, _forget_setting, _now, _parse_time, _stamp,
)
from .constants import FORGOTTEN_PREFIX, MAX_INPUT_BYTES, PRIVACY_ASKED, SEGMENT_DIR, SKIPPED_STUB
from .errors import SomniError, StoreDamage
from .files import _encode_log_record, _read_regular, _sync_directory, _write_bytes_durable
from .hashing import _is_erased, _record_hash, _without_salt, canonical, sha
from .ranking import search_text
from .siblings import _embed_module, _privacy_module


class Forgetting:
    # --- Forgetting: reviewed, old transcript records keep a stub (gist and cited quotes) and their chain hash. ---

    def _forget_protected(self, tonight=()):
        """Records that keep their full text: those an action word's tests or self-tests replay, including words
        tonight's pass defines (``tonight``: its prepared operations), and the latest that shows each word works."""
        events = [event for dream in self.dreams for event in dream.get("actions", ())]
        events += [body for op, body in tonight if op == "action"]
        return {ref for event in events for ref in re.findall(r"t[0-9]{6}", canonical(event))} | self.proof_records()

    def _cited_quotes(self, tonight=()):
        """{record id: quotes any claim or retraction cites}, including tonight's prepared operations, which a dream
        may cite from any record it read: a stub keeps them all, so replaying the notes still checks them."""
        return self._cited("quote", tonight)

    def _cited_images(self, tonight=()):
        return self._cited("image_sha256", tonight)

    def _cited(self, field, tonight):
        quotes = {}
        evidence = [((e.get("claim") or {}).get("evidence") if e.get("op") == "add" else e.get("evidence")) or []
                    for e in self.note_log]
        evidence += [body.get("evidence") or [] for op, body in tonight if op in ("add", "retract")]
        for items in evidence:
            for item in items:
                if item.get(field):
                    quotes.setdefault(item["ref"], set()).add(item[field])
        return quotes

    def _forgettable(self, after_days, now, tonight=()):
        """Records tonight's pass may forget, oldest first. Called before the pass commits: it counts as the night."""
        if after_days <= 0:
            return []
        keep = int(_env_number("SOMNI_DREAM_RECORDS", FORGET_KEEP_RECORDS, 1, FORGET_KEEP_RECORDS))
        keep = min(keep, FORGET_KEEP_RECORDS)
        end = len(self.transcript) - keep
        cutoff = now - _dt.timedelta(days=after_days)
        protected = self._forget_protected(tonight)
        out = []
        for record in self.transcript[:max(0, end)]:
            moment = _parse_time(record.get("at"))
            if "forgotten" not in record and record["id"] not in protected and moment is not None and moment <= cutoff:
                out.append(record)
                if len(out) == FORGET_PER_PASS:
                    break
        return out

    @staticmethod
    def _stub(record, quotes, now):
        gist = " ".join(record["text"].split())
        if len(gist) > FORGET_GIST_CHARS:
            gist = gist[:FORGET_GIST_CHARS].rstrip() + " …"
        text = f"{FORGOTTEN_PREFIX}{_stamp(now)[:10]}] {gist}"
        kept = [quote for quote in sorted(quotes) if quote not in text]
        if kept:
            text += " | quotes kept: " + " … ".join(kept)
        if len(text.encode("utf-8")) >= len(record["text"].encode("utf-8")):
            return None  # nothing to gain
        return {**{key: value for key, value in record.items() if key != "salt"}, **_without_salt(record), "text": text,
                "forgotten": {"sha256": sha(record), "at": _stamp(now),
                                                     "bytes": len(record["text"].encode("utf-8"))}}

    def skips(self):
        """{record id: {"kinds", "at", "current"}}: what dreams left out for privacy. ``current`` is False when the
        privacy setting has changed since the record was last looked at with it."""
        P, out = _privacy_module(), {}
        for dream in self.dreams:
            if "privacy" not in dream:
                continue
            current = P.fingerprint(dream.get("salt", "")) == dream["privacy"]
            for ref in dream.get("redreamed", ()):
                out.pop(ref, None)
            for body in dream.get("skipped", ()):
                entry = out.setdefault(body["ref"], {"kinds": [], "at": dream["at"], "current": current})
                entry["current"] = current
                if body["kind"] not in entry["kinds"]:
                    entry["kinds"].append(body["kind"])
        return out

    def redreamable(self):
        """Skipped records whose text is still whole and that the user's privacy setting may now allow."""
        return [ref for ref, skip in self.skips().items() if not skip["current"] and ref in self._records_by_id
                and "forgotten" not in self._records_by_id[ref]]

    @staticmethod
    def _is_blank(record):
        """Nothing of the record's own text is left: skipped for privacy and old, or erased by the user."""
        return "forgotten" in record and (record["text"][len(FORGOTTEN_PREFIX) + 12:].startswith(SKIPPED_STUB)
                                          or _is_erased(record))

    def secrets_held(self):
        """(messages, active claims) that hold what looks like a secret: from before masking, or while it was turned down.
        Claims the user insisted on don't count."""
        mask = _privacy_module().mask
        return (sum(bool(mask(record["text"])[1]) for record in self.transcript),
                sum(bool(mask(claim["text"])[1]) for claim in self.claims.values()
                    if claim["state"] == "active" and not claim.get("insisted")))

    def _insisted_refs(self):
        return {item["ref"] for claim in self.claims.values() if claim["state"] == "active" and claim.get("insisted")
                for item in claim["evidence"]}

    def privacy_review(self, limit=3):
        """The latest things dreams left out that the user hasn't been asked about, with the text while it is whole."""
        asked = {*self._privacy_asked(), *self._insisted_refs()}
        out = []
        for ref, skip in sorted(self.skips().items(), key=lambda item: item[0], reverse=True):
            record = self._records_by_id.get(ref)
            # What the user said themselves: a reply that repeats it would only ask the same question twice.
            if ref in asked or record is None or "forgotten" in record or not record["text"].startswith("USER:"):
                continue
            out.append({"ref": ref, "at": record.get("at"), "kinds": skip["kinds"],
                        "about": _privacy_module().describe(skip["kinds"]), "text": record["text"][5:].strip()[:600]})
            if len(out) == limit:
                break
        return out

    def _privacy_asked(self):
        try:
            value = json.loads(_read_regular(self.store / PRIVACY_ASKED, MAX_INPUT_BYTES))
        except (OSError, ValueError, SomniError):
            return []
        return [ref for ref in value if isinstance(ref, str)] if isinstance(value, list) else []

    def privacy_asked(self, refs):
        """Remember that the user answered about these records (IDs only), so they aren't asked again."""
        with self._locked():
            self._load_locked()
            known = [ref for ref in refs if isinstance(ref, str) and ref in self._records_by_id]
            kept = list(dict.fromkeys([*self._privacy_asked(), *known]))[-2000:]
            _write_bytes_durable(self.store / PRIVACY_ASKED, canonical(kept).encode("utf-8"))

    def _blank(self, record, quotes, now, images=()):
        """The stub of a record skipped for privacy: no opening words, however short it was, and no images. What a claim
        cites stays (quotes, images), since that claim was kept on purpose."""
        text = f"{FORGOTTEN_PREFIX}{_stamp(now)[:10]}] {SKIPPED_STUB}"
        kept = sorted(quote for quote in quotes if quote not in text)
        if kept:
            text += " | quotes kept: " + " … ".join(kept)
        before = record.get("forgotten")
        cited = [descriptor for descriptor in record.get("images", ()) if descriptor["sha256"] in images]
        return {**{key: value for key, value in record.items() if key not in ("salt", "images")},
                **_without_salt(record), "text": text,
                **({"images": cited} if cited else {}), "forgotten": {"sha256": _record_hash(record), "at": _stamp(now),
                              "bytes": before["bytes"] if before else len(record["text"].encode("utf-8"))}}

    def _plan_forgetting(self, tonight=()):
        """{seq: stub} for tonight's night pass, which lists each stub's hash before any record is rewritten.

        A record is forgotten when it is older than SOMNI_FORGET_AFTER_DAYS (default 30; 0, or a value that isn't a
        number of days, keeps everything), it is outside the newest SOMNI_DREAM_RECORDS (the next dream's window), and
        no action word's tests replay it. The stub keeps the start of the text and every quote a claim cites from it;
        the chain keeps the original record's hash. At most FORGET_PER_PASS records go per night."""
        after_days, _ = _forget_setting()
        now = _now()
        quotes = self._cited_quotes(tonight)
        planned = {}
        for record in self._forgettable(after_days, now, tonight):
            stub = self._stub(record, quotes.get(record["id"], ()), now)
            if stub is not None:
                planned[record["seq"]] = stub
        if after_days > 0:
            # What privacy left out goes completely once it is that old, also when it is short or among the newest.
            cutoff, protected = now - _dt.timedelta(days=after_days), self._forget_protected(tonight)
            images = self._cited_images(tonight)
            for ref in [*self.skips(), *(body["ref"] for op, body in tonight if op == "skip")]:
                record = self._records_by_id.get(ref)
                moment = _parse_time(record.get("at")) if record else None
                if moment is not None and moment <= cutoff and ref not in protected and not self._is_blank(record):
                    planned[record["seq"]] = self._blank(record, quotes.get(ref, ()), now, images.get(ref, ()))
        return planned

    @staticmethod
    def _check_forgotten(transcript, dreams):
        """Every stub must be one a committed night pass listed, so editing a stub's text is caught like any edit."""
        listed = {}
        for dream in dreams:
            for seq, digest in (dream.get("forgot") or {}).items():
                listed.setdefault(seq, set()).add(digest)
        for record in transcript:
            if "forgotten" in record and sha(record) not in listed.get(str(record["seq"]), ()):
                raise StoreDamage(f"forgotten record {record['id']} does not match the night pass that forgot it")

    def _write_forgotten(self, replaced):
        """Rewrite the transcript with tonight's stubs. Called with the lock held, after the pass that lists them.

        A last check first: a stub is written only if it still holds every quote now cited from its record and no
        word's tests replay it. A stub the pass listed but that isn't written leaves the record whole."""
        quotes, protected = self._cited_quotes(), self._forget_protected()
        images = self._cited_images()
        replaced = {seq: stub for seq, stub in replaced.items()
                    if stub["id"] not in protected and all(q in stub["text"] for q in quotes.get(stub["id"], ()))
                    and images.get(stub["id"], set()) <= {d["sha256"] for d in stub.get("images", ())}}
        if not replaced:
            return 0
        originals = {seq: self.transcript[seq - 1] for seq in replaced}
        try:
            self._rewrite_transcript(replaced)
        except (SomniError, OSError):
            # Never leave a store that won't load: put the original records back. They match the chain as they did.
            self._rewrite_transcript(originals)
            return 0
        self._drop_copies(originals.values())
        return len(replaced)

    def _drop_copies(self, originals):
        """What the forgotten records left outside the logs: image files no record names now, and search vectors."""
        kept = {descriptor["sha256"] for record in self.transcript for descriptor in record.get("images", ())}
        for record in originals:
            for descriptor in record.get("images", ()):
                if descriptor["sha256"] not in kept:
                    self._image_path(descriptor).unlink(missing_ok=True)
                    self._image_store_bytes = None  # counted again when the next image is stored
        _embed_module().drop(self, [search_text(record) for record in originals])

    def _rewrite_transcript(self, replaced):
        """Replace records ({seq: record}) in the live log and sealed segments, then reload and verify the store."""
        name = "transcript.jsonl"
        folder = self.store / SEGMENT_DIR
        segments, written, retired, offset = [], [], [], 0
        for segment in self._segments(name):
            first, offset = offset, offset + segment["count"]
            if not any(first < seq <= offset for seq in replaced):
                segments.append(segment)
                continue
            data = b"".join(_encode_log_record(replaced.get(r["seq"], r)) for r in self.transcript[first:offset])
            file = self._next_segment_file(name, written)
            _write_bytes_durable(folder / file, data)
            written.append(file)
            retired.append(segment["file"])
            segments.append({**segment, "file": file, "sha256": sha(data)})
        self._verified = None
        if any(seq > offset for seq in replaced):
            # The live log holds no file hash, and every record keeps its chain hash, so replacing it is one atomic step.
            data = b"".join(_encode_log_record(replaced.get(r["seq"], r)) for r in self.transcript[offset:])
            _write_bytes_durable(self.store / name, data)
        if retired:
            state = deepcopy(self.state)
            state["segments"][name] = segments
            self.state = state
            self._save_state()
            for file in retired:
                (folder / file).unlink(missing_ok=True)
            _sync_directory(folder)
        self.__dict__.pop("_segment_cache", None)
        self._load_locked(force=True)

    def forgotten_counts(self):
        forgotten = [record for record in self.transcript if "forgotten" in record]
        return {"records": len(forgotten), "bytes_dropped": sum(record["forgotten"]["bytes"]
                                                                - len(record["text"].encode("utf-8")) for record in forgotten)}
