"""Trace a memory back to what it rests on, or a record forward to every memory it may have shaped.

The store is a directed graph: records (t000001), claims (n000001), wiki pages (page:slug), journal days (journal:DATE) and
action words (word:name), each with edges from what it was built on. Nothing here writes to the store.

Edges come in three widths, and a trace follows every edge up to the width asked for:

  cited     what the store says a memory rests on: a claim's evidence, the claims it merged, the claims a page cites,
            the records a word's tests or a journal entry cite
  likely    and what it was probably built on without citing it: the claim it replaced; the prompt and tool results of
            the turn an agent's reply answers; the memories that reply was shown (with recording.shown); and an older
            memory or record that holds a name or number of a claim's which nothing the claim cites holds
  possible  and whatever was in view: every record the pass that wrote a claim reviewed, the session's earlier replies,
            and the memories the dreamer was shown (with recording.shown; without it, every older memory)

A narrow trace misses influence nobody cited; a wide one names memories that only stood nearby. Each result carries the
narrowest width that reaches it and one short path, so a reader can judge it.
"""
import re
from collections import deque

from somni.memory.errors import SomniError

WIDTHS = ("cited", "likely", "possible")
REF = re.compile(r"\bt\d{6}\b")
NODE = re.compile(r"t\d{6}|(?:p:)?n\d{6}|page:[a-z0-9][a-z0-9/-]*|journal:\d{4}-\d{2}-\d{2}|word:[a-z][a-z0-9_]*")


WORD = re.compile(r"[^\W_]{3,}")
RARE_SHARE, RARE_COUNT = 0.08, 5  # a borrowed detail is in at most this share of the store's texts, or this many
SENTENCE = re.compile(r"(?:^|[.!?:;|\n\"“(]|->)\s*$")


def _details(text):
    """The names and numbers in a text: words with a digit, and capitalised words that don't merely start a sentence."""
    return {m[0].casefold() for m in WORD.finditer(text) if any(c.isdigit() for c in m[0])
            or (m[0][0].isupper() and not SENTENCE.search(text[max(0, m.start() - 8):m.start()]))}


class TraceError(SomniError):
    pass


def _stream(record):
    """Records of sessions that ran side by side interleave; their tags tell them apart."""
    return next((t for t in record.get("tags", ()) if t.split(":")[0] in ("session", "contributor")), "")


