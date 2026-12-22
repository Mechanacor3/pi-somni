"""One scripted life of a memory, through every backend method, compared with what it did before.

The other tests say what Somni should do. This one says what it does: every reply, refusal and stored line of the script
below, kept in golden/backend.json. It exists so code can be moved without changing behaviour. When a change is meant to
alter something, look at the difference, then accept it with:

    python3 -m tests.unit.test_golden --accept

Hashes, salts and folder names differ between runs, so each becomes a numbered placeholder in order of appearance: the
same hash in two places still has to be the same hash.
"""
import base64
import difflib
import io
import json
import os
import pathlib
import re
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from somni import store as S  # noqa: E402
from tests.unit.test_actions import CANCEL  # noqa: E402
from tests.unit.test_new_features import PNG  # noqa: E402

GOLDEN = pathlib.Path(__file__).with_name("golden") / "backend.json"
SETTINGS = {"TZ": "UTC", "SOMNI_KEEN_MIND": "1", "SOMNI_DREAM_RECORDS": "6", "SOMNI_NEVER_SHARE": "Quentin Marsh"}

TESTS = [{"params": {"booking_id": "BK-1"}, "refs": ["t000002", "t000003"], "result": {"cancelled": True}},
         {"params": {"booking_id": "BK-2"}, "refs": ["t000004"]}]


def op(kind, /, **fields):
    return {"op": kind, **fields}


def cite(ref, quote=None, **more):
    return {"ref": ref, **({"quote": quote} if quote else {}), **more}


class Life:
    def __init__(self, root):
        self.root, self.log, self.viewed = root, [], set()
        (root / "project").mkdir()
        self.project = S.SomniMemory.create(root / "project", "pi", "pi", "session")
        self.personal = S._open_personal(root / "home" / ".somni")
        self.shown = S._Shown()

    def note(self, label, value):
        self.log.append([label, value])

    def ask(self, method, role=None, **args):
        """One request, as the extension sends it. Its reply or its refusal goes in the log."""
        options = {"writable": True, "actions": True, "viewed": self.viewed, "personal": self.personal, "shown": self.shown,
                   "context": {"run_label": "run-1", "tags": ["golden"]}, **(role or {})}
        label = method + (f" as {'+'.join(sorted(role))}" if role else "")
        try:
            reply = S._handle_request(self.project, method, args, **options)
        except (ValueError, OSError, KeyError, TypeError) as exc:
            self.note(label, {"fault": S._fault(exc), "refused": str(exc)})
            return None
        self.note(label, json.loads(json.dumps(reply)))
        return reply

    def dream(self, *operations, role=None, **args):
        return self.ask("dream", role, proposal_json=json.dumps({"schema": 1, "operations": list(operations)}), **args)

    def cli(self, *arguments, workspace="project"):
        out, err = io.StringIO(), io.StringIO()
        argv = ["store.py", "--workspace", str(self.root / workspace), "--subject-id", "pi", *arguments]
        with mock.patch.object(sys, "argv", argv), redirect_stdout(out), redirect_stderr(err):
            try:
                code = S.main()
            except SystemExit as stop:
                code = f"usage error {stop.code}"
        self.note("cli " + arguments[0], {"code": code, "out": out.getvalue(), "err": err.getvalue()})


def at(moment, **settings):
    return mock.patch.dict(os.environ, {"SOMNI_NOW": moment, **settings})


