"""A dream pass: checking a proposal, committing it, and what is kept of attempts that failed."""

from dataclasses import dataclass, replace
import datetime as _dt
import json
import os
import re

from .claims import _require_claim_capacity
from .clock import _now, _stamp
from .constants import (
    ACTION_OPS, CACHE_FILE, CAUSE_CATEGORY, CLAIM_ID, EVIDENCE_ID, FAILURES_FILE, FAILURE_CATEGORIES,
    FAILURE_CAUSES, FAILURE_KINDS, FAILURE_STAGES, MAX_CACHE_READS, MAX_CACHE_TEXT, MAX_DREAM_OPERATIONS,
    MAX_FAILURES_BYTES, MAX_INPUT_BYTES, MAX_RECORD_IMAGES, SCHEMA, SHA256, VAULT_DIR, ZERO_HASH,
)
from .errors import AllRejected, ClaimLimit, NothingCommitted, SomniError
from .evidence import _require_viewed_images, _resolve_digest
from .files import _encode_log_record, _no_symlink, _write_text_atomic
from .hashing import _record_hash, _salt, canonical, sha, token_estimate
from .siblings import _privacy_module
from .transcript import _clip_record


def _op_name(operation):
    return operation.get("op", "?") if isinstance(operation, dict) else type(operation).__name__


USAGE_KEYS = ("input", "output", "cacheRead", "cacheWrite", "totalTokens", "cost", "calls", "duration_ms")


def _usage(value):
    """Model usage reported with a dream pass: known non-negative numbers only."""
    if value is None:
        return None
    if not isinstance(value, dict) or set(value) - set(USAGE_KEYS):
        raise SomniError(f"usage may only report {', '.join(USAGE_KEYS)}")
    out = {}
    for key, number in value.items():
        if isinstance(number, bool) or not isinstance(number, (int, float)) or number != number or not 0 <= number < 1e12:
            raise SomniError(f"usage {key} must be a non-negative number")
        out[key] = round(number, 6) if key == "cost" else int(number)
    return out


class _Horizon(dict):
    """Records visible to a daydream, with the last ID it may cite."""
    horizon = None


def _dream_summary(dream):
    # Legacy passes didn't record which note events belonged to them.
    default = 0 if dream["operation_count"] == dream.get("page_operations", 0) else None
    return {"id": f"d{dream['seq']:06d}", "added_count": dream.get("added_count", default),
            **({"action_count": len(dream["actions"]), "words": [
                {"op": e["op"], "name": e["name"], **({"reason": e["reason"][:160]} if e.get("reason") else {})}
                for e in dream["actions"]]} if dream.get("actions") else {}),
            **({"broken_dependents": broken} if (broken := {k: v for e in dream.get("actions", ())
                                                           for k, v in e.get("broken_dependents", {}).items()}) else {}),
            **({"rejected": dream["rejected"]} if dream.get("rejected") else {}),
            **({"image_downgrades": dream["image_downgrades"]} if dream.get("image_downgrades") else {}),
            **({"live": True} if dream.get("live") else {}),
            **({"backlog": True} if dream.get("backlog") else {}),
            **({"usage": dream["usage"]} if dream.get("usage") else {}),
            **({"added_ids": dream["added_ids"]} if dream.get("added_ids") else {}),
            **({"personal_skipped": dream["personal_skipped"]} if dream.get("personal_skipped") else {}),
            **({"personal_deferred": dream["personal_deferred"]} if dream.get("personal_deferred") else {}),
            **({"skipped": _privacy_module().describe(dream["skipped_new"])} if dream.get("skipped_new") else {}),
            "merged_count": dream.get("merged_count", default), "rejected_count": len(dream.get("rejected", [])),
            "operation_count": dream["operation_count"], "transcript_count": dream["transcript_count"],
            **({"at": dream["at"]} if dream.get("at") else {}),
            "transcript_head": dream["transcript_head"]}


