"""What the backend answers: one handler per request method, each saying what it needs."""

from dataclasses import dataclass
import os

from .constants import (
    DEFAULT_DREAM_IMAGES, DEFAULT_DREAM_RECORDS, DEFAULT_DREAM_RECORD_BYTES, DEFAULT_IMAGE_BYTES, MAX_ACTION_TOOLS,
    MAX_DREAM_IMAGES, MAX_INPUT_BYTES, PERSONAL, SOMNI_VERSION,
)
from .errors import SomniError
from .exact import _keen_exact, _keen_sync
from .hashing import _record_hash, canonical
from .memory import SomniMemory
from .passes import _dream_actions, _dream_request
from .personal import _dream_layered, _layered_index, _layered_recall, _personal_claim, _personal_record
from .recall import _validate_index_request
from .recent import ALLOW_RECORDS, _recent, _redreamed, _whole
from .siblings import _action_module, _privacy_module, _share_module
from .words import _word_stamp

HANDLERS = {}


@dataclass
class _Session:
    """The memory a request is for, and this session's part in it."""
    memory: SomniMemory
    writable: bool  # it owns recording
    context: dict | None = None
    image_bytes: int = DEFAULT_IMAGE_BYTES
    resize: tuple | None = None
    viewed: set | None = None  # images this dream has looked at
    actions: bool = False
    daydream: int | None = None  # the record a daydream reads up to
    contributor: bool = False
    peer: bool = False
    personal: SomniMemory | None = None
    shown: object = None


def _handles(*methods, owner=False, but=None, daydream=True, actions=False):
    """Register a handler. ``owner``: only for the session that owns recording, or one whose part is ``but`` (a second Pi
    on the store may append records as a contributor, such as a sub-agent, or save notes as a peer, another session of the
    user's). ``daydream`` False: not from a daydream. ``actions``: only with action words on."""
    def register(function):
        for method in methods:
            HANDLERS[method] = (function, owner, but, daydream, actions)
        return function
    return register


def _handle_request(memory, method, args, **session):
    s = _Session(memory, **session)
    function, owner, but, in_daydream, actions = HANDLERS.get(method, (None, False, None, True, False))
    if function is None or (actions and not s.actions):
        raise SomniError(f"unknown Somni backend method: {method}")
    if s.daydream is not None and not in_daydream:
        raise SomniError("a daydream may only read memory and submit its pass")
    if owner and not s.writable and not (but and getattr(s, but)):
        raise SomniError("Somni memory changes require the session that owns recording")
    return function(s, args)


# --- Recording ---

@_handles("phase", owner=True, daydream=False)
def _phase(s, args):
    s.memory.set_phase(args["phase"], allow_same=True)


@_handles("record", owner=True, but="contributor", daydream=False)
def _record(s, args):
    if args.get("source") == "outcome":
        raise SomniError("a session can't record an outcome: outcomes come from outside the agent (somni outcome)")
    index_bytes, query = args.get("index_bytes"), args.get("query", "")
    if index_bytes is not None:
        _validate_index_request(index_bytes, query)
    images = args.get("images", [])
    if not isinstance(images, list):
        raise SomniError("invalid tool result image list")
    said = s.shown and args["source"] == "agent_output"
    ref = s.memory.record(args["source"], args["text"], context=s.context, images=images,
                          omitted_images=args.get("omitted_images", 0), clip=True, image_bytes=s.image_bytes, resize=s.resize,
                          tool_ok=args.get("tool_ok"), calls=args.get("calls"), via_word=args.get("via_word"),
                          **({"shown": s.shown.ids, "after": s.shown.last} if said else {}),
                          word_stamp=_word_stamp(s.memory, args) if s.actions and args.get("word") is True else None)
    if said:
        s.shown.said(ref)
    return ref if index_bytes is None else _layered_index(s.memory, s.personal, index_bytes, query=query,
                                                          words=_index_word_names(args) if s.actions else None)