def working_day(life):
    ask = life.ask
    ask("status")
    ask("inject", index_bytes=4096)
    ask("phase", phase="open")
    ask("phase", phase="ajar")
    ask("record", source="ordinary_observation", text="USER: always run the slow tests in a container. I live in Lisbon.",
        index_bytes=2048, query="slow tests", action_words=[])
    ask("record", source="tool_result", tool_ok=True,
        text='TOOL get_booking({"booking_id": "BK-1"}) -> {"booking_id": "BK-1", "refundable": true}')
    ask("record", source="tool_result", tool_ok=True,
        text='TOOL cancel_booking({"booking_id": "BK-1", "reason": "customer request"}) -> {"status": "cancelled"}')
    ask("record", source="tool_result", tool_ok=True,
        text='TOOL get_booking({"booking_id": "BK-2"}) -> {"booking_id": "BK-2", "refundable": false}')
    ask("record", source="tool_result", text="TOOL screenshot({}) -> the calendar", images=[{"mimeType": "image/png", "data": PNG}],
        omitted_images=1)
    ask("record", source="tool_result", text="TOOL screenshot({}) -> odd ones", images=[
        {"mimeType": "image/jpg", "data": base64.b64encode(b"\xff\xd8\xff rest").decode()},
        {"mimeType": "image/gif", "data": base64.b64encode(b"GIF89a rest").decode()},
        {"mimeType": "image/webp", "data": base64.b64encode(b"RIFF1234WEBP").decode()},
        {"mimeType": "image/png", "data": "not base64"}])
    ask("record", source="agent_output", text="AGENT: all done, the tests passed. password: hunter2!x9")
    ask("record", source="ordinary_observation", text="USER: I take lisinopril for my blood pressure.")
    ask("record", source="agent_output", text="AGENT: " + "a long tail " * 900)
    # Refusals of a record
    ask("record", source="outcome", text="graded")
    ask("record", source="rumour", text="x")
    ask("record", source="tool_result", text="x", images="none")
    ask("record", source="tool_result", text="x", calls=[{"tool": "a"}])
    ask("record", source="agent_output", text="x", index_bytes=1)
    ask("record", {"writable": False}, source="agent_output", text="x")
    ask("record", {"daydream": 3}, source="agent_output", text="x")
    ask("privacy_news")
    ask("records_since", count=7)
    ask("records_since", count=-1)
    ask("search", query="container", limit=5)
    ask("search", query="t000002", limit=5)
    ask("search", query='"slow tests"', limit=5)
    ask("search", query="", limit=5)
    ask("search", query="p:Lisbon", limit=5)
    ask("search", {"personal": None}, query="p:Lisbon", limit=5)
    # Notes, in both memories
    ask("note", text="Run slow tests in a container.", status="verified", salience=4, gist="Slow tests: container",
        evidence=[cite("t000001", "run the slow tests in a container")])
    ask("note", text="The user lives in Lisbon.", status="verified", salience=3, scope="personal",
        evidence=[cite("t000001", "I live in Lisbon")])
    ask("note", text="x", status="verified", salience=3, scope="both", evidence=[cite("t000001")])
    ask("note", text="x", status="verified", salience=3, scope="personal", evidence=[cite("t000099")])
    ask("note", {"personal": None}, text="x", status="uncertain", salience=3, scope="personal", evidence=[cite("t000001")])
    ask("note", text="x" * 70_000, status="uncertain", salience=3, evidence=[cite("t000001")])
    for evidence in ([], "t000001", [{"quote": "x"}], [cite("n000001")], [cite("t000099")], [cite("t000001", "never said")],
                     [cite("t000001", kind="hearsay")], [cite("t000001", kind="quote")], [cite("t000001", kind="image")],
                     [cite("t000001", image_sha256="abc123")], [cite("t000005", image_sha256="abc123")]):
        ask("note", text="x", status="verified", salience=3, evidence=evidence)
    ask("note", text="", status="uncertain", salience=3, evidence=[cite("t000001")])
    ask("note", text="x", status="sure", salience=3, evidence=[cite("t000001")])
    ask("note", text="x", status="uncertain", salience=9, evidence=[cite("t000001")])
    ask("note", text="x", status="uncertain", salience=3, gist="g" * 200, evidence=[cite("t000001")])
    ask("secrets_in", texts=["the password: hunter2!x9", "nothing", 3])
    # The tools this session offers
    ask("action_tools", tools=[{"name": "get_booking", "description": "Look a booking up", "parameters": {"type": "object"}},
                               {"name": "somni_note"}, {"name": "big", "parameters": {"d": "x" * 5000}}])
    ask("action_tools", tools=[{"name": "0bad"}])
    ask("action_tools", {"writable": False}, tools=[])
    ask("dream", proposal_json='{"schema": 1, "operations": []}')  # the session is still open