@dataclass(frozen=True)
class PassOptions:
    """How one dream pass is taken."""
    partial: bool = False  # skip and list an operation that fails, instead of refusing the pass
    check: bool = False  # attempts remain: refuse a pass with any rejected operation, so the dream can fix and resubmit it
    dry: bool = False  # validate the pass and save nothing
    allow_empty: bool = False  # accept a pass with no operations: a review that found nothing worth changing, on the record
    snapshot: int | None = None  # a daydream or one part of a backlog: evidence is limited to the first H records, and the
    #                              phase isn't checked, so the pass can commit while the session keeps recording
    backlog: bool = False  # ... one part of a backlog, so not a live pass
    actions: dict | None = None  # action words are on: {"allow": names or None, "reserved": tool names, "author": who}
    viewed_images: set | None = None  # {(ref, sha256)}: cited images must have been viewed in this dream
    lenient_images: bool = False  # keep a citation's {ref} when only its image digest is wrong or unviewed; a verified claim
    #                               left without proof becomes uncertain, and the pass lists each downgrade
    checks: dict | None = None  # {operation index: verdict} of the claim check (claimcheck.py): a claim without full support
    #                             is saved as uncertain, with the verdict
    usage: dict | None = None  # what the dreaming model reported spending
    shown: set | None = None  # the memories the dreamer had in view (see trace.py)
    redreamed: tuple = ()  # records an earlier pass skipped for privacy that this one looked at again
    insisted: tuple = ()  # ... those of them whose detail the user said to keep whatever the settings say
    insisted_all: bool = False  # the same for the whole pass: a note the user insisted on
    strict: bool = False  # the dreamer wasn't told what the privacy settings allow: what it skipped is still to be judged
    personal_skipped: int = 0  # changes left out because personal memory is off
    personal_deferred: tuple = ()  # a daydream whose parent uses personal memory leaves these records to a later night
    personal_reviewed: tuple = ()  # ... and the night that reviews them says so
    forgetting: bool = True  # False keeps every old record whole tonight, because Keen Mind couldn't archive it first

    @property
    def author(self):
        return (self.actions or {}).get("author", "dream")

    def verdict(self, index):
        return (self.checks or {}).get(index)


