"""Search, recall and the index put in front of the agent."""

import math
import re

from .clock import FAINT_BELOW, _now
from .constants import CLAIM_ID, DEFAULT_INJECTION_BYTES, EVIDENCE_ID, MAX_INJECTION_BYTES, _ref_number
from .errors import SomniError
from .ranking import _bm25, _claim_labels, _page_excerpt, _search_fields, _terms, search_text
from .siblings import _embed_module


def _validate_index_request(bound, query=""):
    if type(bound) is not int or not 256 <= bound <= MAX_INJECTION_BYTES:
        raise SomniError(f"injection bound must be 256-{MAX_INJECTION_BYTES} bytes")
    if not isinstance(query, str):
        raise SomniError("injection query must be text")


class Recall:
    def search(self, query, limit=20):
        if not isinstance(query, str) or not query.strip() or len(query) > 256 or not 1 <= limit <= 50:
            raise SomniError("invalid search query or limit")
        if EVIDENCE_ID.fullmatch(query.strip()):
            record = self._records_by_id.get(query.strip())
            if record is not None:
                return [record]
        text = query.strip()
        quoted = len(text) > 2 and text[0] == text[-1] == '"'
        needle = (text[1:-1] if quoted else query).casefold()

        fields = _search_fields
        exact = {record["seq"] for record in self.transcript if any(needle in value.casefold() for value in fields(record))}
        if quoted:  # an exact phrase, as asked: newest first, since a limit should cut the oldest
            return [record for record in reversed(self.transcript) if record["seq"] in exact][:limit]
        # Words, ranked: records holding the whole query come first, then BM25 over each record's words, newer
        # winning ties. Agents search in words ("Series B announcement approval"), which rarely appear together verbatim.
        cache = self.__dict__.setdefault("_search_terms", {})  # seq -> (fields, terms): a session searches often

        def terms(record):
            key = fields(record)
            hit = cache.get(record["seq"])
            if hit is None or hit[0] != key:  # forgetting replaces a record's text
                hit = cache[record["seq"]] = (key, _terms(" ".join(key)))
            return hit[1]

        ranked = {record["seq"]: score for score, record in
                  _bm25([terms(record) for record in self.transcript], self.transcript, query)}
        meaning = _embed_module().rank(self, self.transcript, search_text, query)
        if meaning is not None:  # fuse word and meaning rankings by reciprocal rank
            words = {seq: position for position, seq in
                     enumerate(sorted(ranked, key=lambda s: (ranked[s], s), reverse=True))}
            ranked = {seq: (1 / (60 + words[seq]) if seq in words else 0.0) +
                      (1 / (60 + meaning[seq]) if seq in meaning else 0.0) for seq in {*words, *meaning}}
        hits = [record for record in self.transcript if record["seq"] in exact or record["seq"] in ranked]
        hits.sort(key=lambda r: (r["seq"] in exact, ranked.get(r["seq"], 0.0), r["seq"]), reverse=True)
        return hits[:limit]

    def recall(self, query, limit=3):
        """Rank active claims for ``query``: lexical BM25 over claim text, then salience.

        Deterministic and local.  Returns claim dicts (with ``score``), best first.
        """
        if not isinstance(query, str) or not query.strip() or len(query) > 2_000 or not 1 <= limit <= 50:
            raise SomniError("invalid recall query or limit")
        # Past claims (true until the world changed) are recalled too, ranked below current ones, so a question
        # about how things were can be answered. Corrected and retracted claims are not: they were wrong.
        candidates = [claim for claim in self.claims.values() if claim["state"] in ("active", "past")]
        if not candidates:
            return []
        if CLAIM_ID.fullmatch(query.strip()):
            candidates = [claim for claim in candidates if claim["id"] == query.strip()]
        contexts = {claim["id"]: _claim_labels(claim) for claim in candidates}
        docs = [_terms(" ".join([claim["text"], *contexts[claim["id"]]])) for claim in candidates]
        scores = {claim["id"]: score for score, claim in _bm25(docs, candidates, query)}
        phrase = query.strip().casefold()
        hits = []
        for claim in candidates:
            score = scores.get(claim["id"], 0) * (1 + 0.1 * claim["salience"]) * (1 if claim["state"] == "active" else 0.5)
            exact = claim["id"] == query.strip() or any(phrase == label.casefold() for label in contexts[claim["id"]])
            if exact or score:
                hits.append((exact, score, claim))
        hits.sort(key=lambda item: (-item[0], -item[1], -item[2]["salience"], item[2]["id"]))
        now = _now()
        out = []
        for _, score, claim in hits[:limit]:
            extra = {"strength": self.strength(claim, now)}
            if outcomes := self.outcome_refs(claim):
                extra["outcome_evidence"] = outcomes
            if claim["state"] == "past":
                extra["until"] = self.record_time(claim.get("until_ref"))
            elif history := self.history(claim):
                extra["history"] = history
            out.append({**claim, **extra, "score": round(score, 4)})
        return out

    def recall_pages(self, query, limit=3):
        """Rank wiki pages for ``query`` with BM25 over title and body (title counted twice)."""
        if not isinstance(query, str) or not query.strip() or not 1 <= limit <= 50:
            raise SomniError("invalid recall query or limit")
        stale = self.stale_pages()
        pages = [page for slug, page in self.pages.items() if slug not in stale]
        if not pages:
            return []
        docs = [_terms(f"{p['title']} {p['title']} {p['body']}") for p in pages]
        return [{**page, "score": round(score, 4)} for score, page in _bm25(docs, pages, query)[:limit]]

    def _index_ranks(self, claims, pages, query):
        prompt = " ".join(query.casefold().split())
        labels = {claim["id"]: _claim_labels(claim) for claim in claims}
        matches = {}
        for label in {label for values in labels.values() for label in values}:
            phrase = " ".join(label.casefold().split())
            # Match a whole context label inside a longer prompt. Give more specific phrases precedence.
            if phrase in prompt and re.search(rf"(?<!\w){re.escape(phrase)}(?!\w)", prompt):
                matches[label] = len(phrase.split())
        claim_docs = [_terms(" ".join([c["text"], *labels[c["id"]]])) for c in claims]
        claim_scores = {c["id"]: score for score, c in _bm25(claim_docs, claims, prompt)}
        now = _now()
        activation = {c["id"]: self.strength(c, now)["activation"] for c in claims}
        # A relevant memory that has faded ranks a little lower: ACT-R's retrieval probability scales its score.
        available = {key: 1 / (1 + math.exp(-(value - FAINT_BELOW) / 0.4)) for key, value in activation.items()}
        claim_ranks = {
            c["id"]: (max((matches.get(label, 0) for label in labels[c["id"]]), default=0),
                      claim_scores.get(c["id"], 0) * (1 + 0.1 * c["salience"]) * (0.6 + 0.4 * available[c["id"]]),
                      activation[c["id"]], max(_ref_number(item["ref"]) for item in c["evidence"]), c["salience"], c["id"])
            for c in claims
        }
        page_docs = [_terms(f"{p['title']} {p['title']} {p['slug']} {p['body']}") for p in pages]
        page_scores = {p["slug"]: score for score, p in _bm25(page_docs, pages, prompt)}
        page_ranks = {}
        for page in pages:
            cited = [claim_ranks[ref] for ref in page["claims"]]
            salience = sum(rank[4] for rank in cited) / (len(cited) or 1)
            page_ranks[page["slug"]] = (max((rank[0] for rank in cited), default=0),
                                       page_scores.get(page["slug"], 0) * (1 + 0.1 * salience),
                                       max((rank[2] for rank in cited), default=FAINT_BELOW - 1), salience)
        return claim_ranks, page_ranks

    def inject(self, max_bytes=DEFAULT_INJECTION_BYTES, *, query="", words=None, prefix=""):
        """The bounded index injected before each agent turn.  ``words`` names the action
        words registered as tools in this session; up to five are listed, ranked by the query."""
        _validate_index_request(max_bytes, query)
        header = "# Subject memory index\nClaims are interpretations. Use evidence IDs to inspect the transcript.\n"
        active = [claim for claim in self.claims.values() if claim["state"] == "active"]
        now = _now()
        timing = {claim["id"]: self.describe_time(claim, now) for claim in active}
        if any(timing.values()):
            header += ("Dates say when a memory was last seen or used, or since when it holds. It is still the latest "
                       "you know unless something newer says otherwise: answer with it and give its date.\n")
        lines = [header]
        remaining = max_bytes - len(header.encode("utf-8"))
        standing_lines, shown = self._index_standing(active, timing, remaining // 3, prefix)
        lines += standing_lines
        remaining -= sum(len(line.encode("utf-8")) for line in standing_lines)
        active = [claim for claim in active if claim["id"] not in shown]
        outcome_lines = self._index_outcomes(remaining // 4)
        lines += outcome_lines
        remaining -= sum(len(line.encode("utf-8")) for line in outcome_lines)
        if words:
            word_lines = self._index_words(words, query, min(remaining // 4, 1536))
            lines += word_lines
            remaining -= sum(len(line.encode("utf-8")) for line in word_lines)
        page_budget = remaining // 2
        stale = self.stale_pages()
        pages = [page for slug, page in sorted(self.pages.items()) if slug not in stale]
        page_ranks = {}
        if query.strip():
            claim_ranks, page_ranks = self._index_ranks(active, pages, query)
            pages.sort(key=lambda page: page_ranks[page["slug"]], reverse=True)
            active.sort(key=lambda claim: claim_ranks[claim["id"]], reverse=True)
        else:
            now = _now()
            strength = {claim["id"]: self.strength(claim, now)["activation"] for claim in active}
            active.sort(key=lambda claim: (-claim["salience"], -strength[claim["id"]], claim["id"]))

        included_body = False
        for page in pages:
            line = f"- page `{page['slug']}`: {page['title']}\n"
            size = len(line.encode("utf-8"))
            if size > page_budget:
                continue
            rank = page_ranks.get(page["slug"], (0, 0))
            if not included_body and (rank[0] or rank[1]):
                excerpt = _page_excerpt(page["body"], page_budget - size - 3)
                if excerpt:
                    line += f"\n{excerpt}\n\n"
                    size = len(line.encode("utf-8"))
                    included_body = True
            lines.append(line)
            page_budget -= size
            remaining -= size

        omitted = 0
        for claim in active:
            refs = ",".join(prefix + item["ref"] for item in claim["evidence"])
            labels = ", ".join(_claim_labels(claim))
            context = f" (context: {labels[:160]})" if labels else ""
            text = claim.get("gist", claim["text"])
            when = f" ({timing[claim['id']]})" if timing[claim["id"]] else ""
            backed = ", outcome-backed" if self.outcome_refs(claim) else ""
            line = (f"- {prefix}{claim['id']} [{claim['status']}{backed}; salience={claim['salience']}; evidence={refs}] "
                    f"{text}{when}{context}\n")
            size = len(line.encode("utf-8"))
            if size > remaining:
                omitted += 1
                continue
            lines.append(line)
            remaining -= size
        if omitted:
            suffix = f"- … {omitted} additional active claims omitted; use somni_recall for more.\n"
            if len(suffix.encode("utf-8")) <= remaining:
                lines.append(suffix)
        return "".join(lines)

    @staticmethod
    def _index_standing(active, timing, budget, prefix):
        """Lines for standing claims, listed whatever the query: how the user wants work done shouldn't depend on the
        prompt mentioning it. Returns the lines and the IDs shown; one that doesn't fit stays in the ranked list."""
        standing = sorted((c for c in active if c.get("standing")), key=lambda c: (-c["salience"], c["id"]))
        if not standing:
            return [], set()
        lines = ["How the user wants work done (standing; follow these without being reminded, unless the user now "
                 "says otherwise):\n"]
        used, shown = len(lines[0].encode("utf-8")), set()
        for claim in standing:
            refs = ",".join(prefix + item["ref"] for item in claim["evidence"])
            when = f" ({timing[claim['id']]})" if timing.get(claim["id"]) else ""
            line = f"- {prefix}{claim['id']} [standing; evidence={refs}] {claim.get('gist', claim['text'])}{when}\n"
            size = len(line.encode("utf-8"))
            if used + size > budget:
                continue
            lines.append(line)
            used += size
            shown.add(claim["id"])
        return (lines, shown) if shown else ([], set())

    def _index_outcomes(self, budget, limit=3, chars=160):
        """Lines for the newest outcomes no dream has reviewed yet, so the next session sees them before a dream."""
        pending = self.undreamed_outcomes()[-limit:]
        if not pending:
            return []
        lines = ["Outcomes since the last dream (from outside the agent; about whether work succeeded they outrank its "
                 "own reports):\n"]
        for record in reversed(pending):
            details = record.get("outcome", {})
            labels = "; ".join(filter(None, [details.get("by"), details.get("verdict"),
                                             record.get("run_label") and f"run: {record['run_label'][:40]}"]))
            text = " ".join(record["text"].split())
            report = self.outcome_report(record)
            said = ""
            if report and report["overclaim"]:
                said = f" (the agent had reported success in {report['ref']})"
            lines.append(f"- {record['id']} [{labels or 'outcome'}] {text[:chars]}{'…' if len(text) > chars else ''}{said}\n")
        used = 0
        kept = []
        for line in lines:
            size = len(line.encode("utf-8"))
            if used + size > budget:
                break
            kept.append(line)
            used += size
        return kept if len(kept) > 1 else []
