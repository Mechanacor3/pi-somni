"""The JSON-lines backend the Pi extension talks to."""

import json
import os
import pathlib
import re
import sys

from .constants import (
    DEFAULT_DREAM_IMAGES, DEFAULT_DREAM_RECORDS, DEFAULT_DREAM_RECORD_BYTES, DEFAULT_IMAGE_BYTES, MAX_ACTION_TOOLS,
    MAX_BACKEND_REQUEST, MAX_DREAM_IMAGES, MAX_IMAGE_BYTES, MAX_INPUT_BYTES, PERSONAL, SHOWN_ID,
)
from .dreams import _dream_summary
from .errors import SomniError, _fault
from .exact import _keen_exact, _keen_sync
from .files import _seeded_only
from .hashing import _record_hash, canonical
from .memory import SomniMemory
from .personal import (
    _claim_question, _dream_layered, _is_personal, _layered_index, _layered_recall, _open_personal, _personal_claim,
    _personal_record, _refiles,
)
from .recall import _validate_index_request
from .recent import ALLOW_RECORDS, _recent, _redreamed, _whole
from .sessions import _Lease, _SessionSlot
from .siblings import _action_module, _claimcheck_module, _privacy_module, _share_module
from .transcript import _record_context
from .words import _word_stamp

SHOWN_IN_INDEX = re.compile(r"^- (?:((?:p:)?n\d{6}) |page `([^`]+)`)", re.M)


class _Shown:
    """What a session has put in front of its agent: the index's claims and pages, recall and search results, the claims
    a dream is given. Each reply is recorded with what came since the last one (``ids``), and each dream pass with every
    memory the session has shown (``ever``), so a trace can follow a memory into what the agent said and dreamed."""

    def __init__(self):
        self.ids, self.ever, self.last = set(), set(), None

    def see(self, method, result):
        if isinstance(result, str) and method in ("record", "inject"):
            names = [claim or f"page:{page}" for claim, page in SHOWN_IN_INDEX.findall(result)]
        elif isinstance(result, dict) and method == "recent":
            names = [claim["id"] for claim in result.get("claims", ())]
        elif isinstance(result, list) and method in ("recall", "search", "claims", "day_lessons"):
            names = [hit.get("id") or (f"page:{hit['slug']}" if hit.get("slug") else None) for hit in result]
        else:
            return
        names = {name for name in names if isinstance(name, str) and SHOWN_ID.fullmatch(name)}
        self.ids |= names
        self.ever |= {name for name in names if not name.startswith("t")}

    def said(self, ref):
        self.ids, self.last = set(), ref


def _loads_closed(text):
    """json.loads, for a model that lost count of its brackets: when the text ends after a complete value and only closing
    brackets are missing, they are added. Anything else wrong with it stays an error."""
    try:
        return json.loads(text)
    except ValueError:
        opened, quoted, escaped = [], False, False
        for char in text:
            if quoted:
                quoted, escaped = escaped or char != '"', not escaped and char == "\\"
            elif char == '"':
                quoted = True
            elif char in "[{":
                opened.append("]" if char == "[" else "}")
            elif char in "]}" and (not opened or opened.pop() != char):
                raise
        if quoted or not opened or text.rstrip()[-1:] not in ("}", "]"):
            raise
        try:
            return json.loads(text + "".join(reversed(opened)))
        except ValueError:
            pass
        raise


def _package_version():
    try:
        return json.loads((pathlib.Path(__file__).resolve().parents[2] / "package.json").read_text())["version"]
    except (OSError, ValueError, KeyError):
        return "unknown"


