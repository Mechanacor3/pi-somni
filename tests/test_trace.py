"""Tracing: what a memory rests on, and what is built on a record."""
import json
import os
import pathlib
import subprocess
import sys
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from somni import trace as T  # noqa: E402
from somni.store import SomniError, SomniMemory, _handle_request, _Shown  # noqa: E402


def add(text, *refs, **more):
    return {"op": "add", "text": text, "status": "uncertain", "salience": 3, "evidence": [{"ref": r} for r in refs], **more}


class TraceTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.ws = pathlib.Path(tmp.name)
        self.m = SomniMemory.create(self.ws, "s", "l", "a")
        self.m.set_phase("open")

    def say(self, *items):
        kinds = {"USER": "ordinary_observation", "TOOL": "tool_result", "AGENT": "agent_output"}
        return [self.m.record(kinds[text.split(":")[0].split(" ")[0]], text) for text in items]

    def dream(self, *ops):
        return self.m.dream({"schema": 1, "operations": list(ops)}, snapshot=self.m.load().state["transcript_count"])["added_ids"]

    def ids(self, rows, width=None):
        return {r["id"] for r in rows if width in (None, r["width"])}

    def test_a_reply_leads_back_to_the_file_it_was_read_from(self):
        prompt, tool, reply = self.say("USER: which port?", "TOOL read({}) -> port 6380", "AGENT: Port 6380.")
        self.say("USER: thanks", "AGENT: Any time.")
        claim, = self.dream(add("Redis is on port 6380.", reply))
        self.assertEqual(self.ids(T.sources(self.m, claim, "cited")), {reply})
        rows = T.sources(self.m, claim)
        self.assertEqual(self.ids(rows), {reply, prompt, tool})  # not the next turn
        self.assertEqual({r["id"] for r in rows if r["root"]}, {prompt, tool})
        self.assertEqual([s["id"] for s in next(r for r in rows if r["id"] == tool)["path"]], [claim, reply, tool])
        self.assertIn(claim, self.ids(T.affected(self.m, [tool])))
        self.assertEqual(self.ids(T.affected(self.m, [tool], "cited")), set())

    def test_the_text_output_dates_each_record(self):
        os.environ["SOMNI_NOW"] = "2026-03-02T10:00:00Z"
        self.addCleanup(os.environ.pop, "SOMNI_NOW", None)
        ref, = self.say("USER: the limit is 200")
        claim, = self.dream(add("The limit is 200.", ref))
        self.assertIn(f"- {ref} [2026-03-02, root] USER: the limit is 200", T.render(claim, T.sources(self.m, claim), "sources"))

    def test_replaced_merged_and_documented_memories_are_reached(self):
        a, b, c = self.say("USER: Ana owns billing", "USER: Ana sits in Oslo", "USER: billing moved to Bo")
        one, two = self.dream(add("Ana owns billing.", a), add("Ana sits in Oslo.", b))
        merged, = self.dream({"op": "merge", "claim_ids": [one, two], "text": "Ana, in Oslo, owns billing."})
        new, = self.dream({"op": "correct", "claim_id": merged, "text": "Bo owns billing; Ana sits in Oslo.",
                           "status": "uncertain", "evidence": [{"ref": c}]})
        self.dream({"op": "page", "slug": "people", "title": "People", "body": f"Who owns what [{new}]", "claims": [new]}, add("x", c))
        rows = T.affected(self.m, [b])
        by = {r["id"]: r for r in rows}
        self.assertEqual((by[two]["rests"], by[merged]["rests"]), ("all", "part"))
        # The correction cites only c, yet its words about Oslo came from b: citations alone would miss it.
        self.assertEqual((by[new]["width"], by[new]["rests"]), ("likely", "none"))
        self.assertIn("page:people", by)
        self.assertEqual(self.ids(T.affected(self.m, [b], "cited")), {two, merged})

    def test_possible_reaches_what_the_pass_reviewed(self):
        a, b = self.say("USER: one", "USER: two")
        claim, = self.dream(add("Two.", b))
        self.assertEqual(self.ids(T.affected(self.m, [a])), set())
        self.assertEqual(self.ids(T.affected(self.m, [a], "possible")), {claim})

    def test_default_traces_do_not_need_the_dense_history_of_possible_links(self):
        a, b = self.say("USER: tea", "USER: coffee")
        first, = self.dream(add("Tea.", a))
        second, = self.dream(add("Coffee.", b))
        full = T.Graph(self.m)
        likely = T.Graph(self.m, "likely")
        self.assertIn(first, full.parents[second])
        self.assertNotIn(first, likely.parents[second])
        self.assertEqual(T.sources(self.m, second, graph=likely), T.sources(self.m, second, graph=full))
        self.assertEqual(T.affected(self.m, [a], graph=likely), T.affected(self.m, [a], graph=full))

    def test_sessions_side_by_side_keep_their_own_turns(self):
        left = self.m.record("ordinary_observation", "USER: left question")
        right = self.m.record("ordinary_observation", "USER: right question", context={"tags": ["session:r"]})
        reply = self.m.record("agent_output", "AGENT: left answer")
        self.assertEqual(self.ids(T.sources(self.m, reply)), {left})
        self.assertEqual(self.ids(T.affected(self.m, [right])), set())

    def ask(self, shown, method, **args):
        result = _handle_request(self.m.load(), method, args, writable=True, viewed=set(), shown=shown)
        shown.see(method, result)
        return result

    def test_a_memory_is_followed_into_what_the_agent_said(self):
        wrong, = self.say("USER: the limit is 900")
        claim, = self.dream(add("The limit is 900.", wrong))
        shown = _Shown()
        index = self.ask(shown, "record", source="ordinary_observation", text="USER: what's the limit?", index_bytes=4096, query="limit")
        self.assertIn(claim, index)
        reply = self.ask(shown, "record", source="agent_output", text="AGENT: 900.")
        later, = self.dream(add("Jobs stop at 900.", reply))
        by = {r["id"]: r for r in T.affected(self.m, [wrong])}
        self.assertEqual([s["id"] for s in by[later]["path"]], [wrong, claim, reply, later])
        # The next reply wasn't shown the memory again: only the session links it.
        self.ask(shown, "record", source="ordinary_observation", text="USER: ok")
        second = self.ask(shown, "record", source="agent_output", text="AGENT: Fine.")
        self.assertNotIn(second, self.ids(T.affected(self.m, [wrong])))
        self.assertIn(second, self.ids(T.affected(self.m, [wrong], "possible"), "possible"))
        # Read back from disk, with the hash chain checked.
        self.assertEqual(SomniMemory(self.ws, "s").load()._records_by_id[reply]["shown"], [claim])

    def test_recall_and_search_count_as_shown(self):
        ref, = self.say("USER: the limit is 900")
        claim, = self.dream(add("The limit is 900.", ref))
        shown = _Shown()
        self.ask(shown, "recall", query="limit", limit=3)
        self.ask(shown, "search", query="900", limit=3)
        self.assertEqual(shown.ids, {claim, ref})

    def test_a_join_that_cites_only_the_new_message_still_leads_to_the_old_memory(self):
        old, *_ = self.say("USER: I travel on a Velorian passport", *[f"USER: question {w}" for w in
                           ("one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten", "eleven", "twelve")])
        first, other = self.dream(add("The user travels on a Velorian passport.", old), add("The user asks many questions.", "t000002"))
        trip, = self.say("USER: booked Lisvane for October")
        join, plain = self.dream(add("For the Lisvane trip in October the user's Velorian passport needs a visa.", trip),
                                 add("The user booked Lisvane for October.", trip))
        by = {r["id"]: r for r in T.affected(self.m, [old])}
        self.assertEqual((by[join]["width"], by[join]["rests"]), ("likely", "none"))
        self.assertIn("velorian, which nothing cited does", by[join]["path"][-1]["why"])
        self.assertNotIn(plain, by)  # nothing in it is unexplained
        self.assertNotIn(other, {r["id"] for r in T.sources(self.m, join)})

    def test_a_pass_records_the_memories_in_the_dreamers_view(self):
        ref, = self.say("USER: alpha")
        seen, unseen = self.dream(add("Alpha.", ref), add("Beta.", ref))
        new, = self.say("USER: gamma")
        shown = _Shown()
        self.ask(shown, "recall", query="alpha", limit=1)
        proposal = json.dumps({"schema": 1, "operations": [add("Gamma.", new)]})
        made, = self.ask(shown, "dream", proposal_json=proposal, live=True)["added_ids"]
        self.assertEqual(SomniMemory(self.ws, "s").load().dreams[-1]["shown"], [seen])
        self.assertIn(made, self.ids(T.affected(self.m, [seen], "possible")))
        self.assertNotIn(made, self.ids(T.affected(self.m, [unseen], "possible")))
        # A pass that didn't record its view could have seen any older memory.
        later, = self.dream(add("Delta.", new))
        self.assertIn(later, self.ids(T.affected(self.m, [unseen], "possible")))

    def test_bad_input(self):
        ref, = self.say("USER: x")
        for ids, width, message in (([], "likely", "at least one"), (["nope"], "likely", "not an ID"),
                                    (["t000099"], "likely", "not in this memory"), ([ref], "wide", "width is one of")):
            with self.assertRaisesRegex(T.TraceError, message):
                T.affected(self.m, ids, width)
        with self.assertRaisesRegex(SomniError, "one agent reply"):
            self.m.record("ordinary_observation", "USER: y", shown=["n000001"])

    def test_the_command(self):
        a, reply = self.say("USER: port 6380", "AGENT: Noted.")
        claim, = self.dream(add("Port 6380.", a))
        before = {p: p.read_bytes() for p in self.ws.rglob("*.json*") if p.is_file()}
        run = lambda *argv: subprocess.run([sys.executable, str(ROOT / "bin/somni"), "trace", *argv, "--store", str(self.ws), "--subject", "s"],
                                           capture_output=True, text=True, env={**os.environ, "SOMNI_CONFIG": "none"})
        out = run(a, "--affected", "--json")
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertIn(claim, {r["id"] for r in json.loads(out.stdout)[a]})
        self.assertIn(f"{claim} > {a} (cites)", run(claim).stdout)
        self.assertEqual(run("t000099").returncode, 2)
        self.assertEqual(before, {p: p.read_bytes() for p in self.ws.rglob("*.json*") if p.is_file()})


if __name__ == "__main__":
    unittest.main()
