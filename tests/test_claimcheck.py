#!/usr/bin/env python3
"""The claim check: a real quote isn't enough for a claim that says more than the quote does."""
import json
import os
import pathlib
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from somni import claimcheck as C  # noqa: E402
from somni import store as S  # noqa: E402
from somni.store import SomniMemory  # noqa: E402


def verified(text, ref, quote, **more):
    return {"op": "add", "text": text, "status": "verified", "salience": 3, "evidence": [{"ref": ref, "quote": quote}], **more}


MOVED = verified("The review moved to Friday at 10.", "t000001", "the review moved to Friday")
TEA = verified("The user drinks green tea.", "t000002", "I drink green tea")


def reply(*verdicts):
    return "Here: " + json.dumps({"checks": [{"claim": n, "verdict": v, "reason": f"reason {n}"} for n, v in verdicts]})


class ClaimCheck(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = pathlib.Path(folder.name)
        patcher = patch.dict(os.environ, {"SOMNI_NOW": "2026-01-05T09:00:00Z"})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.memory = self.make("project")
        self.memory.set_phase("open")
        for text in ("USER: the review moved to Friday", "USER: I drink green tea", "USER: the deploy server is called heron"):
            self.memory.record("ordinary_observation", text)
        self.memory.set_phase("closed")

    def make(self, name):
        (self.root / name).mkdir()
        return SomniMemory.create(self.root / name, "pi", "lineage", name)

    def request(self, method, *operations, personal=None, **args):
        return S._handle_request(self.memory, method, {"proposal_json": json.dumps({"schema": 1, "operations": list(operations)}), **args},
                                 writable=True, viewed=set(), personal=personal)

    def claims(self):
        return {c["text"]: (c["status"], c.get("check")) for c in SomniMemory(self.root / "project", "pi").load().claims.values()}

    def test_only_verified_claims_are_asked_about_with_their_records_and_nothing_else(self):
        ask = self.request("dream_check", {**TEA, "status": "uncertain"}, MOVED)
        self.assertEqual(ask["n"], 1)
        self.assertIn("## Claim 1\nThe review moved to Friday at 10.", ask["prompt"])
        self.assertIn('[t000001] ordinary_observation, 2026-01-05, quoted: "the review moved to Friday"', ask["prompt"])
        self.assertNotIn("heron", ask["prompt"])
        self.assertEqual(self.memory.load().state["dream_count"], 0, "asking saves nothing")
        self.assertEqual(self.request("dream_check", {**TEA, "status": "uncertain"})["n"], 0)

    def test_a_pass_that_would_be_refused_costs_no_check(self):
        with self.assertRaisesRegex(S.MemoryError, "rejected"):
            self.request("dream_check", MOVED, {**TEA, "evidence": [{"ref": "t000002", "quote": "coffee"}]}, check=True)

    def test_half_support_is_saved_as_uncertain_and_the_next_dream_is_told_why(self):
        self.request("dream", MOVED, TEA, claim_check=reply((1, "partial"), (2, "full")))
        self.assertEqual(self.claims(), {MOVED["text"]: ("uncertain", {"verdict": "partial", "reason": "reason 1"}),
                                         TEA["text"]: ("verified", {"verdict": "full"})})
        self.assertNotIn("check", self.memory.note_log[0]["claim"], "the claim itself keeps its 0.11 form")
        self.assertEqual([(c["id"], c["doubt"]) for c in self.memory.load().unchecked_claims()], [("n000001", "reason 1")])
        self.request("dream")  # a night that leaves it as it is
        self.assertEqual(self.memory.load().unchecked_claims(), [], "a doubt is raised once")

    def test_the_checker_paraphrasing_a_doubt_cannot_turn_it_into_support(self):
        for part in ("at 10", "to Friday, at 10", "the year 2026", "ten in the morning", ""):
            with self.subTest(part):
                answer = json.dumps({"checks": [{"claim": 1, "verdict": "partial", "part": part, "reason": "r"}]})
                self.assertEqual(C.answers(answer, {1: 0})[0]["verdict"], "partial")

    def test_duplicate_verdicts_do_not_override_each_other_or_change_another_claim(self):
        self.request("dream", MOVED, TEA, claim_check=reply((1, "conflicting"), (2, "full"), (1, "full")))
        self.assertEqual(self.claims()[MOVED["text"]], ("uncertain", {"verdict": "not_checked"}))
        self.assertEqual(self.claims()[TEA["text"]], ("verified", {"verdict": "full"}))

    def test_what_passed_is_not_asked_about_again_when_the_pass_is_rejected(self):
        bad = {**TEA, "text": "Coffee.", "evidence": [{"ref": "t000002", "quote": "coffee"}]}
        with self.assertRaisesRegex(S.MemoryError, "nothing committed"):
            self.request("dream", MOVED, bad, claim_check=reply((1, "full"), (2, "partial")), check=True)
        self.assertEqual(self.request("dream_check", MOVED, TEA)["n"], 1)

    def test_a_failed_check_leaves_claims_unchecked_for_the_next_night(self):
        for text, answer in (("no answer", ""), ("garbled", "{\"checks\": [{\"claim\": 7, \"verdict\": \"full\"}, 3]}")):
            with self.subTest(text):
                self.request("dream", {**TEA, "text": f"Green tea ({text})."}, claim_check=answer)
                self.assertEqual(self.claims()[f"Green tea ({text})."], ("uncertain", {"verdict": "not_checked"}))
        self.assertEqual([c["id"] for c in self.memory.load().unchecked_claims()], ["n000001", "n000002"])
        self.request("dream", {**TEA, "op": "correct", "claim_id": "n000001"}, claim_check=reply((1, "full")))
        self.assertEqual([c["id"] for c in self.memory.load().unchecked_claims()], ["n000002"])

    def test_a_current_memory_on_the_same_subject_is_shown_with_what_it_rests_on(self):
        self.request("dream", verified("The deploy server is called heron.", "t000003", "the deploy server is called heron"))
        self.memory.set_phase("open")
        self.memory.record("tool_result", "TOOL read(old.md) -> the deploy server is called osprey")
        self.memory.set_phase("closed")
        new = verified("The deploy server is called osprey.", "t000004", "the deploy server is called osprey")
        ask = self.request("dream_check", new)
        self.assertIn("Current memory n000001 [verified]: The deploy server is called heron.", ask["prompt"])
        self.assertIn("rests on t000003 (ordinary_observation, 2026-01-05): USER: the deploy server is called heron", ask["prompt"])
        replacing = self.request("dream_check", {**new, "op": "update", "claim_id": "n000001"})["prompt"]
        self.assertNotIn("Current memory n000001", replacing, "the pass already settles it")
        self.assertIn("It replaces, because things changed, the verified memory n000001: The deploy server is called heron.", replacing)

    def test_personal_changes_are_left_out_of_the_check_when_the_store_is_off(self):
        mine = {**TEA, "scope": "personal"}
        self.assertEqual(self.request("dream_check", mine, check=True)["n"], 0)
        ask = self.request("dream_check", mine, MOVED, check=True)
        self.assertEqual(ask["n"], 1)
        self.assertNotIn(TEA["text"], ask["prompt"])
        result = self.request("dream", mine, MOVED, check=True, claim_check=reply((1, "partial")))
        self.assertEqual((result["added_count"], result["personal_skipped"], result["rejected_count"]), (1, 1, 0))
        self.assertEqual(self.memory.load().claims["n000001"]["check"]["verdict"], "partial")
        self.assertEqual(self.memory.claims["n000001"]["status"], "uncertain")

    def test_verdicts_reach_the_right_claims_when_some_are_personal(self):
        personal = self.make("personal")
        skip = {"op": "skip", "ref": "t000002", "kind": "health"}
        self.request("dream", {**TEA, "scope": "personal"}, skip, MOVED, personal=personal, claim_check=reply((1, "partial"), (2, "full")))
        self.assertEqual(personal.load().claims["n000001"]["check"]["verdict"], "partial")
        doubt, = S._handle_request(self.memory, "unchecked_claims", {}, writable=True, personal=personal)
        self.assertEqual(doubt["id"], "p:n000001")
        self.assertTrue(doubt["refs"][0].startswith("p:t"))
        self.assertEqual(self.claims(), {MOVED["text"]: ("verified", {"verdict": "full"})})

    def test_a_long_record_is_shown_around_its_quote(self):
        text = "a" * 3000 + " the quote " + "b" * 3000
        shown = C._excerpt(text, "the quote")
        self.assertIn("the quote", shown)
        self.assertLess(len(shown), 1100)


if __name__ == "__main__":
    unittest.main()
