#!/usr/bin/env python3
"""The personal store: one memory of the user, shared by every project, next to each project's own store."""
import json
import pathlib
import sys
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from tests.unit.test_journal import Clock  # noqa: E402
from somni.store import SomniError, SomniMemory, _handle_request, _layered_index, _open_personal  # noqa: E402

SECTION = "From the user's personal memory"


class PersonalTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = pathlib.Path(tmp.name)
        self.personal = _open_personal(self.root / "home" / ".somni")
        self.a, self.b = self.project("a"), self.project("b")

    def project(self, name):
        workspace = self.root / name
        workspace.mkdir()
        return SomniMemory.create(workspace, "pi", "pi", "session")

    def session(self, memory, *items):
        memory.set_phase("open", allow_same=True)
        ids = memory.record_many(list(items))
        memory.set_phase("closed")
        return ids

    def dream(self, memory, *operations):
        return _handle_request(memory, "dream", {"proposal_json": json.dumps({"schema": 1, "operations": list(operations)})},
                               writable=True, personal=self.personal)

    def test_a_lesson_about_the_user_learned_in_one_project_heads_another_projects_index(self):
        said, fact = self.session(self.a, ("ordinary_observation", "USER: I like 2-space indents, everywhere"),
                                  ("tool_result", "TOOL read -> this repo deploys from release branches"))
        result = self.dream(self.a,
                            {"op": "add", "text": "Indent with 2 spaces.", "status": "verified", "salience": 3,
                             "standing": True, "scope": "personal",
                             "evidence": [{"ref": said, "quote": "I like 2-space indents"}]},
                            {"op": "add", "text": "Deploy from release branches.", "status": "verified", "salience": 3,
                             "evidence": [{"ref": fact, "quote": "deploys from release branches"}]})
        self.assertEqual((result["added_count"], result["personal"]["added_ids"], result["rejected"]), (2, ["p:n000001"], []))
        personal = SomniMemory(self.personal.workspace, "personal").load()  # the copied record's chain verifies
        copy = personal.transcript[0]
        self.assertEqual((copy["source"], copy["text"], copy["imported"]["ref"]),
                         ("ordinary_observation", "USER: I like 2-space indents", said))
        self.assertTrue(personal.claims["n000001"]["standing"])
        self.assertEqual(list(self.a.load().claims), ["n000001"])  # the project keeps only its own lesson
        self.assertEqual(self.a.dreams[-1]["operation_count"], 1)
        index = _layered_index(self.b.load(), self.personal, 4000, query="what's on today?")  # a different project
        self.assertTrue(index.startswith("# Subject memory index\nClaims are interpretations."), index)
        self.assertIn(SECTION, index)
        self.assertIn("- p:n000001 [standing; evidence=p:t000001] Indent with 2 spaces.", index)
        self.assertNotIn("Deploy from release branches.", index)

    def test_an_update_to_a_personal_claim_routes_by_its_p_id_and_cites_newer_records_from_any_project(self):
        first, = self.session(self.a, ("ordinary_observation", "USER: I like 2-space indents"))
        self.dream(self.a, {"op": "add", "text": "Indent with 2 spaces.", "status": "verified", "salience": 3,
                            "standing": True, "scope": "personal", "evidence": [{"ref": first, "quote": "2-space"}]})
        later, = self.session(self.b, ("ordinary_observation", "USER: I've switched to 4-space indents"))
        result = self.dream(self.b, {"op": "update", "claim_id": "p:n000001", "text": "Indent with 4 spaces.",
                                     "status": "verified", "salience": 3,
                                     "evidence": [{"ref": later, "quote": "4-space indents"}]})
        self.assertEqual(result["personal"]["added_ids"], ["p:n000002"])
        personal = self.personal.load()
        self.assertEqual(personal.claims["n000001"]["state"], "past")
        self.assertTrue(personal.claims["n000002"]["standing"])  # an update keeps standing
        self.assertEqual({r["imported"]["from"] for r in personal.transcript}, {str(self.a.store), str(self.b.store)})

    def test_a_record_cited_twice_is_copied_once_and_rejections_keep_their_place(self):
        said, = self.session(self.a, ("ordinary_observation", "USER: keep replies short and lead with the answer"))
        result = self.dream(self.a,
                            {"op": "add", "text": "Keep replies short.", "status": "verified", "salience": 3,
                             "scope": "personal", "evidence": [{"ref": said, "quote": "keep replies short"}]},
                            {"op": "add", "text": "Bad quote.", "status": "verified", "salience": 3,
                             "evidence": [{"ref": said, "quote": "not in the record"}]},
                            {"op": "add", "text": "Lead with the answer.", "status": "verified", "salience": 3,
                             "scope": "personal", "evidence": [{"ref": said, "quote": "lead with the answer"}]},
                            {"op": "add", "text": "Bad scope.", "status": "uncertain", "salience": 3,
                             "scope": "personal", "evidence": [{"ref": "t000099"}]})
        self.assertEqual([r["index"] for r in result["rejected"]], [1, 3])
        self.assertTrue(result["rejected"][1]["reason"].startswith("personal: "))
        self.assertEqual(len(self.personal.load().transcript), 1)
        self.assertEqual(sorted(self.personal.claims), ["n000001", "n000002"])

    def test_a_note_recall_and_search_reach_the_personal_store_with_p_ids(self):
        self.a.set_phase("open")
        said, = self.a.record_many([("ordinary_observation", "USER: from now on, always show me the diff first")])
        claim = _handle_request(self.a, "note", {"text": "Show the diff before applying changes.", "status": "verified",
                                                 "salience": 3, "standing": True, "scope": "personal",
                                                 "evidence": [{"ref": said, "quote": "always show me the diff first"}]},
                                writable=True, personal=self.personal)
        self.assertEqual(claim, "p:n000001")
        hits = _handle_request(self.b, "recall", {"query": "diff before changes", "limit": 3}, writable=True,
                               personal=self.personal)
        mine = [h for h in hits if h.get("personal")]
        self.assertEqual((mine[0]["id"], mine[0]["evidence"][0]["ref"]), ("p:n000001", "p:t000001"))
        found = _handle_request(self.b, "search", {"query": "p:t000001", "limit": 5}, writable=True,
                                personal=self.personal)
        self.assertEqual([r["id"] for r in found], ["p:t000001"])

    def test_without_personal_memory_personal_facts_stay_in_the_project(self):
        said, = self.session(self.a, ("ordinary_observation", "USER: I like tabs"))
        op = {"op": "add", "text": "Use tabs.", "status": "uncertain", "salience": 3, "scope": "personal",
              "evidence": [{"ref": said}]}
        proposal = json.dumps({"schema": 1, "operations": [op, {"op": "promote", "claim_id": "p:n000001", "salience": 4}]})
        result = _handle_request(self.a, "dream", {"proposal_json": proposal, "check": True}, writable=True)
        # The fact is kept here, as in 0.12; a change to a p: claim can't be, and is counted.
        self.assertEqual((result["added_count"], result["rejected_count"], result["personal_skipped"]), (1, 0, 1))
        self.assertEqual([c["text"] for c in self.a.load().claims.values()], ["Use tabs."])
        self.assertEqual(self.a.dreams[-1]["transcript_count"], 1)
        self.a.set_phase("open")
        with self.assertRaisesRegex(SomniError, "personal memory is off"):
            _handle_request(self.a, "note", op, writable=True)
        self.assertEqual(len(self.a.load().claims), 1)  # a direct personal note still needs the store

    def test_a_daydream_without_personal_memory_keeps_personal_facts_in_the_project(self):
        ref, = self.session(self.a, ("ordinary_observation", "USER: Project release Friday. I like tea."))
        self.a.set_phase("open")
        ops = [{"op": "add", "text": "Likes tea", "status": "uncertain", "scope": "personal", "evidence": [{"ref": ref}]},
               {"op": "add", "text": "Release Friday", "status": "uncertain", "evidence": [{"ref": ref}]}]
        result = _handle_request(self.a, "dream", {"proposal_json": json.dumps({"schema": 1, "operations": ops})},
                                 writable=True, personal=self.personal, daydream=1)
        self.assertEqual((result.get("personal_skipped", 0), result["added_count"]), (0, 2))
        self.assertEqual(sorted(c["text"] for c in self.a.load().claims.values()), ["Likes tea", "Release Friday"])
        self.assertFalse(self.personal.load().claims)

    def test_bad_scopes_reject_only_their_operations_on_the_final_attempt(self):
        ref, = self.session(self.a, ("ordinary_observation", "USER: Ship on Fridays. I like tea."))
        local = {"op": "add", "text": "Ship on Fridays", "status": "uncertain", "evidence": [{"ref": ref}]}
        private = {**local, "text": "Likes tea", "scope": "personal"}
        ops = [{**local, "scope": "team"}, private, local,
               {"op": "promote", "scope": "project", "claim_id": "p:n000001", "salience": 5}]
        proposal = json.dumps({"schema": 1, "operations": ops})
        with self.assertRaisesRegex(SomniError, "nothing committed"):
            _handle_request(self.a, "dream", {"proposal_json": proposal, "check": True}, writable=True, personal=self.personal)
        self.assertFalse(self.a.load().dreams)
        self.assertFalse(self.personal.load().dreams)
        result = self.dream(self.a, *ops)
        self.assertEqual([r["index"] for r in result["rejected"]], [0, 3])
        self.assertTrue(all("scope" in r["reason"] for r in result["rejected"]))
        self.assertEqual(result["added_count"], 2)
        self.assertEqual(self.a.load().claims["n000001"]["text"], "Ship on Fridays")
        self.assertEqual(self.personal.load().claims["n000001"]["text"], "Likes tea")
        result = _handle_request(self.a, "dream", {"proposal_json": proposal}, writable=True)
        self.assertEqual((result["added_count"], result.get("personal_skipped", 0)), (2, 0))
        self.assertEqual([r["index"] for r in result["rejected"]], [0, 3])

    def test_a_night_reviews_deferred_sources_in_bounds_before_continuing_the_backlog(self):
        ids = self.session(self.a, *(("ordinary_observation", f"USER: My preference {i}") for i in range(16)))
        ops = [{"op": "add", "text": "Never persist this draft", "status": "uncertain", "scope": "personal",
                "evidence": [{"ref": ref}]} for ref in [*ids[:3], ids[0], ids[-1], "t999999", "p:t000001"]]
        proposal = json.dumps({"schema": 1, "operations": ops})
        live = _handle_request(self.a, "dream", {"proposal_json": proposal, "defer_personal": True},
                               writable=True, daydream=10)
        self.assertEqual(live["personal_deferred"], ids[:3])
        self.assertNotIn("Never persist", str(self.a.load().dreams))
        self.assertFalse(self.a.claims)
        def night():
            return _handle_request(self.a, "recent", {"backlog": True, "related": True, "record_limit": 2},
                                   writable=True, personal=self.personal, viewed=set())
        first = night()
        self.assertEqual(first["personal_review"], ids[:2])
        self.assertEqual((first["through"], first["remaining"]), (10, 7))
        self.assertEqual([r["id"] for r in first["records"]], ids[:2])
        commit = {"through": first["through"], "personal_review": first["personal_review"], "check": True}
        bad = json.dumps({"schema": 1, "operations": [{"op": "bad"}]})
        with self.assertRaisesRegex(SomniError, "nothing committed"):
            _handle_request(self.a, "dream", {**commit, "proposal_json": bad}, writable=True, personal=self.personal)
        self.assertEqual(night()["personal_review"], ids[:2])
        lesson = {**ops[0], "text": "My preference 0", "status": "verified",
                  "evidence": [{"ref": ids[0], "quote": "My preference 0"}]}
        _handle_request(self.a, "dream", {**commit, "proposal_json": json.dumps({"schema": 1, "operations": [lesson]})},
                        writable=True, personal=self.personal)
        self.assertEqual(self.personal.load().claims["n000001"]["text"], "My preference 0")
        second = night()
        self.assertEqual([r["id"] for r in second["records"]], [ids[2], ids[10]])
        self.assertEqual((second["through"], second["remaining"]), (11, 5))
        self.assertEqual(self.a.load().personal_pending(), [ids[2]])
        from somni import amnesia
        amnesia.erase(self.a, [ids[2]])
        self.assertNotIn("personal_review", night())
        self.assertFalse(self.a.load().personal_pending())
        self.assertNotIn(ids[2], self.a.dreams[0]["personal_deferred"])

    def test_scoped_recall_and_literal_ids_when_the_project_has_many_matches(self):
        ref, = self.session(self.a, ("ordinary_observation", "USER: I prefer t000042 examples. Private project details."))
        def add(text):
            return {"op": "add", "text": text, "status": "verified", "evidence": [{"ref": ref, "quote": "t000042 examples"}]}
        self.dream(self.a, add("Project examples"), add("Other examples"),
                   {**add("Prefer t000042 examples"), "scope": "personal"})
        def recall(query, scope="both"):
            return _handle_request(self.a, "recall", {"scope": scope, "query": query, "limit": 2},
                                   writable=True, personal=self.personal)
        self.assertEqual([h["id"] for h in recall("examples")], ["n000001", "p:n000001"])
        self.assertEqual(len(recall("examples", "project")), 2)
        self.assertEqual(len(recall("examples", "personal")), 1)
        self.assertEqual(recall("n000001")[0]["text"], "Project examples")
        fact, = recall("p:n000001")
        self.assertEqual(fact["text"], "Prefer t000042 examples")
        self.assertIn("Prefer t000042 examples", _layered_index(self.b.load(), self.personal, 4000))
        self.assertEqual(fact["evidence"], [{"ref": "p:t000001", "quote": "t000042 examples"}])
        with self.assertRaisesRegex(SomniError, "personal"):
            recall("p:n000001", "project")
        record, = _handle_request(self.b, "search", {"query": "p:t000001", "limit": 1}, writable=True, personal=self.personal)
        self.assertNotIn("imported", record)
        self.assertNotIn("Private", str(record))

    def test_failed_claims_leave_no_excerpts_or_cross_scope_changes(self):
        ref, = self.session(self.a, ("ordinary_observation", "USER: Keep it brief. Unrelated."))
        good = {"op": "add", "scope": "personal", "text": "Brief", "status": "verified",
                "evidence": [{"ref": ref, "quote": "Keep it brief"}]}
        bad = {**good, "salience": 999, "evidence": [{"ref": ref, "quote": "Unrelated"}]}
        for operation in [bad, {**good, "evidence": [{"ref": ref, "quote": "made up"}]}]:
            with self.assertRaises(SomniError):
                self.dream(self.a, operation)
        self.assertFalse(self.personal.load().transcript)
        for invalid in [bad, {**bad, "scope": "project"}]:
            with self.assertRaisesRegex(SomniError, "nothing committed"):
                _handle_request(self.a, "dream", {"check": True, "proposal_json": json.dumps(
                    {"schema": 1, "operations": [good, invalid]})}, writable=True, personal=self.personal)
        self.assertFalse(self.personal.load().transcript)
        duplicate = {**good, "evidence": good["evidence"] + bad["evidence"]}
        self.dream(self.a, duplicate, bad, {**good, "scope": "project"})
        self.assertNotIn("Unrelated", str(self.personal.load().transcript))
        for update in ({"claim_id": "n000001"}, {"claim_id": "p:n000001", "scope": "project"},
                       {"claim_id": "p:n000001", "links": ["n000001"]}):
            with self.assertRaises(SomniError):
                self.dream(self.a, {**good, "op": "correct", **update})
        self.assertEqual(len(self.personal.load().claims), 1)

    def test_personal_ref_and_local_ref_do_not_collide_and_a_later_quote_is_preserved(self):
        ref, = self.session(self.a, ("ordinary_observation", "USER: tea, coffee, unrelated"))
        op = {"op": "add", "scope": "personal", "text": "Likes tea", "status": "verified",
              "evidence": [{"ref": ref, "quote": "tea"}]}
        self.dream(self.a, op)
        self.dream(self.a, {**op, "text": "Likes tea and coffee", "evidence": [
            {"ref": "p:t000001", "quote": "tea"}, {"ref": ref, "quote": "coffee"}]})
        personal = self.personal.load()
        self.assertEqual([e["ref"] for e in personal.claims["n000002"]["evidence"]], ["t000001", "t000002"])
        self.assertNotIn("unrelated", str(personal.transcript))

    def test_catching_up_an_old_project_cannot_roll_back_a_newer_preference(self):
        with Clock("2026-11-01T09:00:00Z"):
            old, = self.session(self.a, ("ordinary_observation", "USER: I drink tea"))
        with Clock("2026-11-02T09:00:00Z"):
            new, = self.session(self.b, ("ordinary_observation", "USER: I drink coffee now"))
        self.dream(self.b, {"op": "add", "scope": "personal", "text": "Drinks coffee", "status": "verified",
                            "evidence": [{"ref": new, "quote": "I drink coffee now"}]})
        with self.assertRaisesRegex(SomniError, "new evidence"):
            self.dream(self.a, {"op": "update", "claim_id": "p:n000001", "text": "Drinks tea", "status": "verified",
                                "evidence": [{"ref": old, "quote": "I drink tea"}]})
        self.assertEqual(self.personal.load().claims["n000001"]["state"], "active")
        self.assertEqual(len(self.personal.transcript), 1)

    def test_a_page_links_to_its_own_claim_and_is_hidden_when_that_claim_is_stale(self):
        ref, = self.session(self.a, ("ordinary_observation", "USER: Release on Fridays"))
        self.dream(self.a, {"op": "add", "text": "Release on Fridays", "status": "verified",
                            "evidence": [{"ref": ref, "quote": "on Fridays"}]},
                   {"op": "page", "slug": "ops/calendar", "title": "Schedule", "body": "Fridays [n000001]", "claims": []})
        def page(memory):
            return _handle_request(memory, "recall", {"query": "page:ops/calendar", "limit": 1}, writable=True, personal=self.personal)
        self.assertEqual(page(self.a)[0]["claims"], ["n000001"])
        self.assertEqual(page(self.b), [])
        self.dream(self.a, {"op": "retract", "claim_id": "n000001", "reason": "Wrong", "evidence": [{"ref": ref}]})
        self.assertEqual(page(self.a), [])

    def test_project_documentation_refuses_personal_references(self):
        ref, = self.session(self.a, ("ordinary_observation", "USER: write a guide"))
        day = self.a.journal_day("today")["date"]
        with self.assertRaisesRegex(SomniError, "personal"):
            self.a.write_journal(day, f"Guide [{ref}] [p:n000001]")
        with self.assertRaisesRegex(SomniError, "personal"):
            self.dream(self.a, {"op": "page", "slug": "guide", "title": "Guide", "body": "[p:n000001]", "claims": []})
        with self.assertRaisesRegex(SomniError, "wiki pass"):
            _handle_request(self.a, "dream", {"wiki_only": True, "proposal_json": json.dumps(
                {"schema": 1, "operations": [{"op": "add", "scope": "personal"}]})}, writable=True, personal=self.personal)


if __name__ == "__main__":
    unittest.main()