def _handle_request(memory, method, args, *, writable, context=None, image_bytes=DEFAULT_IMAGE_BYTES,
                    resize=None, viewed=None, actions=False, daydream=None, contributor=False, peer=False, personal=None,
                    shown=None):
    if daydream is not None and method in {"phase", "record", "note", "wiki", "action_tools", "share"}:
        raise SomniError("a daydream may only read memory and submit its pass")
    # A second Pi on the store may append records: a contributor (such as a sub-agent) or a peer (another session of
    # the user's, which may also save notes). The owner keeps the phase, dreams and the wiki.
    if method in {"phase", "record", "note", "dream", "dream_check", "recent", "wiki", "journal"} and not writable \
            and not (contributor and method == "record") and not (peer and method == "note"):
        raise SomniError("Somni memory changes require the session that owns recording")
    if method == "phase":
        memory.set_phase(args["phase"], allow_same=True)
    elif method == "record":
        if args.get("source") == "outcome":
            raise SomniError("a session can't record an outcome: outcomes come from outside the agent (somni outcome)")
        index_bytes = args.get("index_bytes")
        query = args.get("query", "")
        if index_bytes is not None:
            _validate_index_request(index_bytes, query)
        images, omitted = args.get("images", []), args.get("omitted_images", 0)
        if not isinstance(images, list):
            raise SomniError("invalid tool result image list")
        ref = memory.record(args["source"], args["text"], context=context, images=images, omitted_images=omitted,
                            clip=True, image_bytes=image_bytes, resize=resize, tool_ok=args.get("tool_ok"),
                            calls=args.get("calls"), via_word=args.get("via_word"),
                            **({"shown": shown.ids, "after": shown.last} if shown and args["source"] == "agent_output" else {}),
                            word_stamp=_word_stamp(memory, args) if actions and args.get("word") is True else None)
        if shown and args["source"] == "agent_output":
            shown.said(ref)
        return ref if index_bytes is None else _layered_index(memory, personal, index_bytes, query=query,
                                                              words=_index_word_names(args) if actions else None)
    elif method == "note":
        if len(canonical(args).encode("utf-8")) > MAX_INPUT_BYTES:
            raise SomniError("note input exceeds byte limit")
        if args.get("scope") == "personal":
            # A note about the user, for every project: a one-operation pass in the personal store.
            op = {"op": "add", "text": args["text"], "status": args["status"], "salience": args["salience"],
                  "evidence": args["evidence"], "scope": "personal",
                  **({"gist": args["gist"]} if "gist" in args else {}),
                  **({"standing": True} if args.get("standing") else {})}
            if personal is None:
                raise SomniError("personal memory is off in this session")
            _, layered = _dream_layered(memory, personal, {"schema": 1, "operations": [op]}, project_pass=False,
                                        insisted=args.get("insisted") is True or ())
            if layered["rejected"] or not layered["personal"]:
                raise SomniError(layered["rejected"][0]["reason"] if layered["rejected"] else "personal note not saved")
            return PERSONAL + layered["personal"]["added_ids"][0]
        if args.get("scope") not in (None, "project"):
            raise SomniError('scope is "personal" or "project"')
        return memory.add_note(args["text"], args["status"], args["evidence"], args["salience"], gist=args.get("gist"),
                               standing=args.get("standing", False), insisted=args.get("insisted") is True)
    elif method in ("dream", "dream_check"):  # dream_check validates the pass and returns what the claim check should ask
        proposal = args["proposal_json"]
        if not isinstance(proposal, str) or len(proposal.encode()) > MAX_INPUT_BYTES:
            raise SomniError("dream proposal exceeds byte limit")
        options = None
        if actions:
            options = _dream_actions(args)
            options["reserved"] = sorted(set(options["reserved"]) | set(memory.load().action_tool_catalog()))
        try:
            parsed = _loads_closed(proposal)
        except ValueError as exc:
            raise SomniError(f"proposal_json is not valid JSON ({exc}); nothing committed") from None
        if args.get("wiki_only") and isinstance(parsed, dict) and isinstance(parsed.get("operations"), list):
            if any(not isinstance(op, dict) or op.get("op") not in ("page", "drop_page") or _is_personal(op)
                   for op in parsed["operations"]):
                raise SomniError("a wiki pass only writes project pages")
        if args.get("redreamed") and args.get("check") is True and isinstance(args.get("allowed"), dict):
            operations = parsed.get("operations") if isinstance(parsed, dict) else None
            cited = {item.get("ref") for op in operations or [] if isinstance(op, dict) and op.get("op") in ("add", "correct", "update")
                     for item in (op.get("evidence") if isinstance(op.get("evidence"), list) else []) if isinstance(item, dict)}
            # The settings check has compared them with the user's words: the dreamer doesn't get to overrule that unasked.
            if left := [f'{ref} (allowed: "{by}")' for ref, by in args["allowed"].items() if by != "ordinary" and ref not in cited]:
                raise SomniError(f"nothing committed: no operation adds what the user allowed in {', '.join(left)}. Their own setting "
                                  "comes before every rule about private details. Add each, citing its record. If a claim already "
                                  "holds it, submit the same again")
        # A deep-sleep run commits while its session keeps recording: a live pass bound to the current head.
        live = memory.load().state["transcript_count"] if args.get("live") is True and writable and daydream is None else None
        through = args.get("through") if daydream is None else None
        if through is not None:  # one pass of a backlog: bound to the records it reviewed
            if type(through) is not int or not 0 < through <= memory.load().state["transcript_count"]:
                raise SomniError("through must be a transcript count")
            live = through
        both = personal if daydream is None else None
        review = args.get("personal_review") or []
        if review and (both is None or args.get("wiki_only") or args.get("redreamed") or not isinstance(review, list)
                       or len(review) > DEFAULT_DREAM_RECORDS or not all(isinstance(ref, str) for ref in review)
                       or not set(review).issubset(memory.load().personal_pending())):
            raise SomniError("personal review must name pending daydream records")
        checks = None
        if method == "dream_check" or "claim_check" in args:
            C = _claimcheck_module()
            operations = parsed.get("operations") if isinstance(parsed, dict) else None
            operations = operations if isinstance(operations, list) else []
            if both is not None:
                both.load()
            passed = memory.__dict__.setdefault("_checks_passed", set())
            # Leave gaps so verdicts keep their original operation indexes. Never ask about an unsavable personal fact.
            refile = both is None and not (daydream is not None and args.get("defer_personal") is True)
            candidates = operations if both is not None else [None if _is_personal(op) and not (refile and _refiles(op)) else op
                                                              for op in operations]
            asked = _claim_question(memory, both, candidates, passed)
            if method == "dream_check":
                if asked["numbers"]:  # don't spend a model call on a pass that will be refused anyway
                    mine = [op for op in operations if not _is_personal(op) or (refile and _refiles(op))]
                    memory.dream({**parsed, "operations": [{k: v for k, v in op.items() if k != "scope"} if isinstance(op, dict) else op
                                                           for op in mine]}, partial=True, check=args.get("check") is True,
                                 allow_empty=True, viewed_images=viewed, actions=options, dry=True,
                                 snapshot=daydream if daydream is not None else live, lenient_images=args.get("lenient_images") is True)
                return {"n": len(asked["numbers"]), "system": C.SYSTEM, "prompt": asked["prompt"], "images": asked["images"]}
            checks = C.answers(args["claim_check"], asked["numbers"])
            checks = {i: {**v, **({"reason": memory._mask(v["reason"])} if "reason" in v else {})} for i, v in checks.items()}
            passed.update(C.key(operations[i]) for i, v in checks.items() if v["verdict"] == "full")
            checks.update({i: {"verdict": "full"} for i, op in enumerate(operations)
                           if i not in checks and isinstance(op, dict) and C.key(op) in passed})
        night = method == "dream" and daydream is None and not args.get("wiki_only")
        if night:
            _keen_sync(memory, personal)  # before tonight's forgetting can turn a record into a stub
        dream, layered = _dream_layered(memory, both, parsed, partial=True, **({"checks": checks} if checks else {}),
                                        check=args.get("check") is True,
                                        allow_empty=True, viewed_images=viewed, actions=options,
                                        defer_personal=daydream is not None and args.get("defer_personal") is True,
                                        personal_reviewed=review,
                                        snapshot=daydream if daydream is not None else live, usage=args.get("usage"),
                                        lenient_images=args.get("lenient_images") is True,
                                        **({"shown": shown.ever} if shown else {}),
                                        **({"strict": True} if args.get("strict") is True else {}),
                                        **({"redreamed": _redreamed(memory, args["redreamed"]),
                                            "insisted": _redreamed(memory, args.get("once") or [])} if args.get("redreamed") else {}),
                                        **({"backlog": True} if through is not None else {}))
        memory.clear_dream_cache()
        memory.__dict__.pop("_checks_passed", None)
        if night:
            _keen_sync(memory, personal)  # tonight's privacy verdicts: what may join, and what must leave
        summary = {**dream, **_dream_summary(dream)}
        if layered:
            mine = layered["personal"]
            summary["rejected"] = layered["rejected"]
            summary["rejected_count"] = len(layered["rejected"])
            if mine:
                summary["personal"] = {**_dream_summary(mine), "added_ids": [PERSONAL + i for i in mine.get("added_ids", [])]}
                summary["added_count"] = (summary.get("added_count") or 0) + (mine.get("added_count") or 0)
        return summary
    elif method == "inject":
        return _layered_index(memory.load(), personal, args["index_bytes"], query=args.get("query", ""),
                              words=_index_word_names(args) if actions else None)
    elif method == "search":
        query = args["query"]
        if isinstance(query, str) and query.strip().startswith(PERSONAL):
            if personal is None:
                raise SomniError("personal memory is off in this session")
            return [_personal_record(r) for r in personal.load().search(query.strip()[len(PERSONAL):], args["limit"])]
        return memory.load().search(query, args["limit"])
    elif method == "keen_sync" and writable and daydream is None:
        return _keen_sync(memory, personal, strict=True)
    elif method == "keen_exact":
        return _keen_exact(memory, personal, args)
    elif method == "claims":
        return memory.load().claims_by_id(args.get("ids", []))
    elif method == "unchecked_claims":
        return memory.load().unchecked_claims() + ([_personal_claim(c) for c in personal.load().unchecked_claims()]
                                                   if personal is not None else [])
    elif method == "day_lessons":
        return memory.load().day_lessons()
    elif method == "merge_conflicts":
        return memory.load().merge_conflicts()
    elif method == "recall":
        return _layered_recall(memory, personal, args["query"], args["limit"], args.get("scope", "both"))
    elif method == "action_list" and actions:
        return [{key: word[key] for key in ("name", "description", "params", "uses", "source")}
                for word in memory.load().action_words().values()]
    elif method == "action_tools" and actions:
        if not writable:
            raise SomniError("Somni memory changes require the session that owns recording")
        return memory.load().record_action_tools(args.get("tools"))
    elif method == "status":
        return memory.load().status()
    elif method == "action_catalog" and actions:
        A = _action_module()
        catalog = memory.load().action_tool_catalog()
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
    elif method == "action_workbench" and actions:
        return memory.load().action_workbench()
    elif method == "action_try" and actions:
        return _action_try(memory.load(), args)
    elif method == "action_candidates" and actions:
        memory.load()
        return _action_module().candidates(memory.transcript, memory.action_words())
    elif method == "action_step" and actions:
        words = memory.load().action_words()
        if args.get("name") not in words:
            raise SomniError(f"unknown action word {args.get('name')}")
        A = _action_module()
        # Declared tools only: transcript-derived names change while a word runs, and dir() must replay identically.
        return A.step(A.shared_runtime(words), words[args["name"]], args["params"], args["history"],
                      max_calls=args.get("max_calls", A.MAX_CALLS),
                      catalog=A.namespace(memory._read_action_tools(), words))
    elif method == "action_draft_step" and actions:
        # Deep sleep: step a draft word (not yet stored) against the session's real tools, as action_step does a word.
        A = _action_module()
        words = memory.load().action_words()
        source = A.normalize(args.get("source"))
        draft = {**A.parse(source), "source": source}
        merged = {**words, draft["name"]: draft}
        return A.step(A.shared_runtime(merged), draft, args["params"], args["history"],
                      max_calls=args.get("max_calls", A.MAX_CALLS), catalog=A.namespace(memory._read_action_tools(), merged))
    elif method in ("share_material", "share"):
        S = _share_module()
        memory.load()
        if personal is not None:
            personal.load()
        try:
            if method == "share_material":
                topic = args.get("topic") or ""
                if not isinstance(topic, str) or len(topic) > 2_000:
                    raise SomniError("topic must be text up to 2000 characters")
                return S.material(memory, personal, topic, record_hash=_record_hash, personal_claim=_personal_claim)
            return S.build(memory, personal, args.get("proposal"), record_hash=_record_hash, personal_prefix=PERSONAL,
                           version=_package_version(), cwd=args.get("cwd") or memory.workspace,
                           deny=args.get("deny") or "", home=args.get("home"))
        except S.ShareError as exc:
            raise SomniError(str(exc)) from None
    elif method == "dream_status":  # light: read every turn for the status line
        memory.load()
        last = memory.dreams[-1] if memory.dreams else None
        tail = memory.transcript[last["transcript_count"] if last else 0:]
        dreamt = next((d for d in reversed(memory.dreams) if d.get("author") != "merge"), None)  # a merge isn't a dream
        return {"undreamed": len(tail), "last_at": dreamt.get("at") if dreamt else None,
                "undreamed_turns": sum(r["source"] == "ordinary_observation" and r["text"].startswith("USER:") and
                                       not any(t == "contributor" or t.startswith("contributor:") for t in r.get("tags", ()))
                                       for r in tail)}
    elif method == "records_since":
        memory.load()
        start = args.get("count")
        if type(start) is not int or not 0 <= start <= memory.state["transcript_count"]:
            raise SomniError("count must be a transcript count")
        return memory.transcript[start:start + 64]
    elif method == "privacy":
        P = _privacy_module()
        return {"guide": P.guide(skips=args.get("skips") is not False, strict=args.get("strict") is True), "redreamable": len(memory.load().redreamable())}
    elif method == "allow_question":  # may what was left out come in? After a night with `dream`, else before a re-dream
        P, skips = _privacy_module(), memory.load().skips()
        if args.get("dream"):
            # What it skipped, and what the day's daydreams skipped in records it reviewed.
            tonight = [d for d in memory.dreams if f"d{d['seq']:06d}" == args["dream"]]
            for earlier in reversed(memory.dreams[:tonight[0]["seq"] - 1] if tonight else []):
                if not earlier.get("live"):
                    break
                tonight.append(earlier)
            refs = sorted({body["ref"] for d in tonight for body in d.get("skipped", ())}) if P.policy()[0] else []
            refs = [ref for ref in refs if ref in skips and not skips[ref]["current"]]
        else:
            refs = sorted(set(memory.redreamable()) - set(args.get("done") or []))
        items = [(memory._records_by_id[ref], skips[ref]["kinds"]) for ref in refs
                 if ref in skips and ref not in memory._insisted_refs() and "forgotten" not in memory._records_by_id[ref]][:ALLOW_RECORDS]
        return {"refs": [record["id"] for record, _ in items], "system": P.ALLOW_SYSTEM, "prompt": P.allow_question(items)}
    elif method == "allow_answer":
        if not writable or daydream is not None:
            raise SomniError("Somni memory changes require the session that owns recording")
        P, refs = _privacy_module(), _redreamed(memory.load(), args["refs"])
        found, skips = P.allow_answers(args["reply"], refs), memory.skips()
        refused = [ref for ref in refs if ref in found and not found[ref]]
        # Those looked at with changed settings are marked as still left out, without a dream reading them.
        again = [{"op": "skip", "ref": ref, "kind": kind} for ref in refused if not skips[ref]["current"]
                 for kind in skips[ref]["kinds"] if kind != "never" or P.policy()[1]]
        if stale := sorted({op["ref"] for op in again}):
            memory.dream({"schema": 1, "operations": again}, snapshot=memory.dreams[-1]["transcript_count"], backlog=True, redreamed=stale)
        return {"allowed": {ref: by for ref, by in found.items() if by}, "refused": refused,
                "rest": P.describe({kind for ref in refs if not found.get(ref) for kind in skips[ref]["kinds"]})}
    elif method == "secrets_in":  # what a note would have masked, so the session can ask the user first
        P = _privacy_module()
        return [] if P.secrets_mode() == "keep" else sorted({kind for text in args.get("texts", []) if isinstance(text, str)
                                                             for kind in P.mask(text)[1]})
    elif method == "privacy_review":
        return memory.load().privacy_review()
    elif method == "privacy_answer":  # the user answered /somni-doctor privacy; their settings may have changed
        if not writable or daydream is not None:
            raise SomniError("Somni memory changes require the session that owns recording")
        for key, name in (("keep", "SOMNI_PRIVACY_KEEP"), ("never", "SOMNI_PRIVACY_NEVER")):
            if isinstance(args.get(key), str):
                os.environ[name] = args[key]
        memory.privacy_asked(args.get("asked") or [])
        return True
    elif method == "privacy_news":  # what was masked since the last time the session asked
        removed = [m.removed_secrets() for m in (memory, personal) if m is not None]
        return {kind: max(r.get(kind, 0) for r in removed) for kind in sorted({k for r in removed for k in r})}
    elif method == "recent":
        redream = args.get("redream") is not None and daydream is None
        recent = _recent(memory.load(), args.get("include_images", False), viewed,
                         record_limit=args.get("record_limit", DEFAULT_DREAM_RECORDS),
                         record_bytes=args.get("record_bytes", DEFAULT_DREAM_RECORD_BYTES), head=daydream,
                         backlog=daydream is None and args.get("backlog") is True,
                         related=args.get("related") is True, personal=personal is not None,
                         refs=_whole(memory, args["redream"]) if redream else None)
        if personal is not None and daydream is None and args.get("related") is True:
            # The night dream sees the personal claims these records touch (and every personal standing one), so it
            # updates them instead of adding near-duplicates.
            records = [memory._records_by_id[r["id"]] for r in recent["records"] if r["id"] in memory._records_by_id]
            recent["claims"] = [*recent.get("claims", []),
                                *(_personal_claim(c) for c in personal.load().related_claims(records))]
            recent["personal"] = True
        return recent
    elif method == "image":
        ref = args["ref"]
        memory.load()
        digest = memory._image_descriptor(ref, args["sha256"])["sha256"]
        if args.get("during_dream"):
            cap = args.get("max_images", DEFAULT_DREAM_IMAGES)
            if type(cap) is not int or not 0 <= cap <= MAX_DREAM_IMAGES:
                raise SomniError(f"max_images must be 0-{MAX_DREAM_IMAGES}")
            if len(viewed) >= cap and (ref, digest) not in viewed:
                raise SomniError(f"this dream reached its image limit ({cap} images). Cite the images you have "
                                  "already viewed, use text quotes, or submit the pass now")
            viewed.add((ref, digest))
        image = memory.image(ref, digest)
        return {"sha256": digest, "image": image} if args.get("resolve") else image
    elif method == "dream_images":
        return len(viewed)
    elif method == "dream_failure":
        return memory.record_dream_failure(args, context)
    elif method == "dream_cache_put":
        return memory.cache_dream_read(args, head=daydream)
    elif method == "dream_cache_take":
        return memory.cached_dream_reads(args.get("kind"), args.get("max_age_seconds", 3600), head=daydream)
    elif method == "journal_day":
        return memory.journal_day(args["date"])
    elif method == "journal_days":
        return memory.journal_days(args.get("limit", 7))
    elif method == "journal":
        return memory.write_journal(args["date"], args["body"])
    elif method == "wiki":
        # With python -I, explicitly add this package's root for the formatter.
        root = str(pathlib.Path(__file__).resolve().parents[2])
        if root not in sys.path:
            sys.path.insert(0, root)
        from somni.dream import WIKI_LINK_GUIDE, _uncovered, page_guide, render_pages

        viewed.clear()
        memory.load()
        uncovered = _uncovered(memory)[:120]
        return {
            "pages": render_pages(memory), "guide": f"{page_guide(args.get('page_guide'))} {WIKI_LINK_GUIDE}", "n": len(uncovered),
            "claims": "\n".join(f"[{claim['id']}] {claim['text']}" for claim in uncovered),
        }
    else:
        raise SomniError(f"unknown Somni backend method: {method}")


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
        word, _ = A.build(source, tests, memory._records_by_id, words, allow=options["allow"],
                          reserved=set(options["reserved"]) | set(memory.action_tool_catalog()),
                          replacing=replacing, catalog=space, report=report)
    except (ValueError, TypeError, KeyError, RecursionError) as exc:
        return {"ok": False, "error": str(exc)[:800]}
    return {"ok": True, "would": "revise" if replacing else "define", "name": word["name"],
            "params": word["params"], "uses": word["uses"], "evidence": word["evidence"], "results": report,
            **({"broken_dependents": word["broken_dependents"]} if word.get("broken_dependents") else {})}


