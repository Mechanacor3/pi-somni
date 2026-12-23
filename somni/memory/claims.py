"""Claims: checking, replaying the notes log, merging, and how claims relate over time."""

import re

from .clock import DEFAULT_DECAY, _activation, _env_number, _now, _parse_time, _stamp, _strength_level
from .constants import (
    CLAIM_ID, EVIDENCE_ID, MAX_CLAIMS, MAX_GIST_BYTES, MAX_NOTE_BYTES, MAX_STANDING, SCHEMA, STATUSES, _ref_number,
)
from .errors import ClaimLimit, SomniError
from .evidence import _check_evidence_kind, _locate_quote, _resolve_digest
from .files import _encode_log_record
from .hashing import _is_erased, _record_hash, _salt, sha
from .ranking import _bm25, _claim_labels, _terms
from .transcript import _user_words

CLAIM_MENTION = re.compile(r"(?<![A-Za-z0-9])n[0-9]{6}(?![0-9])")


def _require_claim_capacity(existing_count, limit=None):
    limit = MAX_CLAIMS if limit is None else limit
    if existing_count >= limit:
        raise ClaimLimit(f"claim limit reached: this memory can hold {limit} claims, counting replaced and retracted ones. "
                         "/somni-doctor says what to do")


class Claims:
    @staticmethod
    def _validate_evidence(evidence, records, status=None):
        if not isinstance(evidence, list) or not evidence or len(evidence) > 16:
            raise SomniError("every claim needs 1-16 evidence references")
        normalized = []
        seen = set()
        for item in evidence:
            if not isinstance(item, dict) or set(item) - {"ref", "kind", "quote", "image_sha256"}:
                raise SomniError("evidence must contain ref and optional kind, quote or image_sha256")
            ref, quote = item.get("ref"), item.get("quote")
            if not isinstance(ref, str) or not EVIDENCE_ID.fullmatch(ref):
                raise SomniError(f"evidence reference {ref!r} is not a transcript ID such as t000123")
            if "kind" in item:
                _check_evidence_kind(item)
            if ref not in records:
                horizon = getattr(records, "horizon", None)
                raise SomniError(f"evidence reference {ref!r} is after this pass's snapshot ({horizon})"
                                  if horizon and ref > horizon else f"evidence reference {ref!r} is not in the transcript")
            if quote is not None and isinstance(quote, str) and quote and quote not in records[ref]["text"]:
                quote = _locate_quote(records[ref]["text"], quote) or quote
            if quote is not None and (not isinstance(quote, str) or not quote or quote not in records[ref]["text"]):
                raise SomniError(f"evidence quote for {ref} must occur exactly in that record")
            digest = item.get("image_sha256")
            if ref in seen:
                # A record cited twice: its first quote and first image stand, and one of each can stand together.
                first = next(n for n in normalized if n["ref"] == ref)
                if quote is not None:
                    first.setdefault("quote", quote)
                if digest is not None and "image_sha256" not in first:
                    first["image_sha256"] = _resolve_digest(records[ref], ref, digest)
                continue
            if "image_sha256" in item:
                digest = _resolve_digest(records[ref], ref, digest)
            normalized.append({"ref": ref, **({"quote": quote} if quote is not None else {}),
                               **({"image_sha256": digest} if digest is not None else {})})
            seen.add(ref)
        if status == "verified" and not all("quote" in item or "image_sha256" in item for item in normalized):
            raise SomniError("verified claims require an exact quote or stored image for every evidence reference")
        return normalized

    @staticmethod
    def _claim_context(evidence, records):
        cited = [records[item["ref"]] for item in evidence]
        labels = sorted({r["run_label"] for r in cited if "run_label" in r})
        tags = sorted({tag for r in cited for tag in r.get("tags", [])})
        return {**({"run_labels": labels} if labels else {}), **({"tags": tags} if tags else {})}

    @classmethod
    def _replay_notes(cls, events, transcript, max_claims=None):
        claims = {}
        for event in events:
            cls._replay_note(claims, event, transcript, max_claims)
        return claims

    @classmethod
    def _replay_note(cls, claims, event, transcript, max_claims=None):
        """Apply one note event to ``claims``, checking it."""
        op = event.get("op")
        if op == "add":
            _require_claim_capacity(len(claims), max_claims)
            claim = event.get("claim")
            expected_id = f"n{len(claims) + 1:06d}"
            if not isinstance(claim, dict) or claim.get("id") != expected_id:
                raise SomniError("invalid or duplicate claim event")
            cls._validate_claim(claim, transcript, claims)
            claims[claim["id"]] = {**claim, "state": "active", **({"created_at": event["at"]} if "at" in event else {}),
                                   **({"check": event["check"]} if isinstance(event.get("check"), dict) else {}),
                                   **cls._insisted(claim, claims, event.get("insisted") is True)}
            replaced = claim.get("replaces")
            if replaced:
                if replaced not in claims or claims[replaced]["state"] != "active":
                    raise SomniError("correction replaces a non-active claim")
                cls._supersede(claims, claim)
        elif op == "promote":
            claim_id, salience = event.get("claim_id"), event.get("salience")
            if claim_id not in claims or claims[claim_id]["state"] != "active" or type(salience) is not int or not 1 <= salience <= 5:
                raise SomniError("promotion targets an invalid claim or salience")
            claims[claim_id]["salience"] = salience
            if "at" in event:  # a dream that promotes a claim has used it: a rehearsal
                claims[claim_id]["rehearsed_at"] = [*claims[claim_id].get("rehearsed_at", []), event["at"]]
        elif op == "retract":
            claim_id = event.get("claim_id")
            if (not isinstance(claim_id, str) or not CLAIM_ID.fullmatch(claim_id)
                    or claim_id not in claims or claims[claim_id]["state"] != "active"):
                raise SomniError("retraction targets an invalid or non-active claim")
            if not isinstance(event.get("reason"), str) or not event["reason"].strip():
                raise SomniError("retraction needs a reason")
            cls._validate_evidence(event.get("evidence"), transcript)
            claims[claim_id]["state"] = "retracted"
            claims[claim_id]["retraction_reason"] = event["reason"]
        else:
            raise SomniError("unknown note event operation")

    @staticmethod
    def _insisted(claim, claims, now=False):
        """Whether the user said "remember it anyway" about this claim, or about one it replaces or merges. The mark is on
        the log event, not in the claim, so an older Somni still opens the memory."""
        parents = [claim.get("replaces"), *claim.get("merged_from", ())]
        return {"insisted": True} if now or any(claims.get(p, {}).get("insisted") for p in parents if p) else {}

    @staticmethod
    def _supersede(claims, claim):
        """Retire the claim that ``claim`` replaces. A correction says it was wrong (superseded); an update says the
        world changed, so the old claim stays true of its time (past), until the first newer record that shows it."""
        old = claims[claim["replaces"]]
        old["superseded_by"] = claim["id"]
        if claim.get("change") != "changed":
            old["state"] = "superseded"
            return
        newest_old = max(_ref_number(item["ref"]) for item in old["evidence"])
        old["state"] = "past"
        old["until_ref"] = min((item["ref"] for item in claim["evidence"] if _ref_number(item["ref"]) > newest_old),
                               key=_ref_number)

    @staticmethod
    def _validate_standing(claim, records, existing):
        """A standing claim says how the user wants work done in every session, so it must rest on the user's own
        words, and only a few can be active at once."""
        if claim["standing"] is not True:
            raise SomniError("standing is true or left out")
        if not any(_user_words(records[item["ref"]]) for item in claim["evidence"]):
            raise SomniError("a standing claim must cite the user's own words (a USER message), not only what the "
                              "agent did or said")
        leaving = {claim.get("replaces"), *claim.get("merged_from", [])}
        count = sum(1 for c in existing.values()
                    if c["state"] == "active" and c.get("standing") and c["id"] not in leaving)
        if count >= MAX_STANDING:
            raise SomniError(f"standing limit reached ({MAX_STANDING} active): merge or retract one, or add this "
                              f"one without standing")

    @classmethod
    def _validate_claim(cls, claim, records, existing):
        required = {"id", "text", "status", "salience", "evidence", "links"}
        merge_fields = {"merged_from", "provenance_sha256"}
        if (not isinstance(claim, dict) or not required.issubset(claim)
                or set(claim) - (required | {"gist", "replaces", "change", "run_labels", "tags", "standing"} | merge_fields)):
            raise SomniError("claim has invalid fields")
        text = claim["text"]
        if not isinstance(text, str) or not text.strip() or len(text.encode("utf-8")) > MAX_NOTE_BYTES:
            raise SomniError("claim text is empty or too large")
        if "gist" in claim:
            gist = claim["gist"]
            if (not isinstance(gist, str) or not gist.strip() or not gist.isprintable()
                    or len(gist.encode("utf-8")) > MAX_GIST_BYTES):
                raise SomniError(f"claim gist must be one printable line of up to {MAX_GIST_BYTES} UTF-8 bytes")
        if not isinstance(claim["status"], str) or claim["status"] not in STATUSES:
            raise SomniError(f"claim status must be one of {', '.join(sorted(STATUSES))}; got {claim['status']!r}")
        if type(claim["salience"]) is not int or not 1 <= claim["salience"] <= 5:
            raise SomniError(f"claim salience must be an integer from 1 to 5; got {claim['salience']!r}")
        cls._validate_evidence(claim["evidence"], records, claim["status"])
        context = {key: claim[key] for key in ("run_labels", "tags") if key in claim}
        if context != cls._claim_context(claim["evidence"], records):
            raise SomniError("claim run labels or tags do not match its evidence")
        if not isinstance(claim["links"], list) or len(claim["links"]) > 16:
            raise SomniError("claim links are invalid")
        for link in claim["links"]:
            if not isinstance(link, str) or not CLAIM_ID.fullmatch(link) or link not in existing:
                raise SomniError("claim link is invalid")
        if "standing" in claim:
            cls._validate_standing(claim, records, existing)
        if "replaces" in claim:
            replaced = claim["replaces"]
            if (not isinstance(replaced, str) or not CLAIM_ID.fullmatch(replaced)
                    or replaced not in existing or existing[replaced]["state"] != "active"):
                raise SomniError("replacement target is invalid or non-active")
        if "change" in claim:
            if claim["change"] != "changed" or "replaces" not in claim:
                raise SomniError('change must be "changed" and needs a replaced claim')
            newest_old = max(_ref_number(item["ref"]) for item in existing[claim["replaces"]]["evidence"])
            if not any(_ref_number(item["ref"]) > newest_old for item in claim["evidence"]):
                raise SomniError(f"an update needs evidence newer than {claim['replaces']}'s newest record "
                                  f"(t{newest_old:06d}): the change has to show in a later record. If the old claim "
                                  f"was wrong rather than out of date, use correct")
        if claim.keys() & merge_fields:
            parents = cls._merge_parents(claim.get("merged_from"), existing)
            if ("replaces" in claim or claim["merged_from"] != parents or claim["links"] != parents
                    or claim["evidence"] != cls._merge_evidence(parents, existing)):
                raise SomniError("merged claim must use its canonical parents and evidence")
            if claim.get("provenance_sha256") != cls._merge_digest(claim, records, existing):
                raise SomniError("merged claim provenance hash does not match its parents and content")

    @staticmethod
    def _merge_parents(claim_ids, existing):
        if (not isinstance(claim_ids, list) or not 2 <= len(claim_ids) <= 16
                or any(not isinstance(ref, str) or not CLAIM_ID.fullmatch(ref) for ref in claim_ids)
                or len(set(claim_ids)) != len(claim_ids)):
            raise SomniError("merge requires 2-16 distinct claim IDs")
        if any(ref not in existing or existing[ref]["state"] != "active" for ref in claim_ids):
            raise SomniError("merge requires active parent claims")
        return sorted(claim_ids)

    @staticmethod
    def _merge_evidence(parents, existing):
        evidence = {}
        for ref in parents:
            for citation in existing[ref]["evidence"]:
                rid = citation["ref"]
                previous = evidence.get(rid, {})
                best = previous if previous and (previous.get("quote") or not citation.get("quote")) else citation
                image = previous.get("image_sha256") or citation.get("image_sha256")
                evidence[rid] = {**best, **({"image_sha256": image} if image else {})}
        return [evidence[ref] for ref in sorted(evidence)]

    @classmethod
    def _merge_digest(cls, claim, records, existing):
        def parent_hash(parent):
            if "provenance_sha256" in parent:
                return parent["provenance_sha256"]
            evidence = [
                {**ref, "record_sha256": _record_hash(records[ref["ref"]])}
                for ref in sorted(parent["evidence"], key=lambda ref: ref["ref"])
            ]
            return sha({
                "schema": SCHEMA, "kind": "claim", "text": parent["text"], "status": parent["status"],
                "evidence": evidence, "links": sorted(parent["links"]), "replaces": parent.get("replaces"),
            })

        return sha({
            "schema": SCHEMA, "kind": "merge", "text": claim["text"], "status": claim["status"],
            "parents": [[ref, parent_hash(existing[ref])] for ref in claim["merged_from"]],
        })

    def add_note(self, text, status, evidence, salience=3, links=None, *, gist=None, standing=False, insisted=False):
        """Save a claim during a session. ``insisted``: the user was told it is sensitive, off limits or a secret, and
        said to remember it anyway. It is then saved as worded, as an ordinary cited claim that says so."""
        with self._locked():
            self._load_locked()
            if self.state["phase"] != "open":
                raise SomniError("agent notes require an open subject session")
            note = self._mask_operation({"text": text, "gist": gist, "evidence": evidence}, insisted)
            return self._append_claim(note["text"], status, note["evidence"], salience, links or [], None, gist=note["gist"],
                                      standing=standing, insisted=insisted)

    def _append_claim(self, text, status, evidence, salience, links, replaces, *, gist=None, standing=False, insisted=False):
        _require_claim_capacity(len(self.claims), self._limit("max_claims"))
        claim_id = f"n{self.state['next_claim']:06d}"
        claim = {"id": claim_id, "text": text, "status": status, "salience": salience,
                 "evidence": evidence, "links": links}
        if gist is not None:
            claim["gist"] = gist
        if standing:
            claim["standing"] = standing
        if replaces is not None:
            claim["replaces"] = replaces
        claim["evidence"] = self._validate_evidence(evidence, self._records_by_id, status)
        claim.update(self._claim_context(claim["evidence"], self._records_by_id))
        self._validate_claim(claim, self._records_by_id, self.claims)
        self._check_cited_images(claim["evidence"])
        event = {"schema": SCHEMA, "seq": self.state["note_events"] + 1, "op": "add", "claim": claim,
                 "at": _stamp(_now()), "prev_sha256": self.state["notes_head"], **_salt(),
                 **({"insisted": True} if insisted else {})}
        self._commit_logs({"notes.jsonl": [_encode_log_record(event)]}, {
            **self.state, "note_events": event["seq"], "notes_head": sha(event),
            "next_claim": self.state["next_claim"] + 1,
        })
        self.note_log.append(event)
        self.claims[claim_id] = {**claim, "state": "active", "created_at": event["at"],
                                 **self._insisted(claim, self.claims, bool(insisted))}
        if replaces is not None:
            self._supersede(self.claims, claim)
        return claim_id

    # --- Time and strength ---

    def _mentions(self):
        """{claim id: [times a later record named it]}: an agent's use of a memory (retrieval practice)."""
        cached = self.__dict__.get("_mention_cache")
        if cached is None or cached[0] is not self.transcript or cached[1] > len(self.transcript):
            cached = [self.transcript, 0, {}]
        for record in self.transcript[cached[1]:]:
            if "n0" in record["text"] and record.get("at"):
                for claim_id in set(CLAIM_MENTION.findall(record["text"])):
                    cached[2].setdefault(claim_id, []).append(record["at"])
        cached[1] = len(self.transcript)
        self._mention_cache = cached
        return cached[2]

    def _uses(self, claim):
        """The times a claim was used: its evidence records, its writing and promotions, later mentions of it."""
        records = self._records_by_id
        times = [records[item["ref"]].get("at") for item in claim["evidence"] if item["ref"] in records]
        times += [claim.get("created_at"), *claim.get("rehearsed_at", []), *self._mentions().get(claim["id"], [])]
        return [moment for moment in map(_parse_time, times) if moment is not None]

    def strength(self, claim, now=None):
        """How available a claim is now: ACT-R activation, a fuzzy label and when it was last used."""
        uses = self._uses(claim)
        if not uses:
            return {"activation": 0.0, "level": "fresh"}
        now = now or _now()
        decay = _env_number("SOMNI_MEMORY_DECAY", DEFAULT_DECAY, 0.0, 1.0)  # 0: by number of uses, no clock
        activation = _activation([(now - moment).total_seconds() / 86400 for moment in uses], decay, claim["salience"])
        return {"activation": round(activation, 3), "level": _strength_level(activation), "last_used": _stamp(max(uses)),
                "first_seen": _stamp(min(uses))}

    def record_time(self, ref):
        record = self._records_by_id.get(ref)
        return record.get("at") if record else None

    def history(self, claim):
        """The versions a claim updated, newest first: each was true until the record that showed the change."""
        versions = []
        current = claim
        while current.get("change") == "changed" and current.get("replaces") in self.claims and len(versions) < 8:
            old = self.claims[current["replaces"]]
            versions.append({"id": old["id"], "text": old.get("gist", old["text"]), "until_ref": old.get("until_ref"),
                             "until": self.record_time(old.get("until_ref"))})
            current = old
        return versions

    def describe_time(self, claim, now=None):
        """A short clause about a claim's age and history: empty for a fresh claim with no history.

        A faded claim gets a neutral "as of <date>", and "faint" only once it is faint. In a benchmark, labelling every
        week-old claim "fading" sent the agent to the files instead of using it, and made dreams write "verify before
        relying" into claims."""
        parts = []
        strength = self.strength(claim, now)
        if strength["level"] != "fresh":
            parts.append(f"as of {strength['last_used'][:10]}" + ("; faint" if strength["level"] == "faint" else ""))
        history = self.history(claim)
        if history:
            since = history[0]["until"]
            parts.append(f"since {since[:10] if since else history[0]['until_ref']}; before that: {history[0]['text'][:120]}")
        return "; ".join(parts)

    def related_claims(self, records, limit=12):
        """Active claims that share terms with ``records``: what a dream should check those records against."""
        active = [claim for claim in self.claims.values() if claim["state"] == "active"]
        if not active or not records:
            return []
        text = " ".join(record["text"] for record in records[-60:])[:20000]
        docs = [_terms(" ".join([claim["text"], *_claim_labels(claim)])) for claim in active]
        now = _now()
        hits = [claim for _, claim in _bm25(docs, active, text)[:limit]]
        # Every standing claim comes too, so the dream updates or merges a preference instead of adding a near-duplicate.
        standing = [claim for claim in active if claim.get("standing") and claim not in hits]
        return [{"id": claim["id"], "text": claim["text"], "status": claim["status"],
                 "refs": [item["ref"] for item in claim["evidence"]], "strength": self.strength(claim, now),
                 **({"standing": True} if claim.get("standing") else {}),
                 **({"insisted": True} if claim.get("insisted") else {}),
                 **({"history": history} if (history := self.history(claim)) else {})}
                for claim in standing + hits]

    def claims_by_id(self, ids):
        """The active claims among ``ids``, in that order."""
        if not isinstance(ids, list) or len(ids) > 64 or not all(isinstance(i, str) for i in ids):
            raise SomniError("claim ids must be a list of up to 64 strings")
        return [{"id": i, "text": c["text"], "status": c["status"], "refs": [e["ref"] for e in c["evidence"]]}
                for i in ids if (c := self.claims.get(i)) and c["state"] == "active"]

    def rivals(self, text, limit=2):
        """Active claims on the same subject as ``text``: they share at least a third of its words, or three of them."""
        words = set(_terms(text))
        active = [claim for claim in self.claims.values() if claim["state"] == "active"]
        docs = [_terms(claim["text"]) for claim in active]
        near = [(doc, claim) for doc, claim in zip(docs, active) if len(words & set(doc)) >= min(3, max(1, (len(words) + 2) // 3))]
        return [claim for _, claim in _bm25([doc for doc, _ in near], [claim for _, claim in near], text)[:limit]]

    def unchecked_claims(self, limit=12):
        """What the claim check left for tonight's dream: claims it couldn't look at, and those it doubted in the last
        offline pass, with its reason. A doubt is raised once; after that the claim is an ordinary uncertain one."""
        last = next((set(d.get("added_ids", [])) for d in reversed(self.dreams)
                     if not d.get("live") and not d.get("redreamed") and d.get("author") not in ("merge", "amnesia")), set())
        doubts = {claim["id"]: claim["check"].get("reason", "") for claim in self.claims.values()
                  if claim["state"] == "active" and (verdict := claim.get("check", {}).get("verdict"))
                  and (verdict == "not_checked" or verdict != "full" and claim["id"] in last)}
        return [{**claim, "doubt": doubts[claim["id"]]} for claim in self.claims_by_id(list(doubts)[-limit:])]

    def personal_pending(self):
        """Daydream evidence still waiting for a night with access to personal memory."""
        pending = set()
        for dream in self.dreams:
            pending.update(dream.get("personal_deferred", ()))
            pending.difference_update(dream.get("personal_reviewed", ()))
        return sorted(ref for ref in pending if (r := self._records_by_id.get(ref))
                      and "forgotten" not in r and not _is_erased(r))

    def day_lessons(self, limit=64):
        """Unverified claims that daydreams added since the last offline dream: tonight's dream checks them."""
        ids = []
        for dream in reversed(self.dreams):
            if dream.get("author") == "merge":
                continue
            if dream.get("redreamed"):
                continue
            if not dream.get("live"):
                break
            ids = dream.get("added_ids", []) + ids
        return [c for c in self.claims_by_id(ids[-limit:]) if c["status"] == "uncertain"]

    def merge_conflicts(self, limit=32):
        """Claims merges brought in beside a version of their own (both sides changed one claim) and that are both
        still active: the next dream settles each. Merges since the last ordinary dream."""
        out = []
        for dream in reversed(self.dreams):
            if dream.get("author") != "merge":
                break
            for conflict in (dream.get("merge") or {}).get("conflicts", []):
                ours, theirs = self.claims.get(conflict.get("ours")), self.claims.get(conflict.get("imported_as"))
                if conflict.get("kind") != "both_changed" or not ours:
                    continue
                current = ours
                while current["state"] != "active" and current.get("superseded_by") in self.claims:
                    current = self.claims[current["superseded_by"]]
                if current["state"] != "active" or (theirs is not None and theirs["state"] != "active"):
                    continue
                out.append({"from": dream["merge"].get("from"), "detail": conflict.get("detail", ""),
                            "ours": {"id": current["id"], "text": current["text"]},
                            **({"theirs": {"id": theirs["id"], "text": theirs["text"]}} if theirs else {})})
        return out[:limit]