@_handles("note", owner=True, but="peer", daydream=False)
def _note(s, args):
    if len(canonical(args).encode("utf-8")) > MAX_INPUT_BYTES:
        raise SomniError("note input exceeds byte limit")
    if args.get("scope") == "personal":
        # A note about the user, for every project: a one-operation pass in the personal store.
        op = {"op": "add", "text": args["text"], "status": args["status"], "salience": args["salience"],
              "evidence": args["evidence"], "scope": "personal",
              **({"gist": args["gist"]} if "gist" in args else {}),
              **({"standing": True} if args.get("standing") else {})}
        personal = _need_personal(s)
        _, layered = _dream_layered(s.memory, personal, {"schema": 1, "operations": [op]}, project_pass=False,
                                    insisted_all=args.get("insisted") is True)
        if layered["rejected"] or not layered["personal"]:
            raise SomniError(layered["rejected"][0]["reason"] if layered["rejected"] else "personal note not saved")
        return PERSONAL + layered["personal"]["added_ids"][0]
    if args.get("scope") not in (None, "project"):
        raise SomniError('scope is "personal" or "project"')
    return s.memory.add_note(args["text"], args["status"], args["evidence"], args["salience"], gist=args.get("gist"),
                             standing=args.get("standing", False), insisted=args.get("insisted") is True)


def _need_personal(s):
    if s.personal is None:
        raise SomniError("personal memory is off in this session")
    return s.personal


# --- Remembering ---

@_handles("inject")
def _inject(s, args):
    return _layered_index(s.memory.load(), s.personal, args["index_bytes"], query=args.get("query", ""),
                          words=_index_word_names(args) if s.actions else None)


@_handles("search")
def _search(s, args):
    query = args["query"]
    if isinstance(query, str) and query.strip().startswith(PERSONAL):
        found = _need_personal(s).load().search(query.strip()[len(PERSONAL):], args["limit"])
        return [_personal_record(record) for record in found]
    return s.memory.load().search(query, args["limit"])


@_handles("recall")
def _recall(s, args):
    return _layered_recall(s.memory, s.personal, args["query"], args["limit"], args.get("scope", "both"))


@_handles("keen_sync", owner=True, daydream=False)
def _keen_sync_now(s, args):
    return _keen_sync(s.memory, s.personal, strict=True)


@_handles("keen_exact")
def _keen_exact_words(s, args):
    return _keen_exact(s.memory, s.personal, args)


@_handles("claims")
def _claims(s, args):
    return s.memory.load().claims_by_id(args.get("ids", []))


@_handles("unchecked_claims")
def _unchecked_claims(s, args):
    personal = s.personal.load().unchecked_claims() if s.personal is not None else []
    return s.memory.load().unchecked_claims() + [_personal_claim(claim) for claim in personal]


@_handles("day_lessons")
def _day_lessons(s, args):
    return s.memory.load().day_lessons()


@_handles("merge_conflicts")
def _merge_conflicts(s, args):
    return s.memory.load().merge_conflicts()


@_handles("status")
def _status(s, args):
    return s.memory.load().status()


@_handles("dream_status")  # light: read every turn for the status line
def _dream_status(s, args):
    memory = s.memory.load()
    last = memory.dreams[-1] if memory.dreams else None
    tail = memory.transcript[last["transcript_count"] if last else 0:]
    dreamt = next((d for d in reversed(memory.dreams) if d.get("author") != "merge"), None)  # a merge isn't a dream
    return {"undreamed": len(tail), "last_at": dreamt.get("at") if dreamt else None,
            "undreamed_turns": sum(r["source"] == "ordinary_observation" and r["text"].startswith("USER:") and
                                   not any(t == "contributor" or t.startswith("contributor:") for t in r.get("tags", ()))
                                   for r in tail)}


@_handles("records_since")
def _records_since(s, args):
    memory, start = s.memory.load(), args.get("count")
    if type(start) is not int or not 0 <= start <= memory.state["transcript_count"]:
        raise SomniError("count must be a transcript count")
    return memory.transcript[start:start + 64]


@_handles("image")
def _image(s, args):
    memory, ref = s.memory.load(), args["ref"]
    digest = memory._image_descriptor(ref, args["sha256"])["sha256"]
    if args.get("during_dream"):
        cap = args.get("max_images", DEFAULT_DREAM_IMAGES)
        if type(cap) is not int or not 0 <= cap <= MAX_DREAM_IMAGES:
            raise SomniError(f"max_images must be 0-{MAX_DREAM_IMAGES}")
        if len(s.viewed) >= cap and (ref, digest) not in s.viewed:
            raise SomniError(f"this dream reached its image limit ({cap} images). Cite the images you have "
                             "already viewed, use text quotes, or submit the pass now")
        s.viewed.add((ref, digest))
    image = memory.image(ref, digest)
    return {"sha256": digest, "image": image} if args.get("resolve") else image


# --- Dreaming ---

@_handles("dream", owner=True)
def _dream(s, args):
    return _dream_request(s, args)


@_handles("dream_check", owner=True)
def _dream_check(s, args):
    return _dream_request(s, args, check_only=True)