def _index_word_names(args):
    names = args.get("action_words") or []
    if not (isinstance(names, list) and len(names) <= 64 and all(isinstance(n, str) for n in names)):
        raise SomniError("action_words must be a list of at most 64 tool names")
    return names


def _dream_actions(args):
    allow = args.get("action_allow")
    if allow is not None and not (isinstance(allow, list) and all(isinstance(n, str) for n in allow)):
        raise SomniError("action_allow must be a list of tool names")
    reserved = args.get("tools", [])
    if not (isinstance(reserved, list) and all(isinstance(n, str) for n in reserved)):
        raise SomniError("tools must be a list of tool names")
    return {"author": "dream", "allow": allow, "reserved": reserved}


def _serve(memory, record, *, context, image_bytes, image_max_edge, actions=False, daydream=False,
           session_label=None, peer=False, personal_path=None):
    def reply(request_id, **fields):
        print(json.dumps({"id": request_id, **fields}), flush=True)

    resize = None
    if not 0 <= image_bytes <= MAX_IMAGE_BYTES or not 0 <= image_max_edge <= 4096:
        raise SomniError(f"image byte cap must be 0..{MAX_IMAGE_BYTES} and max edge must be 0..4096")
    if image_bytes and image_max_edge:
        try:
            from PIL import Image
        except ImportError as exc:
            raise SomniError("SOMNI_IMAGE_MAX_EDGE requires Pillow in SOMNI_PYTHON") from exc
        resize = (Image, image_max_edge)
    viewed = set()
    shown = _Shown() if (record or daydream) and os.environ.get("SOMNI_TRACE_SHOWN") == "1" else None
    if daydream:
        # A daydream backend takes no lease: the live session keeps recording. It reads up to the head
        # it saw at start and may write only its dream pass, under the store lock, bound to that head.
        memory = SomniMemory(memory.workspace, memory.subject_id, scheduled_verification=True)
        memory.load()
        head = memory.state["transcript_count"]
        if not head:
            raise SomniError("nothing to daydream about: the transcript is empty")
        # Facing a backlog, a daydream reviews its oldest records first: the next one continues from there.
        head = min(head, (memory.dreams[-1]["transcript_count"] if memory.dreams else 0) + DEFAULT_DREAM_RECORDS)
        reply(0, result={"writable": True, "daydream_head": head})
        while line := sys.stdin.buffer.readline(MAX_BACKEND_REQUEST + 1):
            if len(line) > MAX_BACKEND_REQUEST:
                raise SomniError("Somni backend request exceeds byte limit")
            request_id = None
            try:
                request = json.loads(line)
                request_id = request["id"]
                result = _handle_request(memory, request["method"], request["args"], writable=True, context=context,
                                         image_bytes=image_bytes, resize=resize, viewed=viewed, actions=actions,
                                         daydream=head, shown=shown)
                if shown:
                    shown.see(request["method"], result)
                reply(request_id, result=result)
            except (ValueError, OSError, KeyError, TypeError, RecursionError, OverflowError) as exc:
                category = _fault(exc)
                reply(request_id, error=str(exc) if isinstance(exc, SomniError) else f"{type(exc).__name__}: {exc}",
                      **({"category": category} if category else {}))
        return
    personal = _open_personal(personal_path, scheduled_verification=True) if personal_path else None
    lease = _Lease(memory)
    slot = _SessionSlot(memory, session_label) if record else None
    try:
        owner = lease.acquire()
        if owner and (not os.path.lexists(memory.store) or _seeded_only(memory.store)):
            SomniMemory.create(memory.workspace, memory.subject_id, "pi", "session")
        memory = SomniMemory(memory.workspace, memory.subject_id, scheduled_verification=True)
        synced = None
        if owner and record and actions:
            memory.load()
            if memory.state["phase"] == "closed":
                try:
                    synced = memory.sync_action_files()
                    synced = synced and {**_dream_summary(synced), "author": "human"}
                except (ValueError, OSError) as exc:
                    synced = {"error": str(exc)[:600]}
        if owner and record:
            memory.set_phase("open", allow_same=True)
        else:
            memory.load()
        base_context = context

        def role():
            """This session's part: owner, or (when another session owns recording) a peer or a contributor whose
            records are tagged with its session, so dreams can tell them apart."""
            nonlocal context
            joined = bool(record and not owner)
            is_peer = joined and peer
            if joined:
                tag = f"{'session' if peer else 'contributor'}:{session_label}" if session_label else \
                    ("session" if peer else "contributor")
                context = _record_context(base_context.get("run_label"), [*base_context.get("tags", []), tag][-8:])
            else:
                context = base_context
            return {"writable": owner, **({"contributor": True} if joined else {}), **({"peer": True} if is_peer else {}),
                    **({"others": slot.others()} if slot else {}), **({"personal": True} if personal else {})}

        result = role()
        reply(0, result={**result, **({"action_sync": synced} if synced else {})})
        while line := sys.stdin.buffer.readline(MAX_BACKEND_REQUEST + 1):
            if len(line) > MAX_BACKEND_REQUEST:
                raise SomniError("Somni backend request exceeds byte limit")
            request_id = None
            try:
                request = json.loads(line)
                request_id = request["id"]
                if request["method"] == "role":
                    # Take over recording if its owner has gone: the phase it left open stays open for this session.
                    if record and not owner and lease.acquire():
                        owner = True
                        memory.set_phase("open", allow_same=True)
                    reply(request_id, result=role())
                    continue
                result = _handle_request(memory, request["method"], request["args"], writable=owner, context=context,
                                         image_bytes=image_bytes, resize=resize, viewed=viewed,
                                         actions=actions, contributor=bool(record and not owner),
                                         peer=bool(record and not owner and peer), personal=personal, shown=shown)
                if shown:
                    shown.see(request["method"], result)
                reply(request_id, result=result)
            except (ValueError, OSError, KeyError, TypeError, RecursionError, OverflowError) as exc:
                category = _fault(exc)
                reply(request_id, error=str(exc) if isinstance(exc, SomniError) else f"{type(exc).__name__}: {exc}",
                      **({"category": category} if category else {}))
    finally:
        # The last session out closes the phase. While others record, the owner leaves it open for them, and one of
        # them takes the lease over at its next turn.
        if record and slot is not None:
            if (owner or lease.acquire()) and slot.others() == 0:
                memory.set_phase("closed", allow_same=True)
            slot.close()
        lease.close()