def first_night(life):
    ask, dream = life.ask, life.dream
    ask("phase", phase="closed")
    ask("dream_status")
    ask("recent", include_images=True, related=True, record_limit=6)
    ask("recent", record_limit=0)
    ask("recent", record_bytes=1)
    ask("recent", backlog=True, record_limit=6, record_bytes=200)
    ask("image", ref="t000005", sha256=S.sha(base64.b64decode(PNG))[:12], during_dream=True)
    ask("image", ref="t000005", sha256=S.sha(base64.b64decode(PNG)), resolve=True)
    ask("image", ref="t000099", sha256="abcdef")
    ask("image", ref="t000001", sha256="abcdef")
    ask("image", ref="t000005", sha256=S.sha(base64.b64decode(PNG)), during_dream=True, max_images=-1)
    ask("dream_images")
    ask("dream_cache_put", kind="dream", tool="somni_search", args={"query": "x"}, text="found")
    ask("dream_cache_put", kind="dream", tool="rm", args={}, text="found")
    ask("dream_cache_put", kind="nap", tool="somni_search", args={}, text="found")
    ask("dream_cache_put", kind="dream", tool="somni_search", args={"q": "x" * 3000}, text="found", images=[{"ref": 1}])
    ask("dream_cache_put", kind="dream", tool="somni_search", args={"q": "x" * 3000}, text="found more")
    ask("dream_cache_take", kind="dream")
    ask("dream_cache_take", kind="dream", max_age_seconds=0)
    ask("dream_cache_take", kind="dream", max_age_seconds=-1)
    ask("dream_failure", cause="provider_error", kind="dream", detail="429 for sk-abcdefghijklmnopqrstuvwx", reads=2)
    ask("dream_failure", cause="other", kind="wiki", category="somni_bug", stage="read")
    ask("dream_failure", cause="mood", kind="dream")
    ask("dream_failure", cause="other", kind="dream", stage="bed")
    ask("dream_failure", cause="other", kind="dream", detail=3)
    ask("dream_failure", cause="other", kind="dream", reads=-1)
    ask("action_catalog", live=[{"name": "late_tool", "description": "Registers late", "parameters": {}}])
    ask("action_catalog", live="all")
    ask("action_workbench")
    ask("action_candidates")
    ask("action_try", inspect="get_booking")
    ask("action_try", source=CANCEL, tests=TESTS, tools=["get_booking", "cancel_booking"])
    ask("action_try", source="def broken(", tests=[])
    ask("action_draft_step", source=CANCEL, params={"booking_id": "BK-9"}, history=[])
    # Refused passes
    ask("dream", proposal_json="{not json")
    ask("dream", proposal_json='{"schema": 1, "schema": 1, "operations": []}')
    ask("dream", proposal_json=3)
    ask("dream", proposal_json='{"schema": 2, "operations": []}')
    ask("dream", {"writable": False}, proposal_json='{"schema": 1, "operations": []}')
    dream(op("add", text="A page only", status="uncertain", evidence=[cite("t000001")]), wiki_only=True)
    dream(op("add", text="x", status="uncertain", evidence=[cite("t000001")]), through=99)
    dream(op("add", text="x", status="uncertain", evidence=[cite("t000001")]), personal_review=["t000001"])
    dream(op("add", text="x", status="uncertain", evidence=[cite("t000001")]), action_allow="all")
    dream(op("add", text="x", status="uncertain", evidence=[cite("t000001")]), tools="all")
    dream(op("add", text="x", status="uncertain", evidence=[cite("t000001")]), usage={"mood": 1})
    dream(op("nap"), 3, op("skip", ref="t000001"), op("skip", ref="t000099", kind="health"), op("promote", claim_id="n000001"),
          op("promote", claim_id="n000009", salience=5), op("promote", claim_id="n000001", salience=1), op("drop_page", slug="none"),
          op("correct", text="x", evidence=[cite("t000001")]), op("correct", claim_id="n000009", text="x", evidence=[cite("t000001")]),
          op("merge", claim_ids=["n000001"], text="x"), op("merge", claim_ids=["n000001", "n000009"], text="x"),
          op("merge", claim_ids=["n000001", "n000002"], text="x", evidence=[]), op("retract", claim_id="n000001"),
          op("retract", claim_id="n000009", reason="x", evidence=[cite("t000001")]),
          op("retract", claim_id="n000001", reason=" ", evidence=[cite("t000001")]),
          op("add", text="x", status="uncertain", mood="good", evidence=[cite("t000001")]),
          op("add", text="x", status="uncertain", standing="yes", evidence=[cite("t000001")]),
          op("add", text="x", status="uncertain", standing=True, evidence=[cite("t000002")]),
          op("add", text="x", status="uncertain", scope="everyone", evidence=[cite("t000001")]),
          op("add", text="x", status="uncertain", scope="personal", evidence=[cite("t000001", image_sha256="abc")]),
          op("add", text="x", status="uncertain", links=["n000099"], evidence=[cite("t000001")]),
          op("page", slug="Bad Slug", title="x", body="x", claims=[]), op("page", slug="index", title="x", body="x", claims=[]),
          op("page", slug="journal/x", title="x", body="x", claims=[]), op("page", slug="a", title="", body="x", claims=[]),
          op("page", slug="a", title="x", body="", claims=[]), op("page", slug="a", title="x", body="p:n000001", claims=[]),
          op("page", slug="a", title="x", body="x", claims="n000001"), op("page", slug="a", title="x", body="x", claims=["n000009"]),
          op("page", slug="a", title="x", body="x", claims=[], links="b"), op("page", slug="a", title="x", body="x", claims=[]),
          op("page", slug="a", title="x"), op("page", slug="a", title="x", body="see [[gone]]", claims=["n000001"]),
          op("define_action", source=CANCEL), op("revise_action", source=CANCEL), op("retire_action", name="none"))
    # The claim check, then the pass itself
    night = (op("add", text="Tests ran green in the container on Friday.", status="verified", salience=3,
                evidence=[cite("t000001", "run the slow tests in a container"), cite("t000007", "the tests passed")]),
             op("add", text="The calendar was on screen.", status="verified", salience=2,
                evidence=[cite("t000005", image_sha256=S.sha(base64.b64decode(PNG)))]),
             op("add", text="Lead with the answer.", status="uncertain", standing=True, evidence=[cite("t000001", "always")]),
             op("add", text="Prefers containers for slow work.", status="verified", scope="personal", salience=4,
                evidence=[cite("t000001", "always run the slow tests in a container")]),
             op("skip", ref="t000008", kind="health"),
             op("add", text="This quote is wrong.", status="verified", evidence=[cite("t000002", "nobody said this")]),
             op("page", slug="testing/slow", title="Slow tests", body="Use a container [n000001]. See [[bookings]].", claims=[]),
             op("page", slug="bookings", title="Bookings", body="Some are refundable. Back to [[testing/slow|tests]].", claims=["n000001"]),
             op("define_action", source=CANCEL, tests=TESTS))
    ask("dream_check", proposal_json=json.dumps({"schema": 1, "operations": list(night)}), tools=["get_booking", "cancel_booking"])
    dream(*night, check=True, tools=["get_booking", "cancel_booking"])
    dream(*night, strict=True, tools=["get_booking", "cancel_booking"], usage={"input": 10, "cost": 0.0123456, "calls": 1},
          claim_check=json.dumps({"checks": [{"claim": 1, "verdict": "partial", "reason": "Friday isn't there"},
                                             {"claim": 2, "verdict": "full"}, {"claim": 3, "verdict": "full"}]}))
    ask("unchecked_claims")
    ask("day_lessons")
    ask("merge_conflicts")
    ask("claims", ids=["n000001", "n000099"])
    ask("claims", ids="n000001")
    ask("privacy")
    ask("privacy_review")
    ask("allow_question")
    ask("allow_question", dream="d000002")
    ask("action_list")
    ask("wiki", page_guide="Describe terrain.")
    ask("dream_status")
    ask("status")


