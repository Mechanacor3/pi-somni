"""What a dream or daydream is given to read."""

from .constants import DEFAULT_DREAM_RECORDS, DEFAULT_DREAM_RECORD_BYTES, MAX_RECORD_BYTES, MAX_RECORD_IMAGES
from .errors import SomniError
from .transcript import _clip_record

ALLOW_RECORDS = 32  # left-out records judged against the privacy settings in one call
DAYDREAM_OVERLAP = 8  # records before the last pass's head that a daydream sees again, for context


def _recent(memory, include_images, viewed, *, record_limit=DEFAULT_DREAM_RECORDS,
            record_bytes=DEFAULT_DREAM_RECORD_BYTES, head=None, related=False, backlog=False, refs=None, personal=False):
    """The records a dream reviews: the newest `record_limit` up to the head. A daydream (`head` set) starts a few
    records before the last pass's head instead, so it doesn't resend records earlier passes already reviewed.

    With `backlog`, a night dream facing more unreviewed records than it can take reviews the oldest of them first,
    and says how far it got (`through`, a transcript count to bind its pass to) and how many wait (`remaining`).

    With `refs`, it reviews those records only, all of which an earlier pass has already reviewed."""
    if type(record_limit) is not int or not 1 <= record_limit <= DEFAULT_DREAM_RECORDS:
        raise SomniError(f"dream record limit must be 1-{DEFAULT_DREAM_RECORDS}")
    if type(record_bytes) is not int or not 64 <= record_bytes <= MAX_RECORD_BYTES:
        raise SomniError(f"dream record excerpt must be 64-{MAX_RECORD_BYTES} bytes")
    records = memory.transcript if head is None else memory.transcript[:head]
    reviewed = None
    chunk = {}
    last = memory.dreams[-1]["transcript_count"] if memory.dreams else 0
    if refs is not None:
        records = [memory._records_by_id[ref] for ref in sorted(refs)]
        chunk = {"through": last, "remaining": max(0, len(records) - record_limit)}
        records = records[:record_limit]
    elif head is None and backlog and personal and (pending := memory.personal_pending()):
        # Spend the normal window on deferred sources first. Never rewind the main review cursor or
        # silently advance it past new records displaced by those sources.
        review = pending[:record_limit]
        free = record_limit - len(review)
        through = min(len(records), last + free)
        chunk = {"personal_review": review}
        remaining = len(pending) - len(review) + len(records) - through
        if remaining:
            chunk.update(through=through, remaining=remaining)
        selected = set(review)
        for r in reversed(records[:through]):
            if len(selected) >= record_limit:
                break
            selected.add(r["id"])
        records = [memory._records_by_id[ref] for ref in sorted(selected)]
    elif head is None and backlog and len(records) - last > record_limit:
        start = max(0, last - DAYDREAM_OVERLAP)
        if start:
            reviewed = records[start - 1]["id"]
        through = last + record_limit
        chunk = {"through": through, "remaining": len(records) - through}
        records = records[start:through]
    if head is not None and memory.dreams:
        start = min(max(0, memory.dreams[-1]["transcript_count"] - DAYDREAM_OVERLAP), max(0, len(records) - DAYDREAM_OVERLAP))
        if start:
            reviewed = records[start - 1]["id"]  # this record and those before it were reviewed by earlier passes
        records = records[start:]
    if not chunk:
        records = records[-record_limit:]
    attachments = []
    budget = 1024 * 1024
    viewed.clear()
    if include_images:
        for record in reversed(records):
            for descriptor in record.get("images", []):
                ref, digest = record["id"], descriptor["sha256"]
                if (ref, digest) in viewed or descriptor["bytes"] > budget:
                    continue
                try:
                    image = memory.image(ref, digest)
                except (SomniError, OSError):
                    continue  # Keep the text and descriptor available for inspection.
                attachments.append({"ref": ref, "sha256": digest, "image": image})
                viewed.add((ref, digest))
                budget -= descriptor["bytes"]
                if len(attachments) == MAX_RECORD_IMAGES:
                    break
            if len(attachments) == MAX_RECORD_IMAGES:
                break
    excerpts = [{**r, "text": _clip_record(r["text"], record_bytes, b" [excerpt truncated]"),
                 **({"report": report} if r["source"] == "outcome" and (report := memory.outcome_report(r)) else {})}
                for r in records]
    claims = memory.related_claims(records) if related else []
    return {"records": excerpts, "attachments": attachments, **({"reviewed_through": reviewed} if reviewed else {}),
            **({"claims": claims} if claims else {}), **chunk}


def _whole(memory, refs):
    """Skipped records that may be dreamed again, while their text is whole."""
    return [ref for ref in _redreamed(memory, refs) if "forgotten" not in memory._records_by_id[ref]]


def _redreamed(memory, refs):
    known = memory.skips()
    if not isinstance(refs, list) or not all(isinstance(ref, str) and ref in known for ref in refs):
        raise SomniError("redreamed lists records an earlier pass skipped")
    return refs
