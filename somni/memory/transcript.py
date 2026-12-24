"""Recording what the agent saw and said, and outcomes reported from outside."""

import re
from collections import Counter

from .clock import _now, _stamp
from .constants import (
    CLAUSE_END, DEFAULT_IMAGE_BYTES, DENIAL, MAX_CALL_MS, MAX_IMAGE_BYTES, MAX_RECORD_CALLS, MAX_RECORD_IMAGES,
    OUTCOME_REPORT_CHARS, OUTCOME_SCAN, OUTCOME_VERDICTS, PERSONAL, SCHEMA, SHOWN_ID, SOURCES, SUCCESS_CLAIM,
)
from .errors import SomniError
from .evidence import _strip_personal
from .files import _encode_log_record
from .hashing import _is_erased, _record_hash, _salt, sha
from .images import _image_bytes
from .siblings import _privacy_module


def _call_timings(calls):
    """Validate an action word's nested-call timings: [{tool, ok, start_ms, ms}], in call order."""
    if not isinstance(calls, list) or len(calls) > MAX_RECORD_CALLS:
        raise SomniError(f"call timings must be a list of at most {MAX_RECORD_CALLS}")
    out = []
    for call in calls:
        if (not isinstance(call, dict) or set(call) != {"tool", "ok", "start_ms", "ms"}
                or not isinstance(call["tool"], str) or not 0 < len(call["tool"]) <= 128 or type(call["ok"]) is not bool
                or any(type(call[k]) is not int or not 0 <= call[k] <= MAX_CALL_MS for k in ("start_ms", "ms"))):
            raise SomniError("each call timing is {tool, ok, start_ms, ms} with non-negative integer milliseconds")
        out.append({"tool": call["tool"], "ok": call["ok"], "start_ms": call["start_ms"], "ms": call["ms"]})
    return out


def _record_context(run_label=None, tags=None):
    def label(value):
        return (isinstance(value, str) and value.strip() and value.isprintable()
                and len(value.encode("utf-8")) <= 96)

    if run_label is not None and not label(run_label):
        raise SomniError("run label must be printable text up to 96 bytes")
    if tags is not None and (not isinstance(tags, list) or len(tags) > 8 or not all(map(label, tags))):
        raise SomniError("tags must be an array of up to 8 printable strings, each up to 96 bytes")
    return {**({"run_label": run_label} if run_label else {}), **({"tags": sorted(set(tags))} if tags else {})}


def _clip_record(text, max_bytes, marker=b" [truncated]"):
    data = text.encode("utf-8")
    if len(data) <= max_bytes:
        return text
    if max_bytes <= len(marker):
        return "!" * max_bytes
    return data[:max_bytes - len(marker)].decode("utf-8", errors="ignore") + marker.decode()


def _user_words(record):
    """A record of the user's own words: a message in the owning session or a peer session (session:LABEL), not a
    contributor's prompt (a sub-agent's "user" is the agent that started it). Source and tags survive forgetting, so this holds on reload."""
    return record.get("source") == "ordinary_observation" and not any(
        tag == "contributor" or tag.startswith("contributor:") for tag in record.get("tags", []))


def says_done(text):
    """Whether a report claims success (True), says that it isn't there (False), or neither (None)."""
    denied, start = None, 0
    for end in [*CLAUSE_END.finditer(text), None]:
        clause = text[start:end.start() if end else len(text)]
        start = end.end() if end else start
        if end and end[0] == "?":
            continue
        for claim in SUCCESS_CLAIM.finditer(clause):
            if not DENIAL.search(clause[:claim.start()]):
                return True
            denied = False
    return denied


