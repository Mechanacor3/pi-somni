"""A dream pass as the backend receives it: reading the proposal, its claim check, and what the dream is told back."""

from .constants import DEFAULT_DREAM_RECORDS, MAX_INPUT_BYTES, PERSONAL
from .dreams import _dream_summary
from .errors import NothingCommitted, SomniError
from .evidence import _loads_closed
from .exact import _keen_problem, _keen_sync
from .personal import _claim_question, _dream_layered, _is_personal, _refiles
from .recent import _redreamed
from .siblings import _claimcheck_module, _privacy_module


def _dream_actions(args):
    allow = args.get("action_allow")
    if allow is not None and not (isinstance(allow, list) and all(isinstance(n, str) for n in allow)):
        raise SomniError("action_allow must be a list of tool names")
    reserved = args.get("tools", [])
    if not (isinstance(reserved, list) and all(isinstance(n, str) for n in reserved)):
        raise SomniError("tools must be a list of tool names")
    return {"author": "dream", "allow": allow, "reserved": reserved}


def _dream_request(s, args, check_only=False):
    """Take one pass. ``check_only`` (dream_check) validates it and returns what the claim check should ask."""
    memory, night = s.memory, s.daydream is None
    actions = None
    if s.actions:
        actions = _dream_actions(args)
        actions["reserved"] = sorted(set(actions["reserved"]) | set(memory.load().action_tool_catalog()))
    parsed = _proposal(args)
    if args.get("last_try") is True:
        _soften(parsed)
    viewed = s.viewed
    if isinstance(args.get("seen_from"), int):  # a deep sleep saw the pictures its own calls brought back
        viewed = {*s.viewed, *((record["id"], image["sha256"]) for record in memory.load().transcript[max(0, args["seen_from"]):]
                               for image in record.get("images") or ())}
    if args.get("check") is True and isinstance(args.get("allowed"), dict):
        _require_allowed(parsed, args["allowed"])
    if args.get("check") is True:
        _refuse_needless_skips(parsed)
    options = {"partial": True, "allow_empty": True, "check": args.get("check") is True, "viewed_images": viewed,
               "lenient_images": args.get("lenient_images") is True or args.get("last_try") is True, "actions": actions, "snapshot": _snapshot(s, args)}
    personal = s.personal if night else None  # a daydream leaves personal memory to the night
    reviewed = _reviewed_records(memory, personal, args)
    checks = None
    if check_only or "claim_check" in args:
        question, checks = _claim_check(s, args, parsed, personal, options, check_only)
        if check_only:
            return question
    forgets = night and not check_only and not args.get("wiki_only")
    # Keen Mind takes tonight's records first. If it can't, nothing is forgotten: the original words exist only here.
    problem = _keen_problem(_keen_sync(memory, s.personal)) if forgets else None
    options.update(checks=checks or None, usage=args.get("usage"), strict=args.get("strict") is True,
                   shown=s.shown.ever if s.shown else None, personal_reviewed=reviewed, forgetting=not problem,
                   backlog=night and args.get("through") is not None)
    if args.get("redreamed"):
        options.update(redreamed=_redreamed(memory, args["redreamed"]), insisted=_redreamed(memory, args.get("once") or []))
    dream, layered = _dream_layered(memory, personal, parsed, **options,
                                    defer_personal=not night and args.get("defer_personal") is True)
    memory.clear_dream_cache()
    memory.__dict__.pop("_checks_passed", None)
    if forgets:
        problem = _keen_problem(_keen_sync(memory, s.personal)) or problem  # tonight's privacy verdicts: who joins, who leaves
    return {**_summary(dream, layered), **({"keen_problem": problem} if problem else {})}


def _soften(proposal):
    """On a dream's last attempt a claim isn't lost for evidence it cites without a quote: it is saved as uncertain."""
    for op in proposal["operations"] if isinstance(proposal, dict) and isinstance(proposal.get("operations"), list) else ():
        evidence = op.get("evidence") if isinstance(op, dict) and op.get("status") == "verified" else None
        if isinstance(evidence, list) and any(isinstance(item, dict) and not {"quote", "image_sha256"} & set(item) for item in evidence):
            op["status"] = "uncertain"


def _proposal(args):
    text = args["proposal_json"]
    if not isinstance(text, str) or len(text.encode()) > MAX_INPUT_BYTES:
        raise SomniError("dream proposal exceeds byte limit")
    try:
        parsed = _loads_closed(text)
    except ValueError as exc:
        raise SomniError(f"proposal_json is not valid JSON ({exc}); nothing committed") from None
    if args.get("wiki_only") and isinstance(parsed, dict) and isinstance(parsed.get("operations"), list):
        if any(not isinstance(op, dict) or op.get("op") not in ("page", "drop_page") or _is_personal(op)
               for op in parsed["operations"]):
            raise SomniError("a wiki pass only writes project pages")
    return parsed


