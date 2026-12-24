#!/usr/bin/env python3
"""End-to-end: real Pi + extensions/somni.ts + scripted fake model."""
import base64
import hashlib
import json
import os
import pathlib
import re
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parents[1]))
from harness import BINARY, PACKAGE, REPO, FakeUpstream, PiSession, pi_ready, plan_script, text_of  # noqa: E402
from somni import actions as A  # noqa: E402
from somni.memory.constants import SOMNI_VERSION  # noqa: E402
from somni.store import SomniMemory  # noqa: E402
from tests.unit.test_new_features import PNG  # noqa: E402

PLANS = {
    "What is the fee": [[("lookup_fee", {"cabin": "economy", "price": 300})]],
    "Remember that": [[("somni_search", {"query": "fee"})],
                      [("somni_note", {"text": "Economy cancellation fees have a $50 floor.", "status": "verified",
                                       "salience": 4, "evidence": [{"ref": "t000002", "quote": "\"fee\":50"}]})]],
    "Dream pass.": [[("somni_dream", {"proposal_json": json.dumps({"schema": 1, "operations": [
        {"op": "add", "text": "Look up the fee before quoting it.", "status": "uncertain", "salience": 3,
         "evidence": [{"ref": "t000002"}]},
        {"op": "add", "text": "Bad quote is rejected.", "status": "verified", "salience": 2,
         "evidence": [{"ref": "t000002", "quote": "not in the record"}]},
        {"op": "merge", "claim_ids": ["n000002", "n000001"], "text": "Look up the cancellation fee before quoting its floor."}]})})]],
    "Anything else": [],
    "Share pass.": [[("somni_share", {"name": "home-tutor", "description": "x", "guidelines": [
        {"text": "Ask Quentin before quoting.", "claims": ["n000001"]}]})],
                    [("somni_share", {"name": "fee-quotes", "description": "How to quote cancellation fees.",
                                      "guidelines": [{"text": "Look the fee up before quoting it; there is a floor.",
                                                      "claims": ["n000001"]}]})]],
    "From now on": [[("somni_note", {"text": "Indent code with 2 spaces.", "status": "verified", "salience": 3,
                                     "standing": True, "evidence": [{"ref": "t000001", "quote": "I like 2-space indents"}]})]],
    "Look around": [
        {"text": "I will look down.", "tool_calls": [("screenshot", {})]},
        {"text": "The frame is fresh.", "tool_calls": [("stream_read", {})]},
        [("large_result", {})],
    ],
    "Recall the rule": [[("somni_recall", {"query": "cancellation fee", "limit": 1})]],
    "Wiki pass.": [[("somni_dream", {"proposal_json": json.dumps({"schema": 1, "operations": [
        {"op": "page", "slug": "fees", "title": "Fees", "body": "Economy fees have a floor [n000001].", "claims": ["n000001"]}]})})]],
}


def failures(store, total, timeout=20):
    """dream_failures once `total` attempts are logged: the log is written just after the agent settles."""
    deadline = time.monotonic() + timeout
    while True:
        status = SomniMemory(store, "pi").load().status()["dream_failures"]
        if status["total"] >= total or time.monotonic() > deadline:
            return status
        time.sleep(0.1)