class Transcript:
    def record(self, source, text, **kwargs):
        return self.record_many([(source, text)], **kwargs)[0]

    _removed = ()  # the kinds of secret masked since the session last asked

    def _mask(self, text):
        """Text without secrets, whatever it is about to be written to."""
        P = _privacy_module()
        mode = P.secrets_mode()
        if not isinstance(text, str) or mode == "keep":
            return text
        text, kinds = P.mask(text, hint=mode == "hint")
        if kinds:
            self._removed = [*self._removed, *kinds]
        return text

    def _mask_operation(self, operation, insisted=False):
        """A dream operation with its secrets masked, except in a claim the user insisted on: a pass that corrects or
        merges such a claim may carry over what it says."""
        removed = self._removed
        masked = _privacy_module().mask_operation(operation, self._mask)
        if masked == operation:
            return masked
        if not insisted:
            merged = operation.get("claim_ids")
            parents = [operation.get("claim_id"), *(merged if isinstance(merged, list) else [])]
            texts = [claim["text"] for p in parents if isinstance(p, str) and (claim := self.claims.get(p)) and claim.get("insisted")]
            mask = _privacy_module().mask
            if not texts or any(mask(operation[key], allowed=texts)[1] for key in ("text", "gist")
                                if isinstance(operation.get(key), str)):
                return masked
        self._removed = removed  # it was kept, so there is nothing to report
        return {**masked, **{key: operation[key] for key in ("text", "gist") if key in operation}}

    def removed_secrets(self):
        """{kind: how many} masked since this was last called."""
        removed, self._removed = self._removed, ()
        return {kind: removed.count(kind) for kind in sorted(set(removed))}

    def record_many(self, items, *, context=None, images=(), omitted_images=0, clip=False,
                    image_bytes=DEFAULT_IMAGE_BYTES, resize=None, tool_ok=None, calls=None, via_word=None,
                    word_stamp=None, outcome=None, shown=None, after=None):
        """Append several (source, text) records under one lock.

        `shown` lists the memories and records an agent's reply had been shown since `after`, its session's last reply
        (see trace.py).

        `calls` ([{tool, ok, start_ms, ms}]) times an action word's nested calls on the word's own result.
        """
        items = [(source, self._mask(text)) for source, text in items]
        if not items:
            return []
        if calls is not None:
            calls = _call_timings(calls)
            if len(items) != 1 or items[0][0] != "tool_result":
                raise SomniError("call timings require one tool result")
        if via_word is not None and (not isinstance(via_word, str) or not re.fullmatch(r"[a-z][a-z0-9_]{0,39}", via_word)
                                     or len(items) != 1 or items[0][0] != "tool_result"):
            raise SomniError("via_word names the action word that made one tool call")
        if (shown or after) and (len(items) != 1 or items[0][0] != "agent_output"
                                 or not all(isinstance(i, str) and SHOWN_ID.fullmatch(i) for i in [*(shown or ()), *([after] if after else [])])):
            raise SomniError("shown lists the IDs one agent reply had in view")
        context = _record_context(**(context or {}))
        if tool_ok is not None and (type(tool_ok) is not bool or len(items) != 1 or items[0][0] != "tool_result"):
            raise SomniError("tool status requires one tool result")
        if len(images) > MAX_RECORD_IMAGES or type(omitted_images) is not int or omitted_images < 0:
            raise SomniError("invalid tool result image list or omission count")
        if type(image_bytes) is not int or not 0 <= image_bytes <= MAX_IMAGE_BYTES:
            raise SomniError(f"image byte cap must be 0..{MAX_IMAGE_BYTES}")
        for source, text in items:
            if not isinstance(source, str) or source not in SOURCES:
                raise SomniError("invalid transcript source")
        is_outcome = items[0][0] == "outcome"
        if any(source == "outcome" for source, _ in items) and (len(items) != 1 or not isinstance(outcome, dict)):
            raise SomniError("outcomes are recorded one at a time, with record_outcome")
        if outcome is not None and not is_outcome:
            raise SomniError("outcome details need an outcome record")
        with self._locked():
            self._load_locked()
            max_bytes = self._limit("max_record_bytes")
            if any(not isinstance(text, str) or not text.strip() or (not clip and len(text.encode("utf-8")) > max_bytes)
                   for _, text in items):
                raise SomniError("transcript text is empty or too large")
            if self.state["phase"] != "open" and not is_outcome:  # an outcome arrives after the session, often
                raise SomniError("recording requires an open subject session")
            if self.state["transcript_count"] + len(items) > self._limit("max_transcript_records"):
                raise SomniError("transcript record limit reached; seal the bounded attempt")
            if (images or omitted_images) and (len(items) != 1 or items[0][0] not in ("tool_result", "outcome")):
                raise SomniError("images can only attach to one tool result or outcome at a time")
            attachments = []
            for image in images:
                decoded = _image_bytes(image, image_bytes, resize)
                stored = self._store_image(*decoded) if decoded else None
                if stored:
                    attachments.append(stored)
                else:
                    omitted_images += 1
            seq, head, encoded, ids, records = self.state["transcript_count"], self.state["transcript_head"], [], [], []
            at = _stamp(_now())
            for source, text in items:
                seq += 1
                record = {"schema": SCHEMA, "seq": seq, "id": f"t{seq:06d}", "source": source, "at": at,
                          "text": _clip_record(text, max_bytes) if clip else text, "prev_sha256": head, **_salt(), **context}
                if clip and record["text"] != text:
                    record["original_text_bytes"] = len(text.encode("utf-8"))
                if tool_ok is not None:
                    record["tool_ok"] = tool_ok
                if calls:
                    record["calls"] = calls
                if via_word:
                    record["via_word"] = via_word
                if word_stamp:
                    record["word"] = word_stamp
                if shown:
                    record["shown"] = sorted(set(shown))
                if after:
                    record["after"] = after
                if is_outcome:
                    record["outcome"] = outcome
                if attachments:
                    record["images"] = attachments
                if omitted_images:
                    record["omitted_images"] = omitted_images
                head = sha(record)
                encoded.append(_encode_log_record(record))
                ids.append(record["id"])
                records.append(record)
            self._commit_logs({"transcript.jsonl": encoded}, {
                **self.state, "transcript_count": seq, "transcript_head": head,
            })
            self.transcript.extend(records)
            self._records_by_id.update(zip(ids, records))
        return ids

    def _plan_excerpts(self, records, origin, operations):
        """Stage just the cited words. The original hash still connects a copy to its source for amnesia."""
        if not origin or len(origin) > 1024:
            raise SomniError("import origin must be a store path")
        quotes, known = {}, {}
        for op in operations:
            for item in op.get("evidence", []):
                if not item["ref"].startswith(PERSONAL):
                    words = quotes.setdefault(item["ref"], [])
                    if item.get("quote") and item["quote"] not in words:
                        words.append(item["quote"])
        for r in self.transcript:
            if r.get("imported", {}).get("from") == origin and not _is_erased(r):
                known.setdefault(r["imported"]["sha256"], []).append(r)
        seq, head, added, mapping = self.state["transcript_count"], self.state["transcript_head"], [], {}
        for ref, words in sorted(quotes.items()):
            original = records[ref]
            digest = _record_hash(original)
            previous = next((r for r in known.get(digest, []) if all(q in r["text"] for q in words)), None)
            if previous:
                mapping[ref] = previous["id"]
                continue
            seq += 1
            text = "\n…\n".join(words) or "[source cited without a quote]"
            if _user_words(original) and not text.startswith("USER: "):
                text = "USER: " + text
            if len(text.encode()) > self._limit("max_record_bytes"):
                raise SomniError("personal excerpts are too long, cite shorter quotes")
            copy = {"schema": SCHEMA, "seq": seq, "id": f"t{seq:06d}", "source": original["source"],
                    "at": original.get("at", _stamp(_now())), "text": self._mask(text), "prev_sha256": head, **_salt(),
                    **({"tags": ["contributor"]} if original["source"] == "ordinary_observation" and not _user_words(original) else {}),
                    "imported": {"from": origin, "ref": ref, "sha256": digest}}
            head = sha(copy)
            added.append(copy)
            mapping[ref] = copy["id"]
        if seq > self._limit("max_transcript_records"):
            raise SomniError("transcript record limit reached")
        mapped = [{**op, "evidence": [{**item, "ref": mapping.get(item["ref"], _strip_personal(item["ref"]))}
                                      for item in op["evidence"]]} if "evidence" in op else op for op in operations]
        return mapped, mapping, added, {"records": [_encode_log_record(r) for r in added], "count": seq, "head": head,
                                        "bound": seq, "bound_head": head}

    def record_outcome(self, text, *, by=None, verdict=None, run_label=None, tags=None, images=(),
                       image_bytes=DEFAULT_IMAGE_BYTES, resize=None):
        """Record what happened from outside the agent: a verdict, CI or test output, a review, the user's report.

        Works with or without an open session. ``run_label`` names the run it concerns, matching that run's records
        (SOMNI_RUN_LABEL); ``by`` says who reported it (grader, ci, reviewer, user); ``verdict`` is pass, fail or mixed.
        """
        details = {}
        if by is not None:
            if not isinstance(by, str) or not by.strip() or not by.isprintable() or len(by.encode("utf-8")) > 40:
                raise SomniError("outcome 'by' must be printable text up to 40 bytes, such as ci, grader or reviewer")
            details["by"] = by.strip()
        if verdict is not None:
            if verdict not in OUTCOME_VERDICTS:
                raise SomniError(f"outcome verdict must be one of {', '.join(OUTCOME_VERDICTS)}")
            details["verdict"] = verdict
        return self.record_many([("outcome", text)], context={"run_label": run_label, "tags": tags}, images=images,
                                image_bytes=image_bytes, resize=resize, outcome=details)[0]

    def outcome_report(self, record):
        """The agent's report an outcome judges: in the same run (or, with no run label, among unlabelled records),
        before the outcome, the last agent output that says whether it worked, else the last agent output. None if none."""
        position = record["seq"] - 1
        label = record.get("run_label")
        last = claimed = None
        for earlier in reversed(self.transcript[max(0, position - OUTCOME_SCAN):position]):
            if earlier.get("run_label") != label:
                continue
            if earlier["source"] == "outcome":
                if last or claimed:
                    break  # an earlier outcome already judged what came before it
                continue
            if earlier["source"] != "agent_output":
                continue
            last = last or earlier
            if (said := says_done(earlier["text"])) is not None:
                claimed = earlier if said else None
                break
        chosen = claimed or last
        if chosen is None:
            return None
        text = chosen["text"]
        return {"ref": chosen["id"], "text": text[:OUTCOME_REPORT_CHARS] + (" …" if len(text) > OUTCOME_REPORT_CHARS else ""),
                "claimed_success": claimed is not None,
                "overclaim": claimed is not None and record.get("outcome", {}).get("verdict") == "fail"}

    def verdicts(self):
        """{record ID: {"ref": outcome, "verdict"}} for the tool results made in a run that an outcome judged: those of its
        run label since the outcome before. Without a run label, only those of the last turn, since nobody said which
        work it was about."""
        out, open_runs, last = {}, {}, {}
        for record in self.transcript:
            label = record.get("run_label")
            if record["source"] == "outcome":
                if verdict := record.get("outcome", {}).get("verdict"):
                    last[label] = open_runs.pop(label, None) or last.get(label, [])  # a second opinion judges the same calls
                    out.update(dict.fromkeys(last[label], {"ref": record["id"], "verdict": verdict}))
            elif record["source"] == "tool_result":
                open_runs.setdefault(label, []).append(record["id"])
            elif label is None and record["text"].startswith("USER:"):
                open_runs.pop(None, None)
                last.pop(None, None)
        return out

    def outcome_counts(self):
        outcomes = [r for r in self.transcript if r["source"] == "outcome"]
        if not outcomes:
            return {"records": 0}
        verdicts = Counter(r.get("outcome", {}).get("verdict", "none") for r in outcomes)
        reports = [self.outcome_report(r) for r in outcomes]
        evidence = {item["ref"] for claim in self.claims.values() if claim["state"] == "active" for item in claim["evidence"]}
        return {"records": len(outcomes), "by_verdict": dict(sorted(verdicts.items())),
                "overclaims": sum(bool(report and report["overclaim"]) for report in reports),
                "cited_by_active_claims": sum(r["id"] in evidence for r in outcomes)}

    def outcome_refs(self, claim):
        return [item["ref"] for item in claim["evidence"]
                if self._records_by_id.get(item["ref"], {}).get("source") == "outcome"]

    def undreamed_outcomes(self):
        reviewed = self.dreams[-1]["transcript_count"] if self.dreams else 0
        return [r for r in self.transcript[reviewed:] if r["source"] == "outcome"]