class Graph:
    """The store's provenance edges: ``parents[node] = {parent: (width, why)}``, and ``children`` the other way."""

    def __init__(self, memory, width="possible"):
        self.memory = memory
        self.parents, self.children = {}, {}
        self._records()
        self._claims(width)
        if width != "cited":
            self._borrowed()
        self._documents()

    def _edge(self, node, parent, width, why):
        if node == parent:
            return
        known = self.parents.setdefault(node, {})
        if parent not in known or WIDTHS.index(width) < WIDTHS.index(known[parent][0]):
            known[parent] = (width, why)
            self.children.setdefault(parent, {})[node] = (width, why)

    def _records(self):
        turns = {}  # per stream: the records since its last prompt, prompt included
        for record in self.memory.transcript:
            rid, stream = record["id"], _stream(record)
            self.parents.setdefault(rid, {})
            if record["source"] == "ordinary_observation":
                turns[stream] = [rid]
                continue
            if record["source"] == "agent_output":
                for earlier in turns.get(stream, ()):
                    self._edge(rid, earlier, "likely", "the same turn")
                for seen in record.get("shown", ()):
                    self._edge(rid, seen, "likely", "shown to the agent")
                if record.get("after"):
                    self._edge(rid, record["after"], "possible", "earlier in the session")
            turns.setdefault(stream, []).append(rid)

    def _claims(self, width):
        for claim in self.memory.claims.values():
            cid = claim["id"]
            self.parents.setdefault(cid, {})
            for item in claim["evidence"]:
                self._edge(cid, item["ref"], "cited", "cites")
            for parent in claim.get("merged_from", ()):
                self._edge(cid, parent, "cited", "merged from")
            for parent in claim.get("links", ()):
                self._edge(cid, parent, "likely", "linked")
            if claim.get("replaces"):
                self._edge(cid, claim["replaces"], "likely", "updated" if claim.get("change") == "changed" else "corrected")
        self.pass_of = {cid: dream for dream in self.memory.dreams for cid in dream.get("added_ids", ())}
        if width != "possible":
            return  # linking each pass to all earlier claims can require millions of edges
        reviewed = 0
        for dream in self.memory.dreams:
            added, count = dream.get("added_ids", ()), dream["transcript_count"]
            said = next((r["id"] for r in reversed(self.memory.transcript[:count]) if r.get("shown") or r.get("after")), None)
            for cid in added:
                for record in self.memory.transcript[reviewed:count]:
                    self._edge(cid, record["id"], "possible", "reviewed in the same pass")
                for seen in dream["shown"] if "shown" in dream else (c for c in self.memory.claims if c < added[0]):
                    self._edge(cid, seen, "possible", "in the dreamer's view" if "shown" in dream else "an older memory")
                if said and dream.get("live"):  # a forked daydream holds its session's conversation
                    self._edge(cid, said, "possible", "the session it dreamed about")
            reviewed = max(reviewed, count)

    def _borrowed(self):
        """A dream that joins a new message to an older memory often cites only the message. The join shows in the text: a
        name or number, rare in the store, that nothing cited holds and an older memory or record does."""
        memory = self.memory
        texts = {**{r["id"]: r["text"] for r in memory.transcript}, **{c["id"]: c["text"] for c in memory.claims.values()}}
        words = {node: {w.casefold() for w in WORD.findall(text)} for node, text in texts.items()}
        holders = {}
        for node, held in words.items():
            for word in held:
                holders.setdefault(word, []).append(node)
        for claim in memory.claims.values():
            cid = claim["id"]
            known = [p for p, (width, _) in self.parents[cid].items() if width != "possible" and p in words]
            known += [q for p in known if p[0] == "t" for q, (width, _) in self.parents[p].items()
                      if width != "possible" and q in words]
            unexplained = _details(claim["text"]).difference(*(words[p] for p in known))
            dream = self.pass_of.get(cid)
            bound = dream["transcript_count"] if dream else max((int(i["ref"][1:]) for i in claim["evidence"]), default=0)
            first = dream["added_ids"][0] if dream else cid
            shared = {}
            for word in unexplained:
                if len(holders[word]) > max(RARE_COUNT, RARE_SHARE * len(words)):
                    continue
                for node in holders[word]:
                    if node < first if node[0] == "n" else (
                            int(node[1:]) <= bound and memory._records_by_id[node]["source"] != "agent_output"):
                        shared.setdefault(node, []).append(word)
            for node, held in shared.items():
                self._edge(cid, node, "likely", "holds " + ", ".join(sorted(held)[:4]) + ", which nothing cited does")

    def _documents(self):
        for slug, page in self.memory.pages.items():
            for ref in page.get("claims", ()):
                self._edge(f"page:{slug}", ref, "cited", "cites")
        for day, entry in self.memory.journal.items():
            for ref in [*entry.get("records", ()), *entry.get("claims", ())]:
                self._edge(f"journal:{day}", ref, "cited", "cites")
        for name, word in self.memory.action_words().items():
            for ref in sorted(set(REF.findall(str(word.get("tests"))))):
                self._edge(f"word:{name}", ref, "cited", "tested on")

    def walk(self, start, edges, width):
        """{node: (width, distance, previous node, why)} for all that ``start`` reaches, each by its narrowest path."""
        found = {node: ("cited", 0, None, None) for node in start}
        for level in WIDTHS[:WIDTHS.index(width) + 1]:  # finish each width before widening, so a path is as narrow as it can be
            queue = deque(sorted(found, key=lambda n: found[n][1]))
            while queue:
                node = queue.popleft()
                for other, (edge, why) in edges.get(node, {}).items():
                    if other not in found and WIDTHS.index(edge) <= WIDTHS.index(level):
                        found[other] = (level, found[node][1] + 1, node, why)
                        queue.append(other)
        return found


def _path(found, node):
    steps = []
    while node is not None:
        _, _, previous, why = found[node]
        steps.append({"id": node, **({"why": why} if why else {})})
        node = previous
    return steps[::-1]