def second_day(life):
    ask = life.ask
    ask("phase", phase="open")
    ask("recall", query="slow tests container", limit=5)
    ask("recall", query="n000001", limit=5, scope="project")
    ask("recall", query="p:n000001", limit=5)
    ask("recall", query="page:testing/slow", limit=5)
    ask("recall", query="golden", limit=5, scope="personal")
    ask("recall", query="run-1", limit=2)
    ask("recall", query="x", limit=5, scope="mine")
    ask("recall", query="", limit=5)
    ask("recall", {"personal": None}, query="lisbon", limit=5)
    ask("record", source="ordinary_observation", text="USER: cancel BK-9 please", index_bytes=4096, query="cancel booking run-1",
        action_words=["cancel_if_refundable"])
    ask("inject", index_bytes=3000, query="slow tests in a container", action_words=["cancel_if_refundable"])
    ask("inject", index_bytes=600, query="slow tests")
    ask("inject", index_bytes=4096, action_words="all")
    ask("inject", index_bytes=4096, query="x" * 70_000)
    ask("inject", {"actions": False, "personal": None}, index_bytes=4096, query="bookings")
    ask("action_step", name="cancel_if_refundable", params={"booking_id": "BK-9"}, history=[])
    ask("action_step", name="cancel_if_refundable", params={"booking_id": "BK-9"},
        history=[{"tool": "get_booking", "args": {"booking_id": "BK-9"}, "result": {"refundable": False}}])
    ask("action_step", name="none", params={}, history=[])
    ask("record", source="tool_result", word=True, tool_ok=True, calls=[{"tool": "get_booking", "ok": True, "start_ms": 0, "ms": 4}],
        text='TOOL cancel_if_refundable({"booking_id": "BK-9"}) -> {"cancelled": false, "reason": "not refundable"}')
    ask("record", source="tool_result", via_word="cancel_if_refundable", tool_ok=True,
        text='TOOL get_booking({"booking_id": "BK-9"}) -> {"refundable": false}')
    ask("record", source="agent_output", text="AGENT: used n000001; the booking stays.")
    ask("record", {"writable": False, "contributor": True}, source="ordinary_observation", text="USER: sub-agent task")
    ask("note", {"writable": False, "peer": True}, text="Peers may note.", status="uncertain", salience=2, evidence=[cite("t000001")])
    # A daydream beside the session: it reads up to its head and commits one live pass
    aside = {"daydream": life.project.load().state["transcript_count"], "personal": None}
    ask("recent", aside, related=True, record_limit=4)
    ask("note", aside, text="x")
    life.dream(op("update", claim_id="n000001", text="Run slow tests in a container; the host flakes.",
                  evidence=[cite("t000010", "cancel BK-9")]), op("add", text="Likes short answers.", status="uncertain",
                  scope="personal", evidence=[cite("t000010")]), role=aside, defer_personal=True)
    ask("status", aside)
    life.dream(op("add", text="A live lesson.", status="uncertain", evidence=[cite("t000010")]), live=True)
    ask("day_lessons")
    ask("phase", phase="closed")
    # Journal
    ask("journal_days", limit=3)
    ask("journal_days", limit=0)
    ask("journal_day", date="2026-01-02")
    ask("journal_day", date="tomorrow")
    ask("journal", date="2026-01-02", body="# Friday\nKept BK-9 [t000010] as n says [n000001].\nA loose line.")
    ask("journal", date="2026-01-02", body="Rewritten [t000010].")
    for date, body in (("2026-01-02", ""), ("2026-01-02", "p:n000001"), ("2026-01-02", "x" * 9000), ("2026-01-09", "x"),
                       ("2025-12-31", "x"), ("2026-01-02", "uncited"), ("2026-01-02", "[t000001]"), ("2026-01-02", "[t000099]"),
                       ("2026-01-02", "[t000010] [n000099]")):
        ask("journal", date=date, body=body)