@_handles("recent", owner=True)
def _recent_records(s, args):
    night, memory, personal = s.daydream is None, s.memory.load(), s.personal
    recent = _recent(memory, args.get("include_images", False), s.viewed,
                     record_limit=args.get("record_limit", DEFAULT_DREAM_RECORDS),
                     record_bytes=args.get("record_bytes", DEFAULT_DREAM_RECORD_BYTES), head=s.daydream,
                     backlog=night and args.get("backlog") is True,
                     related=args.get("related") is True, personal=personal is not None,
                     refs=_whole(memory, args["redream"]) if night and args.get("redream") is not None else None)
    if personal is not None and night and args.get("related") is True:
        # The night dream sees the personal claims these records touch (and every personal standing one), so it
        # updates them instead of adding near-duplicates.
        records = [memory._records_by_id[r["id"]] for r in recent["records"] if r["id"] in memory._records_by_id]
        recent["claims"] = [*recent.get("claims", []), *(_personal_claim(c) for c in personal.load().related_claims(records))]
        recent["personal"] = True
    return recent


@_handles("dream_images")
def _dream_images(s, args):
    return len(s.viewed)


@_handles("dream_failure")
def _dream_failure(s, args):
    return s.memory.record_dream_failure(args, s.context)


@_handles("dream_cache_put")
def _dream_cache_put(s, args):
    return s.memory.cache_dream_read(args, head=s.daydream)


@_handles("dream_cache_take")
def _dream_cache_take(s, args):
    return s.memory.cached_dream_reads(args.get("kind"), args.get("max_age_seconds", 3600), head=s.daydream)


@_handles("wiki", owner=True, daydream=False)
def _wiki(s, args):
    from somni.dream import WIKI_LINK_GUIDE, _uncovered, page_guide, render_pages

    s.viewed.clear()
    memory = s.memory.load()
    uncovered = _uncovered(memory)[:120]
    return {
        "pages": render_pages(memory), "guide": f"{page_guide(args.get('page_guide'))} {WIKI_LINK_GUIDE}", "n": len(uncovered),
        "claims": "\n".join(f"[{claim['id']}] {claim['text']}" for claim in uncovered),
    }


@_handles("journal_day")
def _journal_day(s, args):
    return s.memory.journal_day(args["date"])


@_handles("journal_days")
def _journal_days(s, args):
    return s.memory.journal_days(args.get("limit", 7))


@_handles("journal", owner=True)
def _journal(s, args):
    return s.memory.write_journal(args["date"], args["body"])


# --- Privacy ---

@_handles("privacy")
def _privacy(s, args):
    return {"guide": _privacy_module().guide(skips=args.get("skips") is not False, strict=args.get("strict") is True),
            "redreamable": len(s.memory.load().redreamable())}


@_handles("allow_question")
def _allow_question(s, args):
    """May what was left out come in? After a night with ``dream``, else before a re-dream."""
    P, memory = _privacy_module(), s.memory.load()
    skips = memory.skips()
    if args.get("dream"):
        # What it skipped, and what the day's daydreams skipped in records it reviewed.
        tonight = [d for d in memory.dreams if f"d{d['seq']:06d}" == args["dream"]]
        for earlier in reversed(memory.dreams[:tonight[0]["seq"] - 1] if tonight else []):
            if not earlier.get("live"):
                break
            tonight.append(earlier)
        refs = sorted({body["ref"] for d in tonight for body in d.get("skipped", ())}) if P.policy()[0] or not P.filtering() else []
        refs = [ref for ref in refs if ref in skips and not skips[ref]["current"]]
    else:
        refs = sorted(set(memory.redreamable()) - set(args.get("done") or []))
    items = [(memory._records_by_id[ref], skips[ref]["kinds"]) for ref in refs
             if ref in skips and ref not in memory._insisted_refs() and "forgotten" not in memory._records_by_id[ref]][:ALLOW_RECORDS]
    return {"refs": [record["id"] for record, _ in items], "system": P.ALLOW_SYSTEM, "prompt": P.allow_question(items),
            **({"reply": P.allow_everything(len(items))} if not P.filtering() and not P.policy()[1] else {})}