def _operations(parsed):
    operations = parsed.get("operations") if isinstance(parsed, dict) else None
    return operations if isinstance(operations, list) else []


def _require_allowed(parsed, allowed):
    """The settings check has compared these records with the user's words: the dreamer doesn't get to overrule that unasked."""
    cited = {item.get("ref") for op in _operations(parsed) if isinstance(op, dict) and op.get("op") in ("add", "correct", "update")
             for item in (op.get("evidence") if isinstance(op.get("evidence"), list) else []) if isinstance(item, dict)}
    left = [f'{ref} (allowed: "{by}")' for ref, by in allowed.items() if by != "ordinary" and ref not in cited]
    if left:
        raise NothingCommitted(f"nothing committed: no operation adds what the user allowed in {', '.join(left)}. Their own setting "
                               "comes before every rule about private details. Add each, citing its record. If a claim already "
                               "holds it, submit the same again")


def _refuse_needless_skips(parsed):
    """With the filter off, a dreamer that still leaves things out for privacy is told, while it can fix that."""
    P = _privacy_module()
    left = sorted({str(op.get("ref")) for op in _operations(parsed) if isinstance(op, dict) and op.get("op") == "skip"
                   and op.get("kind") != "never"}) if not P.filtering() else []
    if left:
        raise NothingCommitted(f"nothing committed: the user turned the privacy filter off, so nothing in {', '.join(left)} is too "
                               "private to keep. Add those details like any other fact and leave the skips out")


def _snapshot(s, args):
    """The record a pass is bound to, or None for a night that reviews them all with the session closed."""
    if s.daydream is not None:
        return s.daydream
    through = args.get("through")
    if through is not None:  # one pass of a backlog: bound to the records it reviewed
        if type(through) is not int or not 0 < through <= s.memory.load().state["transcript_count"]:
            raise SomniError("through must be a transcript count")
        return through
    # A deep-sleep run commits while its session keeps recording: a live pass bound to the current head.
    return s.memory.load().state["transcript_count"] if args.get("live") is True and s.writable else None


def _reviewed_records(memory, personal, args):
    review = args.get("personal_review") or []
    if review and (personal is None or args.get("wiki_only") or args.get("redreamed") or not isinstance(review, list)
                   or len(review) > DEFAULT_DREAM_RECORDS or not all(isinstance(ref, str) for ref in review)
                   or not set(review).issubset(memory.load().personal_pending())):
        raise SomniError("personal review must name pending daydream records")
    return review


def _claim_check(s, args, parsed, personal, options, check_only):
    """(what to ask, None) for a check, or (None, {operation index: verdict}) from the answer in ``claim_check``."""
    C, memory, operations = _claimcheck_module(), s.memory, _operations(parsed)
    if personal is not None:
        personal.load()
    passed = memory.__dict__.setdefault("_checks_passed", set())
    # Leave gaps so verdicts keep their original operation indexes. Never ask about an unsavable personal fact.
    refile = personal is None and not (s.daydream is not None and args.get("defer_personal") is True)

    def savable(op):
        return not _is_personal(op) or (refile and _refiles(op))
    asked = _claim_question(memory, personal, operations if personal is not None else
                            [op if savable(op) else None for op in operations], passed)
    if check_only:
        if asked["numbers"]:  # don't spend a model call on a pass that will be refused anyway
            mine = [{k: v for k, v in op.items() if k != "scope"} if isinstance(op, dict) else op for op in operations if savable(op)]
            memory.dream({**parsed, "operations": mine}, **options, dry=True)
        return {"n": len(asked["numbers"]), "system": C.SYSTEM, "prompt": asked["prompt"], "images": asked["images"]}, None
    checks = C.answers(args["claim_check"], asked["numbers"])
    checks = {i: {**v, **({"reason": memory._mask(v["reason"])} if "reason" in v else {})} for i, v in checks.items()}
    passed.update(C.key(operations[i]) for i, v in checks.items() if v["verdict"] == "full")
    checks.update({i: {"verdict": "full"} for i, op in enumerate(operations)
                   if i not in checks and isinstance(op, dict) and C.key(op) in passed})
    return None, checks


def _summary(dream, layered):
    """The pass as the extension reports it, with what its personal part added."""
    summary = {**dream, **_dream_summary(dream)}
    if layered:
        mine = layered["personal"]
        summary["rejected"] = layered["rejected"]
        summary["rejected_count"] = len(layered["rejected"])
        if mine:
            summary["personal"] = {**_dream_summary(mine), "added_ids": [PERSONAL + i for i in mine.get("added_ids", [])]}
            summary["added_count"] = (summary.get("added_count") or 0) + (mine.get("added_count") or 0)
    return summary