def settings_change(life):
    """The user allows something dreams had left out."""
    ask, dream = life.ask, life.dream
    ask("privacy", skips=False)
    asked = ask("allow_question")
    reply = json.dumps({"messages": [{"message": 1, "detail": "a medicine", "by": "blood pressure medicine"}]})
    ask("allow_answer", {"writable": False}, refs=[], reply="")
    ask("allow_answer", refs=["t000001"], reply=reply)
    ask("allow_answer", refs=(asked or {}).get("refs", []), reply=reply)
    ask("recent", redream=["t000008"])
    dream(redreamed=["t000008"], allowed={"t000008": "blood pressure medicine"}, check=True)
    dream(op("add", text="Takes lisinopril.", status="verified", evidence=[cite("t000008", "I take lisinopril")]),
          redreamed=["t000008"], once=["t000008"], allowed={"t000008": "blood pressure medicine"}, through=8)
    ask("privacy_answer", keep="blood pressure medicine", asked=["t000008"])
    ask("privacy_answer", {"writable": False})
    ask("privacy_review")


def later(life):
    ask, dream = life.ask, life.dream
    life.project.record_outcome("CI failed: BK-9 was refundable", by="ci", verdict="fail", run_label="run-1")
    ask("inject", index_bytes=4096, query="cancel")
    ask("recent", record_limit=6, related=True)
    ask("dream_status")
    pending = life.project.load().personal_pending()
    dream(op("correct", claim_id="n000005", text="Check the refund flag twice.", status="uncertain", evidence=[cite("t000015")]),
          op("add", text="Likes short answers.", status="uncertain", scope="personal", evidence=[cite("t000010")]),
          op("merge", claim_ids=["n000002", "n000003"], text="Tests ran, with the calendar open.", salience=2),
          op("promote", claim_id="n000004", salience=5),
          op("update", claim_id="p:n000001", text="Moved to Porto.", status="uncertain", scope="personal", evidence=[cite("t000010")]),
          op("update", claim_id="p:n000001", text="Moved.", status="uncertain", evidence=[cite("t000001")]),
          op("merge", claim_ids=["p:n000001", "n000001"], text="mixed"),
          op("retire_action", name="cancel_if_refundable", reason="it missed a refund"),
          op("drop_page", slug="bookings", reason="folded in"),
          op("page", slug="testing/slow", title="Slow tests", body="Use a container [n000006].", claims=[]),
          personal_review=pending, record_limit=6)
    ask("recall", query="slow tests", limit=5)
    ask("status")
    # Keen Mind
    ask("keen_sync")
    ask("keen_exact", ref="t000001", around=1)
    ask("keen_exact", ref="p:t000001")
    ask("keen_exact", ref="t000999")
    ask("keen_exact", query='"slow tests"', limit=3)
    ask("keen_exact", query="container lisbon", scope="personal")
    ask("keen_exact", query="container", source="ordinary_observation", since="2026-01-01", until="2027-01-01")
    ask("keen_exact", {"personal": None}, ref="p:t000001")
    ask("keen_exact")
    ask("share_material", topic="slow tests")
    ask("share_material", topic=3)
    draft = {"name": "slow-tests", "description": "How to run slow suites.",
             "guidelines": [{"text": "Run slow suites in a container.", "claims": ["n000006"]}]}
    ask("share", proposal=draft)
    ask("share", proposal={**draft, "guidelines": [{"text": "Ask Quentin.", "claims": ["n000006"]}]})
    ask("share", proposal={**draft, "guidelines": [{"text": "x", "claims": ["n000001"]}]})
    ask("nonsense")
    ask("status")