@_handles("allow_among")
def _allow_among(s, args):
    """Before a daydream or journal entry is saved: does the user allow what it is about to leave out (``skips``, as
    {"ref", "kind"}, or only a ref when nobody has judged it yet)? Without ``reply`` the question, with it what may come in
    and what holds something private they didn't allow. Nothing is written."""
    P, memory, kinds = _privacy_module(), s.memory.load(), {}
    for skip in args["skips"] if P.policy()[0] and P.filtering() and isinstance(args.get("skips"), list) else []:
        ref, kind = (skip.get("ref"), skip.get("kind", "")) if isinstance(skip, dict) else (None, None)
        record = memory._records_by_id.get(ref) if isinstance(ref, str) else None
        if record is not None and "forgotten" not in record and isinstance(kind, str) and (not kind or kind in P.KINDS) and kind != "never":
            kinds.setdefault(ref, []).extend([kind] if kind else [])
    refs = sorted(kinds)[:ALLOW_RECORDS]
    if "reply" in args:
        found = P.allow_answers(args["reply"], refs)
        return {"allowed": {ref: by for ref, by in found.items() if by}, "private": [ref for ref, by in found.items() if not by]}
    return {"refs": refs, "system": P.ALLOW_SYSTEM, "prompt": P.allow_question([(memory._records_by_id[r], kinds[r]) for r in refs])}


@_handles("allow_answer", owner=True, daydream=False)
def _allow_answer(s, args):
    memory = s.memory.load()
    P, refs = _privacy_module(), _redreamed(memory, args["refs"])
    found, skips = P.allow_answers(args["reply"], refs), memory.skips()
    refused = [ref for ref in refs if ref in found and not found[ref]]
    # Those looked at with changed settings are marked as still left out, without a dream reading them.
    again = [{"op": "skip", "ref": ref, "kind": kind} for ref in refused if not skips[ref]["current"]
             for kind in skips[ref]["kinds"] if kind != "never" or P.policy()[1]]
    if stale := sorted({op["ref"] for op in again}):
        memory.dream({"schema": 1, "operations": again}, snapshot=memory.dreams[-1]["transcript_count"], backlog=True,
                     redreamed=stale)
    return {"allowed": {ref: by for ref, by in found.items() if by}, "refused": refused,
            "rest": P.describe({kind for ref in refs if not found.get(ref) for kind in skips[ref]["kinds"]})}


@_handles("secrets_in")
def _secrets_in(s, args):
    """What a note would have masked, so the session can ask the user first."""
    P = _privacy_module()
    return [] if P.secrets_mode() == "keep" else sorted({kind for text in args.get("texts", []) if isinstance(text, str)
                                                         for kind in P.mask(text)[1]})


@_handles("privacy_review")
def _privacy_review(s, args):
    return s.memory.load().privacy_review()


@_handles("privacy_answer", owner=True, daydream=False)
def _privacy_answer(s, args):
    """The user answered /somni-doctor privacy; their settings may have changed."""
    for key, name in (("keep", "SOMNI_PRIVACY_KEEP"), ("never", "SOMNI_PRIVACY_NEVER"), ("filter", "SOMNI_PRIVACY_FILTER")):
        if isinstance(args.get(key), str):
            os.environ[name] = args[key]
    s.memory.privacy_asked(args.get("asked") or [])
    return True


@_handles("privacy_news")
def _privacy_news(s, args):
    """What was masked since the last time the session asked."""
    removed = [memory.removed_secrets() for memory in (s.memory, s.personal) if memory is not None]
    return {kind: max(r.get(kind, 0) for r in removed) for kind in sorted({k for r in removed for k in r})}


# --- Action words ---

@_handles("action_list", actions=True)
def _action_list(s, args):
    memory = s.memory.load()
    doubts = memory.word_doubts()
    return [{**{key: word[key] for key in ("name", "description", "params", "uses", "source")},
             **({"doubt": doubts[name]} if name in doubts else {})} for name, word in memory.action_words().items()]


@_handles("action_tools", owner=True, daydream=False, actions=True)
def _action_tools(s, args):
    return s.memory.load().record_action_tools(args.get("tools"))


@_handles("action_catalog", actions=True)
def _action_catalog(s, args):
    A = _action_module()
    catalog = s.memory.load().action_tool_catalog()
    live = args.get("live") or []
    if not (isinstance(live, list) and len(live) <= MAX_ACTION_TOOLS and all(isinstance(t, dict) for t in live)):
        raise SomniError("live must be a list of tool declarations")
    for tool in live:
        if isinstance(tool.get("name"), str):
            catalog[tool["name"]] = {"description": str(tool.get("description") or "")[:A.MAX_DESCRIPTION],
                                     "parameters": tool.get("parameters") if isinstance(tool.get("parameters"), dict)
                                     else {}, "declared": True, "live": True}
    for tool, entry in catalog.items():
        entry["signature"] = A.signature(tool, entry["parameters"] if entry["declared"] else None,
                                         entry["description"] or ("" if entry["declared"] else
                                                                  "seen in the transcript; see its recorded calls"))
    return catalog


