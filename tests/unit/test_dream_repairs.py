#!/usr/bin/env python3
"""Dream operations that used to be lost: quotes of formatted tool output, a checked pass that can be fixed before it
commits, and "scope": "project" without a personal memory."""
import pathlib
import sys
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from somni.store import SomniError, SomniMemory, _dream_layered, _locate_quote  # noqa: E402

DOC = ('TOOL read({"path":"docs/change-freeze.md"}) -> 1\t# Staging change freeze\n2\t\n'
       "3\tThe weekly staging freeze starts Thursday at 18:00 and ends Monday at 08:00.\n4\t\n"
       "6\t- **Hotfixes may still ship to staging until Friday 12:00**, with the on-call engineer's approval in the\n"
       "7\t  change ticket.\n8\t- After Friday 12:00 nothing ships to staging until Monday.")
PLAIN = "- Hotfixes may still ship to staging until Friday 12:00, with the on-call engineer's approval in the change ticket."


class RepairTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.ws = pathlib.Path(tmp.name)
        self.m = SomniMemory.create(self.ws, "s", "l", "a")
        self.m.set_phase("open", allow_same=True)
        [self.ref] = self.m.record_many([("tool_result", DOC)])
        self.m.set_phase("closed")

    def add(self, quote, text="Hotfixes may ship to staging until Friday 12:00 with on-call approval."):
        return {"op": "add", "text": text, "status": "verified", "salience": 3,
                "evidence": [{"ref": self.ref, "quote": quote}]}

    def test_a_quote_without_the_tool_formatting_is_kept_as_the_record_spells_it(self):
        self.m.dream({"schema": 1, "operations": [self.add(PLAIN)]})
        quote = SomniMemory(self.ws, "s").load().claims["n000001"]["evidence"][0]["quote"]
        self.assertIn(quote, DOC)
        self.assertTrue(quote.startswith("- **Hotfixes") and quote.endswith("change ticket."), quote)

    def test_a_quote_the_record_does_not_hold_is_still_refused(self):
        for quote in ("Hotfixes are included in the freeze.", "Friday", "nothing ships until Tuesday"):
            self.assertIsNone(_locate_quote(DOC, quote), quote)
        with self.assertRaisesRegex(SomniError, "must occur exactly"):
            self.m.dream({"schema": 1, "operations": [self.add("Hotfixes are included in the freeze.")]})

    def test_a_value_in_a_json_result_may_be_quoted_as_it_reads(self):
        record = 'TOOL read({"x":0}) -> {"ok":true,"text":"Road\\nPress where it \\"starts\\", drag"}'
        self.assertEqual(_locate_quote(record, 'Road\nPress where it "starts"'), 'Road\\nPress where it \\"starts\\"')
        self.assertIsNone(_locate_quote(record, "Road\nPress where it ends"))

    def test_a_checked_pass_with_a_rejected_operation_commits_nothing_and_lists_why(self):
        good, bad = self.add(PLAIN), self.add("Hotfixes are included in the freeze.", "Hotfixes are frozen too.")
        with self.assertRaisesRegex(SomniError, r"nothing committed: 1 of 2 .*op 1 \(add\).*must occur exactly"):
            self.m.dream({"schema": 1, "operations": [good, bad]}, partial=True, check=True)
        self.assertEqual(SomniMemory(self.ws, "s").load().dreams, [])
        self.m.dream({"schema": 1, "operations": [good, bad]}, partial=True)  # the last attempt keeps what is valid
        self.assertEqual(len(SomniMemory(self.ws, "s").load().claims), 1)

    def test_without_a_personal_memory_personal_facts_are_kept_in_the_project(self):
        op = {**self.add(PLAIN), "scope": "project"}
        _dream_layered(self.m, None, {"schema": 1, "operations": [op]}, partial=True, check=True)
        with self.assertRaisesRegex(SomniError, "nothing committed"):
            _dream_layered(self.m, None, {"schema": 1, "operations": [{**op, "scope": "team"}]}, partial=True, check=True)
        private = {**op, "scope": "personal", "text": "The user wants on-call approval for staging hotfixes."}
        bad = self.add("This sentence does not occur.")
        proposal = {"schema": 1, "operations": [private, op, bad]}
        with self.assertRaisesRegex(SomniError, "must occur exactly"):
            _dream_layered(self.m, None, proposal, partial=True, check=True)
        self.assertEqual(len(self.m.load().dreams), 1)
        committed, _ = _dream_layered(self.m, None, proposal, partial=True)
        self.assertNotIn("personal_skipped", committed)
        self.assertEqual([r["index"] for r in committed["rejected"]], [2])
        claims = SomniMemory(self.ws, "s").load().claims
        self.assertEqual(len(claims), 3)
        self.assertIn(private["text"], [c["text"] for c in claims.values()])


if __name__ == "__main__":
    unittest.main()