def command_line(life):
    cli = life.cli
    (life.root / "other").mkdir()
    cli("init", "--lineage-id", "l", "--attempt-id", "a", workspace="other")
    cli("init", "--lineage-id", "l", "--attempt-id", "a", workspace="other")
    cli("session-open", workspace="other")
    cli("session-open", workspace="other")
    cli("record", "--source", "ordinary_observation", "--text", "USER: pens are blue", "--run-label", "r", "--tag", "x", workspace="other")
    cli("record", "--source", "tool_result", "--text", "blue pens", "--inject-max-bytes", "2048", workspace="other")
    inputs = life.root / "other"
    (inputs / "note.json").write_text(json.dumps({"text": "Pens are blue.", "status": "verified", "evidence": [cite("t000001", "blue")]}))
    (inputs / "bad.json").write_text('{"text": "x", "mood": 1}')
    (inputs / "broken.json").write_text("{")
    (inputs / "dream.json").write_text(json.dumps({"schema": 1, "operations": [op("promote", claim_id="n000001", salience=5)]}))
    for name in ("note.json", "bad.json", "broken.json", "missing.json", "../other/note.json"):
        cli("note", "--input", name, workspace="other")
    cli("session-close", workspace="other")
    cli("dream", "--input", "dream.json", workspace="other")
    cli("outcome", "--text", "wrong colour", "--by", "user", "--verdict", "fail", workspace="other")
    (inputs / "end.png").write_bytes(base64.b64decode(PNG))
    (inputs / "graded.txt").write_text("graded 0.4")
    cli("outcome", "--text-file", str(inputs / "graded.txt"), "--image", str(inputs / "end.png"), workspace="other")
    cli("outcome", "--text", "x", "--image", str(inputs / "graded.txt"), workspace="other")
    cli("outcome", "--text", "x", "--image", str(inputs / "end.png"), "--image-bytes", "10", workspace="other")
    cli("search", "blue", workspace="other")
    cli("inject", "--query", "pens", workspace="other")
    cli("report", workspace="other")
    cli("report")
    cli("metrics", workspace="other")
    cli("status", workspace="other")
    cli("status", "--json", workspace="other")


