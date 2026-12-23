"""Word matching: stems, BM25 and the part of a page worth showing."""

import functools
import math
import re
from collections import Counter


def _search_fields(record):
    return (record["text"], record.get("run_label", ""), *record.get("tags", []))


def search_text(record):
    """The text a record's search vectors are made from, and keyed by."""
    return " ".join(_search_fields(record))


_STOP = frozenset("""a an and are as at be by can do does for from has have if in into is it its of on or
that the their then this to was were when which while will with you your i me my we our they them""".split())


def _claim_labels(claim):
    return claim.get("run_labels", []) + claim.get("tags", [])


def _page_excerpt(body, max_bytes):
    if len(body.encode("utf-8")) <= max_bytes:
        return body
    marker = "\n…"
    remaining = max_bytes - len(marker.encode("utf-8"))
    if remaining < 24:
        return ""
    headings = list(re.finditer(r"(?m)^ {0,3}(#{1,6})[ \t]+([^\n]+)", body))
    for number, heading in enumerate(headings):
        if re.match(r"(?:procedure|steps|workflow)\b", heading[2], re.IGNORECASE):
            end = next((h.start() for h in headings[number + 1:] if len(h[1]) <= len(heading[1])), len(body))
            body = body[heading.start():end]
            break
    sections = re.split(r"(?m)(?=^ {0,3}#{1,6}[ \t]+)", body)
    sections = [section.strip() for section in sections if section.strip()]
    excerpt = []
    for section in sections:
        size = len(section.encode("utf-8")) + (2 if excerpt else 0)
        if size > remaining:
            break
        excerpt.append(section)
        remaining -= size
    if not excerpt:
        prefix = sections[0].encode("utf-8")[:remaining].decode("utf-8", errors="ignore")
        complete_lines, _, _ = prefix.rpartition("\n")
        if complete_lines and not re.fullmatch(r"#{1,6}[ \t]+[^\n]*", complete_lines.strip()):
            prefix = complete_lines
        excerpt.append(prefix.rstrip())
    return "\n\n".join(excerpt) + marker


def _bm25(docs, items, query):
    q_terms = set(_terms(query))
    if not docs or not q_terms:
        return []
    avg = (sum(len(d) for d in docs) / len(docs)) or 1.0
    counts = [Counter(d) for d in docs]
    df = Counter(term for doc in counts for term in doc.keys() & q_terms)
    scored = []
    for item, doc, frequencies in zip(items, docs, counts):
        score = 0.0
        norm = 1.2 * (0.25 + 0.75 * len(doc) / avg)
        for term in sorted(frequencies.keys() & q_terms):
            tf = frequencies[term]
            idf = math.log(1 + (len(docs) - df[term] + 0.5) / (df[term] + 0.5))
            score += idf * tf * 2.2 / (tf + norm)
        if score > 0:
            scored.append((score, item))
    scored.sort(key=lambda x: -x[0])
    return scored


_SUFFIXES = ("ations", "ation", "ings", "ing", "edly", "ed", "ies", "es", "s")


@functools.lru_cache(maxsize=65_536)  # every prompt ranks every claim, and their words repeat
def _stem(term):
    """Tiny suffix stripper so cancel/cancelled/cancellation(s) and refund/refunds/refunded match."""
    for suffix in _SUFFIXES:
        if term.endswith(suffix) and len(term) - len(suffix) >= 3:
            term = term[: -len(suffix)] + ("y" if suffix == "ies" else "")
            break
    if len(term) > 3 and term[-1] == term[-2] and term[-1] not in "aeiouslz":
        term = term[:-1]
    if len(term) > 3 and term.endswith("ll"):
        term = term[:-1]
    return term


def _terms(text):
    return [_stem(t) for t in re.findall(r"[a-z0-9]+", text.casefold()) if t not in _STOP and len(t) > 1]