class Dreams:
    _image_downgrades = None  # a list while a lenient-image dream pass is being prepared

    def dream(self, proposal, partial=False, **options):
        """Apply one offline consolidation pass; ``options`` are the fields of PassOptions.

        By default the pass is all-or-nothing.  With ``partial=True`` an operation that fails validation is skipped and
        listed in the pass record's ``rejected`` field (index and reason), so a model-authored pass keeps its valid
        operations and the rejection itself becomes part of the trace.  At least one operation must still be accepted.
        """
        opts = PassOptions(partial=partial, **options)
        if not isinstance(proposal, dict) or proposal.get("schema") != SCHEMA or set(proposal) != {"schema", "operations"}:
            raise SomniError(f'a dream proposal is exactly {{"schema": {SCHEMA}, "operations": [...]}}; '
                              f"got {'keys ' + ', '.join(sorted(map(str, proposal))) if isinstance(proposal, dict) else type(proposal).__name__}")
        operations = proposal["operations"]
        minimum = 0 if opts.allow_empty else 1
        if not isinstance(operations, list) or not minimum <= len(operations) <= MAX_DREAM_OPERATIONS:
            got = f"this one has {len(operations)}" if isinstance(operations, list) else f"got {type(operations).__name__}"
            raise SomniError(f"a dream proposal takes {minimum}-{MAX_DREAM_OPERATIONS} operations; {got}. "
                              "Keep the most useful ones")
        self.load()
        operations = [self._mask_operation(operation, opts.insisted_all) for operation in operations]
        operations = [{**op, "status": "uncertain"} if opts.verdict(i) and opts.verdict(i)["verdict"] != "full" else op
                      for i, op in enumerate(operations)]
        opts = replace(opts, usage=_usage(opts.usage))
        proposal_bytes = canonical({**proposal, "operations": operations}).encode("utf-8")
        if len(proposal_bytes) > MAX_INPUT_BYTES:
            raise SomniError("dream proposal exceeds byte limit")
        with self._locked():
            self._load_locked()
            self._check_pass_allowed(opts)
            prepared, next_claim, rejected, downgrades = self._simulate_pass(operations, opts)
            self._refuse_if_rejected(operations, prepared, rejected, opts)
            if opts.dry:
                return None
            refused = {r["index"] for r in rejected}  # every other operation prepared exactly one change, in order
            kept = [i for i in range(len(operations)) if i not in refused]
            added = [(i, body) for i, (op, body) in zip(kept, prepared) if op == "add"]
            # Sleep prunes: a night pass forgets old raw detail. It lists each stub's hash, then the stubs are written.
            night = opts.snapshot is None and opts.author == "dream" and opts.forgetting
            forget = self._plan_forgetting(prepared) if night else {}
            self._commit_dream(proposal_bytes, prepared, next_claim, rejected, opts, author=opts.author,
                               claim_checks={body["id"]: opts.verdict(i) for i, body in added if opts.verdict(i)},
                               insisted_claims={body["id"] for _, body in added if opts.insisted_all or any(
                                   item["ref"] in opts.insisted for item in body["evidence"])},
                               downgrades=downgrades, forgot={str(seq): sha(stub) for seq, stub in forget.items()})
            self._load_locked(force=True)
            if forget:
                self._write_forgotten(forget)
            if self.dreams[-1].get("actions"):
                self.write_action_files(self.dreams[-1]["actions"])
            if self.pages or os.path.isdir(self.store / VAULT_DIR):
                self.write_vault()
            return self.dreams[-1]

    def _check_pass_allowed(self, opts):
        if opts.snapshot is None:
            if self.state["phase"] != "closed":
                raise SomniError("dreaming is offline-only; close the subject session first")
        elif type(opts.snapshot) is not int or not 0 < opts.snapshot <= self.state["transcript_count"]:
            raise SomniError(f"snapshot must be a transcript count in 1..{self.state['transcript_count']}")
        if self.state["dream_count"] >= self._limit("max_dream_passes"):
            raise SomniError("dream pass limit reached; seal the bounded attempt")

    def _simulate_pass(self, operations, opts):
        """Check every operation against the memory as this pass may see it: (changes, next claim, rejected, downgrades)."""
        records = self._records_by_id
        if opts.snapshot is not None:
            # Evidence is limited to the snapshot: records after H do not exist for this pass.
            self._records_by_id = _Horizon({r["id"]: r for r in self.transcript[:opts.snapshot]})
            self._records_by_id.horizon = self.transcript[opts.snapshot - 1]["id"]
        self._image_downgrades = [] if opts.lenient_images else None
        try:
            prepared, next_claim, rejected = self._prepare_dream(operations, opts.partial, opts.viewed_images, opts.actions)
            return prepared, next_claim, rejected, self._image_downgrades or []
        finally:
            self._records_by_id = records
            self._image_downgrades = None

    @staticmethod
    def _refuse_if_rejected(operations, prepared, rejected, opts):
        listed = "; ".join(f"op {r['index']} ({_op_name(operations[r['index']])}): {r['reason']}" for r in rejected)[:1500]
        if not prepared and operations:
            raise AllRejected(f"nothing committed: all {len(operations)} operation(s) were rejected. {listed}")
        if opts.check and rejected:  # attempts remain: let the dream fix the rejected operations instead of losing them
            raise NothingCommitted(f"nothing committed: {len(rejected)} of {len(operations)} operation(s) were rejected. "
                                   f"Fix them and resubmit the whole pass. {listed}")

    def _prepare_dream(self, operations, partial, viewed_images, actions):
        # Removing a broken wiki operation can expose another broken link or an
        # earlier page version. Rebuild the simulation before checking again.
        link_rejections = {}
        while True:
            simulated = {key: dict(value) for key, value in self.claims.items()}
            words = None
            pages = self.pages.copy()
            page_changes = {}
            prepared = []
            rejected = link_rejections.copy()
            next_claim = self.state["next_claim"]
            if self._image_downgrades is not None:
                self._image_downgrades = []
            for index, operation in enumerate(operations):
                if index in rejected:
                    continue
                try:
                    # Valid scopes have already been routed and stripped by _dream_layered.
                    if isinstance(operation, dict) and "scope" in operation:
                        raise SomniError("scope must be project or personal and agree with claim targets")
                    if isinstance(operation, dict) and isinstance(operation.get("op"), str) and operation["op"] in ACTION_OPS:
                        if actions is None:
                            raise SomniError("action words are disabled (SOMNI_ACTIONS=1 enables them)")
                        if words is None:
                            words = self.action_words()
                        prepared.append(("action", self._prepare_action(
                            operation, words, actions, [body for op, body in prepared if op == "action"])))
                        continue
                    if self._image_downgrades is not None:
                        operation = self._lenient_image_evidence(operation, viewed_images, index)
                    next_claim = self._prepare_dream_op(operation, simulated, pages, prepared, next_claim, viewed_images)
                except (SomniError, OSError) as exc:
                    if not partial or isinstance(exc, ClaimLimit):
                        raise
                    rejected[index] = str(exc)[:300]
                    continue
                if operation["op"] in {"page", "drop_page"}:
                    page_changes[operation["slug"]] = (index, operation["op"])

            conflict = self._wiki_link_conflict(pages, page_changes)
            if conflict is None:
                return prepared, next_claim, [{"index": index, "reason": rejected[index]} for index in sorted(rejected)]
            index, reason = conflict
            if not partial:
                raise SomniError(reason)
            link_rejections[index] = reason

    def _lenient_image_evidence(self, operation, viewed_images, index):
        """With lenient image evidence, keep a citation's {ref} when only its image is wrong or unviewed.

        A verified claim whose item is left with neither quote nor image becomes uncertain.  Each change
        is recorded so the pass shows what was downgraded.
        """
        if not isinstance(operation, dict) or not isinstance(operation.get("evidence"), list):
            return operation
        evidence, changes = [], []
        for item in operation["evidence"]:
            if not isinstance(item, dict) or "image_sha256" not in item or not isinstance(item.get("ref"), str):
                evidence.append(item)
                continue
            record = self._records_by_id.get(item["ref"])
            try:
                full = _resolve_digest(record or {}, item["ref"], item["image_sha256"])
                problem = None if viewed_images is None or (item["ref"], full) in viewed_images else "image not viewed in this dream"
            except SomniError as exc:
                problem = str(exc)
            if problem is None:
                evidence.append(item)
                continue
            evidence.append({key: value for key, value in item.items() if key not in ("image_sha256", "kind")})
            changes.append({"index": index, "ref": item["ref"], "reason": problem[:200]})
        if not changes:
            return operation
        operation = {**operation, "evidence": evidence}
        if operation.get("status") == "verified" and any("quote" not in item and "image_sha256" not in item
                                                         for item in evidence if isinstance(item, dict)):
            operation["status"] = "uncertain"
            changes[-1]["status"] = "verified -> uncertain"
        self._image_downgrades.extend(changes)
        return operation

    def _prepare_dream_op(self, operation, simulated, pages, prepared, next_claim, viewed_images):
        if not isinstance(operation, dict):
            raise SomniError("dream operation must be an object")
        op = operation.get("op")
        if not isinstance(op, str):
            raise SomniError("dream operation type is invalid")
        if op == "page":
            page = self._validate_page(operation, simulated, pages)
            prepared.append(("page", page))
            pages[page["slug"]] = page
            return next_claim
        if op == "skip":
            kinds = _privacy_module().KINDS
            if set(operation) != {"op", "ref", "kind"} or operation["kind"] not in list(kinds):
                raise SomniError(f'skip is {{"op":"skip","ref":"t000012","kind":...}} with a kind of {", ".join(kinds)}, and nothing else')
            if not isinstance(operation["ref"], str) or operation["ref"] not in self._records_by_id:
                raise SomniError(f"skip names {operation['ref']!r}, which is not a record this pass can see")
            prepared.append(("skip", {"ref": operation["ref"], "kind": operation["kind"]}))
            return next_claim
        if op == "promote":
            if set(operation) != {"op", "claim_id", "salience"}:
                raise SomniError("promote needs exactly claim_id and salience")
            claim_id, salience = operation["claim_id"], operation["salience"]
            if claim_id not in simulated or simulated[claim_id]["state"] != "active":
                raise SomniError("promote targets an invalid or non-active claim")
            if type(salience) is not int or not simulated[claim_id]["salience"] < salience <= 5:
                raise SomniError("promote must raise salience (up to 5)")
            prepared.append(("promote", {"claim_id": claim_id, "salience": salience}))
            simulated[claim_id]["salience"] = salience
            return next_claim
        if op == "drop_page":
            slug = operation.get("slug")
            if set(operation) != {"op", "slug", "reason"} or not isinstance(slug, str) or slug not in pages:
                raise SomniError("drop_page needs an existing slug and a reason")
            if not isinstance(operation["reason"], str) or not operation["reason"].strip():
                raise SomniError("drop_page needs a reason")
            prepared.append(("drop_page", {"slug": slug, "reason": operation["reason"]}))
            del pages[slug]
            return next_claim
        if op in {"add", "correct", "update", "merge"}:
            _require_claim_capacity(len(simulated), self._limit("max_claims"))
            allowed = {"op", "text", "gist", "status", "salience", "standing"}
            allowed |= {"claim_ids"} if op == "merge" else {"evidence", "links"}
            replacing = op in {"correct", "update"}
            if replacing:
                allowed.add("claim_id")
            if op == "merge":
                unproved = operation.get("status") == "verified" and not all(
                    item.get("quote") or item.get("image_sha256")
                    for item in self._merge_evidence(self._merge_parents(operation.get("claim_ids"), simulated), simulated))
                if unproved or "evidence" in operation:
                    raise SomniError("a merge keeps the evidence of its claims and takes none of its own"
                                      + (". Theirs isn't all exact quotes, so this one can't be verified" if unproved else "")
                                      + f". Leave evidence out{' and use status uncertain' if unproved else ''}, or correct one of the "
                                      "claims with the quotes you have and retract the others")
            if set(operation) - allowed:
                raise SomniError(f"{op} has unknown field(s): {', '.join(sorted(map(str, set(operation) - allowed)))}; "
                                  f"it takes {', '.join(sorted(allowed - {'op'}))}")
            if replacing and "claim_id" not in operation:
                raise SomniError(f"{op} needs the claim_id of the claim it replaces")
            replaces = operation.get("claim_id") if replacing else None
            if replacing and (not isinstance(replaces, str) or not CLAIM_ID.fullmatch(replaces)
                    or replaces not in simulated or simulated[replaces]["state"] != "active"):
                raise SomniError(f"{'correction' if op == 'correct' else 'update'} targets an invalid or non-active claim")
            claim_id = f"n{next_claim:06d}"
            status = operation.get("status")
            if status is None and replaces is not None:
                # An update or correction that leaves out status keeps the old claim's, if its evidence still proves it.
                proved = all(isinstance(item, dict) and (item.get("quote") or item.get("image_sha256"))
                             for item in operation.get("evidence") or [None])
                status = simulated[replaces]["status"] if proved else "uncertain"
            claim = {"id": claim_id, "text": operation.get("text"), "status": status,
                     "salience": operation.get("salience", 3), "evidence": operation.get("evidence"),
                     "links": operation.get("links", [])}
            if "gist" in operation:
                claim["gist"] = operation["gist"]
            # A corrected, updated or merged preference stays standing unless the operation says standing: false.
            inherited = any(simulated[parent].get("standing") for parent in
                            ([replaces] if replaces else operation.get("claim_ids", []) if op == "merge" else [])
                            if isinstance(parent, str) and parent in simulated)
            standing = operation.get("standing", inherited)
            if standing is not True and standing is not False:
                raise SomniError("standing must be true or false")
            if standing:
                claim["standing"] = True
            if replaces is not None:
                claim["replaces"] = replaces
            if op == "update":
                claim["change"] = "changed"
            if op == "merge":
                parents = self._merge_parents(operation.get("claim_ids"), simulated)
                claim.update(merged_from=parents, links=parents, evidence=self._merge_evidence(parents, simulated))
                claim["status"] = operation.get("status", "uncertain")
                claim["provenance_sha256"] = self._merge_digest(claim, self._records_by_id, simulated)
            evidence = self._validate_evidence(claim["evidence"], self._records_by_id, claim["status"])
            if op != "merge":
                claim["evidence"] = evidence
            claim.update(self._claim_context(evidence, self._records_by_id))
            self._validate_claim(claim, self._records_by_id, simulated)
            self._check_cited_images(evidence)
            if op != "merge":
                _require_viewed_images(evidence, viewed_images)
            prepared.append(("add", claim))
            simulated[claim_id] = {**claim, "state": "active", **self._insisted(claim, simulated)}
            if replaces:
                self._supersede(simulated, claim)
            next_claim += 1
        elif op == "retract":
            if set(operation) != {"op", "claim_id", "reason", "evidence"}:
                expected = {"op", "claim_id", "reason", "evidence"}
                missing, extra = sorted(expected - set(operation)), sorted(map(str, set(operation) - expected))
                raise SomniError("retract takes exactly claim_id, reason and evidence"
                                  + (f"; missing {', '.join(missing)}" if missing else "")
                                  + (f"; unknown {', '.join(extra)}" if extra else ""))
            claim_id = operation["claim_id"]
            if (not isinstance(claim_id, str) or not CLAIM_ID.fullmatch(claim_id)
                    or claim_id not in simulated or simulated[claim_id]["state"] != "active"):
                raise SomniError("retraction targets an invalid or non-active claim")
            if not isinstance(operation["reason"], str) or not operation["reason"].strip():
                raise SomniError("retraction needs a reason")
            if simulated[claim_id].get("insisted") and operation["reason"].strip().lower().startswith("privacy"):
                raise SomniError(f"the user insisted on keeping {claim_id}: privacy is no reason to retract it")
            evidence = self._validate_evidence(operation["evidence"], self._records_by_id)
            self._check_cited_images(evidence)
            _require_viewed_images(evidence, viewed_images)
            prepared.append(("retract", {"claim_id": claim_id, "reason": operation["reason"], "evidence": evidence}))
            simulated[claim_id]["state"] = "retracted"
        else:
            raise SomniError("unknown dream operation")
        return next_claim

    def _commit_dream(self, proposal_bytes, prepared, next_claim, rejected, opts=PassOptions(), *, author="dream",
                      insisted_claims=(), claim_checks=None, downgrades=(), forgot=None, merge=None):
        """Commit one pass. ``insisted_claims`` holds the IDs of new claims the user said to keep anyway, ``claim_checks``
        {ID: verdict}. ``merge`` (somni/merge.py) is {"records": encoded imported records, "count", "head": the
        transcript after them, "bound" and "bound_head": where the pass reviewed through, "report": what it records}: the
        imported records, the claim changes and the pass are then one atomic commit."""
        words = [body for op, body in prepared if op == "action"]
        known = {(ref, kind) for ref, skip in self.skips().items() for kind in skip["kinds"]}
        kept = self._insisted_refs()  # the user has already been told, and answered
        skipped = []
        for op, body in prepared:
            if op == "skip" and body not in skipped:
                skipped.append(body)
        prepared = [(op, body) for op, body in prepared if op not in ("action", "skip")]
        wiki_events = []
        wiki_seq, wiki_head = self.state.get("wiki_events", 0), self.state.get("wiki_head", ZERO_HASH)
        for op, body in prepared:
            if op in ("page", "drop_page"):
                wiki_seq += 1
                event = {"schema": SCHEMA, "seq": wiki_seq, "op": op, "prev_sha256": wiki_head, **_salt(),
                         **({"page": body} if op == "page" else body)}
                wiki_events.append(event)
                wiki_head = sha(event)
        page_ops = len(prepared) - len([1 for op, _ in prepared if op not in ("page", "drop_page")])
        prepared = [(op, body) for op, body in prepared if op not in ("page", "drop_page")]
        note_events = []
        note_seq = self.state["note_events"]
        notes_head = self.state["notes_head"]
        at = _stamp(_now())
        for op, body in prepared:
            note_seq += 1
            event = {"schema": SCHEMA, "seq": note_seq, "op": op, "at": at,
                     "prev_sha256": notes_head, **_salt(), **({"claim": body} if op == "add" else body),
                     **({"insisted": True} if op == "add" and body["id"] in insisted_claims else {}),
                     **({"check": claim_checks[body["id"]]} if claim_checks and op == "add" and body["id"] in claim_checks else {})}
            note_events.append(event)
            notes_head = sha(event)
        pass_number = self.state["dream_count"] + 1
        count = self.state["transcript_count"] if opts.snapshot is None else opts.snapshot
        head = self.state["transcript_head"] if opts.snapshot is None else _record_hash(self.transcript[opts.snapshot - 1])
        if merge is not None:
            count, head = merge["bound"], merge["bound_head"]
        dream = {"schema": SCHEMA, "seq": pass_number, "transcript_count": count, "at": at,
                 "transcript_head": head, "operation_count": len(prepared),
                 "input_bytes": len(proposal_bytes),
                 "input_tokens_estimate": token_estimate(proposal_bytes), "prev_sha256": self.state["dreams_head"], **_salt()}
        merged = sum(op == "add" and "merged_from" in body for op, body in prepared)
        dream["added_count"] = sum(op == "add" for op, _ in prepared) - merged
        dream["merged_count"] = merged
        if added := [body["id"] for op, body in prepared if op == "add"]:
            dream["added_ids"] = added  # the claims this pass created, so a session can show them
        if words:
            dream["actions"] = words
            dream["operation_count"] += len(words)
        if author != "dream":
            dream["author"] = author
        if opts.snapshot is not None and opts.backlog:
            dream["backlog"] = True  # one pass of a backlog: it reviewed records up to its snapshot only
        elif opts.snapshot is not None:
            dream["live"] = True  # a daydream: committed while recording continued past its snapshot
        if downgrades:
            dream["image_downgrades"] = list(downgrades)
        if opts.personal_skipped:
            dream["personal_skipped"] = opts.personal_skipped
        if opts.personal_deferred:
            dream["personal_deferred"] = sorted(opts.personal_deferred)
        if opts.personal_reviewed:
            dream["personal_reviewed"] = sorted(opts.personal_reviewed)
        if skipped or opts.redreamed:
            dream["privacy"] = _privacy_module().fingerprint(dream["salt"], strict=opts.strict)
        if skipped:
            dream["skipped"] = skipped  # sensitive details left out: the record and the kind, never the detail
            dream["operation_count"] += len(skipped)
            if news := sorted({body["kind"] for body in skipped if (body["ref"], body["kind"]) not in known
                               and body["ref"] not in kept}):
                dream["skipped_new"] = news  # what the user hasn't been told about yet
        if opts.redreamed:
            dream["redreamed"] = sorted(opts.redreamed)
        if forgot:
            dream["forgot"] = forgot  # {seq: sha256 of the stub} for the records this night forgets
        if opts.usage:
            dream["usage"] = opts.usage  # what the dreaming model reported spending, up to this submission
        if opts.shown is not None:
            dream["shown"] = sorted(opts.shown)  # the memories the dreamer had in view (see trace.py)
        if wiki_events:
            dream["page_operations"] = len(wiki_events)
            dream["operation_count"] += page_ops
        if rejected:
            dream["rejected"] = rejected
        if merge is not None and "report" in merge:
            dream["merge"] = merge["report"]
        note_bytes = [_encode_log_record(event) for event in note_events]
        wiki_bytes = [_encode_log_record(event) for event in wiki_events]
        entries = {}
        if note_bytes:
            entries["notes.jsonl"] = note_bytes
        if wiki_bytes:
            wiki_path = self.store / "wiki.jsonl"
            if not os.path.lexists(wiki_path):
                os.close(os.open(wiki_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600))
            entries["wiki.jsonl"] = wiki_bytes
        entries["dreams.jsonl"] = [_encode_log_record(dream)]
        if merge is not None and merge["records"]:
            entries = {"transcript.jsonl": merge["records"], **entries}
        self._commit_logs(entries, {
            **self.state, "note_events": note_seq, "notes_head": notes_head, "next_claim": next_claim,
            "dream_count": pass_number, "dreams_head": sha(dream),
            **({"wiki_events": wiki_seq, "wiki_head": wiki_head} if wiki_bytes else {}),
            **({"transcript_count": merge["count"], "transcript_head": merge["head"]} if merge is not None else {}),
        })

    def _cache_key(self, kind, head=None):
        if kind not in FAILURE_KINDS:
            raise SomniError(f"dream kind must be one of {', '.join(FAILURE_KINDS)}")
        transcript_head = self.state["transcript_head"] if head is None else _record_hash(self.transcript[head - 1])
        # A committed pass changes dream_count, so a cache never outlives the attempt it belongs to.
        return {"kind": kind, "transcript_head": transcript_head, "dream_count": self.state["dream_count"]}

    def cache_dream_read(self, read, head=None):
        """Keep one evidence read of the current dream: {kind, tool, args, text, images?: [{ref, sha256}]}."""
        if not isinstance(read, dict) or set(read) - {"kind", "tool", "args", "text", "images"}:
            raise SomniError("a cached dream read is {kind, tool, args, text, images?}")
        tool, text, images = read.get("tool"), read.get("text"), read.get("images", [])
        if not isinstance(tool, str) or not re.fullmatch(r"somni_[a-z_]{1,40}", tool) or not isinstance(text, str):
            raise SomniError("a cached dream read needs a Somni tool name and its result text")
        if not isinstance(images, list) or len(images) > MAX_RECORD_IMAGES or not all(
                isinstance(i, dict) and set(i) == {"ref", "sha256"} and isinstance(i["ref"], str)
                and EVIDENCE_ID.fullmatch(i["ref"]) and isinstance(i["sha256"], str) and SHA256.fullmatch(i["sha256"])
                for i in images):
            raise SomniError("cached dream images are [{ref, sha256}]")
        args = read.get("args")
        if len(canonical(args).encode("utf-8")) > 2_000:
            args = {"omitted": "arguments over 2000 bytes"}
        with self._locked():
            self._load_locked()
            key = self._cache_key(read.get("kind"), head)
            path = self.store / CACHE_FILE
            _no_symlink(path)
            cache = self._read_cache()
            if cache.get("key") != key:
                cache = {"key": key, "started": _dt.datetime.now(_dt.timezone.utc).isoformat(timespec="seconds"), "reads": []}
            entry = {"tool": tool, "args": args, "text": _clip_record(text, MAX_CACHE_TEXT, b" [cached excerpt truncated]"),
                     **({"images": images} if images else {})}
            if entry not in cache["reads"]:
                cache["reads"] = (cache["reads"] + [entry])[-MAX_CACHE_READS:]
            cache["updated"] = _dt.datetime.now(_dt.timezone.utc).isoformat(timespec="seconds")
            _write_text_atomic(path, json.dumps(cache, ensure_ascii=False) + "\n")
        return len(cache["reads"])

    def _read_cache(self):
        try:
            cache = json.loads((self.store / CACHE_FILE).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        return cache if isinstance(cache, dict) and isinstance(cache.get("reads"), list) else {}

    def cached_dream_reads(self, kind, max_age_seconds=3600, head=None):
        """The reads an interrupted attempt made on these same records, if it was recent enough; else []."""
        if type(max_age_seconds) is not int or not 0 <= max_age_seconds <= 7 * 86400:
            raise SomniError("max_age_seconds must be 0-604800")
        self.load()
        cache = self._read_cache()
        if not max_age_seconds or cache.get("key") != self._cache_key(kind, head):
            return []
        try:  # age from the latest read, so an attempt that keeps reading stays fresh
            updated = _dt.datetime.fromisoformat(cache.get("updated") or cache["started"])
        except (KeyError, TypeError, ValueError):
            return []
        if (_dt.datetime.now(_dt.timezone.utc) - updated).total_seconds() > max_age_seconds:
            return []
        return cache["reads"]

    def clear_dream_cache(self):
        try:
            (self.store / CACHE_FILE).unlink()
        except FileNotFoundError:
            pass

    def record_dream_failure(self, failure, context=None):
        """Log a dream attempt that committed nothing: its cause, where a fault came from, and what it had used.

        The log sits beside the hash-chained logs, not in them: it describes the dreamer, not the subject.
        """
        if not isinstance(failure, dict) or set(failure) - {"cause", "kind", "category", "stage", "detail", "reads",
                                                            "submissions", "images"}:
            raise SomniError("a dream failure is {cause, kind, category?, stage?, detail?, reads?, submissions?, images?}")
        if failure.get("cause") not in FAILURE_CAUSES or failure.get("kind") not in FAILURE_KINDS:
            raise SomniError(f"dream failure cause must be one of {', '.join(FAILURE_CAUSES)} "
                              f"and kind one of {', '.join(FAILURE_KINDS)}")
        category, stage = failure.get("category", CAUSE_CATEGORY.get(failure["cause"])), failure.get("stage")
        if category not in (None, *FAILURE_CATEGORIES) or stage not in (None, *FAILURE_STAGES):
            raise SomniError(f"dream failure category must be one of {', '.join(FAILURE_CATEGORIES)} "
                              f"and stage one of {', '.join(FAILURE_STAGES)}")
        detail = failure.get("detail", "")
        if not isinstance(detail, str):
            raise SomniError("dream failure detail must be text")
        entry = {"at": _dt.datetime.now(_dt.timezone.utc).isoformat(timespec="seconds"), "cause": failure["cause"],
                 "kind": failure["kind"], **({"category": category} if category else {}),
                 **({"stage": stage} if stage else {}), 
                 # This log gets pasted into bug reports, so it is masked whatever privacy.secrets says.
                 "detail": " ".join(_privacy_module().mask(detail)[0].split())[:500]}
        for key in ("reads", "submissions", "images"):
            value = failure.get(key, 0)
            if type(value) is not int or not 0 <= value <= 10_000:
                raise SomniError(f"dream failure {key} must be a count")
            entry[key] = value
        with self._locked():
            self._load_locked()
            entry["transcript_count"] = self.state["transcript_count"]
            if (context or {}).get("run_label") is not None:
                entry["run_label"] = str(context["run_label"])[:200]
            path = self.store / FAILURES_FILE
            _no_symlink(path)
            line = json.dumps(entry, ensure_ascii=False, sort_keys=True) + "\n"
            if path.exists() and path.stat().st_size + len(line) > MAX_FAILURES_BYTES:
                # Keep the newest half; a header line carries the count of every entry dropped so far.
                old = self._failure_rows(path.read_text(encoding="utf-8").splitlines())
                kept = old["entries"][len(old["entries"]) // 2:]
                header = {"dropped": old["dropped"] + len(old["entries"]) - len(kept)}
                _write_text_atomic(path, "".join(json.dumps(row, ensure_ascii=False, sort_keys=True) + "\n"
                                                 for row in [header, *kept]))
            with open(path, "a", encoding="utf-8") as handle:
                handle.write(line)
                handle.flush()
                os.fsync(handle.fileno())
        return entry

    @staticmethod
    def _failure_rows(rows):
        out = {"dropped": 0, "entries": []}
        for row in rows:
            try:
                value = json.loads(row)
            except ValueError:
                continue
            if isinstance(value, dict) and set(value) == {"dropped"} and type(value["dropped"]) is int:
                out["dropped"] += value["dropped"]
            elif isinstance(value, dict) and value.get("cause") in FAILURE_CAUSES:
                out["entries"].append(value)
        return out

    def dream_failures(self):
        """Counts of failed dream attempts by cause, kind and category, with the latest one. An entry written before
        categories existed gets the one its cause implies."""
        path = self.store / FAILURES_FILE
        if not path.is_file():
            return {"total": 0, "by_cause": {}, "by_kind": {}, "by_category": {}}
        rows = self._failure_rows(path.read_text(encoding="utf-8").splitlines())
        by_cause, by_kind, by_category = {}, {}, {}
        for entry in rows["entries"]:
            by_cause[entry["cause"]] = by_cause.get(entry["cause"], 0) + 1
            by_kind[entry.get("kind", "dream")] = by_kind.get(entry.get("kind", "dream"), 0) + 1
            category = entry.get("category", CAUSE_CATEGORY.get(entry["cause"]))
            if category:
                category = category if category in FAILURE_CATEGORIES else "unknown"  # a newer Somni's
                by_category[category] = by_category.get(category, 0) + 1
        return {"total": len(rows["entries"]) + rows["dropped"], "by_cause": dict(sorted(by_cause.items())),
                "by_kind": dict(sorted(by_kind.items())), "by_category": dict(sorted(by_category.items())),
                **({"dropped": rows["dropped"]} if rows["dropped"] else {}),
                **({"last": rows["entries"][-1]} if rows["entries"] else {})}