def live():
    """The whole life. Returns its log, then every file it left."""
    with tempfile.TemporaryDirectory() as folder, mock.patch.dict(os.environ, {
            **{k: v for k, v in os.environ.items() if not k.startswith("SOMNI_")}, **SETTINGS}, clear=True), \
            mock.patch.object(S, "FORGET_KEEP_RECORDS", 2):
        root = pathlib.Path(folder).resolve()
        with at("2026-01-01T09:00:00Z"):
            life = Life(root)
            working_day(life)
        with at("2026-01-01T23:00:00Z"):
            first_night(life)
        with at("2026-01-02T10:00:00Z"):
            second_day(life)
        with at("2026-01-03T09:00:00Z", SOMNI_PRIVACY_KEEP="blood pressure medicine"):
            settings_change(life)
        with at("2026-03-01T09:00:00Z"):  # past the 30 days after which old records shrink to stubs
            later(life)
            command_line(life)
        files = {}
        for path in sorted(p for p in root.rglob("*") if p.is_file()):
            name = str(path.relative_to(root))
            files[name] = path.read_text(encoding="utf-8") if path.suffix in (".jsonl", ".json", ".md", ".py") else "(binary)"
        return normalized({"replies": life.log, "files": {name: text.splitlines() for name, text in files.items()}}, str(root))


def normalized(value, root):
    text = json.dumps(value, ensure_ascii=False, indent=0, sort_keys=True).replace(root, "ROOT").replace(S.SOMNI_VERSION, "VERSION")
    text = re.sub(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(\.\d+)?\+00:00", "NOW", text)  # logs that don't use the store's clock
    seen = {}
    text = re.sub(r"\b[0-9a-f]{64}\b|\b[0-9a-f]{32}\b|\b[0-9a-f]{16}\b", lambda m: seen.setdefault(m[0], f"HASH-{len(seen) + 1}"), text)
    return text.splitlines()


class GoldenTest(unittest.TestCase):
    maxDiff = None

    def test_a_scripted_life_goes_as_it_did(self):
        before, now = GOLDEN.read_text(encoding="utf-8").splitlines(), live()
        if before != now:
            changes = list(difflib.unified_diff(before, now, "golden", "now", lineterm="", n=2))
            self.fail("\n".join(line[:400] for line in changes[:80]) + f"\n({len(changes)} lines of difference). If you meant this: "
                      "python3 -m tests.unit.test_golden --accept")

    def test_the_script_calls_every_backend_method(self):
        called = {label.split(" as ")[0] for label, _ in json.loads(GOLDEN.read_text(encoding="utf-8"))["replies"]}
        source = (ROOT / "somni" / "store.py").read_text(encoding="utf-8")
        body = source[source.index("def _handle_request("):source.index("def _action_try(")]
        methods = {name for line in re.findall(r"^    (?:el)?if (method .*)", body, re.M) for name in re.findall(r'"(\w+)"', line)}
        self.assertEqual(methods - called, set())
        self.assertGreater(len(methods), 40)


if __name__ == "__main__":
    if sys.argv[1:] == ["--accept"]:
        GOLDEN.write_text("\n".join(live()) + "\n", encoding="utf-8")
        print(f"wrote {GOLDEN}")
    else:
        unittest.main()