@_handles("action_workbench", actions=True)
def _action_workbench(s, args):
    return s.memory.load().action_workbench()


@_handles("action_dropped", actions=True)
def _action_dropped(s, args):
    """The latest words that were dropped for failing or deleted by the user, so a dream doesn't build them again."""
    return [{k: v for k, v in word.items() if k != "steps"} for word in s.memory.load().dropped_words()[:12]]


@_handles("action_candidates", actions=True)
def _action_candidates(s, args):
    memory = s.memory.load()
    failed = {ref for ref, judged in memory.verdicts().items() if judged["verdict"] == "fail"}
    return _action_module().candidates(memory.transcript, memory.action_words(), failed=failed)


@_handles("action_step", actions=True)
def _action_step(s, args):
    memory = s.memory.load()
    words = memory.action_words()
    if args.get("name") not in words:
        raise SomniError(f"unknown action word {args.get('name')}")
    return _step(memory, words, words[args["name"]], args)


@_handles("action_draft_step", actions=True)
def _action_draft_step(s, args):
    """Deep sleep: step a draft word (not yet stored) against the session's real tools, as action_step does a word."""
    A, memory = _action_module(), s.memory.load()
    source = A.normalize(args.get("source"))
    draft = {**A.parse(source), "source": source}
    return _step(memory, {**memory.action_words(), draft["name"]: draft}, draft, args)


def _step(memory, words, word, args):
    A = _action_module()
    # Declared tools only: transcript-derived names change while a word runs, and dir() must replay identically.
    return A.step(A.shared_runtime(words), word, args["params"], args["history"], max_calls=args.get("max_calls", A.MAX_CALLS),
                  catalog=A.namespace(memory._read_action_tools(), words))


@_handles("action_try", actions=True)
def _action_try_now(s, args):
    return _action_try(s.memory.load(), args)


def _action_try(memory, args):
    """Dry-run the action gate (or inspect rpc) for a dream; nothing is committed."""
    A = _action_module()
    words = memory.action_words()
    space = A.namespace(memory.action_tool_catalog(), words)
    if args.get("inspect"):
        return {"inspect": A.inspect(args["inspect"], space)}
    options = _dream_actions(args)
    try:
        source = A.normalize(args.get("source"))
        name = A.parse(source)["name"]
        replacing = name if name in words else None
        tests = args.get("tests")
        if tests is None:
            tests = words[name]["tests"] if replacing else []
        report = []
        word, dropped = A.build(source, tests, memory._records_by_id, words, allow=options["allow"],
                          reserved=set(options["reserved"]) | set(memory.action_tool_catalog()),
                          replacing=replacing, catalog=space, report=report)
        memory.check_not_dropped(word)
        for row in report:
            if told := memory.told_then(row.get("refs")):
                row["user_was_told"] = told[:600]
        memory.check_answers(name, report)
    except (ValueError, TypeError, KeyError, RecursionError) as exc:
        return {"ok": False, "error": str(exc)[:800]}
    return {"ok": True, "would": "revise" if replacing else "define", "name": word["name"],
            "params": word["params"], "uses": word["uses"], "evidence": word["evidence"], "results": report,
            **({"tests_left_out": [f"{' '.join(d['test']['refs'][:2])}...: {d['reason'][:200]}" for d in dropped]} if dropped else {}),
            **({"broken_dependents": word["broken_dependents"]} if word.get("broken_dependents") else {})}


def _index_word_names(args):
    names = args.get("action_words") or []
    if not (isinstance(names, list) and len(names) <= 64 and all(isinstance(n, str) for n in names)):
        raise SomniError("action_words must be a list of at most 64 tool names")
    return names


# --- Sharing ---

@_handles("share_material")
def _share_material(s, args):
    topic = args.get("topic") or ""
    if not isinstance(topic, str) or len(topic) > 2_000:
        raise SomniError("topic must be text up to 2000 characters")
    return _share_module().material(s.memory.load(), _loaded(s.personal), topic, record_hash=_record_hash,
                                    personal_claim=_personal_claim)


@_handles("share", daydream=False)
def _share(s, args):
    return _share_module().build(s.memory.load(), _loaded(s.personal), args.get("proposal"), record_hash=_record_hash,
                                 personal_prefix=PERSONAL, version=SOMNI_VERSION, cwd=args.get("cwd") or s.memory.workspace,
                                 deny=args.get("deny") or "", home=args.get("home"))


def _loaded(memory):
    return memory if memory is None else memory.load()
