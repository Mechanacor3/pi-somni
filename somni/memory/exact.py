"""Keen Mind from the backend's side: keeping its archive in step, and exact recall."""

from .clock import _env_number
from .constants import PERSONAL
from .errors import SomniError
from .siblings import _keen_module


def _keen_sync(memory, personal, strict=False):
    """Keen Mind's archive (somni/keen.py) catches up with the project's store and the personal one. Off unless enabled.
    Around a dream it never fails the dream (``strict`` False): the next sync catches up, and until then nights forget
    nothing."""
    K = _keen_module()
    if not K.enabled():
        return None
    keep = int(_env_number("SOMNI_KEEN_MIND_KEEP_DAYS", 0, 0, 36500))
    out = {}
    for name, store in (("project", memory), ("personal", personal)):
        if store is None:
            continue
        try:
            out[name] = K.sync(store, keep_days=keep)
        except Exception as exc:  # noqa: BLE001 - an archive problem mustn't cost a night's dream
            if strict:
                raise
            out[name] = {"error": str(exc)[:300]}
    return out


def _keen_problem(synced):
    """What kept a sync from finishing, or None."""
    return next((store["error"] for store in (synced or {}).values() if "error" in store), None)


def _keen_exact(memory, personal, args):
    """``somni_exact``: a record's original words (``ref``, ``around``), or a ranked search of the originals (``query``)."""
    K = _keen_module()
    if not K.enabled():
        raise SomniError("Keen Mind is off (keen_mind.enabled)")
    ref = args.get("ref")
    if isinstance(ref, str) and ref.strip():
        ref = ref.strip()
        if ref.startswith(PERSONAL):
            if personal is None:
                raise SomniError("personal memory is off in this session")
            return [{**r, "id": PERSONAL + r["id"]} for r in K.get(personal, ref[len(PERSONAL):], int(args.get("around") or 0))]
        return K.get(memory, ref, int(args.get("around") or 0))
    query, limit = args.get("query"), int(args.get("limit") or 8)
    filters = {key: args.get(key) for key in ("since", "until", "source") if isinstance(args.get(key), str) and args.get(key)}
    hits = K.search(memory, query, limit, **filters) if args.get("scope") != "personal" else []
    if personal is not None and args.get("scope") != "project":
        mine = [{**r, "id": PERSONAL + r["id"]} for r in K.search(personal, query, limit, **filters)]
        hits = [hit for pair in zip(hits, mine) for hit in pair] + hits[len(mine):] + mine[len(hits):]  # both rankings, taking turns
    return hits[:limit]
