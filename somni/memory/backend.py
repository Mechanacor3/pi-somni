"""The JSON-lines backend the Pi extension talks to: one request a line, answered in order."""

import json
import os
import re
import sys

from .constants import DEFAULT_DREAM_RECORDS, MAX_BACKEND_REQUEST, MAX_IMAGE_BYTES, SHOWN_ID
from .dreams import _dream_summary
from .errors import SomniError, _answerable, _error_reply
from .files import _seeded_only
from .memory import SomniMemory
from .personal import _open_personal
from .requests import _handle_request
from .sessions import _Lease, _SessionSlot
from .transcript import _record_context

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
            except Exception as exc:
                if not _answerable(exc):
                    raise
                reply(request_id, **_error_reply(exc))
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
            except Exception as exc:
                if not _answerable(exc):
                    raise
                reply(request_id, **_error_reply(exc))
    finally:
        # The last session out closes the phase. While others record, the owner leaves it open for them, and one of
        # them takes the lease over at its next turn.
        if record and slot is not None:
            if (owner or lease.acquire()) and slot.others() == 0:
                memory.set_phase("closed", allow_same=True)
            slot.close()
        lease.close()