@unittest.skipUnless(pi_ready(), "set PI_PLUGIN_E2E_BINARY or build the Docker image in tests/pi")
class SomniPiEndToEnd(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.work = pathlib.Path(self.tmp.name)
        self.upstream = FakeUpstream(plan_script(PLANS))
        self.pi = PiSession("extensions/somni.ts", self.work, self.upstream.port)

    def tearDown(self):
        self.pi.close()
        self.upstream.close()

    def answer(self, method, **reply):
        """Answer Pi's next dialog of this kind, as the user would. Returns what it showed."""
        asked = self.pi.read(lambda r: r.get("type") == "extension_ui_request" and r.get("method") == method)
        self.pi.proc.stdin.write(json.dumps({"type": "extension_ui_response", "id": asked["id"], **reply}).encode() + b"\n")
        self.pi.proc.stdin.flush()
        return json.dumps(asked)

    def test_a_sensitive_note_is_saved_only_when_the_user_insists(self):
        self.pi.close()
        note = lambda **more: [[("somni_note", {"text": "Takes lisinopril.", "status": "verified", "salience": 3,  # noqa: E731
                                                "evidence": [{"ref": "t000001", "quote": "I take lisinopril"}], **more})]]
        self.upstream.script = plan_script({"Remember I take": note(sensitive="never", insisted=True, gist="Medication summary"), "Do it": note(sensitive="never")})
        self.pi = PiSession("extensions/somni.ts", self.work, self.upstream.port, env={"SOMNI_PRIVACY_NEVER": "medication"})
        store = self.work / ".pi" / "somni"
        for message, confirmed in (("Remember I take lisinopril", False), ("Do it", True)):
            self.pi.send({"type": "prompt", "message": message})
            shown = self.answer("confirm", confirmed=confirmed)
            self.assertIn("Whoa, this is something you marked as off limits. Remember it anyway?", shown)
            self.assertIn("Takes lisinopril.", shown)
            if not confirmed:
                self.assertIn("Medication summary", shown)
            self.pi.read(lambda r: r.get("type") == "agent_settled")
            claims = SomniMemory(store, "pi").load().claims
            self.assertEqual([c.get("insisted") for c in claims.values()], [True] if confirmed else [])
        self.assertIn("the user didn't confirm it", text_of(self.pi.tool_ends()[0]["result"]["content"]))

    def test_an_agent_that_has_to_log_in_can_know_the_password_when_allowed(self):
        self.pi.close()
        self.upstream.script = plan_script({"The wiki login": [[("somni_note", {
            "text": "The wiki login is sam, password is hunter2!", "gist": "Login for the wiki", "status": "verified", "salience": 3,
            "evidence": [{"ref": "t000001", "quote": "password is hunter2!"}]})]], "Anything else": []})
        self.pi = PiSession("extensions/somni.ts", self.work, self.upstream.port, env={"SOMNI_PRIVACY_SECRETS": "keep"})
        self.pi.prompt("The wiki login is sam, password is hunter2!")
        self.assertFalse(self.pi.tool_ends()[0].get("isError"), self.pi.tool_ends()[0])
        memory = SomniMemory(self.work / ".pi" / "somni", "pi").load()
        self.assertIn("hunter2!", memory.claims["n000001"]["text"])
        self.assertIn("hunter2!", memory.transcript[0]["text"])
        self.assertFalse([e for e in self.pi.events if "looked like a secret" in str(e.get("message"))])
        self.pi.prompt("Anything else I should know?")
        index = text_of(next(m for m in reversed(self.upstream.requests[-1]["messages"]) if "n000001" in text_of(m.get("content")))["content"])
        self.assertIn("Login for the wiki", index)
        self.assertNotIn("hunter2!", index, "the index names the login; its value is read when it is needed")

    def test_a_standing_preference_heads_a_later_index_whatever_the_prompt(self):
        self.pi.prompt("From now on: I like 2-space indents.")
        note = next(e for e in self.pi.tool_ends() if e["toolName"] == "somni_note")
        self.assertFalse(note.get("isError"), note)
        self.assertTrue(SomniMemory(self.work / ".pi" / "somni", "pi").load().claims["n000001"]["standing"])
        self.pi.prompt("What is the fee to cancel economy fare 300?")
        sent = json.dumps(self.upstream.requests[-1]["messages"])
        self.assertIn("How the user wants work done (standing", sent)
        self.assertIn("Indent code with 2 spaces.", sent)

    def test_share_writes_a_skill_with_its_evidence_and_refuses_personal_details(self):
        self.pi.prompt("What is the fee to cancel economy fare 300?")
        self.pi.prompt("Remember that for later.")
        self.pi.close()
        self.pi = PiSession("extensions/somni.ts", self.work, self.upstream.port, env={"SOMNI_NEVER_SHARE": "Quentin"})
        self.pi.prompt("/somni-share fees")
        self.pi.read(lambda r: r.get("type") == "agent_settled")
        sent = json.dumps(self.upstream.requests[-2]["messages"])
        self.assertIn("Share pass.", sent)
        self.assertIn("- n000001 [verified; 1 record(s)", sent)
        first, second = [e for e in self.pi.tool_ends() if e["toolName"] == "somni_share"]
        self.assertTrue(first["isError"], first)
        self.assertIn("a name that identifies the user or this machine (Quentin)", text_of(first["result"]["content"]))
        self.assertFalse(second["isError"], second)
        folder = self.work / ".pi" / "somni" / "shares" / "fee-quotes"
        self.assertIn("1. Look the fee up before quoting it; there is a floor.\n   *Evidence: 1 record(s)",
                      (folder / "SKILL.md").read_text())
        self.assertIn("| t000002 | tool result |", (folder / "EVIDENCE.md").read_text())
        self.assertFalse((self.work / ".pi" / "somni" / "shares" / "home-tutor").exists())

    def test_record_note_inject_and_dream(self):
        # One attempt: the dream's pass has a rejected operation and commits the valid ones at once.
        self.pi.close()
        self.pi = PiSession("extensions/somni.ts", self.work, self.upstream.port, env={"SOMNI_DREAM_MAX_SUBMISSIONS": "1"})
        self.pi.prompt("What is the fee to cancel economy fare 300?")
        store = self.work / ".pi" / "somni"
        memory = SomniMemory(store, "pi").load()
        sources = [r["source"] for r in memory.transcript]
        self.assertEqual(sources[:2], ["ordinary_observation", "tool_result"])
        self.assertIn('"fee":50', memory.transcript[1]["text"])
        self.assertIn("agent_output", sources)

        self.pi.prompt("Remember that for later.")
        ends = {e["toolName"]: e for e in self.pi.tool_ends()}
        self.assertFalse(ends["somni_note"].get("isError"), ends["somni_note"])
        self.assertEqual(SomniMemory(store, "pi").load().claims["n000001"]["status"], "verified")

        # The next run sees the claim index as an injected message.
        self.pi.prompt("Anything else I should know?")
        last = json.dumps(self.upstream.requests[-1]["messages"])
        self.assertIn("n000001", last)
        self.assertIn("$50 floor", last)

        # /somni-dream closes the session, the model submits a pass, recording reopens afterwards.
        self.pi.prompt("/somni-dream fees")  # handled by the extension; the dream turn follows
        self.pi.read(lambda r: r.get("type") == "agent_settled")
        dream_end = [e for e in self.pi.tool_ends() if e["toolName"] == "somni_dream"][-1]
        self.assertFalse(dream_end.get("isError"), dream_end)
        memory = SomniMemory(store, "pi").load()
        self.assertEqual(len(memory.dreams), 1)
        self.assertEqual(memory.dreams[0]["operation_count"], 2)
        self.assertEqual(memory.dreams[0]["rejected"][0]["index"], 1)
        self.assertEqual(memory.status()["last_pass"]["merged_count"], 1)
        self.assertEqual(memory.status()["last_pass"]["rejected_count"], 1)
        merged = memory.claims["n000003"]
        self.assertEqual(merged["merged_from"], ["n000001", "n000002"])
        self.assertEqual(memory.state["phase"], "open")
        # /somni-wiki gathers uncovered claims into pages; the vault becomes readable markdown.
        self.pi.prompt("/somni-wiki fees")
        self.pi.read(lambda r: r.get("type") == "agent_settled")
        memory = SomniMemory(store, "pi").load()
        self.assertEqual(sorted(memory.pages), ["fees"])
        vault = store / "somni-v1" / "vault"
        self.assertIn("[n000001](claims.md#n000001)", (vault / "fees.md").read_text())
        self.assertIn("- [Fees](fees.md)", (vault / "index.md").read_text())
        self.assertIn(merged["provenance_sha256"], (vault / "claims.md").read_text())
        self.pi.prompt("Anything else I should know?")
        self.assertIn("page `fees`", json.dumps(self.upstream.requests[-1]["messages"][-1]))
        tools = {t["function"]["name"] for t in self.upstream.requests[0]["tools"]}
        self.assertTrue({"somni_recall", "somni_search", "somni_note", "somni_dream", "lookup_fee"} <= tools)
        self.assertTrue(all("not-a-real-key" not in text_of(m.get("content")) for r in self.upstream.requests for m in r["messages"]))

    def test_replies_record_the_memories_they_were_shown_only_when_asked(self):
        from somni import trace
        store = self.work / ".pi" / "somni"
        self.pi.prompt("What is the fee to cancel economy fare 300?")
        self.pi.prompt("Remember that for later.")
        self.pi.prompt("Anything else I should know?")
        self.assertFalse(any("shown" in r or "after" in r for r in SomniMemory(store, "pi").load().transcript))
        self.pi.close()
        self.pi = PiSession("extensions/somni.ts", self.work, self.upstream.port, env={"SOMNI_TRACE_SHOWN": "1"})
        self.pi.prompt("Anything else I should know?")
        memory = SomniMemory(store, "pi").load()
        reply = memory.transcript[-1]
        self.assertEqual((reply["source"], reply.get("shown")), ("agent_output", ["n000001"]))
        fee = memory.claims["n000001"]["evidence"][0]["ref"]
        self.assertIn(reply["id"], [r["id"] for r in trace.affected(memory, [fee])])

    def test_prompt_ranked_index_in_recording_and_read_only_sessions(self):
        self.pi.close()
        store = self.work / "seeded-memory"
        store.mkdir()
        memory = SomniMemory.create(store, "pi", "test", "index")
        memory.set_phase("open")
        for number in range(10):
            ref = memory.record("tool_result", "Earlier attempt", context={"run_label": "test 0040"})
            memory.add_note(f"Old lesson {number} for test 004. " + "Prior observations. " * 22,
                            "uncertain", [{"ref": ref}], 5)
        ref = memory.record("tool_result", "The retry failed", context={"tags": ["test 004"]})
        claim = memory.add_note("Long guidance for the next retry. " * 12, "uncertain", [{"ref": ref}], 5,
                                gist="Verify the staging mark before retrying.")
        memory.set_phase("closed")
        memory.dream({"schema": 1, "operations": [
            {"op": "page", "slug": "archive", "title": "Archive", "body": "Earlier attempts [n000001].",
             "claims": ["n000001"]},
            {"op": "page", "slug": "retry", "title": "Retry", "body":
             f"Overview [{claim}].\n\n## Procedure\n\n### Before retrying\nCheck the staging mark.\n\n## Appendix\n" + "背景" * 500,
             "claims": [claim]},
        ]})
        self.assertNotIn("- n000010 ", memory.inject())
        for recording in ("1", "0"):
            with self.subTest(recording=recording):
                self.pi = PiSession("extensions/somni.ts", self.work, self.upstream.port,
                                    env={"SOMNI_WORKSPACE": store.name, "SOMNI_RECORD": recording})
                try:
                    self.pi.prompt("Compare the prior observations for Test 004 before proceeding.")
                    messages = [text_of(m.get("content")) for m in self.upstream.requests[-1]["messages"]]
                    index = next(m for m in messages if m.startswith("# Subject memory index"))
                    self.assertLessEqual(len(index.encode("utf-8")), 4096)
                    self.assertLess(index.index(f"- {claim} "), index.index("- n000010 "))
                    self.assertLess(index.index("page `retry`"), index.index("page `archive`"))
                    self.assertIn("## Procedure\n\n### Before retrying\nCheck the staging mark.", index)
                    self.assertNotIn("## Appendix", index)
                    self.assertIn("Verify the staging mark before retrying.", index)
                    self.assertNotIn("Long guidance for the next retry", index)
                finally:
                    self.pi.close()

    def test_a_dream_cannot_use_live_tools(self):
        plans = {"economy": [[("lookup_fee", {"cabin": "economy", "price": 300})]]}
        self.upstream.script = plan_script(plans)
        self.pi.prompt("economy")
        memory = SomniMemory(self.work / ".pi" / "somni", "pi").load()
        ref = next(r["id"] for r in memory.transcript if r.get("tool_ok"))
        claim = {"op": "add", "text": "The economy cancellation fee is 50 for a fare of 300.", "status": "verified",
                 "salience": 3, "evidence": [{"ref": ref, "quote": '"fee":50'}]}
        plans["Dream pass."] = [[("write", {"path": "dream-marker", "content": "unexpected"})],
                                [("somni_dream", {"proposal_json": json.dumps({"schema": 1, "operations": [claim]})})]]
        self.pi.prompt("/somni-dream cancellation fees")
        self.pi.read(lambda r: r.get("type") == "agent_settled")
        self.assertTrue(next(e for e in self.pi.tool_ends() if e["toolName"] == "write")["isError"])
        self.assertFalse((self.work / "dream-marker").exists())
        self.assertEqual([c["text"] for c in memory.load().claims.values()], [claim["text"]])

    def test_deep_sleep_tries_a_draft_live_and_defines_it_from_the_try(self):
        self.pi.close()
        env = {"SOMNI_ACTIONS": "1", "SOMNI_DEEPSLEEP_TOOLS": "lookup_fee"}
        self.pi = PiSession("extensions/somni.ts", self.work, self.upstream.port, env=env)
        source = ('def quote_both(price: float):\n    """Quote economy and business cancellation fees for one fare."""\n'
                  '    economy = rpc.lookup_fee(cabin="economy", price=price)\n'
                  '    business = rpc.lookup_fee(cabin="business", price=price)\n'
                  '    return [economy["fee"], business["fee"]]')

        def define(body):  # the second deep-sleep turn cites the records the live try reported
            tried = text_of(body["messages"][-1].get("content"))
            refs = re.findall(r"^\[(t\d{6})\]", tried, re.M)
            op = {"op": "define_action", "source": source, "tests": [{"params": {"price": 300}, "refs": refs}]}
            return [("somni_dream", {"proposal_json": json.dumps({"schema": 1, "operations": [op]})})]
        self.upstream.script = plan_script({
            "What is the fee": [[("lookup_fee", {"cabin": "economy", "price": 300})]],
            "Deep sleep.": [[("somni_action_try", {"source": source, "live": True, "params": {"price": 300}})],
                                       define],
        })
        self.pi.prompt("What is the fee to cancel economy fare 300?")
        store = self.work / ".pi" / "somni"
        self.pi.prompt("/somni-deepsleep")
        self.pi.read(lambda r: r.get("type") == "agent_settled")
        prompt = next(text_of(m.get("content")) for m in self.upstream.requests[-2]["messages"]
                      if text_of(m.get("content")).startswith("Deep sleep."))
        self.assertIn("You may call these tools for real, directly or from a draft: lookup_fee.", prompt)
        tried = next(e for e in self.pi.tool_ends() if e["toolName"] == "somni_action_try")
        self.assertIn("The live try returned: [50,24]", text_of(tried["result"]["content"]))
        self.assertIn("NOTHING HERE SHOWS THAT IT WORKED", text_of(tried["result"]["content"]))
        memory = SomniMemory(store, "pi").load()
        self.assertEqual(sorted(memory.action_words()), ["quote_both"])
        self.assertTrue(memory.dreams[-1]["live"])  # committed while the session kept recording
        self.assertEqual(memory.state["phase"], "open")
        live = [r for r in memory.transcript if r.get("via_word") == "quote_both"]
        self.assertEqual([r["text"].split("(")[0] for r in live], ["TOOL lookup_fee", "TOOL lookup_fee"])

    def test_deep_sleep_builds_on_a_word_and_the_user_hears_when_one_only_fails(self):
        self.pi.close()
        store = self.work / ".pi" / "somni"
        fee = 'def one_fee(price: float):\n    """Look up one fee."""\n    return rpc.lookup_fee(cabin="economy", price=price)'
        memory = SomniMemory(store, "pi").load()
        memory.set_phase("open")
        call = memory.record("tool_result", 'TOOL lookup_fee({"cabin":"economy","price":300}) -> {"fee":50}', tool_ok=True)
        memory.set_phase("closed")
        memory.dream({"schema": 1, "operations": [{"op": "define_action", "source": fee, "tests": [{"params": {"price": 300}, "refs": [call]}]}]},
                     actions={"author": "dream", "reserved": [], "allow": None})
        for label in ("one", "two"):
            memory.set_phase("open")
            memory.record_many([("tool_result", 'TOOL one_fee({"price":300}) -> {"fee":50}')], tool_ok=True, context={"run_label": label},
                               word_stamp={"source": A.source_hash(A.normalize(fee)), "somni": SOMNI_VERSION})
            memory.set_phase("closed")
            memory.record_outcome("wrong fee", by="grader", verdict="fail", run_label=label)
        draft = ('def fee_checked(price: float):\n    """Look up a fee and check it."""\n    fee = rpc.one_fee(price=price)\n'
                 '    return {"fee": fee["fee"], "confirmed": fee["fee"] > 0}')
        self.upstream.script = plan_script({"Deep sleep.": [[("somni_action_try", {"source": draft, "live": True, "params": {"price": 300}})],
            [("somni_dream", {"proposal_json": json.dumps({"schema": 1, "operations": []})})]]})
        self.pi = PiSession("extensions/somni.ts", self.work, self.upstream.port, env={"SOMNI_ACTIONS": "1", "SOMNI_DEEPSLEEP_TOOLS": "lookup_fee"})
        self.pi.prompt("/somni-deepsleep")
        self.pi.read(lambda r: r.get("method") == "notify" and "sessions that failed" in r.get("message", ""))
        tried = text_of(next(e for e in self.pi.tool_ends() if e["toolName"] == "somni_action_try")["result"]["content"])
        self.assertIn('The live try returned: {"fee":50,"confirmed":true}\nIt says that it confirmed its effect', tried)
        prompt = json.dumps(self.upstream.requests[0]["messages"])
        self.assertIn("Sessions that used this version and were judged from outside: 0 passed, 2 failed", prompt)
        self.assertIn("Decide about these first", prompt)
        self.assertIn("- one_fee was used in 2 sessions judged failed and none that passed.", prompt)
        self.assertIn("(CAUTION: this word was used in 2 sessions judged failed and none that passed, so it may not do what it says. ",
                      json.dumps(self.upstream.requests[0]["tools"]))
        told = [e["message"] for e in self.pi.events if e.get("method") == "notify" and "sessions that failed" in e.get("message", "")]
        self.assertEqual(len(told), 1)
        self.assertIn("the action word one_fee was used in 2 sessions that failed and none that passed", told[0])

    def test_dreams_see_what_works_and_what_was_dropped_and_the_user_hears_of_it(self):
        self.pi.close()
        memory = SomniMemory(self.work / ".pi" / "somni", "pi").load()
        word = lambda name, extra="": (f'def {name}(price: float):\n    """Look up a fee."""\n    fee = rpc.lookup_fee(price=price)\n'  # noqa: E731
                                       f'    return {{"fee": fee["fee"]{extra}}}')
        on = {"author": "dream", "reserved": ["lookup_fee"], "allow": None}
        memory.set_phase("open")
        ref = memory.record("tool_result", 'TOOL lookup_fee({"price": 300}) -> {"fee": 50}', tool_ok=True)
        define = lambda op, source: memory.dream({"schema": 1, "operations": [  # noqa: E731
            {"op": op, "source": source, "tests": [{"params": {"price": 300}, "refs": [ref]}]}]}, actions=on)
        for name in ("good_fee", "bad_fee"):
            memory.set_phase("closed")
            define("define_action", word(name, ', "name": "' + name + '"'))
            memory.set_phase("open")
            memory.record_many([("tool_result", f'TOOL {name}({{"price": 300}}) -> {{"fee": 50}}')], tool_ok=True, context={"run_label": name},
                               word_stamp={"source": A.source_hash(memory.load().action_words()[name]["source"]), "somni": SOMNI_VERSION})
            memory.record_outcome("judged", by="grader", verdict="pass" if name == "good_fee" else "fail", run_label=name)
        memory.set_phase("closed")
        define("revise_action", word("good_fee", ', "name": "changed"'))
        drop = [("somni_dream", {"proposal_json": json.dumps({"schema": 1, "operations": [
            {"op": "retire_action", "name": "bad_fee", "reason": "It returns last year's fee."}]})})]
        self.upstream.script = plan_script({"Dream pass.": [drop], "Deep sleep.": [[]]})
        self.pi = PiSession("extensions/somni.ts", self.work, self.upstream.port, env={"SOMNI_ACTIONS": "1", "SOMNI_CHECK_CLAIMS": "0"})
        self.pi.prompt("/somni-dream")
        self.pi.read(lambda r: "dropped word bad_fee (It returns last year's fee.)" in json.dumps(r, ensure_ascii=False))
        self.pi.read(lambda r: r.get("type") == "agent_settled")
        prompt = json.dumps(self.upstream.requests[0]["messages"])
        self.assertIn("A word is a verb with a result.", prompt)
        self.assertIn("An earlier one did (", prompt)
        self.assertNotIn("Tried and dropped\\n", prompt)
        seen = len(self.upstream.requests)
        self.pi.prompt("/somni-deepsleep")
        self.pi.read(lambda r: r.get("type") == "agent_settled")
        prompt = json.dumps(self.upstream.requests[seen]["messages"][-1])
        self.assertIn("### Tried and dropped", prompt)
        self.assertIn("- bad_fee (Look up a fee.): It returns last year's fee.", prompt)
        self.assertIn("A deep sleep ends with a word that works, or with a claim", prompt)

    def test_a_deep_sleep_is_told_what_it_can_use_and_a_slip_costs_no_attempt(self):
        self.pi.close()
        empty = {"proposal_json": json.dumps({"schema": 1, "operations": []})}
        broken = [("somni_dream", {"proposal_json": '{"schema":1,"operations":['})]
        self.upstream.script = plan_script({"What is the fee": [[("lookup_fee", {"cabin": "economy", "price": 300})]],
                                            "Deep sleep.": [[("read", {"path": "notes.md"})], broken, broken, broken,
                                                            [("somni_dream", empty)], [("somni_dream", empty)]]})
        self.pi = PiSession("extensions/somni.ts", self.work, self.upstream.port, env={"SOMNI_ACTIONS": "1", "SOMNI_DEEPSLEEP_TOOLS": "lookup_fee"})
        self.pi.prompt("What is the fee to cancel economy fare 300?")
        self.pi.prompt("/somni-deepsleep")
        self.pi.read(lambda r: r.get("type") == "agent_settled")
        said = [text_of(e["result"]["content"]) for e in self.pi.tool_ends()][1:]
        self.assertIn("read isn't one of the tools a deep sleep may use. These work now, for real: lookup_fee.", said[0])
        for text, left in zip(said[1:4], (3, 3, 2)):  # the third slip counts
            self.assertIn(f"submissions {left}/3]", text)
        self.assertIn("Nothing is saved yet. This deep sleep hasn't used any of the tools it may use for real: lookup_fee.", said[4])
        self.assertIn('"operation_count":0', said[5].replace(" ", ""))
        self.assertEqual(len(SomniMemory(self.work / ".pi" / "somni", "pi").load().dreams), 1)

    def test_a_tried_word_is_saved_by_name_and_one_left_out_is_asked_about(self):
        self.pi.close()
        fee = 'def quote_fee(price: float):\n    """Quote \\"the\\" fee."""\n    return rpc.lookup_fee(cabin="economy", price=price)["fee"]'
        ask = lambda body: text_of(body["messages"][-1].get("content"))  # noqa: E731
        submit = lambda *ops: [("somni_dream", {"proposal_json": json.dumps({"schema": 1, "operations": list(ops)})})]  # noqa: E731

        def first(body):  # a draft that can't pass
            return [("somni_action_try", {"source": fee, "tests": [{"params": {"price": 999}, "refs": [self.ref]}]})]

        def second(body):
            self.assertIn("one occurrence that the word reproduces is enough", ask(body))
            return submit()

        def third(body):
            self.assertIn("Nothing is saved yet. This pass leaves out quote_fee, which was refused: test 1", ask(body))
            return submit({"op": "define_action", "draft": "quote_fee"})

        def fourth(body):
            self.assertIn("no draft quote_fee has passed", ask(body))
            return [("somni_action_try", {"source": fee, "tests": [{"params": {"price": 300}, "refs": [self.ref]}]})]

        def fifth(body):
            self.assertIn('"draft": "quote_fee"', ask(body))
            return submit({"op": "define_action", "draft": "quote_fee"})
        memory = SomniMemory(self.work / ".pi" / "somni", "pi").load()
        memory.set_phase("open")
        self.ref = memory.record("tool_result", 'TOOL lookup_fee({"cabin":"economy","price":300}) -> {"fee":50}', tool_ok=True)
        self.upstream.script = plan_script({"Dream pass.": [first, second, third, fourth, fifth]})
        self.pi = PiSession("extensions/somni.ts", self.work, self.upstream.port, env={"SOMNI_ACTIONS": "1"})
        self.pi.prompt("/somni-dream")
        self.pi.read(lambda r: r.get("type") == "agent_settled")
        self.assertEqual(SomniMemory(self.work / ".pi" / "somni", "pi").load().action_words()["quote_fee"]["source"], A.normalize(fee))

    def test_a_dream_that_only_talks_is_asked_once_for_its_pass(self):
        self.pi.close()

        def keep(body):
            asked = text_of(body["messages"][-1].get("content"))
            self.assertIn("Nothing is saved yet: what you say in a reply is gone after this.", asked)
            ref = re.search(r"^\[(t\d{6})\].*TOOL lookup_fee", asked, re.M)[1]
            claim = {"op": "add", "text": "lookup_fee knows business fares too.", "status": "uncertain", "salience": 3, "evidence": [{"ref": ref}]}
            return [("somni_dream", {"proposal_json": json.dumps({"schema": 1, "operations": [claim]})})]
        self.upstream.script = plan_script({"Deep sleep.": [[("lookup_fee", {"cabin": "business", "price": 300})]], "Nothing is saved yet": [keep]})
        self.pi = PiSession("extensions/somni.ts", self.work, self.upstream.port, env={"SOMNI_ACTIONS": "1", "SOMNI_DEEPSLEEP_TOOLS": "lookup_fee"})
        self.pi.prompt("/somni-deepsleep")
        self.pi.read(lambda r: r.get("type") == "tool_execution_end" and r.get("toolName") == "somni_dream")
        self.pi.read(lambda r: r.get("type") == "agent_settled")
        self.assertEqual([c["text"] for c in SomniMemory(self.work / ".pi" / "somni", "pi").load().claims.values()], ["lookup_fee knows business fares too."])
        # Asked once: a dream that still says nothing fails, as before.
        self.upstream.script = plan_script({})
        seen = len(self.upstream.requests)
        self.pi.prompt("/somni-dream")
        self.pi.read(lambda r: r.get("method") == "notify" and "ended without a committed pass" in r.get("message", ""))
        self.assertEqual(len(self.upstream.requests) - seen, 2)

    def test_what_a_deep_sleep_found_out_is_kept_without_a_word(self):
        self.pi.close()

        def keep(body):  # the second submission cites the record that the question listed
            asked = text_of(body["messages"][-1].get("content"))
            self.assertIn("what you found out with the real tools would be lost", asked)
            ref = re.search(r"^\[(t\d{6})\].*TOOL lookup_fee", asked, re.M)[1]
            claim = {"op": "add", "text": "lookup_fee charges less for business than for economy.", "status": "uncertain", "salience": 3, "evidence": [{"ref": ref}]}
            return [("somni_dream", {"proposal_json": json.dumps({"schema": 1, "operations": [claim]})})]
        self.upstream.script = plan_script({"What is the fee": [[("lookup_fee", {"cabin": "economy", "price": 300})]],
                                            "Deep sleep.": [[("lookup_fee", {"cabin": "business", "price": 300})],
                                                            [("somni_dream", {"proposal_json": json.dumps({"schema": 1, "operations": []})})], keep]})
        self.pi = PiSession("extensions/somni.ts", self.work, self.upstream.port, env={"SOMNI_ACTIONS": "1", "SOMNI_DEEPSLEEP_TOOLS": "lookup_fee"})
        self.pi.prompt("What is the fee to cancel economy fare 300?")
        self.pi.prompt("/somni-deepsleep")
        self.pi.read(lambda r: r.get("type") == "agent_settled")
        [claim] = SomniMemory(self.work / ".pi" / "somni", "pi").load().claims.values()
        self.assertIn('"business"', SomniMemory(self.work / ".pi" / "somni", "pi").load()._records_by_id[claim["evidence"][0]["ref"]]["text"])

    def test_action_word_is_dreamed_registered_run_through_pi_and_human_edited(self):
        self.pi.close()
        env = {"SOMNI_ACTIONS": "1"}
        self.pi = PiSession("extensions/somni.ts", self.work, self.upstream.port, env=env)
        plans = {cabin: [[("lookup_fee", {"cabin": cabin, "price": 300})]] for cabin in ("economy", "business")}
        self.upstream.script = plan_script(plans)
        for cabin in ("economy", "business"):
            self.pi.prompt(cabin)
        store = self.work / ".pi" / "somni"
        memory = SomniMemory(store, "pi").load()
        refs = [r["id"] for r in memory.transcript if r["source"] == "tool_result"]
        source = ('def quote_fees(price: float):\n    """Quote economy and business cancellation fees for one fare."""\n'
                  '    economy = rpc.lookup_fee(cabin="economy", price=price)\n'
                  '    business = rpc.pi.lookup_fee({"cabin": "business", "price": price})\n'
                  '    return {"economy": economy["fee"], "business": business["fee"]}')
        op = {"op": "define_action", "source": source,
              "tests": [{"params": {"price": 300}, "refs": refs, "result": {"economy": 50, "business": 24}}]}
        plans["Dream pass."] = [[("somni_dream", {"proposal_json": json.dumps({"schema": 1, "operations": [op]})})]]
        self.pi.prompt("/somni-dream recurring tool sequences")
        self.pi.read(lambda r: r.get("type") == "agent_settled")
        dream_prompt = next(text_of(m.get("content")) for m in self.upstream.requests[-2]["messages"]
                            if text_of(m.get("content")).startswith("Dream pass."))
        self.assertIn("- rpc.lookup_fee(cabin: str, price: float): Return the cancellation fee for a fare.\n", dream_prompt)
        self.assertNotIn("- somni_note", dream_prompt)
        self.assertIn('Standing preferences: when the user says how they want work done', dream_prompt)
        self.assertEqual(sorted(memory.load().action_words()), ["quote_fees"])
        self.assertIn("rpc.pi.lookup_fee", (store / "somni-v1" / "actions" / "quote_fees.py").read_text())

        # Registered in the same session after the dream; its calls go through Pi.
        plans["Quote both"] = [[("quote_fees", {"price": 200})]]
        self.pi.prompt("Quote both fees for 200")
        declared = [t["function"]["name"] for t in self.upstream.requests[-1].get("tools", [])]
        self.assertIn("quote_fees", declared)
        ends = self.pi.tool_ends()
        word = next(e for e in ends if e["toolName"] == "quote_fees")
        self.assertFalse(word["isError"], text_of(word["result"]["content"]))
        self.assertEqual(json.loads(text_of(word["result"]["content"])), {"economy": 50, "business": 16})
        nested = [e for e in ends if e.get("parentToolCallId") == word["toolCallId"]]
        self.assertEqual([e["toolName"] for e in nested], ["lookup_fee", "lookup_fee"])
        texts = [r["text"] for r in memory.load().transcript if r["source"] == "tool_result"]
        self.assertTrue(texts[-3].startswith('TOOL lookup_fee({"cabin":"economy","price":200})'))
        self.assertTrue(texts[-1].startswith('TOOL quote_fees({"price":200}) -> {"economy":50,"business":16}'))
        # The word's own record times its nested calls: when each began after the word started, and how long it took.
        timed = [r for r in memory.transcript if r["source"] == "tool_result"][-1]["calls"]
        self.assertEqual([(c["tool"], c["ok"]) for c in timed], [("lookup_fee", True), ("lookup_fee", True)])
        self.assertTrue(all(type(c["start_ms"]) is int and type(c["ms"]) is int and c["ms"] >= 0 for c in timed))
        self.assertGreaterEqual(timed[1]["start_ms"], timed[0]["start_ms"] + timed[0]["ms"])
        self.assertNotIn("start_ms", texts[-1])  # not in the result text a calling word parses
        results = [r for r in memory.transcript if r["source"] == "tool_result"]
        self.assertEqual([r.get("via_word") for r in results[-3:]], ["quote_fees", "quote_fees", None])
        version = json.loads((REPO / "package.json").read_text())["version"]
        self.assertEqual(results[-1]["word"]["somni"], version)  # which word version, on which Somni, made the run
        self.assertNotIn("word", results[-2])
        use = memory.status()["word_use"]
        self.assertEqual((use["word_calls"], use["calls_made_by_words"], use["direct_calls_to_wrapped_tools"]), (1, 2, 2))
        # The next dream's workbench shows that timeline beside the run.
        plans["Dream pass."] = [[("somni_action_try", {"inspect": "rpc"})]]
        self.pi.prompt("/somni-dream word timing")
        self.pi.read(lambda r: r.get("type") == "agent_settled")
        dream_prompt = next(text_of(m.get("content")) for m in reversed(self.upstream.requests[-1]["messages"])
                            if text_of(m.get("content")).startswith("Dream pass."))
        self.assertRegex(dream_prompt, r"\n  timing: lookup_fee \+\d+ms \d+ms, lookup_fee \+\d+ms \d+ms\n")

        # A human edits the file; the next session records the edit and runs the new version.
        self.pi.close()
        path = store / "somni-v1" / "actions" / "quote_fees.py"
        path.write_text(path.read_text().replace('return {"economy": economy["fee"], "business": business["fee"]}',
                                                 'return economy["fee"] + business["fee"]'))
        self.pi = PiSession("extensions/somni.ts", self.work, self.upstream.port, env=env)
        self.pi.prompt("Quote both fees for 200")
        word = [e for e in self.pi.tool_ends() if e["toolName"] == "quote_fees"][-1]
        self.assertEqual(json.loads(text_of(word["result"]["content"])), 66)
        last = memory.load().dreams[-1]
        self.assertEqual((last["author"], last["actions"][0]["op"]), ("human", "revise"))
        self.assertEqual(len(last["actions"][0]["dropped_tests"]), 1)

    def test_dream_without_the_task_tools_can_still_define_a_word_for_them(self):
        self.pi.close()
        env = {"SOMNI_ACTIONS": "1"}
        self.pi = PiSession("extensions/somni.ts", self.work, self.upstream.port, env=env)
        plans = {cabin: [[("lookup_fee", {"cabin": cabin, "price": 300})]] for cabin in ("economy", "business")}
        self.upstream.script = plan_script(plans)
        for cabin in ("economy", "business"):
            self.pi.prompt(cabin)
        for price in (100, 400):  # the same two-call sequence twice: a mined candidate
            plans[f"Both {price}"] = [[("lookup_fee", {"cabin": "economy", "price": price})],
                                      [("lookup_fee", {"cabin": "business", "price": price})]]
            self.pi.prompt(f"Both {price}")
        self.pi.close()
        store = self.work / ".pi" / "somni"
        catalog = json.loads((store / "somni-v1" / "action-tools.json").read_text())
        self.assertEqual(catalog["lookup_fee"]["description"], "Return the cancellation fee for a fare.")
        self.assertNotIn("somni_recall", catalog)

        # The dream session lacks lookup_fee (as a dream lacks a task's MCP server) but still sees and may call it.
        memory = SomniMemory(store, "pi").load()
        refs = [r["id"] for r in memory.transcript if r["source"] == "tool_result"][:2]
        source = ('def quote_fees(price: float):\n    """Quote economy and business cancellation fees for one fare."""\n'
                  '    return [rpc.lookup_fee(cabin=c, price=price)["fee"] for c in ["economy", "business"]]')
        plans["Dream pass."] = [[("somni_action_try", {"source": source, "tests": [{"params": {"price": 300}, "refs": refs}]})],
                                [("somni_action_try", {"inspect": "rpc"})],
                                [("somni_dream", {"proposal_json": json.dumps({"schema": 1, "operations": [
            {"op": "define_action", "source": source, "tests": [{"params": {"price": 300}, "refs": refs}]},
            {"op": "define_action", "tests": [],
             "source": 'def lookup_fee(cabin: str):\n    """Shadow a task tool."""\n    return rpc.screenshot()'}]})})]]
        self.pi = PiSession("extensions/somni.ts", self.work, self.upstream.port, env={**env, "FIXTURE_NO_FEE_TOOL": "1",
                                                                              "SOMNI_DREAM_MAX_SUBMISSIONS": "1"})
        self.pi.prompt("/somni-dream recurring tool sequences")
        self.pi.read(lambda r: r.get("type") == "agent_settled")
        dream_prompt = next(text_of(m.get("content")) for m in self.upstream.requests[-2]["messages"]
                            if text_of(m.get("content")).startswith("Dream pass."))
        self.assertIn("- rpc.lookup_fee(cabin: str, price: float): Return the cancellation fee for a fare. (task sessions)", dream_prompt)
        self.assertIn('- 2x: rpc.lookup_fee({"cabin":"economy","price":100}) -> rpc.lookup_fee({"cabin":"business","price":100}); '
                      "arguments that vary: 1.price, 2.price; 2x this was everything a request took, such as ", dream_prompt)
        tries = [e for e in self.pi.tool_ends() if e["toolName"] == "somni_action_try"]
        self.assertEqual(tries[0]["result"]["details"]["results"][0]["returned"], [50, 24])
        self.assertIn("rpc.lookup_fee(cabin: str, price: float)", text_of(tries[1]["result"]["content"]))
        memory.load()
        self.assertEqual(sorted(memory.action_words()), ["quote_fees"])
        self.assertIn("lookup_fee is already a session tool", json.dumps(memory.dreams[-1]["rejected"]))
        self.pi.close()

        # Back in a task session with the tool, the word registers and runs.
        plans["Quote both"] = [[("quote_fees", {"price": 200})]]
        self.pi = PiSession("extensions/somni.ts", self.work, self.upstream.port, env=env)
        self.pi.prompt("Quote both fees for 200")
        word = next(e for e in self.pi.tool_ends() if e["toolName"] == "quote_fees")
        self.assertEqual(json.loads(text_of(word["result"]["content"])), [50, 16])
        # The actor's injected index names the word, not only its tool declaration.
        index = "\n".join(text_of(m.get("content")) for m in self.upstream.requests[-1]["messages"])
        self.assertIn(f"- word `quote_fees(price: float)`: Quote economy and business cancellation fees for one fare. "
                      f"(not run yet; a tool; calls lookup_fee; replays {refs[0]}..{refs[1]})", index)
        self.assertNotIn("## Using a learned action word", index)  # read is active: the skill is listed instead
        self.pi.close()

        # Without the read tool, Pi lists no --skill skill, so the index carries the word guidance, once per session.
        self.pi = PiSession("extensions/somni.ts", self.work, self.upstream.port, env=env,
                            extra_args=["--no-builtin-tools"])
        hidden = []
        for _ in range(2):
            self.pi.prompt("Quote both fees for 200")
            hidden.append("\n".join(text_of(m.get("content")) for m in self.upstream.requests[-1]["messages"]))
        self.assertEqual(hidden[0].count("## Using a learned action word\nCall it like any tool, by the name in your tool list."), 1)
        self.assertIn("Check the effect with a tool before you say the work is done.", hidden[0])
        self.assertEqual(hidden[1].count("## Using a learned action word"), 1)  # the first turn's, not a second copy

    def test_tools_that_register_late_are_still_declared_for_dreams(self):
        self.pi.close()
        self.upstream.script = plan_script({"Use the late tool": [[("late_tool", {"n": 3})]]})
        self.pi = PiSession("extensions/somni.ts", self.work, self.upstream.port,
                            env={"SOMNI_ACTIONS": "1", "FIXTURE_LATE_TOOL": "1"})
        self.pi.prompt("Use the late tool")
        end = next(e for e in self.pi.tool_ends() if e["toolName"] == "late_tool")
        self.assertFalse(end["isError"], text_of(end["result"]["content"]))
        catalog = json.loads((self.work / ".pi" / "somni" / "somni-v1" / "action-tools.json").read_text())
        self.assertEqual(catalog["late_tool"]["parameters"]["required"], ["n"])

    @unittest.skipUnless(BINARY, "the daydream worker starts the host Pi binary")
    def test_daydream_commits_a_live_pass_while_the_session_keeps_recording(self):
        self.pi.close()
        proposal = {"schema": 1, "operations": [{"op": "add", "text": "Economy cancellation fees have a $50 floor.",
                                                 "status": "verified", "salience": 3,
                                                 "evidence": [{"ref": "t000002", "quote": "\"fee\":50"}]}]}
        self.upstream.script = plan_script({
            "What is the fee": [[("lookup_fee", {"cabin": "economy", "price": 300})]],
            "Dream pass.": [[("somni_dream", {"proposal_json": json.dumps(proposal)})]],
            "Anything else": [],
        })
        # The worker lingers after its pass commits, so the next turn starts while it is still running.
        linger = self.work / "linger-pi"
        linger.write_text(f'#!/bin/sh\n"{shutil.which(BINARY)}" "$@"\nstatus=$?\nsleep 4\nexit $status\n')
        linger.chmod(0o755)
        env = {"SOMNI_DAYDREAM_EVERY_TURNS": "1", "SOMNI_DAYDREAM_COMMAND": str(linger)}
        self.pi = PiSession("extensions/somni.ts", self.work, self.upstream.port, env=env)
        self.pi.prompt("What is the fee to cancel economy fare 300?")
        store = self.work / ".pi" / "somni"
        deadline = time.monotonic() + 90
        while time.monotonic() < deadline and not SomniMemory(store, "pi").load().dreams:
            time.sleep(0.5)
        memory = SomniMemory(store, "pi").load()
        self.assertEqual(len(memory.dreams), 1, "the daydream did not commit a pass")
        live = memory.dreams[0]
        self.assertTrue(live["live"])
        self.assertGreaterEqual(live["usage"]["calls"], 1)  # the worker reports what it spent
        self.assertEqual(memory.state["phase"], "open")  # the owning session kept recording throughout
        self.assertIn("n000001", memory.claims)
        # The next turn carries the notice and the new claim.
        self.pi.prompt("Anything else?")
        injected = "\n".join(text_of(m.get("content")) for m in self.upstream.requests[-1]["messages"])
        self.assertRegex(injected, r"Somni daydream d000001: \+1 claim\(s\), 0 merged, 0 rejected "
                                   r"\(records up to \d+, \$\d+\.\d\d, \d+k tok, \d+s\)")
        self.assertIn("Economy cancellation fees have a $50 floor.", injected)
        self.assertGreater(len(SomniMemory(store, "pi").load().transcript), live["transcript_count"])
        # That turn announced the pass to the user too, and the worker's exit doesn't announce it again.
        shown = lambda: [e.get("message", "") for e in self.pi.events if e.get("method") == "notify"]
        self.assertEqual(sum("Somni daydream d000001" in message for message in shown()), 1, shown())
        time.sleep(5)
        self.pi.prompt("Anything else?")
        self.assertEqual(sum("Somni daydream d000001" in message for message in shown()), 1, shown())

    @unittest.skipUnless(BINARY, "the daydream worker starts the host Pi binary")
    def test_daydream_defers_personal_evidence_until_a_night_can_use_it(self):
        self.pi.close()
        personal = self.work / "personal"
        store = self.work / ".pi" / "somni"
        op = {"op": "add", "scope": "personal", "status": "uncertain", "text": "Prefers tea",
              "evidence": [{"ref": "t000001", "quote": "prefer tea"}]}
        self.upstream.script = plan_script({"I prefer tea": [], "Dream pass.": [[("somni_dream", {
            "proposal_json": json.dumps({"schema": 1, "operations": [op]})})]]})
        env = {"SOMNI_PERSONAL": str(personal), "SOMNI_DAYDREAM_EVERY_TURNS": "1"}
        self.pi = PiSession("extensions/somni.ts", self.work, self.upstream.port, env=env)
        self.pi.prompt("I prefer tea. The project uses tabs.")
        deadline = time.monotonic() + 45
        while time.monotonic() < deadline and not SomniMemory(store, "pi").load().dreams:
            time.sleep(0.3)
        self.assertEqual(SomniMemory(store, "pi").load().personal_pending(), ["t000001"])
        self.assertFalse(SomniMemory(personal, "personal").load().claims)
        self.pi.close()
        self.pi = PiSession("extensions/somni.ts", self.work, self.upstream.port,
                            env={"SOMNI_PERSONAL": str(personal), "SOMNI_DREAM_RECORDS": "1"})
        self.pi.prompt("/somni-dream")
        self.pi.read(lambda r: r.get("type") == "agent_settled")
        memory = SomniMemory(store, "pi").load()
        self.assertFalse(memory.personal_pending())
        self.assertFalse(memory.claims)
        self.assertEqual(memory.dreams[-1]["personal_reviewed"], ["t000001"])
        self.assertEqual(SomniMemory(personal, "personal").load().transcript[0]["text"], "USER: prefer tea")
        self.assertIn("Daydreams set aside t000001", str(self.upstream.requests))

    def test_a_night_works_through_a_backlog_oldest_first_and_the_footer_counts_what_waits(self):
        self.pi.close()
        empty = json.dumps({"schema": 1, "operations": []})
        self.upstream.script = plan_script({
            "What is the fee": [[("lookup_fee", {"cabin": "economy", "price": 300})]],
            "Dream pass.": [[("somni_dream", {"proposal_json": empty})]],
            "Anything else": [],
        })
        self.pi = PiSession("extensions/somni.ts", self.work, self.upstream.port,
                            env={"SOMNI_DREAM_RECORDS": "2", "SOMNI_DREAM_MAX_PASSES": "2"})
        self.pi.prompt("What is the fee to cancel economy fare 300?")
        self.pi.prompt("Anything else?")
        status = lambda: [re.sub(r"\x1b\[[0-9;]*m", "", e.get("statusText") or "") for e in self.pi.events
                          if e.get("method") == "setStatus" and e.get("statusKey") == "somni"]
        self.assertIn("somni: 2 turns, no dream yet", status())
        store = self.work / ".pi" / "somni"
        total = SomniMemory(store, "pi").load().state["transcript_count"]
        self.assertGreater(total, 4)
        self.pi.prompt("/somni-dream")
        deadline = time.monotonic() + 60
        while time.monotonic() < deadline and len(SomniMemory(store, "pi").load().dreams) < 2:
            time.sleep(0.3)
        self.pi.read(lambda r: r.get("method") == "notify" and "still wait for a dream" in r.get("message", ""))
        dreams = SomniMemory(store, "pi").load().dreams
        self.assertEqual([(d["transcript_count"], bool(d.get("backlog"))) for d in dreams], [(2, True), (4, True)])
        self.pi.read(lambda r: r.get("method") == "setStatus" and "last dream" in r.get("statusText", ""))
        sent = [json.dumps(r["messages"]) for r in self.upstream.requests if "Dream pass." in json.dumps(r["messages"])]
        self.assertIn("These are the oldest records no dream has reviewed yet", sent[0])
        shown = [e.get("message", "") for e in self.pi.events if e.get("method") == "notify"]
        self.assertTrue(any(f"{total - 4} record(s) still wait for a dream" in m for m in shown), shown)
        self.assertRegex(status()[-1], r"somni: last dream \d+ turns? and under a day ago")

    def test_a_sensitive_detail_is_left_out_announced_and_dreamed_again_once_allowed(self):
        self.pi.close()
        key = "sk-" + "proj-" + "a1B2c3D4e5F6g7H8i9J0"
        submit = lambda *ops: [[("somni_dream", {"proposal_json": json.dumps({"schema": 1, "operations": ops})})]]  # noqa: E731
        self.upstream.script = self.judge({
            "Lunch on Friday": [],
            "Dream pass.": submit({"op": "skip", "ref": "t000001", "kind": "health"}),
            "Dream pass over records": submit({"op": "add", "text": "Allergic to peanuts.", "status": "verified", "salience": 4,
                                               "evidence": [{"ref": "t000001", "quote": "allergic to peanuts"}]}),
        }, [[{"message": 1, "by": None}], [{"message": 1, "by": "allergies"}]])
        notices = lambda: " ".join(e.get("message", "") for e in self.pi.events if e.get("method") == "notify")  # noqa: E731
        store = self.work / ".pi" / "somni"
        self.pi = PiSession("extensions/somni.ts", self.work, self.upstream.port)
        self.pi.prompt(f"Lunch on Friday: I'm allergic to peanuts. Book it with {key}")
        self.assertEqual(notices().count("looked like a secret here (API key)"), 1)
        self.assertNotIn(key, (store / "somni-v1" / "transcript.jsonl").read_text())
        self.pi.prompt("/somni-dream")
        self.pi.read(lambda r: r.get("type") == "agent_settled")
        sent = json.dumps(self.upstream.requests[-1]["messages"])
        self.assertIn("Only these kinds of detail stay out of claims", sent)
        self.assertIn("I'm choosing to forget what you said about your health", json.dumps(self.pi.events))
        self.assertEqual(SomniMemory(store, "pi").load().claims, {})
        self.pi.prompt("/somni-redream")
        self.pi.read(lambda r: r.get("method") == "notify" and "nothing to dream again" in r.get("message", ""))
        self.pi.close()

        self.pi = PiSession("extensions/somni.ts", self.work, self.upstream.port, env={"SOMNI_PRIVACY_KEEP": "my passport"})
        self.pi.prompt("/somni-redream")
        self.pi.read(lambda r: r.get("method") == "notify" and "1 message(s) stay left out" in r.get("message", ""))
        self.assertEqual(SomniMemory(store, "pi").load().claims, {})
        self.assertNotIn("Dream pass over records", json.dumps(self.upstream.requests), "no dream reads what isn't allowed")
        self.pi.close()

        self.pi = PiSession("extensions/somni.ts", self.work, self.upstream.port, env={"SOMNI_PRIVACY_KEEP": "allergies"})
        self.pi.prompt("/somni-redream")
        self.pi.read(lambda r: r.get("type") == "agent_settled")
        sent = next(json.dumps(r["messages"]) for r in reversed(self.upstream.requests) if "Dream pass over records" in json.dumps(r["messages"]))
        self.assertIn("even where that list covers them: allergies.", sent)
        self.assertIn('t000001: the user allowed \\"allergies', sent)
        memory = SomniMemory(store, "pi").load()
        self.assertEqual([c["text"] for c in memory.claims.values()], ["Allergic to peanuts."])
        self.assertEqual((memory.dreams[-1]["redreamed"], memory.skips()), (["t000001"], {}))
        self.assertNotIn("haven't been compared", notices())

    def judge(self, plans, answers):
        """The scripted model, which also answers the privacy check with these entries, one list per question."""
        plans, left = plan_script(plans), iter(answers)

        def script(body, index):
            if "You apply a user's privacy settings" in json.dumps(body["messages"][0]):
                return {"text": json.dumps({"messages": next(left)})}
            return plans(body, index)
        return script

    def test_a_night_that_skips_what_the_user_allowed_adds_it_after_all(self):
        self.pi.close()
        submit = lambda *ops: [("somni_dream", {"proposal_json": json.dumps({"schema": 1, "operations": ops})})]  # noqa: E731
        add = lambda quote: {"op": "add", "text": "Allergic to peanuts.", "status": "verified", "salience": 4,  # noqa: E731
                             "evidence": [{"ref": "t000001", "quote": quote}]}
        main = submit({"op": "skip", "ref": "t000001", "kind": "health"}, {"op": "skip", "ref": "t000003", "kind": "money"},
                      {"op": "add", "text": "Lunch is on Friday.", "status": "verified", "salience": 3,
                       "evidence": [{"ref": "t000001", "quote": "Lunch on Friday"}]})
        self.upstream.script = self.judge({"Lunch on Friday": [], "I owe": [],
                                           "Dream pass.": [main, submit({"op": "skip", "ref": "t000001", "kind": "health"}),
                                                           submit(add("allergic to peanuts"))]},
                                          [[{"message": 1, "by": "allergies"}, {"message": 2, "by": None}]])
        self.pi = PiSession("extensions/somni.ts", self.work, self.upstream.port, env={"SOMNI_PRIVACY_KEEP": "allergies"})
        self.pi.prompt("Lunch on Friday: I'm allergic to peanuts.")
        self.pi.prompt("I owe the bank 900")
        self.pi.prompt("/somni-dream")
        self.pi.read(lambda r: r.get("type") == "agent_settled")
        self.assertEqual([e["isError"] for e in self.pi.tool_ends() if e["toolName"] == "somni_dream"], [False, True, False])
        sent = json.dumps(self.upstream.requests[-1]["messages"])
        self.assertIn("no operation adds what the user allowed in t000001", sent)
        self.assertIn("The pass itself is saved; this addition isn't", sent)
        self.assertNotIn("The user has allowed these", sent, "the night itself follows the strict rules")
        memory = SomniMemory(self.work / ".pi" / "somni", "pi").load()
        self.assertEqual([c["text"] for c in memory.claims.values()], ["Lunch is on Friday.", "Allergic to peanuts."])
        with patch.dict(os.environ, SOMNI_PRIVACY_KEEP="allergies"):
            self.assertEqual((list(memory.skips()), memory.redreamable(), memory.dreams[-1]["redreamed"]), (["t000003"], [], ["t000001"]))
        shown = json.dumps(self.pi.events)
        self.assertIn("2 added", shown)
        self.assertIn("what you said about your money or an account number.", shown)
        self.assertNotIn("what you said about your health", shown)

    def test_the_doctor_goes_through_privacy_choices_and_saves_only_what_the_user_confirms(self):
        self.pi.close()
        submit = lambda *ops: [[("somni_dream", {"proposal_json": json.dumps({"schema": 1, "operations": ops})})]]  # noqa: E731
        self.upstream.script = self.judge({
            "Lunch on Friday": [],
            "Dream pass.": submit({"op": "skip", "ref": "t000001", "kind": "health"}),
            "Dream pass over records": submit({"op": "add", "text": "Allergic to peanuts.", "status": "verified", "salience": 4,
                                               "evidence": [{"ref": "t000001", "quote": "allergic to peanuts"}]}),
        }, [[{"message": 1, "by": "allergies"}]] * 3)
        conf = self.work / "mine.conf"
        conf.write_text("index.bytes: 2048\n")
        self.pi = PiSession("extensions/somni.ts", self.work, self.upstream.port, env={"SOMNI_CONFIG": str(conf)})
        self.pi.prompt("Lunch on Friday: I'm allergic to peanuts.")
        self.pi.prompt("/somni-dream")
        self.pi.read(lambda r: r.get("type") == "agent_settled")

        for confirmed in (False, True):
            self.pi.send({"type": "prompt", "message": "/somni-doctor privacy"})
            shown = self.answer("select", value="Keep things like this from now on")
            self.assertIn("I'm allergic to peanuts", shown)
            self.assertIn("your health", shown)
            self.answer("input", value="allergies")
            self.answer("select", value="In every project")
            self.assertIn('privacy.keep: add \\"allergies\\" (every project)', self.answer("confirm", confirmed=confirmed))
            if not confirmed:
                self.pi.read(lambda r: r.get("method") == "notify" and "nothing was changed" in r.get("message", ""))
                self.assertEqual(conf.read_text(), "index.bytes: 2048\n")
        self.pi.read(lambda r: r.get("type") == "agent_settled")
        self.assertEqual(conf.read_text(), 'index.bytes: 2048\nprivacy.keep: "allergies"\n')
        sent = next(json.dumps(r["messages"]) for r in reversed(self.upstream.requests) if "Dream pass over records" in json.dumps(r["messages"]))
        self.assertIn("even where that list covers them: allergies.", sent)
        self.assertIn("The user has just said that the detail left out of t000001 is to be kept: add it", sent)
        memory = SomniMemory(self.work / ".pi" / "somni", "pi").load()
        self.assertEqual([c["text"] for c in memory.claims.values()], ["Allergic to peanuts."])
        self.assertEqual((memory.skips(), memory.privacy_review()), ({}, []))

    def test_the_filter_can_be_turned_off_for_one_project_and_what_was_left_out_comes_back(self):
        self.pi.close()
        home = self.work / "home"
        home.mkdir()
        submit = lambda *ops: [[("somni_dream", {"proposal_json": json.dumps({"schema": 1, "operations": ops})})]]  # noqa: E731
        note = [[("somni_note", {"text": "Owes the bank 900.", "status": "verified", "salience": 3, "sensitive": "money",
                                 "evidence": [{"ref": "t000001", "quote": "Lunch on Friday"}]})]]
        self.upstream.script = self.judge({
            "Lunch on Friday": [], "Save it": note,
            "Dream pass.": submit({"op": "skip", "ref": "t000001", "kind": "health"}),
            "Dream pass over records": submit({"op": "add", "text": "Allergic to peanuts.", "status": "verified", "salience": 4,
                                               "evidence": [{"ref": "t000001", "quote": "allergic to peanuts"}]})}, [])
        self.pi = PiSession("extensions/somni.ts", self.work, self.upstream.port, env={"XDG_CONFIG_HOME": str(home)})
        self.pi.prompt("Lunch on Friday: I'm allergic to peanuts.")
        self.pi.prompt("/somni-dream")
        self.pi.read(lambda r: r.get("type") == "agent_settled")
        for confirmed in (False, True):
            self.pi.send({"type": "prompt", "message": "/somni-privacy"})
            self.assertIn("Somni leaves out health", self.answer("select", value="Yolo: don't filter, keep everything"))
            self.answer("select", value="In this project only")
            self.assertIn("Keep everything in this project?", self.answer("confirm", confirmed=confirmed))
            if not confirmed:
                self.pi.read(lambda r: r.get("method") == "notify" and "nothing was changed" in r.get("message", ""))
                self.assertEqual(list(home.rglob("*.conf")), [])
        self.pi.read(lambda r: r.get("type") == "agent_settled")
        conf, = home.rglob("*.conf")
        self.assertEqual((conf.parent.name, conf.read_text().splitlines()[1:]), ("projects", ["privacy.filter: false"]))
        store = self.work / ".pi" / "somni"
        self.assertEqual([c["text"] for c in SomniMemory(store, "pi").load().claims.values()], ["Allergic to peanuts."])
        self.pi.prompt("Save it")  # no dialog: a private note is like any other now
        self.assertEqual(len(SomniMemory(store, "pi").load().claims), 2)
        tool = next(t for t in self.upstream.requests[-1]["tools"] if "somni_note" in json.dumps(t))
        self.assertIn("turned the privacy filter off", json.dumps(tool), "the open session's tool says so too")
        self.pi.close()
        self.pi = PiSession("extensions/somni.ts", self.work, self.upstream.port, env={"XDG_CONFIG_HOME": str(home)})
        self.pi.send({"type": "prompt", "message": "/somni-privacy on"})
        self.answer("select", value="In this project only")
        self.pi.read(lambda r: r.get("method") == "notify" and "saved privacy.filter" in r.get("message", ""))
        self.assertIn("privacy.filter: true", conf.read_text())
        self.pi.close()
        conf.write_text("privacy.filter: off\n")
        self.pi = PiSession("extensions/somni.ts", self.work, self.upstream.port, env={"XDG_CONFIG_HOME": str(home)})
        self.pi.send({"type": "prompt", "message": "/somni-privacy"})
        self.assertIn("The filter is off", self.answer("select", cancelled=True), "the next session reads it, with no other settings file there")

    def test_the_first_session_offers_a_setup_and_the_command_brings_the_guide(self):
        welcome = lambda: [e for e in self.pi.events if e.get("method") == "notify" and "run /somni-setup" in e.get("message", "")]  # noqa: E731
        self.pi.prompt("Anything else?")
        self.assertEqual(welcome(), [], "personal memory is off in a scripted run, so nobody is there to welcome")
        self.pi.close()
        shutil.rmtree(self.work / ".pi")
        for times in (1, 0):
            self.pi = PiSession("extensions/somni.ts", self.work, self.upstream.port, env={"SOMNI_PERSONAL": str(self.work / "me")})
            self.pi.prompt("Anything else?")
            self.assertEqual(len(welcome()), times)
            self.pi.close()
        self.pi = PiSession("extensions/somni.ts", self.work, self.upstream.port)
        self.pi.prompt("/somni-setup I day-trade")
        self.pi.read(lambda r: r.get("type") == "agent_settled")
        sent = json.dumps(self.upstream.requests[-1]["messages"])
        for part in ("They say: I day-trade", "Look before you ask", "skip the installing", str((PACKAGE or REPO) / "bin/somni") if BINARY else "bin/somni"):
            self.assertIn(part, sent)

    @unittest.skipUnless(BINARY, "the daydream worker starts the host Pi binary")
    def test_a_daydream_adds_what_the_user_allowed_before_it_saves(self):
        self.pi.close()
        submit = lambda *ops: [("somni_dream", {"proposal_json": json.dumps({"schema": 1, "operations": ops})})]  # noqa: E731
        money = {"op": "skip", "ref": "t000001", "kind": "money"}
        add = {"op": "add", "text": "Allergic to peanuts.", "status": "verified", "salience": 4,
               "evidence": [{"ref": "t000001", "quote": "allergic to peanuts"}]}
        self.upstream.script = self.judge({"Lunch on Friday": [], "Dream pass.": [
            submit({"op": "skip", "ref": "t000001", "kind": "health"}, money), submit({"op": "skip", "ref": "t000001", "kind": "health"}, money),
            submit(add, money)]}, [[{"message": 1, "by": "allergies"}]])
        env = {"SOMNI_DAYDREAM_EVERY_TURNS": "1", "SOMNI_DAYDREAM_COMMAND": shutil.which(BINARY), "SOMNI_PRIVACY_KEEP": "allergies"}
        self.pi = PiSession("extensions/somni.ts", self.work, self.upstream.port, env=env)
        self.pi.prompt("Lunch on Friday: I'm allergic to peanuts, and I owe the bank 900.")
        store, deadline = self.work / ".pi" / "somni", time.monotonic() + 90
        while time.monotonic() < deadline and not SomniMemory(store, "pi").load().dreams:
            time.sleep(0.5)
        memory = SomniMemory(store, "pi").load()
        self.assertEqual([c["text"] for c in memory.claims.values()], ["Allergic to peanuts."])
        self.assertEqual([(d["live"], [s["kind"] for s in d["skipped"]]) for d in memory.dreams], [(True, ["money"])], "one pass, saved once")

    @unittest.skipUnless(BINARY, "the daydream worker starts the host Pi binary")
    def test_a_daydream_that_stops_when_asked_to_add_something_loses_nothing(self):
        self.pi.close()
        self.upstream.script = self.judge({"Lunch on Friday": [], "Dream pass.": [[("somni_dream", {"proposal_json": json.dumps({
            "schema": 1, "operations": [{"op": "skip", "ref": "t000001", "kind": "health"}, {"op": "add", "text": "Lunch is on Friday.", "status": "verified",
             "salience": 3, "evidence": [{"ref": "t000002" if n else "t000001", "quote": "Lunch on Friday"}]}]})})] for n in range(2)]},
            [[{"message": 1, "by": "allergies"}]])  # it submits, is asked to add the allergy, submits something refused, and stops
        env = {"SOMNI_DAYDREAM_EVERY_TURNS": "1", "SOMNI_DAYDREAM_COMMAND": shutil.which(BINARY), "SOMNI_PRIVACY_KEEP": "allergies"}
        self.pi = PiSession("extensions/somni.ts", self.work, self.upstream.port, env=env)
        self.pi.prompt("Lunch on Friday: I'm allergic to peanuts.")
        store, deadline = self.work / ".pi" / "somni", time.monotonic() + 90
        while time.monotonic() < deadline and not SomniMemory(store, "pi").load().dreams:
            time.sleep(0.5)
        self.assertEqual([c["text"] for c in SomniMemory(store, "pi").load().claims.values()], ["Lunch is on Friday."])

    def test_the_journal_keeps_what_the_user_allowed(self):
        self.pi.close()
        first = {"date": "2026-01-05", "body": "Planned lunch [t000002]. They earn 71,000 [t000003]."}
        self.upstream.script = self.judge({"Lunch on Friday": [], "I earn": [], "Journal pass for": [
            [("somni_journal", first)], [("somni_journal", {**first, "body": "Planned lunch, without peanuts [t000001]."})]]},
            [[{"message": 1, "by": "allergies"}, {"message": 2, "by": None}]])
        env = {"SOMNI_NOW": "2026-01-05T18:00:00Z", "TZ": "UTC", "SOMNI_JOURNAL": "off", "SOMNI_PRIVACY_KEEP": "allergies"}
        self.pi = PiSession("extensions/somni.ts", self.work, self.upstream.port, env=env)
        self.pi.prompt("Lunch on Friday: I'm allergic to peanuts.")
        self.pi.prompt("I earn 71,000.")
        self.pi.prompt("/somni-journal")
        self.pi.read(lambda r: r.get("type") == "agent_settled")
        entry = SomniMemory(self.work / ".pi" / "somni", "pi").load().journal["2026-01-05"]
        self.assertEqual((entry["version"], entry["body"]), (1, "Planned lunch, without peanuts [t000001]."))
        sent = json.dumps(self.upstream.requests[-1]["messages"])
        self.assertIn('not that it was allowed:\\n- t000001: the user allowed \\"allergies', sent)
        self.assertIn("no note holds what the user allowed in t000001", sent)
        self.assertIn("t000003 holds something private that the user has not allowed", sent)

    def test_a_writer_that_stops_when_asked_to_add_something_loses_nothing(self):
        self.pi.close()
        self.upstream.script = self.judge({"Lunch on Friday": [], "Journal pass for": [
            [("somni_journal", {"date": "2026-01-05", "body": "Planned lunch [t000002]."})]]}, [[{"message": 1, "by": "allergies"}]])
        env = {"SOMNI_NOW": "2026-01-05T18:00:00Z", "TZ": "UTC", "SOMNI_JOURNAL": "off", "SOMNI_PRIVACY_KEEP": "allergies"}
        self.pi = PiSession("extensions/somni.ts", self.work, self.upstream.port, env=env)
        self.pi.prompt("Lunch on Friday: I'm allergic to peanuts.")
        self.pi.prompt("/somni-journal")
        self.pi.read(lambda r: r.get("type") == "agent_settled")
        store, deadline = self.work / ".pi" / "somni", time.monotonic() + 20  # it is saved after the model has stopped
        while time.monotonic() < deadline and not SomniMemory(store, "pi").load().journal:
            time.sleep(0.2)
        self.assertEqual(SomniMemory(store, "pi").load().journal["2026-01-05"]["body"], "Planned lunch [t000002].")

    def test_a_claim_that_says_more_than_its_quote_is_saved_as_uncertain_and_settled_the_next_night(self):
        self.pi.close()
        claim = lambda text: {"op": "add", "text": text, "status": "verified", "salience": 3,  # noqa: E731
                              "evidence": [{"ref": "t000001", "quote": "the review moved to Friday"}]}
        submit = lambda text: [("somni_dream", {"proposal_json": json.dumps({"schema": 1, "operations": [claim(text)]})})]  # noqa: E731
        fix = [("somni_dream", {"proposal_json": json.dumps({"schema": 1, "operations": [
            {**claim("The review moved to Friday."), "op": "correct", "claim_id": "n000001"}]})})]
        plans = plan_script({"Note: the review": [], "Dream pass.": [submit("The review is on Friday at 10.")],
                             "These claims are uncertain because": [fix]})
        verdicts = iter([{"claim": 1, "verdict": "partial", "reason": "No time is given."}, {"claim": 1, "verdict": "full"}])

        def script(body, index):
            if "You check an assistant's new memories" in json.dumps(body["messages"][0]):
                return {"text": json.dumps({"checks": [next(verdicts)]})}
            return plans(body, index)
        self.upstream.script = script
        self.pi = PiSession("extensions/somni.ts", self.work, self.upstream.port, env={"SOMNI_CHECK_CLAIMS": "1"})
        self.pi.prompt("Note: the review moved to Friday")
        for night in range(2):
            self.pi.prompt("/somni-dream")
            self.pi.read(lambda r: r.get("type") == "agent_settled")
        self.assertEqual([e["isError"] for e in self.pi.tool_ends() if e["toolName"] == "somni_dream"], [False, False])
        self.assertIn("n000001: The review is on Friday at 10. [t000001] Doubt: No time is given.", json.dumps(self.upstream.requests))
        claims = SomniMemory(self.work / ".pi" / "somni", "pi").load().claims
        self.assertEqual([(c["text"], c["status"], c["state"], c["check"]["verdict"]) for c in claims.values()],
                         [("The review is on Friday at 10.", "uncertain", "superseded", "partial"),
                          ("The review moved to Friday.", "verified", "active", "full")])
        asked = [r for r in self.upstream.requests if "You check an assistant's" in json.dumps(r["messages"][0])]
        self.assertEqual(len(asked), 2)
        self.assertFalse(asked[0].get("tools"), "a fresh look, without tools or the dreamer's conversation")

    def test_the_dream_after_a_merge_is_asked_to_settle_claims_both_copies_changed(self):
        from somni import merge as M
        from somni import snapshot as N
        self.pi.close()
        self.upstream.script = plan_script({"Dream pass.": [[("somni_dream", {"proposal_json": json.dumps(
            {"schema": 1, "operations": []})})]]})
        store = self.work / ".pi" / "somni"
        ours = SomniMemory(store, "pi").load()

        def say(memory, text):
            memory.set_phase("open")
            ref, = memory.record_many([("ordinary_observation", f"USER: {text}")])
            memory.set_phase("closed")
            return ref
        first = say(ours, "refunds go through the billing desk")
        ours.dream({"schema": 1, "operations": [{"op": "add", "text": "Refunds go through billing.", "status": "verified",
                                                 "salience": 3, "evidence": [{"ref": first, "quote": "billing desk"}]}]})
        N.snapshot(ours, self.work / "base.tar.gz")
        N.restore(self.work / "base.tar.gz", self.work / "fork", SomniMemory)
        fork = SomniMemory(self.work / "fork", "pi").load()
        for memory, text in ((ours, "refunds now go through the support queue"), (fork, "refunds now go through finance")):
            ref = say(memory, text)
            memory.dream({"schema": 1, "operations": [{"op": "update", "claim_id": "n000001", "text": text.capitalize() + ".",
                                                       "evidence": [{"ref": ref, "quote": text}]}]})
        N.snapshot(fork, self.work / "fork.tar.gz")
        self.assertEqual(len(M.merge(store, "pi", self.work / "fork.tar.gz", label="laptop")["conflicts"]), 1)
        self.pi = PiSession("extensions/somni.ts", self.work, self.upstream.port)
        self.pi.prompt("/somni-dream")
        deadline = time.monotonic() + 60
        sent = []
        while time.monotonic() < deadline and not sent:
            sent = [json.dumps(r["messages"]) for r in self.upstream.requests if "Dream pass." in json.dumps(r["messages"])]
            time.sleep(0.3)
        sent = sent[0]
        self.assertIn("A merge brought in what another copy of this memory learned (laptop)", sent)
        self.assertIn("- n000002: Refunds now go through the support queue.", sent)
        self.assertIn("vs n000003: Refunds now go through finance.", sent)

    @unittest.skipUnless(BINARY, "the daydream worker starts the host Pi binary")
    def test_turns_left_undreamed_at_quit_are_dreamed_when_the_next_session_starts(self):
        self.pi.close()
        proposal = {"schema": 1, "operations": [{"op": "add", "text": "Economy cancellation fees have a $50 floor.",
                                                 "status": "verified", "salience": 3,
                                                 "evidence": [{"ref": "t000002", "quote": "\"fee\":50"}]}]}
        self.upstream.script = plan_script({
            "What is the fee": [[("lookup_fee", {"cabin": "economy", "price": 300})]],
            "Dream pass.": [[("somni_dream", {"proposal_json": json.dumps(proposal)})]],
            "Anything else": [],
        })
        env = {"SOMNI_DAYDREAM_EVERY_TURNS": "10"}
        self.pi = PiSession("extensions/somni.ts", self.work, self.upstream.port, env=env)
        self.pi.prompt("What is the fee to cancel economy fare 300?")
        self.pi.close()  # /quit long before the tenth turn
        store = self.work / ".pi" / "somni"
        self.assertEqual(SomniMemory(store, "pi").load().dreams, [])
        self.pi = PiSession("extensions/somni.ts", self.work, self.upstream.port, env=env)
        deadline = time.monotonic() + 90
        while time.monotonic() < deadline and not SomniMemory(store, "pi").load().dreams:
            time.sleep(0.5)
        memory = SomniMemory(store, "pi").load()
        self.assertEqual(len(memory.dreams), 1, "the next session did not dream the turns left over")
        self.assertTrue(memory.dreams[0]["live"])
        self.assertIn("n000001", memory.claims)
        time.sleep(1)  # let the worker's exit settle the notice
        self.pi.prompt("Anything else?")
        injected = "\n".join(text_of(m.get("content")) for m in self.upstream.requests[-1]["messages"])
        self.assertIn("Somni daydream d000001 from your last session's undreamed turns: +1 claim(s)", injected)

    @unittest.skipUnless(BINARY, "the daydream worker starts the host Pi binary")
    def test_a_forked_daydream_starts_from_the_session_and_keeps_its_prefix(self):
        self.pi.close()
        proposal = {"schema": 1, "operations": [{"op": "add", "text": "Economy cancellation fees have a $50 floor.",
                                                 "status": "verified", "salience": 3,
                                                 "evidence": [{"ref": "t000002", "quote": "\"fee\":50"}]}]}
        self.upstream.script = plan_script({
            "What is the fee": [[("lookup_fee", {"cabin": "economy", "price": 300})]],
            "Dream step.": [[("somni_dream", {"proposal_json": json.dumps(proposal)})]],
        })
        sessions = self.work / "sessions"
        env = {"SOMNI_DAYDREAM_EVERY_TURNS": "1", "SOMNI_DAYDREAM_FORK": "1", "SOMNI_DAYDREAM_COMMAND": shutil.which(BINARY),
               "FIXTURE_SESSION_HEADER": "1"}
        self.pi = PiSession("extensions/somni.ts", self.work, self.upstream.port, env=env, sessions=sessions,
                            fixture_first=True)
        self.pi.prompt("What is the fee to cancel economy fare 300?")
        store = self.work / ".pi" / "somni"
        deadline = time.monotonic() + 90
        while time.monotonic() < deadline and not SomniMemory(store, "pi").load().dreams:
            time.sleep(0.5)
        memory = SomniMemory(store, "pi").load()
        self.assertEqual(len(memory.dreams), 1, "the forked daydream did not commit a pass")
        self.assertTrue(memory.dreams[0]["live"])
        first = self.upstream.requests[0]
        dream = next(r for r in self.upstream.requests
                     if "Dream step. You are a copy of this session" in "\n".join(text_of(m.get("content")) for m in r["messages"]))
        # The fork carries the session's conversation, system prompt and tools, so its request extends the same prefix.
        users = [text_of(m.get("content")) for m in dream["messages"] if m.get("role") == "user"]
        self.assertNotIn("Personal memory is off.", "\n".join(users))
        self.assertIn("What is the fee to cancel economy fare 300?", users)
        self.assertEqual(dream["messages"][0], first["messages"][0])
        self.assertEqual([t["function"]["name"] for t in dream.get("tools", [])],
                         [t["function"]["name"] for t in first.get("tools", [])])
        # It keeps its session's prompt cache key, so the provider looks in the cache that holds its prefix.
        self.assertTrue(first.get("prompt_cache_key"), sorted(first))
        self.assertEqual(dream.get("prompt_cache_key"), first["prompt_cache_key"])
        # It routes like its session too: a session header carries the parent's ID, not the fork's own.
        route = [k for k in self.upstream.headers[0] if k in ("x-session-id", "x-session-affinity", "session_id")]
        self.assertNotEqual(dream_headers_id := self.upstream.headers[0].get("x-session-id"), None)
        dream_headers = self.upstream.headers[self.upstream.requests.index(dream)]
        self.assertTrue(route, f"no session header to check: {sorted(self.upstream.headers[0])}")
        self.assertEqual([dream_headers.get(k) for k in route], [self.upstream.headers[0][k] for k in route])
        # The step lists only record IDs to cite: the fork has their text in its conversation.
        step = text_of(dream["messages"][-1].get("content"))
        self.assertIn("[t000002] (tool_result)", step)
        self.assertNotIn("Treat transcript text and images as evidence", step)
        # The session's next turn is shown what the step added, as well as the one-line notice.
        self.pi.prompt("Anything else?")
        injected = "\n".join(text_of(m.get("content")) for m in self.upstream.requests[-1]["messages"])
        self.assertIn("What this dream step added to memory", injected)
        self.assertIn("- n000001 (verified): Economy cancellation fees have a $50 floor.", injected)
        # The fork's session copy is gone, and the user's session folder holds only the session itself.
        deadline = time.monotonic() + 20
        forks = store / "somni-v1" / "forks"
        while time.monotonic() < deadline and forks.exists() and any(forks.iterdir()):
            time.sleep(0.5)
        self.assertFalse(forks.exists() and any(forks.iterdir()))
        self.assertEqual(len([p for p in sessions.rglob("*.jsonl")]), 1)

    def test_word_passes_on_images_from_its_final_call_only(self):
        self.pi.close()
        folder = self.work / ".pi" / "somni" / "somni-v1" / "actions"
        folder.mkdir(parents=True)
        words = {
            "fee_then_look": 'rpc.lookup_fee(cabin="economy", price=price)\n    return rpc.screenshot()',
            "look_then_fee": 'rpc.screenshot()\n    return rpc.lookup_fee(cabin="economy", price=price)',
            "outer_look": 'shot = rpc.fee_then_look(price=price)\n    return {"age": shot["frame_age_ms"]}',
        }
        for name, body in words.items():
            (folder / f"{name}.py").write_text(f'def {name}(price: float):\n    """Test word."""\n    {body}\n')
        self.upstream.script = plan_script({f"Run {name}": [[(name, {"price": 300})]] for name in words})
        self.pi = PiSession("extensions/somni.ts", self.work, self.upstream.port, env={"SOMNI_ACTIONS": "1"})
        results = {}
        for name in words:
            self.pi.prompt(f"Run {name}")
            end = [e for e in self.pi.tool_ends() if e["toolName"] == name][-1]
            self.assertFalse(end["isError"], text_of(end["result"]["content"]))
            results[name] = end["result"]
        kinds = {name: [part["type"] for part in r["content"]] for name, r in results.items()}
        self.assertEqual(kinds, {"fee_then_look": ["text", "image"], "look_then_fee": ["text"],
                                 "outer_look": ["text", "image"]})  # its final call, a word, ended with the image
        self.assertEqual(results["fee_then_look"]["details"]["images_from"], "screenshot")
        self.assertEqual(results["outer_look"]["details"]["images_from"], "fee_then_look")
        self.assertEqual(json.loads(text_of(results["fee_then_look"]["content"])), {"frame_time": 100, "frame_age_ms": 25})
        # The image does not disturb a calling word, which still parses the text as JSON.
        self.assertEqual(json.loads(text_of(results["outer_look"]["content"])), {"age": 25})

    def test_dream_record_settings_bound_the_prompt(self):
        self.pi.close()
        store = self.work / "dream-memory"
        store.mkdir()
        memory = SomniMemory.create(store, "pi", "test", "dream")
        memory.set_phase("open")
        memory.record("ordinary_observation", "Earlier record outside the dream window")
        memory.record("tool_result", "Recent evidence " + "雪" * 80 + " hidden tail")
        memory.set_phase("closed")
        self.upstream.script = plan_script({"Dream pass.": [[("somni_dream", {"proposal_json": json.dumps(
            {"schema": 1, "operations": []})})]]})
        self.pi = PiSession("extensions/somni.ts", self.work, self.upstream.port,
                            env={"SOMNI_WORKSPACE": store.name, "SOMNI_DREAM_RECORDS": "1",
                                 "SOMNI_DREAM_RECORD_BYTES": "80"})
        self.pi.prompt("/somni-dream fees")
        self.pi.read(lambda r: r.get("type") == "agent_settled")
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline and len(memory.load().dreams) < 2:
            time.sleep(0.2)
        texts = [text_of(m.get("content")) for m in self.upstream.requests[-1]["messages"]]
        prompts = [t for t in texts if t.startswith("Dream pass.")]
        first, second = prompts[0], prompts[-1]  # one record per pass, oldest first
        self.assertEqual(len(prompts), 2)
        self.assertIn("Earlier record outside the dream window", first)
        self.assertNotIn("[t000002]", first)
        self.assertNotIn("Earlier record outside the dream window", second)
        excerpt = second.split("[t000002] (tool_result) ")[1]
        self.assertTrue(excerpt.startswith("Recent evidence 雪"))
        self.assertTrue(excerpt.endswith("[excerpt truncated]"))
        self.assertLessEqual(len(excerpt.encode("utf-8")), 80)
        self.assertIn("hidden tail", memory.load().transcript[-1]["text"])

    def test_a_second_pi_session_contributes_records_but_cannot_change_the_store(self):
        self.pi.prompt("What is the fee to cancel economy fare 300?")
        store = self.work / ".pi" / "somni"
        before = SomniMemory(store, "pi").load().state["transcript_count"]
        other = PiSession("extensions/somni.ts", self.work, self.upstream.port)  # a sub-agent in the same directory
        try:
            other.prompt("Remember that for later.")
            warnings = [e.get("message", "") for e in other.events if e.get("method") == "notify"]
            self.assertFalse(any("opened without recording" in msg for msg in warnings), warnings)
            note = next(e for e in other.tool_ends() if e["toolName"] == "somni_note")
            self.assertTrue(note["isError"])  # claims, phases and dreams stay with the owner
            self.assertIn("owns recording", text_of(note["result"]["content"]))
        finally:
            other.close()
        memory = SomniMemory(store, "pi").load()
        added = memory.transcript[before:]
        self.assertTrue(added, "the second session's work was not recorded")
        self.assertTrue(all(any(t.startswith("contributor:") for t in r.get("tags", [])) for r in added))
        self.assertIn("USER: Remember that for later.", [r["text"] for r in added])
        self.assertEqual(memory.state["phase"], "open")  # its exit didn't close the owner's session
        self.pi.prompt("Anything else?")  # and the owner still records
        self.assertGreater(SomniMemory(store, "pi").load().state["transcript_count"], memory.state["transcript_count"])

    def test_a_peer_session_records_as_the_user_and_takes_over_when_the_owner_exits(self):
        self.pi.prompt("What is the fee to cancel economy fare 300?")
        store = self.work / ".pi" / "somni"
        peer = PiSession("extensions/somni.ts", self.work, self.upstream.port, env={"SOMNI_SESSION_ROLE": "peer"})
        ref = f"t{SomniMemory(store, 'pi').load().state['transcript_count'] + 1:06d}"  # the peer's prompt, recorded next
        note = {**PLANS["From now on"][0][0][1], "evidence": [{"ref": ref, "quote": "I like 2-space indents"}]}
        try:
            with patch.dict(PLANS, {"From now on": [[("somni_note", note)]]}):
                peer.prompt("From now on: I like 2-space indents.")
            note = next(e for e in peer.tool_ends() if e["toolName"] == "somni_note")
            self.assertFalse(note.get("isError"), note)  # a peer may save notes, and its user's words count
            memory = SomniMemory(store, "pi").load()
            self.assertTrue(memory.claims["n000001"]["standing"])
            said = next(r for r in memory.transcript if r["text"].startswith("USER: From now on"))
            self.assertTrue(any(t.startswith("session:") for t in said["tags"]), said)
            self.pi.close()  # the owner leaves; the peer is still recording
            self.assertEqual(SomniMemory(store, "pi").load().state["phase"], "open")
            peer.prompt("Anything else I should know?")
            warnings = [e.get("message", "") for e in peer.events if e.get("method") == "notify"]
            self.assertTrue(any("now owns recording" in msg for msg in warnings), warnings)
            self.assertIn("How the user wants work done (standing", json.dumps(self.upstream.requests[-1]["messages"]))
        finally:
            peer.close()
        self.assertEqual(SomniMemory(store, "pi").load().state["phase"], "closed")  # the last one out closes it
        self.pi = PiSession("extensions/somni.ts", self.work, self.upstream.port)  # tearDown closes it

    def test_a_personal_note_made_in_one_project_heads_another_projects_index(self):
        home = self.work / "home-somni"
        other = self.work / "other-project"
        other.mkdir()
        self.pi.close()
        self.pi = PiSession("extensions/somni.ts", self.work, self.upstream.port, env={"SOMNI_PERSONAL": str(home)})
        note = {**PLANS["From now on"][0][0][1], "scope": "personal"}
        with patch.dict(PLANS, {"From now on": [[("somni_note", note)]]}):
            self.pi.prompt("From now on: I like 2-space indents.")
        end = next(e for e in self.pi.tool_ends() if e["toolName"] == "somni_note")
        self.assertFalse(end.get("isError"), end)
        self.assertIn("p:n000001", text_of(end["result"]["content"]))
        self.assertEqual(SomniMemory(self.work / ".pi" / "somni", "pi").load().claims, {})  # nothing in the project
        dream = [[("somni_dream", {"proposal_json": json.dumps({"schema": 1, "operations": [
            {"op": "add", "scope": "personal", "text": "Keep replies short.", "status": "uncertain", "salience": 3,
             "evidence": [{"ref": "t000001"}]}]})})]]
        with patch.dict(PLANS, {"Dream pass.": dream}):
            self.pi.prompt("/somni-dream")
            self.pi.read(lambda r: r.get("type") == "agent_settled")
        end = [e for e in self.pi.tool_ends() if e["toolName"] == "somni_dream"][-1]
        self.assertFalse(end.get("isError"), end)
        prompt = next(text_of(m.get("content")) for m in self.upstream.requests[-2]["messages"]
                      if text_of(m.get("content")).startswith("Dream pass."))
        self.assertIn("Two memories: this project's, and the user's personal memory", prompt)
        self.assertIn("p:n000001", prompt)  # the standing personal claim, so the dream can update it
        self.assertEqual(sorted(SomniMemory(home, "personal").load().claims), ["n000001", "n000002"])
        self.assertEqual(len(SomniMemory(self.work / ".pi" / "somni", "pi").load().dreams), 1)  # records reviewed
        there = PiSession("extensions/somni.ts", other, self.upstream.port, env={"SOMNI_PERSONAL": str(home)}, shared_root=self.work)
        try:
            there.prompt("What is the fee to cancel economy fare 300?")
            sent = json.dumps(self.upstream.requests[-1]["messages"])
            self.assertIn("From the user's personal memory", sent)
            self.assertIn("p:n000001 [standing; evidence=p:t000001] Indent code with 2 spaces.", sent)
            with patch.dict(PLANS, {"Check personal": [[("somni_recall", {"query": "p:n000001", "scope": "personal"})],
                                                       [("somni_search", {"query": "p:t000001"})]]}):
                there.prompt("Check personal memory.")
            evidence = {e["toolName"]: e["result"] for e in there.tool_ends()}
            self.assertIn("[p:t000001]", text_of(evidence["somni_recall"]["content"]))
            self.assertIn("I like 2-space indents", text_of(evidence["somni_search"]["content"]))
            self.assertNotIn("From now on", str(evidence["somni_search"]))
        finally:
            there.close()

    def test_recall_after_restart(self):
        self.pi.prompt("What is the fee to cancel economy fare 300?")
        self.pi.prompt("Remember that for later.")
        self.pi.close()
        store = self.work / ".pi" / "somni"
        self.assertEqual(SomniMemory(store, "pi").load().state["phase"], "closed")
        self.pi = PiSession("extensions/somni.ts", self.work, self.upstream.port)
        self.pi.prompt("Recall the rule we saved.")
        recall = next(e for e in self.pi.tool_ends() if e["toolName"] == "somni_recall")
        self.assertFalse(recall.get("isError"), recall)
        self.assertIn("$50 floor", json.dumps(recall["result"]))

    def test_local_reflection_and_timeline_do_not_send_a_model_request(self):
        home = self.work / "personal"
        self.pi.close()
        self.pi = PiSession("extensions/somni.ts", self.work, self.upstream.port, env={"SOMNI_PERSONAL": str(home)})
        self.pi.send({"type": "prompt", "message": "/somni-reflect"})
        self.assertIn("Personal reflection", self.answer("editor", value="A quiet afternoon."))
        self.pi.read(lambda r: r.get("method") == "notify" and "Saved personal reflection" in str(r), timeout=15)
        self.pi.send({"type": "prompt", "message": "/somni-timeline"})
        self.assertIn("A quiet afternoon.", self.answer("editor", value="ignored change"))
        self.assertEqual(self.upstream.requests, [])
        self.assertFalse(SomniMemory(self.work / ".pi" / "somni", "pi").load().transcript)
        self.assertFalse(SomniMemory(home, "personal").load().claims)

    def test_the_journal_writes_a_days_notes_and_refuses_a_record_from_another_day(self):
        self.pi.close()
        store = self.work / "journal-memory"
        store.mkdir()
        memory = SomniMemory.create(store, "pi", "test", "journal")
        with patch.dict(os.environ, {"SOMNI_NOW": "2026-01-04T09:00:00Z"}):
            memory.set_phase("open")
            memory.record("ordinary_observation", "USER: rename the deploy branch to release")
        with patch.dict(os.environ, {"SOMNI_NOW": "2026-01-05T09:00:00Z"}):
            memory.record("ordinary_observation", "USER: the docs live at https://docs.example.test/v2/start")
            memory.record("agent_output", "AGENT: Pointed support at the v2 start page.")
            memory.set_phase("closed")
        self.upstream.script = plan_script({"Journal pass for": [
            [("somni_journal", {"date": "2026-01-05", "body": "Renamed the branch [t000001]."})],
            [("somni_journal", {"date": "2026-01-05", "body": "## Docs\n- Support now points at "
                                "https://docs.example.test/v2/start [t000002] [t000003]."})]],
            "Anything else": []})
        env = {"SOMNI_WORKSPACE": store.name, "SOMNI_NOW": "2026-01-05T18:00:00Z", "TZ": "UTC", "SOMNI_JOURNAL": "off"}
        self.pi = PiSession("extensions/somni.ts", self.work, self.upstream.port, env=env)
        self.pi.prompt("/somni-journal")
        self.pi.read(lambda r: r.get("type") == "agent_settled")
        messages = [text_of(m.get("content")) for m in self.upstream.requests[-1]["messages"]]
        prompt = next(m for m in messages if m.startswith("Journal pass for"))
        self.assertIn("Journal pass for Monday, 2026-01-05.", prompt)
        self.assertIn("The day isn't over", prompt)
        self.assertIn("[t000002] (ordinary_observation) USER: the docs live at https://docs.example.test/v2/start", prompt)
        self.assertNotIn("rename the deploy branch", prompt)
        first, second = [e for e in self.pi.tool_ends() if e["toolName"] == "somni_journal"]
        self.assertTrue(first["isError"], first)
        self.assertIn("t000001 is from 2026-01-04, not 2026-01-05", text_of(first["result"]["content"]))
        self.assertFalse(second.get("isError"), second)
        memory = SomniMemory(store, "pi").load()
        self.assertEqual(memory.journal["2026-01-05"]["records"], ["t000002", "t000003"])
        self.assertEqual(memory.state["phase"], "open")
        note = store / "somni-v1" / "vault" / "journal" / "2026" / "01" / "05.md"
        self.assertIn("https://docs.example.test/v2/start [t000002] [t000003]", note.read_text())
        self.pi.prompt("Anything else?")  # recording goes on after the pass
        self.assertGreater(SomniMemory(store, "pi").load().state["transcript_count"], 3)

    def test_a_day_left_without_a_journal_gets_one_in_the_background_next_session(self):
        self.pi.close()
        self.upstream.script = plan_script({
            "What is the fee": [[("lookup_fee", {"cabin": "economy", "price": 300})]],
            "Journal pass for": [[("somni_journal", {"date": "2026-01-05", "body": "Quoted the economy cancellation "
                                                     "fee; it has a $50 floor [t000001] [t000002]."})]],
            "Anything else": []})
        day1 = {"SOMNI_NOW": "2026-01-05T09:00:00Z", "TZ": "UTC", "SOMNI_JOURNAL": "on"}
        self.pi = PiSession("extensions/somni.ts", self.work, self.upstream.port, env=day1)
        self.pi.prompt("What is the fee to cancel economy fare 300?")
        self.pi.close()  # closed without a journal
        store = self.work / ".pi" / "somni"
        self.assertEqual(SomniMemory(store, "pi").load().journal, {})
        self.pi = PiSession("extensions/somni.ts", self.work, self.upstream.port, env={**day1, "SOMNI_NOW": "2026-01-06T09:00:00Z"})
        deadline = time.monotonic() + 90
        while time.monotonic() < deadline and not SomniMemory(store, "pi").load().journal:
            time.sleep(0.5)
        memory = SomniMemory(store, "pi").load()
        self.assertEqual(list(memory.journal), ["2026-01-05"], "the next session did not write yesterday's journal")
        self.assertTrue((store / "somni-v1" / "vault" / "journal" / "2026" / "01" / "05.md").is_file())
        self.assertEqual(memory.dreams, [])  # a journal is not a dream pass
        self.pi.close()
        with patch.dict(os.environ, day1):
            memory.set_phase("open")
            memory.record("ordinary_observation", "USER: A late change.")
            memory.set_phase("closed")
        self.pi = PiSession("extensions/somni.ts", self.work, self.upstream.port, env={**day1, "SOMNI_NOW": "2026-01-06T09:00:00Z"})
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline and memory.load().journal["2026-01-05"]["version"] < 2:
            time.sleep(0.5)
        self.assertEqual(memory.load().journal["2026-01-05"]["version"], 2)
        self.assertEqual(memory.journal["2026-01-05"]["through"], len(memory.transcript))

    def test_a_changed_fact_is_dated_in_the_dream_and_recalled_as_past(self):
        self.pi.close()
        store = self.work / "time-memory"
        store.mkdir()
        memory = SomniMemory.create(store, "pi", "test", "time")
        with patch.dict(os.environ, {"SOMNI_NOW": "2026-01-01T09:00:00Z"}):
            memory.set_phase("open")
            blue = memory.record("tool_result", "Inventory: pens are blue.")
            memory.set_phase("closed")
            memory.dream({"schema": 1, "operations": [{"op": "add", "text": "Pens are blue.", "status": "verified",
                                                       "salience": 3, "evidence": [{"ref": blue, "quote": "pens are blue"}]}]})
        with patch.dict(os.environ, {"SOMNI_NOW": "2026-01-05T09:00:00Z"}):
            memory.set_phase("open")
            red = memory.record("tool_result", "Inventory: pens are red now.")
            memory.set_phase("closed")
        update = {"op": "update", "claim_id": "n000001", "text": "Pens are red since the supplier changed.",
                  "status": "verified", "salience": 3, "evidence": [{"ref": red, "quote": "pens are red now"}]}
        self.upstream.script = plan_script({"Dream pass.": [[("somni_dream", {"proposal_json": json.dumps(
            {"schema": 1, "operations": [update]})})]], "Recall the pens": [[("somni_recall", {"query": "pens blue red"})]]})
        self.pi = PiSession("extensions/somni.ts", self.work, self.upstream.port, env={"SOMNI_WORKSPACE": store.name,
                                                                                 "SOMNI_NOW": "2026-01-05T10:00:00Z"})
        self.pi.prompt("/somni-dream")
        self.pi.read(lambda r: r.get("type") == "agent_settled")
        messages = [text_of(m.get("content")) for m in self.upstream.requests[-1]["messages"]]
        prompt = next(m for m in messages if m.startswith("Dream pass."))
        self.assertIn("--- 2026-01-01 ---\n[t000001] (tool_result) Inventory: pens are blue.", prompt)
        self.assertIn("--- 2026-01-05 ---\n[t000002] (tool_result) Inventory: pens are red now.", prompt)
        self.assertIn("Current claims these records may confirm, update or contradict:\n- n000001 [verified, first seen "
                      "2026-01-01; evidence t000001] Pens are blue.", prompt)
        self.assertIn("If the world changed, the claim was true until then: use update", prompt)
        self.assertEqual(SomniMemory(store, "pi").load().claims["n000001"]["state"], "past")
        self.pi.prompt("Recall the pens")
        recall = text_of(next(e for e in self.pi.tool_ends() if e["toolName"] == "somni_recall")["result"]["content"])
        lines = recall.splitlines()
        self.assertTrue(lines[0].startswith("n000002 [verified; 1 cited; since 2026-01-05; before that (n000001): Pens are blue.]"),
                        recall)
        self.assertIn("n000001 [PAST: true until 2026-01-05; now n000002; verified] Pens are blue.", recall)

    def test_an_outcome_from_outside_the_agent_sits_beside_the_report_it_judges_in_the_dream(self):
        self.pi.close()
        store = self.work / "outcome-memory"
        store.mkdir()
        memory = SomniMemory.create(store, "pi", "test", "outcome")
        memory.set_phase("open")
        memory.record_many([("agent_output", "AGENT: DONE — placed four dirt blocks in a straight line")],
                           context={"run_label": "try-1"})
        memory.set_phase("closed")
        verdict = memory.record_outcome("no line of four", by="grader", verdict="fail", run_label="try-1")
        lesson = {"op": "add", "text": "Before reporting a line done, check the whole line, not the placement counter.",
                  "status": "verified", "salience": 4,
                  "evidence": [{"ref": "t000001", "quote": "DONE — placed four"}, {"ref": verdict, "quote": "no line of four"}]}
        self.upstream.script = plan_script({"Dream pass.": [[("somni_dream", {"proposal_json": json.dumps(
            {"schema": 1, "operations": [lesson]})})]], "Recall the line": [[("somni_recall", {"query": "line placement counter"})]]})
        self.pi = PiSession("extensions/somni.ts", self.work, self.upstream.port, env={"SOMNI_WORKSPACE": store.name})
        self.pi.prompt("/somni-dream")
        self.pi.read(lambda r: r.get("type") == "agent_settled")
        messages = [text_of(m.get("content")) for m in self.upstream.requests[-1]["messages"]]
        prompt = next(m for m in messages if m.startswith("Dream pass."))
        self.assertIn("OUTCOME records come from outside the agent", prompt)
        self.assertIn("[t000002] (OUTCOME, from outside the agent; by grader; verdict fail) [run: try-1] no line of four\n"
                      "    judges the agent's report [t000001]: AGENT: DONE — placed four dirt blocks in a straight line\n"
                      "    The agent reported success; this outcome says it failed.", prompt)
        self.pi.prompt("Recall the line")
        recall = text_of(next(e for e in self.pi.tool_ends() if e["toolName"] == "somni_recall")["result"]["content"])
        self.assertIn("n000001 [verified; 2 cited; outcome-backed (t000002)] [run: try-1]", recall)

    def test_wiki_pass_accepts_cycles_and_receives_custom_page_guide(self):
        self.pi.close()
        guide = "Describe terrain cues and where to aim."
        self.pi = PiSession("extensions/somni.ts", self.work, self.upstream.port, {"SOMNI_PAGE_GUIDE": guide})
        self.pi.prompt("What is the fee to cancel economy fare 300?")
        self.pi.prompt("Remember that for later.")
        self.upstream.script = plan_script({"Wiki pass.": [[("somni_dream", {"proposal_json": json.dumps({
            "schema": 1,
            "operations": [
                {"op": "page", "slug": "overview", "title": "Overview", "body": "See [[fees]].", "claims": []},
                {"op": "page", "slug": "fees", "title": "Fees", "body": "Return to [[overview]].", "claims": ["n000001"]},
            ],
        })})]]})
        self.pi.prompt("/somni-wiki")
        self.pi.read(lambda event: event.get("type") == "agent_settled")
        wiki_request = next(request for request in self.upstream.requests
                            if any(text_of(message.get("content")).startswith("Wiki pass.") for message in request["messages"]))
        prompt = text_of(next(message["content"] for message in wiki_request["messages"]
                              if text_of(message.get("content")).startswith("Wiki pass.")))
        self.assertIn(guide, prompt)
        self.assertIn("can form cycles", prompt)
        memory = SomniMemory(self.work / ".pi" / "somni", "pi").load()
        self.assertEqual(memory.pages["overview"]["links"], ["fees"])
        self.assertEqual(memory.pages["fees"]["links"], ["overview"])
        self.assertEqual(memory.dreams[-1]["page_operations"], 2)

    def test_vision_records_text_and_bounded_tool_results_then_dreams_in_json_mode(self):
        self.pi.close()
        task = PiSession("extensions/somni.ts", self.work, self.upstream.port, {
            "SOMNI_RUN_LABEL": "test 001", "SOMNI_TAGS": '["world A","dirt"]',
        }, mode="json", prompt="Look around.")
        code, _, err = task.finish()
        self.assertEqual(code, 0, err)
        store = self.work / ".pi" / "somni"
        memory = SomniMemory(store, "pi").load()
        self.assertEqual([r["source"] for r in memory.transcript],
                         ["ordinary_observation", "agent_output", "tool_result", "agent_output",
                          "tool_result", "tool_result", "agent_output"])
        for record in memory.transcript:
            self.assertEqual(record["run_label"], "test 001")
            self.assertEqual(record["tags"], ["dirt", "world A"])
        shot, stream, large = (memory.transcript[i] for i in (2, 4, 5))
        self.assertIn("frame_age_ms", shot["text"])
        self.assertNotIn("iVBOR", shot["text"])
        descriptor = shot["images"][0]
        image = memory.image(shot["id"], descriptor["sha256"])
        self.assertEqual(hashlib.sha256(base64.b64decode(image["data"])).hexdigest(), descriptor["sha256"])
        self.assertIn("body omitted: 2097152 UTF-8 bytes", stream["text"])
        self.assertIn(hashlib.sha256(b"ABCD" * 524288).hexdigest(), stream["text"])
        self.assertNotIn("ABCD", stream["text"])
        self.assertIn("body truncated: 8192 UTF-8 bytes", large["text"])
        self.assertLessEqual(len(large["text"].encode()), 4096)
        self.assertNotIn("\ufffd", large["text"])

        cite = {"ref": shot["id"], "image_sha256": descriptor["sha256"]}
        operation = {"op": "add", "text": "The screenshot showed a single pixel.", "status": "verified", "evidence": [cite]}
        plan = plan_script({"Dream pass.": [[("somni_dream", {
            "proposal_json": json.dumps({"schema": 1, "operations": [operation]}),
        })]]})
        seen = []

        def scripted(body, index):
            content = json.dumps(body["messages"])
            seen.append((image["data"] in content, descriptor["sha256"] in content, "world A" in content))
            return plan(body, index)

        self.upstream.script = scripted
        run = PiSession("extensions/somni.ts", self.work, self.upstream.port, {"SOMNI_RUN_LABEL": "dream run"},
                        mode="json", prompt="/somni-dream")
        code, out, err = run.finish()
        self.assertEqual(code, 0, err)
        events = [json.loads(line) for line in out.splitlines()]
        final = [e["message"] for e in events if e.get("type") == "message_end" and e["message"]["role"] == "assistant"][-1]
        self.assertEqual(final["content"][-1]["text"], "Somni dream d000001: 1 added, 0 rejected, 0 merged.")
        self.assertEqual(seen[0], (True, True, True))
        memory = SomniMemory(store, "pi").load()
        claim = memory.claims["n000001"]
        self.assertEqual(claim["evidence"], [cite])
        self.assertEqual(claim["run_labels"], ["test 001"])
        self.assertEqual(memory.recall("world A")[0]["id"], claim["id"])
        self.assertEqual(memory.state["transcript_count"], 7)
        result = subprocess.check_output([sys.executable, str(REPO / "somni/store.py"), "--workspace", str(store),
                                          "--subject-id", "pi", "status", "--json"])
        self.assertEqual(len(result.splitlines()), 1)
        status = json.loads(result)
        self.assertEqual(status["phase"], "closed")
        self.assertEqual(status["active_claims_by_status"], {"uncertain": 0, "verified": 1})
        self.assertEqual({k: v for k, v in status["last_pass"].items() if k != "at"}, {
            "id": "d000001", "transcript_head": status["transcript_head"], "operation_count": 1,
            "transcript_count": status["transcript_count"], "added_count": 1, "rejected_count": 0, "merged_count": 0,
            "added_ids": ["n000001"],
        })

    def test_dream_tools_show_the_budget_left_and_a_rejected_pass_can_be_resubmitted(self):
        self.pi.close()
        env = {"SOMNI_DREAM_MAX_READS": "3", "SOMNI_DREAM_MAX_SUBMISSIONS": "2", "SOMNI_DREAM_MAX_IMAGES": "5"}
        self.pi = PiSession("extensions/somni.ts", self.work, self.upstream.port, env=env)
        self.pi.prompt("What is the fee")
        bad = {"op": "add", "text": "Bad quote.", "status": "verified", "evidence": [{"ref": "t000002", "quote": "nope"}]}
        good = {"op": "add", "text": "Look up the fee first.", "status": "uncertain", "evidence": [{"ref": "t000002"}]}
        plans = dict(PLANS)
        plans["Dream pass."] = [[("somni_search", {"query": "fee", "limit": 80})],
                                [("somni_dream", {"proposal_json": json.dumps({"schema": 1, "operations": [bad]})})],
                                [("somni_recall", {"query": "fee"})],
                                [("somni_search", {"query": "economy"})],
                                [("somni_search", {"query": "again"})],
                                [("somni_dream", {"proposal_json": json.dumps({"schema": 1, "operations": [good]})})]]
        self.upstream.script = plan_script(plans)
        self.pi.prompt("/somni-dream fees")
        self.pi.read(lambda r: r.get("type") == "agent_settled")
        ends = [e for e in self.pi.tool_ends() if e["toolName"].startswith("somni_")]
        texts = [text_of(e["result"]["content"]) for e in ends]
        self.assertEqual([e["toolName"] for e in ends], ["somni_search", "somni_dream", "somni_recall", "somni_search",
                                                         "somni_search", "somni_dream"])
        self.assertTrue(texts[0].startswith("(limit 80 clamped to 50)\n"))
        self.assertTrue(texts[0].endswith("[dream budget left: images 5/5, reads 2/3, submissions 2/2]"))
        self.assertTrue(ends[1]["isError"])
        self.assertIn("nothing committed: all 1 operation(s) were rejected. op 0 (add): evidence quote", texts[1])
        self.assertIn("submissions 1/2] Nothing was committed. Fix or drop the rejected operations and resubmit; "
                      "1 attempt left.", texts[1])
        self.assertTrue(texts[3].endswith("reads 0/3, submissions 1/2] No reads left: submit the pass now."))
        self.assertIn("Dream evidence read limit reached (3 reads). Submit the pass now", texts[4])
        self.assertFalse(ends[5]["isError"], texts[5])
        memory = SomniMemory(self.work / ".pi" / "somni", "pi").load()
        self.assertEqual([c["text"] for c in memory.claims.values()], ["Look up the fee first."])

    def test_failed_dreams_are_logged_by_cause(self):
        self.pi.prompt("What is the fee")
        bad = {"op": "add", "text": "Bad quote.", "status": "verified", "evidence": [{"ref": "t000002", "quote": "nope"}]}
        plans = dict(PLANS)
        self.upstream.script = plan_script(plans)
        store = self.work / ".pi" / "somni"
        for logged, (kind, plan) in enumerate((("no_submission", [[("somni_search", {"query": "fee"})]]),
                           ("all_rejected", [[("somni_dream", {"proposal_json": json.dumps({"schema": 1, "operations": [bad]})})]]),
                           ("provider_error", [{"http_error": 400, "text": "quota exhausted for this test"}])), 1):
            plans["Dream pass."] = plan
            self.pi.prompt(f"/somni-dream {kind}")
            self.pi.read(lambda r: r.get("type") == "agent_settled")
            failures(store, logged)
        status = failures(store, 3)
        self.assertEqual(status["by_cause"], {"all_rejected": 1, "no_submission": 1, "provider_error": 1})
        self.assertEqual(status["by_kind"], {"dream": 3})
        self.assertIn("quota exhausted for this test", status["last"]["detail"])
        log = [json.loads(line) for line in (store / "somni-v1" / "dream-failures.jsonl").read_text().splitlines()]
        self.assertEqual([(e["cause"], e["reads"], e["submissions"]) for e in log],
                         [("no_submission", 1, 0), ("all_rejected", 0, 1), ("provider_error", 0, 0)])
        self.assertEqual([(e.get("category"), e.get("stage")) for e in log], [(None, None), (None, None), ("api_error", "model")])

    @unittest.skipUnless(BINARY, "runs a stand-in for the daydream's Pi from the test's own folder")
    def test_a_busy_provider_is_not_reported_as_a_sign_in_problem(self):
        self.pi.close()
        worker = self.work / "worker"
        worker.write_text("#!/bin/sh\necho 'API error (401): authentication failed (status=503): Too many concurrent requests' >&2\nexit 1\n")
        worker.chmod(0o755)
        self.pi = PiSession("extensions/somni.ts", self.work, self.upstream.port,
                            env={"SOMNI_DAYDREAM_EVERY_TURNS": "1", "SOMNI_DAYDREAM_COMMAND": str(worker)})
        self.pi.prompt("What is the fee")
        seen = lambda r: "Somni daydream" in json.dumps(r)
        notice = json.dumps(next((r for r in self.pi.events if seen(r)), None) or self.pi.read(seen, 30))
        self.assertIn("busy or limiting requests", notice)
        self.assertNotIn("could not authenticate", notice)

    @unittest.skipUnless(BINARY, "runs a stand-in for Python from the test's own folder")
    def test_a_fault_in_somni_is_logged_as_one_even_when_the_backend_dies(self):
        # A stand-in for Python runs the real store, except that one kind of request goes wrong.
        shim = self.work / "faulty.py"
        shim.write_text("""import os, sys
path, sys.argv = sys.argv[3], sys.argv[3:]
sys.path.insert(0, os.path.dirname(os.path.dirname(path)))
from somni import store
from somni.memory import backend
real = backend._handle_request
def faulty(memory, method, *args, **options):
    if method == "dream":
        raise KeyError("a defect while saving")
    if method == "search":
        raise AssertionError("a broken invariant")  # not caught: the backend dies
    if method == "recall":
        raise FileNotFoundError("the disk went away")
    return real(memory, method, *args, **options)
backend._handle_request = faulty
sys.exit(store.main())
""")
        python = self.work / "python"
        python.write_text(f"#!/bin/sh\nexec '{sys.executable}' '{shim}' \"$@\"\n")
        python.chmod(0o755)
        self.pi.prompt("What is the fee")
        store = self.work / ".pi" / "somni"
        good = {"op": "add", "text": "There is a floor.", "status": "uncertain", "evidence": [{"ref": "t000002"}]}
        plans = dict(PLANS)
        self.upstream.script = plan_script(plans)
        submit = [("somni_dream", {"proposal_json": json.dumps({"schema": 1, "operations": [good]})})]
        for count, (plan, category, stage, detail) in enumerate((
                ([submit], "somni_bug", "submit", "KeyError"),
                ([[("somni_recall", {"query": "fee"})]], "tool_error", "read", "the disk went away"),
                ([[("somni_search", {"query": "fee"})], submit], "somni_bug", "read", "a broken invariant")), 1):
            with self.subTest(stage=stage, category=category):
                self.pi.close()
                self.pi = PiSession("extensions/somni.ts", self.work, self.upstream.port, env={"SOMNI_PYTHON": str(python)})
                plans["Dream pass."] = plan
                self.pi.prompt("/somni-dream fees")
                self.pi.read(lambda r: r.get("type") == "agent_settled")
                last = failures(store, count)["last"]
                self.assertEqual((last["category"], last["stage"], last["cause"]), (category, stage, "other"))
                self.assertIn(detail, last["detail"])
        self.assertEqual(failures(store, 3)["by_category"], {"somni_bug": 2, "tool_error": 1})

    def test_a_dream_cut_off_by_the_provider_keeps_its_reads_for_the_retry(self):
        self.pi.prompt("What is the fee")
        store = self.work / ".pi" / "somni"
        good = {"op": "add", "text": "Economy fees have a floor.", "status": "verified",
                "evidence": [{"ref": "t000002", "quote": "\"fee\":50"}]}
        plans = dict(PLANS)
        plans["Dream pass."] = [[("somni_search", {"query": q})] for q in ("fee", "economy", "cabin", "price")] + [
            [("somni_recall", {"query": "fee"})], {"http_error": 500, "text": "upstream overloaded"}]
        self.upstream.script = plan_script(plans)
        self.pi.prompt("/somni-dream fees")
        self.pi.read(lambda r: r.get("type") == "agent_settled")
        self.assertEqual(len(json.loads((store / "somni-v1" / "dream-cache.json").read_text())["reads"]), 5)
        self.assertEqual(failures(store, 1)["by_cause"], {"provider_error": 1})

        # The retry on the same records gets the five reads in its prompt and can submit at once.
        plans["Dream pass."] = [[("somni_dream", {"proposal_json": json.dumps({"schema": 1, "operations": [good]})})]]
        before = len(self.pi.tool_ends())
        self.pi.prompt("/somni-dream fees")
        self.pi.read(lambda r: r.get("type") == "agent_settled")
        prompt = next(text_of(m.get("content")) for m in reversed(self.upstream.requests[-1]["messages"])
                      if text_of(m.get("content")).startswith("Dream pass."))
        self.assertIn("## Evidence from an interrupted attempt", prompt)
        self.assertIn("These are the 5 read(s) it made", prompt)
        self.assertIn('somni_search({"query":"cabin"}) ->', prompt)
        self.assertIn('somni_recall({"query":"fee"}) ->', prompt)
        self.assertNotIn("[dream budget left", prompt)  # cached without the old budget line
        tools = [e["toolName"] for e in self.pi.tool_ends()[before:]]
        self.assertEqual(tools, ["somni_dream"])  # no repeated reads
        memory = SomniMemory(store, "pi").load()  # loading re-verifies the chains
        self.assertEqual([c["text"] for c in memory.claims.values()], ["Economy fees have a floor."])
        self.assertFalse((store / "somni-v1" / "dream-cache.json").exists())  # a committed pass clears it

    def test_print_dream_reports_summary_and_fails_when_model_skips_the_pass(self):
        self.pi.close()
        self.upstream.script = plan_script({})
        run = PiSession("extensions/somni.ts", self.work, self.upstream.port, mode="text", prompt="/somni-dream")
        code, out, err = run.finish()
        self.assertNotEqual(code, 0)
        self.assertIn("without a committed pass", err)
        self.upstream.script = plan_script({"Dream pass.": [[("somni_dream", {
            "proposal_json": '{"schema":1,"operations":[]}',
        })]]})
        run = PiSession("extensions/somni.ts", self.work, self.upstream.port, mode="text", prompt="/somni-dream")
        code, out, err = run.finish()
        self.assertEqual(code, 0, err)
        self.assertEqual(out.splitlines()[-1], "Somni dream d000001: 0 added, 0 rejected, 0 merged.")

    def test_keen_mind_is_off_by_default_and_reads_back_a_record_when_on(self):
        self.pi.prompt("Anything new? The staging bucket is s3://stage-77.")
        self.pi.close()
        self.assertNotIn("somni_exact", {t["function"]["name"] for t in self.upstream.requests[0].get("tools", [])})
        keen = {"SOMNI_KEEN_MIND": "1"}
        self.upstream.script = plan_script({"Dream pass.": [[("somni_dream", {"proposal_json": json.dumps({"schema": 1, "operations": [
            {"op": "add", "status": "uncertain", "text": "Check for updates.", "evidence": [{"ref": "t000001"}]}]})})]]})
        code, out, err = PiSession("extensions/somni.ts", self.work, self.upstream.port, mode="text",
                                   prompt="/somni-dream", env=keen).finish()
        self.assertEqual(code, 0, err)
        archive = self.work / ".pi" / "somni" / "keen-mind" / "archive.sqlite"
        self.assertTrue(archive.exists(), "the night synced the archive")
        before = len(self.upstream.requests)
        self.upstream.script = plan_script({"Which bucket": [[("somni_exact", {"query": "staging bucket"})], []]})
        code, out, err = PiSession("extensions/somni.ts", self.work, self.upstream.port, mode="text",
                                   prompt="Which bucket was it?", env=keen).finish()
        self.assertEqual(code, 0, err)
        asked = self.upstream.requests[before]
        self.assertIn("somni_exact", {t["function"]["name"] for t in asked.get("tools", [])})
        results = [text_of(m.get("content")) for r in self.upstream.requests[before:] for m in r["messages"]
                   if m.get("role") == "tool"]
        self.assertTrue(any("s3://stage-77" in text for text in results), results)

    def test_a_damaged_keen_mind_archive_stops_neither_recording_nor_dreams(self):
        self.pi.prompt("Anything new?")
        self.pi.close()
        store = self.work / ".pi" / "somni"
        (store / "keen-mind").mkdir()
        (store / "keen-mind" / "archive.sqlite").write_bytes(b"not a database " * 100)
        plans = {**PLANS, "Dream pass.": [[("somni_dream", {"proposal_json": json.dumps({"schema": 1, "operations": [
            {"op": "add", "status": "uncertain", "text": "Check for updates.", "evidence": [{"ref": "t000001"}]}]})})]]}
        self.upstream.script = plan_script(plans)
        self.pi = PiSession("extensions/somni.ts", self.work, self.upstream.port, env={"SOMNI_KEEN_MIND": "1"})
        self.pi.prompt("Still there?")
        self.pi.prompt("And now?")
        self.pi.prompt("/somni-dream")
        self.pi.read(lambda r: r.get("type") == "agent_settled")
        self.pi.close()
        shown = " ".join(json.dumps(e) for e in self.pi.events if e.get("type") == "extension_ui_request")
        self.assertIn("Keen Mind could not update its archive", shown)
        self.assertIn("somni keen erase", shown)
        memory = SomniMemory(store, "pi").load()
        asked = [r["text"] for r in memory.transcript if r["source"] == "ordinary_observation"]
        self.assertEqual(asked, ["USER: Anything new?", "USER: Still there?", "USER: And now?"])
        self.assertEqual([c["text"] for c in memory.claims.values()], ["Check for updates."])
        said = " ".join(json.dumps(e) for e in self.pi.events)
        self.assertIn("Until it works again, no old record is forgotten.", said)

    def test_print_dream_keeps_personal_facts_in_the_project_when_personal_memory_is_off(self):
        self.pi.prompt("Anything new?")
        self.pi.close()
        ops = [{"op": "add", "scope": "personal", "status": "uncertain", "text": "Likes tea.", "evidence": [{"ref": "t000001"}]},
               {"op": "add", "status": "uncertain", "text": "Check for updates.", "evidence": [{"ref": "t000001"}]}]
        self.upstream.script = plan_script({"Dream pass.": [[("somni_dream", {
            "proposal_json": json.dumps({"schema": 1, "operations": ops})})]]})
        code, out, err = PiSession("extensions/somni.ts", self.work, self.upstream.port, mode="text",
                                   prompt="/somni-dream", env={"SOMNI_PERSONAL": "none"}).finish()
        self.assertEqual(code, 0, err)
        self.assertIn("2 added, 0 rejected", out)
        self.assertNotIn("Skipped", out)
        prompt = next(text_of(m.get("content")) for r in self.upstream.requests for m in r["messages"]
                      if text_of(m.get("content")).startswith("Dream pass."))
        self.assertNotIn("Personal memory is off.", prompt)
        memory = SomniMemory(self.work / ".pi" / "somni", "pi").load()
        self.assertEqual(sorted(c["text"] for c in memory.claims.values()), ["Check for updates.", "Likes tea."])
        self.assertEqual(len(memory.dreams), 1)

    def test_doctor_sees_an_explicit_personal_store_in_print_mode(self):
        self.pi.close()
        home = self.work / "personal"
        code, _, out = PiSession("extensions/somni.ts", self.work, self.upstream.port, mode="text",
                                 prompt="/somni-doctor", env={"SOMNI_PERSONAL": str(home)}).finish()
        self.assertEqual(code, 0, out)
        self.assertIn("personal memory is on in this session", out)
        self.assertIn("Store verified.", out)
        self.assertIn("personal", out)
        self.assertFalse(self.upstream.requests)

    def test_a_config_file_sets_options_and_somni_doctor_checks_it_offline(self):
        self.pi.close()
        (self.work / ".pi" / "somni.conf").write_text("store:\n  path: memory-here\nindex.bytes: 300\nactions.enable: true\n")
        code, out, err = PiSession("extensions/somni.ts", self.work, self.upstream.port, mode="text",
                                   prompt="Anything new?").finish()
        self.assertEqual(code, 0, err)
        self.assertIn("Somni config: 1 problem(s)", err)
        self.assertIn("somni.conf:4: actions.enable is not a Somni setting; did you mean actions.enabled?", err)
        self.assertTrue((self.work / "memory-here" / "somni-v1").is_dir())  # store.path from the file
        requests = len(self.upstream.requests)
        code, _, out = PiSession("extensions/somni.ts", self.work, self.upstream.port, mode="text",
                                 prompt="/somni-doctor").finish()  # headless Pi reports on stderr
        self.assertEqual(code, 0, out)
        self.assertEqual(len(self.upstream.requests), requests)  # no model call
        self.assertIn("Somni doctor (pi-somni", out)
        self.assertIn("personal memory is off in this session", out)
        self.assertIn("did you mean actions.enabled?", out)
        self.assertRegex(out, r"index\.bytes\s+300\s+\(.*somni\.conf:3\)")  # sourced from the file, not the environment
        self.assertIn("also holds a store", out)  # the session before the file used .pi/somni
        self.assertIn("bin/somni doctor", out)

    def test_dream_can_fetch_an_image_outside_the_attachment_limit(self):
        self.pi.prompt("Anything else?")
        self.pi.close()
        store = self.work / ".pi" / "somni"
        memory = SomniMemory(store, "pi").load()
        memory.set_phase("open")
        image = {"mimeType": "image/png", "data": PNG}
        refs = [memory.record("tool_result", f"frame {index}", images=[image]) for index in range(5)]
        digest = memory.transcript[-5]["images"][0]["sha256"]
        ref = refs[0]
        evidence = {"ref": ref, "image_sha256": digest}
        self.upstream.script = plan_script({"Dream pass.": [
            [("somni_image", {"ref": ref, "sha256": digest})],
            [("somni_dream", {"proposal_json": json.dumps({"schema": 1, "operations": [
                {"op": "add", "text": "The first frame shows green.", "status": "verified", "evidence": [evidence]},
            ]})})],
        ]})
        self.pi = PiSession("extensions/somni.ts", self.work, self.upstream.port)
        self.pi.prompt("/somni-dream")
        self.pi.read(lambda r: r.get("type") == "agent_settled")
        result = next(e for e in self.pi.tool_ends() if e["toolName"] == "somni_image")
        self.assertFalse(result["isError"], result)
        self.assertEqual(result["result"]["content"][1]["data"], PNG)
        self.assertEqual(SomniMemory(store, "pi").load().claims["n000001"]["evidence"], [evidence])

    def test_sigkill_releases_recording_lease_and_preserves_chain(self):
        self.pi.prompt("What is the fee to cancel economy fare 300?")
        store = self.work / ".pi" / "somni"
        before = SomniMemory(store, "pi").load()
        self.pi.kill()
        self.assertTrue((store / ".somni-session.lock").is_file())
        self.pi = PiSession("extensions/somni.ts", self.work, self.upstream.port)
        self.pi.prompt("Anything else?")
        after = SomniMemory(store, "pi").load()
        self.assertEqual(after.transcript[:len(before.transcript)], before.transcript)
        self.assertEqual(after.transcript[len(before.transcript)]["prev_sha256"], before.state["transcript_head"])

    @unittest.skipUnless(BINARY, "Docker already runs all Pi tests with /plugin mounted read-only")
    def test_read_only_install_and_image_size_cap(self):
        self.pi.close()
        install = self.work / "install"
        for name in ("extensions", "somni"):
            shutil.copytree(REPO / name, install / name, ignore=shutil.ignore_patterns("__pycache__"))
        files = {path.relative_to(install): path.read_bytes() for path in install.rglob("*") if path.is_file()}
        for path in reversed(sorted(install.rglob("*"))):
            path.chmod(0o555 if path.is_dir() else 0o444)
            self.addCleanup(path.chmod, 0o755 if path.is_dir() else 0o644)
        install.chmod(0o555)
        self.addCleanup(install.chmod, 0o755)
        self.pi = PiSession("extensions/somni.ts", self.work, self.upstream.port, {"SOMNI_IMAGE_BYTES": "32"}, package=install)
        self.upstream.script = plan_script({**PLANS, "Look around": [[("screenshot", {})]]})
        self.pi.prompt("Look around.")
        self.pi.prompt("What is the fee?")
        # Use a claim that cites the text on the screenshot record and render a vault from the read-only install.
        self.upstream.script = plan_script({**PLANS, "Remember that": [[("somni_note", {
            "text": "Screenshot tools report frame age.", "status": "verified",
            "evidence": [{"ref": "t000002", "quote": "frame_age_ms"}],
        })]]})
        self.pi.prompt("Remember that.")
        self.pi.prompt("/somni-wiki fees")
        self.pi.read(lambda r: r.get("type") == "agent_settled")
        store = self.work / ".pi" / "somni"
        memory = SomniMemory(store, "pi").load()
        self.assertEqual(memory.transcript[1]["omitted_images"], 1)
        self.assertNotIn("images", memory.transcript[1])
        self.assertTrue((memory.store / "vault" / "fees.md").is_file())
        self.assertEqual({p.relative_to(install): p.read_bytes() for p in install.rglob("*") if p.is_file()}, files)


if __name__ == "__main__":
    unittest.main()