def _check(graph, ids, width):
    if width not in WIDTHS:
        raise TraceError(f"width is one of {', '.join(WIDTHS)}")
    if not ids:
        raise TraceError("name at least one record, claim, page, journal day or word")
    for node in ids:
        if not isinstance(node, str) or not NODE.fullmatch(node):
            raise TraceError(f"{node!r} is not an ID such as t000123, n000123, page:slug, journal:2026-01-31 or word:name")
        if node not in graph.parents and node not in graph.children:
            raise TraceError(f"{node} is not in this memory")


def _describe(memory, node):
    if node in memory._records_by_id:
        record = memory._records_by_id[node]
        return {"kind": "record", "source": record["source"], "at": record.get("at"), "text": record["text"],
                **({"forgotten": record["forgotten"]["sha256"]} if "forgotten" in record else {})}
    if node in memory.claims:
        claim = memory.claims[node]
        return {"kind": "claim", "state": claim["state"], "status": claim["status"], "text": claim["text"]}
    kind, _, name = node.partition(":")
    if kind == "page":
        return {"kind": "page", "text": memory.pages[name]["title"] if name in memory.pages else f"{name} (dropped)"}
    return {"kind": kind if kind in ("journal", "word") else "elsewhere", "text": name}


def sources(memory, node, width="likely", graph=None):
    """Everything ``node`` rests on, nearest first. ``root`` marks a record with nothing behind it at this width: a
    prompt, a tool result, an outcome."""
    graph = graph or Graph(memory, width)
    _check(graph, [node], width)
    found = graph.walk([node], graph.parents, width)
    limit = WIDTHS.index(width)
    rows = []
    for other, (level, distance, _, _) in found.items():
        if other == node:
            continue
        behind = any(WIDTHS.index(w) <= limit for w, _ in graph.parents.get(other, {}).values())
        rows.append({"id": other, "width": level, "distance": distance, "root": not behind, "path": _path(found, other),
                     **_describe(memory, other)})
    return sorted(rows, key=lambda r: (WIDTHS.index(r["width"]), r["distance"], r["id"]))


def affected(memory, ids, width="likely", graph=None):
    """Everything built on ``ids``, the likeliest first. A claim's ``rests`` says how much of what it cites is reached:
    "all", "part" (it also cites something else, which may or may not be enough without this) or "none" (reached only by
    edges nobody cited)."""
    ids = list(dict.fromkeys(ids))
    graph = graph or Graph(memory, width)
    _check(graph, ids, width)
    found = graph.walk(ids, graph.children, width)
    rows = []
    for other, (level, distance, _, _) in found.items():
        if other in ids:
            continue
        row = {"id": other, "width": level, "distance": distance, "path": _path(found, other), **_describe(memory, other)}
        if other in memory.claims:
            cited = [item["ref"] for item in memory.claims[other]["evidence"]]
            hit = sum(ref in found and WIDTHS.index(found[ref][0]) <= WIDTHS.index(level) for ref in cited)
            row["rests"] = "all" if hit == len(cited) else "part" if hit else "none"
        rows.append(row)
    return sorted(rows, key=lambda r: (WIDTHS.index(r["width"]), r["distance"], r["id"]))


def render(node, rows, direction, *, chars=160):
    """A trace as text for a person or an agent."""
    if not rows:
        return f"{node}: nothing found {'behind' if direction == 'sources' else 'built on'} it at this width.\n"
    lines = [f"{node}: {len(rows)} {'behind it' if direction == 'sources' else 'built on it'}"]
    for width in WIDTHS:
        group = [r for r in rows if r["width"] == width]
        if not group:
            continue
        lines.append(f"\n{width} ({len(group)})")
        for r in group:
            text = " ".join(r["text"].split())
            text = text if len(text) <= chars else text[:chars].rstrip() + " …"
            notes = [r["at"][:10]] if r.get("at") else []  # which of two sources is newer often settles it
            notes += [r[k] for k in ("state", "status") if k in r] + (["root"] if r.get("root") else [])
            notes += [f"rests {r['rests']}"] if r.get("rests") else []
            route = " > ".join(s["id"] for s in r["path"]) + f" ({r['path'][-1].get('why', '')})"
            lines.append(f"- {r['id']} [{', '.join(notes) or r['kind']}] {text}\n    {route}")
    return "\n".join(lines) + "\n"
