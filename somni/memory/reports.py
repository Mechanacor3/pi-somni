"""Counts and readable reports about a store."""

from collections import Counter

from .clock import _forget_setting
from .constants import LIMIT_KEYS, SEGMENTED_LOGS, STATUSES
from .dreams import _dream_summary
from .hashing import canonical, token_estimate


class Reports:
    def metrics(self):
        transcript_bytes = sum(len((canonical(item) + "\n").encode("utf-8")) for item in self.transcript)
        note_bytes = sum(len((canonical(item) + "\n").encode("utf-8")) for item in self.note_log)
        dream_input = sum(item["input_bytes"] for item in self.dreams)
        return {
            "transcript_records": len(self.transcript), "transcript_bytes": transcript_bytes,
            "transcript_tokens_estimate": token_estimate(b"x" * transcript_bytes),
            "note_events": len(self.note_log), "active_claims": sum(c["state"] == "active" for c in self.claims.values()),
            "note_bytes": note_bytes, "note_tokens_estimate": token_estimate(b"x" * note_bytes),
            "dream_passes": len(self.dreams), "dream_input_bytes": dream_input,
            "wiki_pages": len(self.pages), "wiki_links": sum(len(p["links"]) for p in self.pages.values()),
            "journal_days": len(self.journal), "journal_last": max(self.journal, default=None),
            "dream_input_tokens_estimate": sum(item["input_tokens_estimate"] for item in self.dreams),
            "local_memory_processing_usd": 0,
        }

    def status(self):
        active = {status: 0 for status in sorted(STATUSES)}
        for claim in self.claims.values():
            if claim["state"] == "active":
                active[claim["status"]] += 1
        return {
            "phase": self.state["phase"], "transcript_count": self.state["transcript_count"],
            "undreamed": self.state["transcript_count"] - (self.dreams[-1]["transcript_count"] if self.dreams else 0),
            "undreamed_turns": sum(r["source"] == "ordinary_observation" and r["text"].startswith("USER:")
                                   and not any(t == "contributor" or t.startswith("contributor:") for t in r.get("tags", ()))
                                   for r in self.transcript[self.dreams[-1]["transcript_count"] if self.dreams else 0:]),
            "transcript_head": self.state["transcript_head"], "active_claims_by_status": active,
            "claim_count": len(self.claims), "dream_count": self.state["dream_count"],
            "last_pass": _dream_summary(self.dreams[-1]) if self.dreams else None,
            "action_words": sorted(self.action_words()),
            "segments": {name.split(".")[0]: len(self._segments(name)) for name in SEGMENTED_LOGS},
            "transcript_live_records": self.state["transcript_count"]
            - sum(segment["count"] for segment in self._segments("transcript.jsonl")),
            "limits": {key: self._limit(key) for key in LIMIT_KEYS},
            "dream_failures": self.dream_failures(),
            "forgotten": self.forgotten_counts(),
            "forgetting": {"after_days": (forget := _forget_setting())[0], **({"problem": forget[1]} if forget[1] else {})},
            "claims_by_strength": dict(Counter(self.strength(claim)["level"] for claim in self.claims.values()
                                               if claim["state"] == "active")),
            "past_claims": sum(claim["state"] == "past" for claim in self.claims.values()),
            "outcomes": self.outcome_counts(),
            "journal": {"days": len(self.journal), "last": max(self.journal, default=None)},
            **({"word_use": use} if (use := self.word_use()) else {}),
        }

    def report(self):
        metrics = self.metrics()
        lines = [
            "# Somni memory report", "",
            f"- Subject: `{self.manifest['subject_id']}`",
            f"- Lineage / attempt: `{self.manifest['lineage_id']}` / `{self.manifest['attempt_id']}`",
            f"- Transcript: {metrics['transcript_records']} records, {metrics['transcript_bytes']} bytes, ~{metrics['transcript_tokens_estimate']} tokens",
            f"- Notes: {metrics['active_claims']} active claims / {metrics['note_events']} events, {metrics['note_bytes']} bytes, ~{metrics['note_tokens_estimate']} tokens",
            f"- Dreaming: {metrics['dream_passes']} passes, {metrics['dream_input_bytes']} input bytes, ~{metrics['dream_input_tokens_estimate']} input tokens",
            "- Local memory processing cost: $0 (external model-review cost is not known to this store)", "",
            "## Current claims", "",
        ]
        for claim in sorted(self.claims.values(), key=lambda item: item["id"]):
            refs = ", ".join(item["ref"] for item in claim["evidence"])
            lines.append(f"- **{claim['id']}** [{claim['state']}; {claim['status']}; evidence: {refs}] {claim['text']}")
            if claim.get("retraction_reason"):
                lines.append(f"  Retraction: {claim['retraction_reason']}")
        if not self.claims:
            lines.append("- No claims.")
        if self.pages:
            lines.extend(["", "## Wiki pages", ""])
            for page in sorted(self.pages.values(), key=lambda p: p["slug"]):
                lines.append(f"### {page['title']} (`{page['slug']}`, v{page['version']}; claims: {', '.join(page['claims'])})")
                lines.extend(["", page["body"], ""])
        lines.extend(["", "## Evidence transcript", ""])
        for record in self.transcript:
            lines.append(f"- **{record['id']}** `{record['source']}` — {record['text']}")
        if not self.transcript:
            lines.append("- No transcript records.")
        lines.extend(["", "Verified describes the evidence check. Assess semantic proof from the cited excerpts and images.", ""])
        return "\n".join(lines)
