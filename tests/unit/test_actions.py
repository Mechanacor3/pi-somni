"""Action words: learned Python that calls session tools through rpc.TOOL(...)."""
import json
import tempfile
import unittest

from somni import actions as A
from somni.memory.constants import SOMNI_VERSION
from somni.store import SomniError, SomniMemory

CANCEL = '''
def cancel_if_refundable(booking_id: str):
    """Cancel a booking only when it is refundable, and report what happened."""
    booking = rpc.get_booking(booking_id=booking_id)
    if not booking["refundable"]:
        return {"cancelled": False, "reason": "not refundable"}
    result = rpc.pi.cancel_booking({"booking_id": booking_id, "reason": "customer request"})
    return {"cancelled": result["status"] == "cancelled"}
'''
TESTS = [{"params": {"booking_id": "BK-1"}, "refs": ["t000001", "t000002"], "result": {"cancelled": True}},
         {"params": {"booking_id": "BK-2"}, "refs": ["t000003"]}]
ON = {"author": "dream", "reserved": ["get_booking", "cancel_booking"], "allow": None}


class ActionWordTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.m = SomniMemory.create(tmp.name, "s", "l", "a")
        self.m.set_phase("open")
        self.tool("get_booking", {"booking_id": "BK-1"}, {"booking_id": "BK-1", "refundable": True})
        self.tool("cancel_booking", {"booking_id": "BK-1", "reason": "customer request"}, {"status": "cancelled"})
        self.tool("get_booking", {"booking_id": "BK-2"}, {"booking_id": "BK-2", "refundable": False})
        self.m.set_phase("closed")

    def tool(self, name, args, result, ok=True):
        return self.m.record("tool_result", f"TOOL {name}({json.dumps(args)}) -> {json.dumps(result)}", tool_ok=ok)

    def dream(self, *ops, actions=ON, partial=False):
        return self.m.dream({"schema": 1, "operations": list(ops)}, actions=actions, partial=partial)

    def define(self, source=CANCEL, tests=TESTS):
        return self.dream({"op": "define_action", "source": source, "tests": tests})

    def run_word(self, name, params, results):
        """Drive a word the way the Pi extension does, with canned tool results."""
        words = self.m.load().action_words()
        history = []
        with A.ActionRuntime(words) as runtime:
            while True:
                out = A.step(runtime, words[name], params, history)
                if "result" in out:
                    return out["result"], [h["tool"] for h in history]
                history.append({**out["call"], "result": results[out["call"]["tool"]]})

    def test_define_replays_history_and_runs_step_by_step(self):
        dream = self.define()
        self.assertEqual(dream["actions"][0]["op"], "define")
        word = self.m.load().action_words()["cancel_if_refundable"]
        self.assertEqual(word["params"], {"booking_id": "string"})
        self.assertEqual(word["uses"], ["cancel_booking", "get_booking"])
        self.assertEqual(word["evidence"], ["t000001", "t000002", "t000003"])
        self.assertEqual(self.m.status()["action_words"], ["cancel_if_refundable"])
        result, calls = self.run_word("cancel_if_refundable", {"booking_id": "BK-9"},
                                      {"get_booking": {"refundable": True}, "cancel_booking": {"status": "cancelled"}})
        self.assertEqual((result, calls), ({"cancelled": True}, ["get_booking", "cancel_booking"]))
        result, calls = self.run_word("cancel_if_refundable", {"booking_id": "BK-9"},
                                      {"get_booking": {"refundable": False}})
        self.assertEqual(calls, ["get_booking"])
        self.assertFalse(result["cancelled"])

    def test_human_readable_file_is_rendered(self):
        self.define()
        text = (self.m.store / "actions" / "cancel_if_refundable.py").read_text()
        self.assertIn("# somni: calls cancel_booking, get_booking; evidence t000001, t000002, t000003", text)
        self.assertIn("# somni: test cancel_if_refundable(booking_id='BK-1') replays t000001 t000002", text)
        self.assertIn(A.normalize(CANCEL), text)
        self.assertEqual(A.source_of(text), A.normalize(CANCEL))

    def test_gate_rejects_unsupported_words(self):
        cases = {
            "the record shows": [{"params": {"booking_id": "BK-1"}, "refs": ["t000001", "t000003"]}],
            "never exercise cancel_booking": [TESTS[1]],
            "returned": [{**TESTS[0], "result": {"cancelled": False}}],
            "not a tool_result": [{"params": {"booking_id": "BK-1"}, "refs": ["t000009"]}],
            "parameter booking_id must be string": [{"params": {"booking_id": 1}, "refs": ["t000003"]}],
        }
        for reason, tests in cases.items():
            with self.subTest(reason), self.assertRaisesRegex(SomniError, reason):
                self.define(tests=tests)
        with self.assertRaisesRegex(SomniError, "disabled"):
            self.dream({"op": "define_action", "source": CANCEL, "tests": TESTS}, actions=None)
        with self.assertRaisesRegex(SomniError, "SOMNI_ACTION_TOOLS"):
            self.dream({"op": "define_action", "source": CANCEL, "tests": TESTS}, actions={**ON, "allow": ["get_booking"]})
        with self.assertRaisesRegex(SomniError, "session tool"):
            self.dream({"op": "define_action", "source": CANCEL, "tests": TESTS},
                       actions={**ON, "reserved": ["cancel_if_refundable"]})
        self.assertFalse(self.m.load().dreams)

    def test_syntax_policy(self):
        body = '    """Doc."""\n    x = rpc.get_booking(booking_id=b)\n'
        bad = {
            "a word file holds one def": "x = 1\n" + CANCEL,
            "only import a word file may have is `from rpc import replay` at the top$": "from os import path\n" + CANCEL,
            "defines exactly one word": CANCEL + "\ndef helper(x: int):\n    \"\"\"x\"\"\"\n    return rpc.get_booking(booking_id=x)\n",
            "need `from rpc import replay`": CANCEL + '\ndef test_a():\n    with replay("t000001"):\n        cancel_if_refundable(booking_id="BK-1")\n',
            "with dir\\(\\)/help\\(\\)": 'def w(b: str):\n' + body + '    return len(rpc.mcp)\n',
            "only import .* at the top$": 'def w(b: str):\n' + body + '    import os\n',
            # Date math needs no import; the error says so and names the line to delete.
            "date, datetime, timedelta, floor, ceil are already available .* delete line 1$":
                "from datetime import datetime, timedelta\n" + CANCEL,
            "already available .* not math.floor.* delete line 4$": 'def w(b: str):\n' + body + '    import math\n',
            "docstring": "def w(b: str):\n    return rpc.get_booking(booking_id=b)\n",
            "annotate": 'def w(b):\n' + body,
            "not available": 'def w(b: str):\n' + body + '    return open("/etc/passwd")\n',
            "only be used to call": 'def w(b: str):\n' + body + '    f = rpc.get_booking\n',
            "plain identifiers": 'def w(b: str):\n' + body + '    rpc._secret(b=1)\n',
            "keyword arguments or a single dict": 'def w(b: str):\n' + body + '    rpc.get_booking(b, x=1)\n',
            "Somni": 'def w(b: str):\n' + body + '    rpc.somni_note(text=b)\n',
            "rpc.mcp.SERVER.TOOL": 'def w(b: str):\n' + body + '    rpc.a.b(x=1)\n',
        }
        for reason, source in bad.items():
            with self.subTest(reason), self.assertRaisesRegex(A.ActionError, reason):
                A.parse(source)
        info = A.parse('def w(q: str, n: int):\n    """Search docs."""\n    return rpc.mcp.docs.search(query=q, limit=n)\n')
        self.assertEqual((info["uses"], info["params"]), (["mcp__docs__search"], {"q": "string", "n": "integer"}))

    def test_step_guards(self):
        self.define()
        word = self.m.load().action_words()["cancel_if_refundable"]
        with A.ActionRuntime({"cancel_if_refundable": word}) as runtime:
            forged = [{"tool": "get_booking", "args": {"booking_id": "OTHER"}, "result": {"refundable": True}}]
            with self.assertRaisesRegex(A.ActionError, "deterministically"):
                A.step(runtime, word, {"booking_id": "BK-1"}, forged)
            with self.assertRaisesRegex(A.ActionError, "takes parameters"):
                A.step(runtime, word, {}, [])
        spin = 'def spin(n: int):\n    """Spin."""\n    for i in range(n):\n        pass\n    return rpc.get_booking(booking_id="x")\n'
        with A.ActionRuntime({"spin": {"source": spin}}) as runtime:
            with self.assertRaisesRegex(A.ActionError, "CPU time"):
                A.step(runtime, {"name": "spin", "params": {"n": "integer"}, "uses": ["get_booking"]}, {"n": 10**10}, [])

    def test_words_compose_and_cycles_and_dependents_are_refused(self):
        self.define()
        self.m.set_phase("open")
        self.tool("cancel_if_refundable", {"booking_id": "BK-3"}, {"cancelled": True})
        self.m.set_phase("closed")
        outer = ('def cancel_all(first: str):\n    """Cancel one booking through the learned word."""\n'
                 '    return rpc.cancel_if_refundable(booking_id=first)\n')
        self.define(outer, [{"params": {"first": "BK-3"}, "refs": ["t000004"], "result": {"cancelled": True}}])
        cyclic = CANCEL.replace('return {"cancelled": result["status"] == "cancelled"}',
                                'return rpc.cancel_all(first=booking_id)')
        with self.assertRaisesRegex(SomniError, "call itself"):
            self.dream({"op": "revise_action", "source": cyclic})
        with self.assertRaisesRegex(SomniError, "retire cancel_all first"):
            self.dream({"op": "retire_action", "name": "cancel_if_refundable", "reason": "obsolete"})
        self.dream({"op": "retire_action", "name": "cancel_all", "reason": "obsolete"})
        self.assertEqual(sorted(self.m.load().action_words()), ["cancel_if_refundable"])
        self.assertFalse((self.m.store / "actions" / "cancel_all.py").exists())

    def test_human_edits_are_synced_as_a_human_pass(self):
        self.define()
        folder = self.m.store / "actions"
        path = folder / "cancel_if_refundable.py"
        path.write_text(path.read_text().replace('"customer request"', '"requested by customer"'))
        (folder / "lookup.py").write_text('def lookup(b: str):\n    """Fetch a booking."""\n'
                                          '    return rpc.get_booking(booking_id=b)\n')
        synced = self.m.sync_action_files()
        self.assertEqual(synced["author"], "human")
        events = {e["name"]: e for e in synced["actions"]}
        self.assertEqual(events["cancel_if_refundable"]["op"], "revise")
        self.assertEqual(len(events["cancel_if_refundable"]["dropped_tests"]), 1)  # its cancel call changed
        self.assertEqual(events["lookup"]["op"], "define")
        words = self.m.load().action_words()
        self.assertIn('"requested by customer"', words["cancel_if_refundable"]["source"])
        self.assertIsNone(self.m.sync_action_files())  # nothing changed since
        path.unlink()
        self.assertEqual(self.m.sync_action_files()["actions"][0]["op"], "retire")
        (folder / "lookup.py").write_text("def lookup(b: str):\n    return 1\n")  # no docstring, no rpc
        with self.assertRaisesRegex(SomniError, "docstring"):
            self.m.sync_action_files()
        self.assertEqual(sorted(self.m.load().action_words()), ["lookup"])

    def test_call_cap_is_configurable(self):
        source = ('def lookups(n: int):\n    """Look up n bookings."""\n'
                  '    return [rpc.get_booking(booking_id=str(i)) for i in range(n)]')
        word = {"name": "lookups", "params": {"n": "integer"}, "uses": ["get_booking"], "source": source}
        history = [{"tool": "get_booking", "args": {"booking_id": str(i)}, "result": {}} for i in range(16)]
        with A.ActionRuntime({"lookups": word}) as runtime:
            with self.assertRaisesRegex(A.ActionError, "exceeded 16 tool calls"):
                A.step(runtime, word, {"n": 20}, history[:16])
            self.assertEqual(A.step(runtime, word, {"n": 20}, history, max_calls=20)["call"]["args"],
                             {"booking_id": "16"})
            with self.assertRaisesRegex(A.ActionError, "max_calls"):
                A.step(runtime, word, {"n": 1}, [], max_calls=65)

    def test_words_seeded_before_the_first_session_are_adopted(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        folder = SomniMemory(tmp.name, "s").store / "actions"
        folder.mkdir(parents=True)
        (folder / "lookup.py").write_text('def lookup(b: str):\n    """Fetch a booking."""\n'
                                          '    return rpc.get_booking(booking_id=b)\n')
        memory = SomniMemory.create(tmp.name, "s", "l", "a")
        self.assertEqual(memory.sync_action_files()["author"], "human")
        self.assertEqual(sorted(memory.load().action_words()), ["lookup"])
        (folder / "other.py").write_text("x = 1\n")
        with self.assertRaisesRegex(SomniError, "already exists"):
            SomniMemory.create(tmp.name, "s", "l", "a")

    def test_truncated_or_failed_records_are_not_evidence(self):
        self.m.set_phase("open")
        self.m.record("tool_result", 'TOOL get_booking({"booking_id": "BK-4"}) -> {"x": 1 [body truncated: 9 UTF-8 bytes '
                      'sha256=00]', tool_ok=True)
        self.tool("get_booking", {"booking_id": "BK-5"}, {"refundable": False}, ok=False)
        self.m.set_phase("closed")
        for ref, reason in (("t000004", "truncated result"), ("t000005", "failed tool call")):
            with self.subTest(ref), self.assertRaisesRegex(SomniError, reason):
                self.define(tests=[TESTS[0], {"params": {"booking_id": "BK-4" if ref == "t000004" else "BK-5"},
                                              "refs": [ref]}])

    def test_recurring_sequences_are_mined_with_refs_that_pass_the_gate(self):
        self.m.set_phase("open")
        for booking in ("BK-3", "BK-4", "BK-5"):
            self.m.record("ordinary_observation", f"USER: cancel {booking}")
            self.tool("get_booking", {"booking_id": booking}, {"booking_id": booking, "refundable": True})
            self.m.record("agent_output", "It is refundable; cancelling.")
            self.tool("cancel_booking", {"booking_id": booking, "reason": "customer request"}, {"status": "cancelled"})
        self.m.record("ordinary_observation", "USER: cancel BK-6")
        self.tool("get_booking", {"booking_id": "BK-6"}, {"booking_id": "BK-6", "refundable": True})
        self.tool("cancel_booking", {"booking_id": "BK-6", "reason": "customer request"}, {"error": "down"}, ok=False)
        self.m.record("ordinary_observation", "USER: and BK-7")
        self.tool("get_booking", {"booking_id": "BK-7"}, {"booking_id": "BK-7", "refundable": True})
        self.tool("somni_recall", {"query": "x"}, [])
        self.tool("cancel_booking", {"booking_id": "BK-7", "reason": "customer request"}, {"status": "cancelled"})
        self.m.set_phase("closed")
        found = A.candidates(self.m.load().transcript)
        top = found[0]
        # t000001-2 (setup) plus three prompts; the failed and somni-interrupted runs do not count.
        self.assertEqual((top["tools"], top["count"]), (["get_booking", "cancel_booking"], 4))
        self.assertEqual(top["varying"], ["1.booking_id", "2.booking_id"])
        word = 'def cancel(booking_id: str):\n    """Cancel a refundable booking."""\n    rpc.get_booking(booking_id=booking_id)\n' \
               '    return rpc.cancel_booking(booking_id=booking_id, reason="customer request")'
        tests = [{"params": {"booking_id": self.m._records_by_id[refs[0]]["text"].split('"')[3]}, "refs": refs}
                 for refs in top["refs"]]
        self.assertEqual(self.define(word, tests)["actions"][0]["name"], "cancel")

    def test_a_word_that_gives_another_answer_than_the_user_got_is_refused(self):
        m = self.m
        m.set_phase("open")
        refs = []
        for day, said in (("Monday", "auth: 2 errors"), ("Tuesday", "- **auth**: 1")):
            m.record("ordinary_observation", f"USER: Errors on {day}?")
            refs.append(m.record("tool_result", f'TOOL grep({{"day":"{day}"}}) -> a\nb\n[2 matches]', tool_ok=True))
            m.record("agent_output", f"AGENT: {said}")
        m.record("ordinary_observation", "USER: thanks")
        m.record("agent_output", "AGENT: auth 7")
        m.set_phase("closed")
        source = 'def errors_on(day: str):\n    """Count errors."""\n    return {"auth": len(rpc.grep(day=day).splitlines())%s}'
        case = lambda n, day: {"params": {"day": day}, "refs": [refs[n]]}  # noqa: E731
        with self.assertRaisesRegex(SomniError, f"another answer than the user got \\(auth: 3 instead of 2, in the turn of {refs[0]}"):
            self.define(source % "", [case(0, "Monday")])
        own = "from rpc import replay\n\n" + source % "" + f'\n\ndef test_it():\n    with replay("{refs[0]}"):\n        assert errors_on(day="Monday")["auth"] == 3'
        with self.assertRaisesRegex(SomniError, "auth: 3 instead of 2"):
            self.define(own, [])  # its own test can't vouch for it
        self.define(source % " - 1", [case(1, "Tuesday"), case(0, "Monday")])  # right once: the agent was wrong the other time

    def test_an_occurrence_that_went_another_way_does_not_refuse_the_word(self):
        self.m.set_phase("open")
        other = self.tool("get_booking", {"booking_id": "BK-3", "verbose": True}, {"refundable": False})
        self.m.set_phase("closed")
        strange = {"params": {"booking_id": "BK-3"}, "refs": [other]}
        with self.assertRaisesRegex(SomniError, "one occurrence that the word reproduces is enough"):
            self.define(tests=[strange])
        with self.assertRaisesRegex(SomniError, "tests never exercise cancel_booking"):
            self.define(tests=[strange, TESTS[1]])
        [word] = self.define(tests=[strange, *TESTS])["actions"]
        self.assertEqual((word["tests"], word["evidence"]), (TESTS, ["t000001", "t000002", "t000003"]))
        self.assertEqual([d["test"] for d in word["dropped_tests"]], [strange])
        # A test that makes the right calls and returns something else still counts.
        with self.assertRaisesRegex(SomniError, "expected"):
            self.dream({"op": "revise_action", "source": CANCEL, "tests": [*TESTS, {**TESTS[1], "result": {"cancelled": True}}]})

    def test_a_word_may_fill_a_local_dict_or_list(self):
        source = 'def look_up(ids: list):\n    """Look up bookings."""\n    out, seen = {}, []\n    for one in ids:\n        out[one] = rpc.get_booking(booking_id=one)\n' \
                 '        seen.append(f"{one}!")\n    return {"by_id": {k: v["refundable"] for k, v in out.items()}, "seen": ",".join(seen)}'
        self.define(source, [{"params": {"ids": ["BK-1", "BK-2"]}, "refs": ["t000001", "t000003"], "result": {"by_id": {"BK-1": True, "BK-2": False}, "seen": "BK-1!,BK-2!"}}])
        for bad in ("rpc['x'] = 1", "date['x'] = 1", "out.x = 1", "len['x'] = 1"):
            with self.assertRaises(SomniError):
                self.define(source.replace("look_up", "bad_one").replace("out, seen = {}, []", "out, seen = {}, []\n    " + bad), [])

    def test_everything_a_request_took_is_shown_whole_with_what_was_asked(self):
        """A chore that looks in many places is one sequence, not pairs and sixes of its calls."""
        m = self.m
        m.set_phase("open")
        for day, places in (("Monday", 8), ("Tuesday", 8), ("Friday", 8)):
            m.record("ordinary_observation", f"USER: How many errors on {day}?")
            self.tool("somni_recall", {"query": "errors"}, {})
            for n in range(places):
                self.tool("grep", {"path": f"service-{n}/{day}.log"}, {"count": n})
        m.record("ordinary_observation", "USER: something else")
        m.set_phase("closed")
        [found] = [c for c in A.candidates(m.load().transcript) if "grep" in c["tools"]]
        self.assertEqual((found["tools"], found["count"], found["whole"]), (["grep"] * 8, 3, 3))
        self.assertEqual(found["asked"], ["How many errors on Monday?", "How many errors on Tuesday?", "How many errors on Friday?"])
        source = 'def errors_on(day: str):\n    """Count a day\'s errors in every service."""\n' \
                 '    return [rpc.grep(path="service-" + str(n) + "/" + day + ".log")["count"] for n in range(8)]'
        self.dream({"op": "define_action", "source": source, "tests": [{"params": {"day": "Monday"}, "refs": found["refs"][0]}]})
        # A request that a failed call interrupted isn't shown as everything it took.
        m.set_phase("open")
        for day in ("June", "July"):
            m.record("ordinary_observation", f"USER: Compare {day}.")
            self.tool("sum", {"of": day}, {"error": "busy"}, ok=False)
            for n in range(7):
                self.tool("sum", {"of": day, "n": n}, {})
        m.set_phase("closed")
        self.assertFalse([c for c in A.candidates(m.load().transcript) if "sum" in c["tools"] and c.get("whole")])

    def test_a_contributing_session_does_not_break_the_owners_runs(self):
        self.m.set_phase("open")
        sub = {"tags": ["contributor:sub-1"]}
        for booking in ("BK-3", "BK-4", "BK-5"):
            self.m.record("ordinary_observation", f"USER: cancel {booking}")
            self.tool("get_booking", {"booking_id": booking}, {"booking_id": booking, "refundable": True})
            # A sub-agent records into the same store between the owner's two calls.
            self.m.record("tool_result", f'TOOL lookup_fee({{"booking": "{booking}"}}) -> {{"fee": 5}}', tool_ok=True,
                          context=sub)
            self.tool("cancel_booking", {"booking_id": booking, "reason": "customer request"}, {"status": "cancelled"})
        self.m.set_phase("closed")
        top = A.candidates(self.m.load().transcript)[0]
        self.assertEqual((top["tools"], top["count"]), (["get_booking", "cancel_booking"], 4))  # setUp adds one

    def test_index_lists_registered_words_ranked_by_the_prompt(self):
        self.define()
        self.dream({"op": "define_action", "tests": [{"params": {"booking_id": "BK-2"}, "refs": ["t000003"]}],
                    "source": 'def check_booking(booking_id: str):\n    """Look up whether a booking is refundable."""\n'
                              '    return rpc.get_booking(booking_id=booking_id)["refundable"]'})
        memory = self.m.load()
        both = ["cancel_if_refundable", "check_booking"]
        index = memory.inject(4096, query="please cancel my booking", words=both)
        lines = [line for line in index.splitlines() if line.startswith("- word ")]
        self.assertEqual(lines[0], "- word `cancel_if_refundable(booking_id: str)`: Cancel a booking only when it is "
                                   "refundable, and report what happened. (not run yet; a tool; calls cancel_booking, "
                                   "get_booking; replays t000001..t000003)")
        self.assertTrue(lines[1].startswith("- word `check_booking(booking_id: str)`"))
        self.assertIn("You have 2 learned action words. When one fits the next step, call it instead of making its "
                      "tool calls one by one", index)
        # Only words this session registered are listed; none at all without the list.
        self.assertEqual(len([l for l in memory.inject(4096, words=["check_booking", "nope"]).splitlines()
                              if l.startswith("- word ")]), 1)
        self.assertNotIn("- word ", memory.inject(4096))
        self.assertNotIn("- word ", memory.inject(512, words=both))  # a quarter of a small index cannot fit one
        # Each line carries the word's recent run record, so the agent sees which words have worked.
        self.m.set_phase("open")
        self.tool("cancel_if_refundable", {"booking_id": "BK-1"}, {"cancelled": True})
        self.tool("cancel_if_refundable", {"booking_id": "BK-9"}, "stopped at call 1", ok=False)
        self.m.set_phase("closed")
        self.assertIn("(last 2 runs: 1 ok, 1 failed (latest failed); a tool;",
                      self.m.load().inject(4096, words=["cancel_if_refundable"]))
        self.m.set_phase("open")
        self.tool("cancel_if_refundable", {"booking_id": "BK-1"}, {"cancelled": True, "confirmed": True})
        self.tool("cancel_if_refundable", {"booking_id": "BK-1"}, {"cancelled": False, "confirmed": False})
        self.m.set_phase("closed")
        self.assertIn("(last 4 runs: 3 ok (1 confirmed, 1 unconfirmed), 1 failed (latest ok); a tool;",
                      self.m.load().inject(4096, words=["cancel_if_refundable"]))
        runs = self.m.action_workbench()["cancel_if_refundable"]["runs"]
        self.assertEqual([run["confirmed"] for run in runs], [False, True, None])
        # Words whose recent runs all succeeded are named first, confirmed effects ahead of plain successes.
        self.m.set_phase("open")
        for _ in range(3):
            self.tool("check_booking", {"booking_id": "BK-2"}, {"refundable": False, "confirmed": True})
        self.m.set_phase("closed")
        self.assertIn("You have 2 learned action words; most reliable: check_booking (3/3 confirmed). When one fits",
                      self.m.load().inject(4096, words=both))

    def test_parameters_bind_by_name_after_the_word_is_stored(self):
        source = ('def zeta_first(zeta: str, alpha: int):\n    """Look up a booking and echo a number."""\n'
                  '    rpc.get_booking(booking_id=zeta)\n    return alpha')
        self.dream({"op": "define_action", "source": source,
                    "tests": [{"params": {"zeta": "BK-1", "alpha": 3}, "refs": ["t000001"], "result": 3}]})
        words = SomniMemory(self.m.workspace, "s").load().action_words()  # from disk: params come back key-sorted
        self.assertEqual(list(words["zeta_first"]["params"]), ["alpha", "zeta"])
        result = {"booking_id": "BK-1", "refundable": True}
        with A.ActionRuntime(words) as runtime:
            for params in ({"zeta": "BK-9", "alpha": 7}, {"alpha": 7, "zeta": "BK-9"}):
                call = A.step(runtime, words["zeta_first"], params, [])["call"]
                self.assertEqual(call, {"tool": "get_booking", "args": {"booking_id": "BK-9"}})
                done = A.step(runtime, words["zeta_first"], params, [{**call, "result": result}])
                self.assertEqual(done, {"result": 7})
        # The rendered file and the index keep the declared order.
        self.assertIn("def zeta_first(zeta: str, alpha: int):", (self.m.store / "actions" / "zeta_first.py").read_text())
        self.assertIn("- word `zeta_first(zeta: str, alpha: int)`", self.m.load().inject(4096, words=["zeta_first"]))

    def test_self_tests_in_the_file_replay_records_and_assert_on_results(self):
        source = ("from rpc import replay\n\n" + CANCEL.strip() + """

def test_refundable_is_cancelled():
    with replay("t000001", "t000002"):
        result = cancel_if_refundable(booking_id="BK-1")
        assert result["cancelled"]

def test_other_booking_is_kept():
    with replay("t000003"):
        assert cancel_if_refundable(booking_id="BK-2") == {"cancelled": False, "reason": "not refundable"}
""")
        dream = self.dream({"op": "define_action", "source": source, "tests": []})
        word = self.m.load().action_words()["cancel_if_refundable"]
        self.assertEqual(word["selftests"], ["test_refundable_is_cancelled", "test_other_booking_is_kept"])
        self.assertEqual(word["evidence"], ["t000001", "t000002", "t000003"])
        self.assertIn("self-tests test_refundable_is_cancelled, test_other_booking_is_kept ran and passed",
                      (self.m.store / "actions" / "cancel_if_refundable.py").read_text())
        # The word still runs normally; the tests are not part of its runtime.
        self.assertEqual(self.run_word("cancel_if_refundable", {"booking_id": "BK-1"},
                                       {"get_booking": {"refundable": True}, "cancel_booking": {"status": "cancelled"}})[0],
                         {"cancelled": True})
        failing = {
            "assert result\\[.cancelled.\\] == False": ('assert result["cancelled"]', 'assert result["cancelled"] == False'),
            "at t000002 the word called cancel_booking": ('"t000001", "t000002"', '"t000001", "t000002"'),
            "more calls than replay\\(t000001\\)": ('with replay("t000001", "t000002"):', 'with replay("t000001"):'),
            "stopped after 1 call": ('with replay("t000003"):', 'with replay("t000003", "t000004"):'),
        }
        self.m.set_phase("open")
        self.tool("cancel_booking", {"booking_id": "BK-2", "reason": "other"}, {"status": "cancelled"})  # t000004
        self.m.set_phase("closed")
        for reason, (old, new) in failing.items():
            bad = source.replace(old, new).replace('"customer request"', '"customer request"')
            if "cancel_booking" in reason:
                bad = source.replace('"reason": "customer request"', '"reason": "changed"')
            with self.subTest(reason), self.assertRaisesRegex(SomniError, reason):
                self.dream({"op": "revise_action", "source": bad, "tests": []})

    def test_dir_and_help_list_tools_with_signatures(self):
        schema = {"type": "object", "properties": {"code": {"type": "string"},
                                                   "action": {"enum": ["press", "down", "up"]}, "hold_ms": {"type": "integer"}},
                  "required": ["code"]}
        self.assertEqual(A.signature("mcp__body__key", schema, "Press a key."),
                         'rpc.mcp.body.key(code: str, action?: "press"|"down"|"up", hold_ms?: int): Press a key.')
        space = A.namespace({"mcp__body__key": {"description": "Press a key.", "parameters": schema},
                             "mcp__body__look": {"description": "Turn.", "parameters": {}},
                             "get_booking": {"description": "Fetch.", "parameters": {}}})
        self.assertEqual(space["names"][""], ["get_booking", "mcp", "pi"])
        self.assertEqual(space["names"]["mcp.body"], ["key", "look"])
        self.assertIn("- rpc.mcp.body.key(code: str", A.inspect("rpc.mcp.body", space))
        source = ('def peek(b: str):\n    """List body tools, then fetch."""\n    names = dir(rpc.mcp.body)\n'
                  '    rpc.get_booking(booking_id=b)\n    return {"names": names, "help": help(rpc.mcp.body.key)}')
        word = A.parse(source)
        self.assertEqual(word["uses"], ["get_booking"])  # dir/help are not calls
        with A.ActionRuntime({"peek": word}) as runtime:
            out = A.step(runtime, {**word, "name": "peek"}, {"b": "BK-1"}, [], catalog=space)
            self.assertEqual(out["call"]["tool"], "get_booking")
            out = A.step(runtime, {**word, "name": "peek"}, {"b": "BK-1"},
                         [{**out["call"], "result": {}}], catalog=space)
        self.assertEqual(out["result"]["names"], ["key", "look"])
        self.assertTrue(out["result"]["help"].startswith("rpc.mcp.body.key(code: str"))

    def test_dependencies_are_shown_and_checked(self):
        self.define()
        caller = ('def cancel_twice(first: str, second: str):\n    """Cancel two bookings."""\n'
                  '    a = rpc.cancel_if_refundable(booking_id=first)\n    b = rpc.cancel_if_refundable(booking_id=second)\n'
                  '    return [a, b]')
        self.m.set_phase("open")
        self.tool("cancel_if_refundable", {"booking_id": "BK-1"}, {"cancelled": True})   # t000004
        self.tool("cancel_if_refundable", {"booking_id": "BK-2"}, {"cancelled": False})  # t000005
        self.m.set_phase("closed")
        self.dream({"op": "define_action", "source": caller,
                    "tests": [{"params": {"first": "BK-1", "second": "BK-2"}, "refs": ["t000004", "t000005"]}]})
        folder = self.m.store / "actions"
        self.assertIn("# somni: used by cancel_twice", (folder / "cancel_if_refundable.py").read_text().replace("uses words none; ", ""))
        self.assertIn("uses words cancel_if_refundable; used by none", (folder / "cancel_twice.py").read_text())
        self.assertIn("used by cancel_twice", self.m.load().inject(4096, words=["cancel_if_refundable"]))
        # A new caller with the wrong keyword arguments is rejected.
        with self.assertRaisesRegex(SomniError, r"calls cancel_if_refundable with \['id'\]"):
            self.dream({"op": "define_action", "tests": [{"params": {"x": "BK-1"}, "refs": ["t000004"]}],
                        "source": 'def bad(x: str):\n    """x"""\n    return rpc.cancel_if_refundable(id=x)'})
        # Changing the signature of a used word is allowed but reports the dependents it breaks.
        renamed = CANCEL.replace("booking_id: str", "ref: str").replace("booking_id=booking_id", "booking_id=ref") \
            .replace('{"booking_id": booking_id,', '{"booking_id": ref,')
        tests = [{"params": {"ref": "BK-1"}, "refs": ["t000001", "t000002"]}, {"params": {"ref": "BK-2"}, "refs": ["t000003"]}]
        dream = self.dream({"op": "revise_action", "source": renamed, "tests": tests})
        from somni.store import _dream_summary
        self.assertIn("cancel_twice", _dream_summary(dream)["broken_dependents"])
        self.assertNotIn("broken_dependents", self.m.load().action_words()["cancel_if_refundable"])

    def test_try_dry_runs_the_gate_and_workbench_shows_runs(self):
        from somni.store import _action_try
        out = _action_try(self.m.load(), {"source": CANCEL, "tests": TESTS})
        self.assertTrue(out["ok"], out)
        self.assertEqual(out["results"][0]["returned"], {"cancelled": True})
        self.assertFalse(self.m.load().action_words())  # nothing saved
        bad = _action_try(self.m, {"source": CANCEL, "tests": [{"params": {"booking_id": "BK-1"}, "refs": ["t000003"]}]})
        self.assertFalse(bad["ok"])
        self.assertIn("at t000003", bad["error"])
        self.assertIn("holds:", _action_try(self.m, {"inspect": "rpc"})["inspect"])
        self.define()
        self.m.set_phase("open")
        self.m.record("tool_result", 'TOOL cancel_if_refundable({"booking_id":"BK-9"}) -> cancel_if_refundable stopped at call 1', tool_ok=False)
        self.m.set_phase("closed")
        runs = self.m.load().action_workbench()["cancel_if_refundable"]["runs"]
        self.assertEqual((runs[0]["ok"], runs[0]["args"]), (False, {"booking_id": "BK-9"}))
        self.assertIn("stopped at call 1", runs[0]["result"])
        self.assertNotIn("calls", runs[0])

    def test_word_runs_carry_nested_call_timings(self):
        self.define()
        self.m.set_phase("open")
        timing = [{"tool": "get_booking", "ok": True, "start_ms": 0, "ms": 640},
                  {"tool": "cancel_booking", "ok": False, "start_ms": 655, "ms": 912}]
        self.m.record("tool_result", 'TOOL cancel_if_refundable({"booking_id":"BK-9"}) -> cancel_if_refundable stopped at call 2',
                      tool_ok=False, calls=timing)
        for bad in ([{"tool": "x", "ok": True, "start_ms": -1, "ms": 1}], [{"tool": "x", "ok": True, "ms": 1}],
                    [{"tool": "x", "ok": 1, "start_ms": 0, "ms": 1}], [{"tool": "x", "ok": True, "start_ms": 0, "ms": 1.5}],
                    [timing[0]] * 65, "fast"):
            with self.subTest(bad=str(bad)[:40]), self.assertRaisesRegex(SomniError, "call timing"):
                self.m.record("tool_result", "TOOL x({}) -> 1", calls=bad)
        with self.assertRaisesRegex(SomniError, "one tool result"):
            self.m.record("agent_output", "AGENT: hi", calls=timing)
        self.m.set_phase("closed")
        runs = SomniMemory(self.m.workspace, self.m.subject_id).load().action_workbench()["cancel_if_refundable"]["runs"]
        self.assertEqual(runs[0]["calls"], timing)  # survives a reload through the hash-chained log

    def test_status_counts_word_use_by_run_label(self):
        self.define()
        m = self.m
        m.set_phase("open")
        word = "cancel_if_refundable"
        timing = [{"tool": t, "ok": True, "start_ms": 0, "ms": 1} for t in ("get_booking", "cancel_booking")]
        one, two = {"run_label": "try 1"}, {"run_label": "try 2"}
        m.record("tool_result", 'TOOL get_booking({"booking_id":"BK-5"}) -> {"refundable":true}', tool_ok=True,
                 via_word=word, context=one)
        m.record("tool_result", 'TOOL cancel_booking({"booking_id":"BK-5"}) -> {"status":"cancelled"}', tool_ok=True,
                 via_word=word, context=one)
        m.record("tool_result", f'TOOL {word}({{"booking_id":"BK-5"}}) -> {{"cancelled":true,"confirmed":true}}',
                 tool_ok=True, calls=timing, context=one)
        m.record("tool_result", 'TOOL get_booking({"booking_id":"BK-6"}) -> {"refundable":false}', tool_ok=True, context=one)
        m.record("tool_result", f'TOOL {word}({{"booking_id":"BK-7"}}) -> {word} stopped at call 1', tool_ok=False, context=two)
        m.record("tool_result", f'TOOL {word}({{"booking_id":"BK-8"}}) -> {{"cancelled":true,"confirmed":false}}',
                 tool_ok=True, context=two)
        # A record from before via_word existed: the word's timing list marks the two calls before it as its own.
        m.record("tool_result", 'TOOL get_booking({"booking_id":"BK-9"}) -> {"refundable":true}', tool_ok=True)
        m.record("tool_result", 'TOOL cancel_booking({"booking_id":"BK-9"}) -> {"status":"cancelled"}', tool_ok=True)
        m.record("tool_result", f'TOOL {word}({{"booking_id":"BK-9"}}) -> {{"cancelled":true}}', tool_ok=True, calls=timing)
        m.record("tool_result", 'TOOL weather({}) -> {"sky":"clear"}', tool_ok=True)  # not wrapped by any word
        with self.assertRaisesRegex(SomniError, "via_word"):
            m.record("tool_result", "TOOL x({}) -> 1", via_word="Not A Word")
        m.set_phase("closed")
        use = SomniMemory(m.workspace, m.subject_id).load().status()["word_use"]
        self.assertEqual({k: use[k] for k in ("word_calls", "word_failed", "confirmed", "unconfirmed",
                                              "calls_made_by_words", "direct_calls_to_wrapped_tools", "word_share")},
                         {"word_calls": 4, "word_failed": 1, "confirmed": 1, "unconfirmed": 1, "calls_made_by_words": 4,
                          "direct_calls_to_wrapped_tools": 4, "word_share": 0.5})
        self.assertEqual(use["by_run_label"]["try 1"]["word_calls"], 1)
        self.assertEqual(use["by_run_label"]["try 1"]["calls_made_by_words"], 2)
        self.assertEqual(use["by_run_label"]["try 1"]["direct_calls_to_wrapped_tools"], 1)
        self.assertEqual({k: use["by_run_label"]["try 2"][k] for k in ("word_calls", "word_failed", "unconfirmed")},
                         {"word_calls": 2, "word_failed": 1, "unconfirmed": 1})
        fresh = SomniMemory.create(tempfile.mkdtemp(), "s", "l", "a")
        self.assertNotIn("word_use", fresh.status())  # a store without words reports nothing

    def test_a_word_is_not_retired_for_failures_of_older_code(self):
        from somni.store import SOMNI_VERSION
        self.define()
        m, word = self.m, "cancel_if_refundable"
        current = {"source": A.source_hash(m.load().action_words()[word]["source"]), "somni": SOMNI_VERSION}
        m.set_phase("open")
        unstamped = m.record("tool_result", f'TOOL {word}({{"booking_id":"BK-1"}}) -> {word} stopped at call 1', tool_ok=False)
        old_source = m.record("tool_result", f'TOOL {word}({{"booking_id":"BK-2"}}) -> {word} stopped at call 2', tool_ok=False,
                              word_stamp={**current, "source": "0" * 16})
        old_somni = m.record("tool_result", f'TOOL {word}({{"booking_id":"BK-3"}}) -> {{"cancelled":false,"confirmed":false}}',
                             tool_ok=True, word_stamp={**current, "somni": "0.0.1"})
        m.set_phase("closed")
        runs = {r["ref"]: r.get("stale") for r in m.load().word_runs([word], per_word=10)[word]}
        self.assertEqual(runs, {unstamped: "unstamped run (recorded before runs carried versions)",
                                old_source: "older source of this word", old_somni: "older Somni (0.0.1)"})
        retire = {"op": "retire_action", "name": word, "reason": "it keeps failing"}
        with self.assertRaisesRegex(SomniError, r"failed runs .* are all from older code"):
            self.dream(retire)
        with self.assertRaisesRegex(SomniError, rf"cites no failing run of its current source .*{old_source}: older source"):
            self.dream({**retire, "runs": [old_source, old_somni]})
        with self.assertRaisesRegex(SomniError, "t000002 is not a recorded run"):
            self.dream({**retire, "runs": ["t000002"]})
        self.assertIn(word, m.load().action_words())
        # A failure of the current version is grounds; an uncited retire records the runs it rests on.
        m.set_phase("open")
        fresh = m.record("tool_result", f'TOOL {word}({{"booking_id":"BK-4"}}) -> {word} stopped at call 1', tool_ok=False,
                         word_stamp=current)
        m.set_phase("closed")
        dream = self.dream(retire)
        self.assertEqual(dream["actions"][0], {"op": "retire", "name": word, "reason": "it keeps failing", "runs": [fresh]})

    def session(self, label, verdict, *calls):
        """One session: word runs recorded as the extension does, then a verdict from outside. Returns the runs' IDs."""
        self.m.set_phase("open")
        word = self.m.load().action_words()["cancel_if_refundable"]
        refs = [self.m.record_many([("tool_result", f'TOOL cancel_if_refundable({{"booking_id": "BK-1"}}) -> {json.dumps(result)}')], tool_ok=True,
                                   context={"run_label": label}, word_stamp={"source": A.source_hash(word["source"]), "somni": SOMNI_VERSION})[0]
                for result in calls]
        self.m.record_outcome("graded", by="grader", verdict=verdict, run_label=label)
        self.m.set_phase("closed")
        return refs

    def index(self):
        return self.m.load().inject(4096, words=["cancel_if_refundable"])

    def test_a_word_used_only_in_failed_sessions_is_not_recommended(self):
        self.define()
        self.session("one", "fail", {"cancelled": True}, {"cancelled": True})
        self.session("two", "fail", {"cancelled": True})
        self.assertIn("You have 1 learned action word. When", self.index())
        self.assertIn("(last 3 runs: 3 ok, 0 failed; 0 of 2 judged sessions that used this version passed, so check its effect yourself; a tool;", self.index())
        bench = self.m.action_workbench()["cancel_if_refundable"]
        self.assertEqual(bench["judged"], {"pass": 0, "fail": 2, "mixed": 0})
        self.assertEqual({run["judged"]["verdict"] for run in bench["runs"]}, {"fail"})
        # One session that passed is enough to name it again, with what is known about it.
        self.session("three", "pass", {"cancelled": True})
        self.assertIn("most reliable: cancel_if_refundable (4/4 without an error, effect not checked)", self.index())
        # What is known about a word survives a new description; new code starts with a clean record.
        self.dream({"op": "revise_action", "source": CANCEL.replace("report what happened", "say what happened")})
        self.assertIn("1 of 3 judged sessions that used this version passed", self.index())
        self.assertNotIn("stale", json.dumps(self.m.action_workbench()["cancel_if_refundable"]["runs"]))
        self.dream({"op": "revise_action", "source": CANCEL.replace("not refundable", "kept")})
        self.assertNotIn("judged", self.index())

    def test_a_dream_may_retire_a_word_for_the_sessions_it_failed_in(self):
        self.define()
        retire = {"op": "retire_action", "name": "cancel_if_refundable", "reason": "cancels nothing"}
        passed = self.session("one", "pass", {"cancelled": True})
        with self.assertRaisesRegex(SomniError, "nothing says it failed"):
            self.dream({**retire, "runs": passed})
        failed = self.session("two", "fail", {"cancelled": True})
        self.assertEqual(self.dream({**retire, "runs": failed})["actions"][0]["runs"], failed)

    def test_an_unused_copy_of_a_failing_word_can_be_retired_for_its_failures(self):
        self.define()
        failed = self.session("one", "fail", {"cancelled": True})
        verdict = self.m.load().verdicts()[failed[0]]["ref"]
        copy = "inspect_then_cancel"  # people may keep a copy; a dream may no longer make one
        self.m.sync_action_files()
        (self.m.store / "actions" / f"{copy}.py").write_text(CANCEL.replace("cancel_if_refundable", copy))
        self.m.sync_action_files()
        retire = {"op": "retire_action", "reason": "cancels nothing"}
        with self.assertRaisesRegex(SomniError, f"t000001 is not a recorded run of {copy}. Its failing runs are {failed[0]}: cite those"):
            self.dream({**retire, "name": copy, "runs": ["t000001"]})
        # Describing either of them more modestly is no new copy.
        modest = CANCEL.replace("Cancel a booking only when it is refundable, and report what happened", "Ask for a cancellation")
        self.dream({"op": "revise_action", "source": modest}, {"op": "revise_action", "source": modest.replace("cancel_if_refundable", copy), "tests": TESTS})
        # Naming the outcome that says it failed is naming the runs it judged; both words go in one pass.
        dream = self.dream({**retire, "name": "cancel_if_refundable", "runs": [verdict]}, {**retire, "name": copy, "runs": failed})
        self.assertEqual([(op["name"], op["runs"]) for op in dream["actions"]], [("cancel_if_refundable", failed), (copy, failed)])

    def test_what_nothing_speaks_for_is_said_beside_the_word(self):
        self.define()
        listed = lambda: self.m.load().word_doubts()  # noqa: E731
        self.assertEqual(listed(), {}, "nobody judged anything yet")
        self.session("one", "fail", {"cancelled": True})
        copy = "inspect_then_cancel"
        (self.m.store / "actions" / f"{copy}.py").write_text(CANCEL.replace("cancel_if_refundable", copy))
        self.m.sync_action_files()
        self.assertEqual(listed()["cancel_if_refundable"], f"was used in 1 session judged failed and none that passed (counting {copy}, the same code)")
        self.assertIn("counting cancel_if_refundable", listed()[copy], "an unused copy is no better")
        self.session("two", "pass", {"cancelled": True})
        self.assertEqual(listed(), {}, "a session that passed speaks for both")

    def test_a_word_taken_only_from_failed_sessions_is_doubted_until_one_passes(self):
        self.m.record_outcome("no", verdict="fail")
        self.define()
        doubt = self.m.load().word_doubts().get("cancel_if_refundable", "")
        self.assertIn("was taken from a session judged failed", doubt)
        self.session("one", "pass", {"cancelled": True})
        self.assertEqual(self.m.load().word_doubts(), {})

    def test_a_word_that_proved_itself_in_a_live_try_is_offered_before_its_first_use(self):
        checked = CANCEL.replace('{"cancelled": result["status"] == "cancelled"}', '{"confirmed": result["status"] == "cancelled"}')
        self.define(checked, [{k: v for k, v in case.items() if k != "result"} for case in TESTS])
        self.assertIn("(not run yet; a tool;", self.index(), "replaying somebody else's calls is no try")
        self.dream({"op": "retire_action", "name": "cancel_if_refundable", "reason": "start over"})
        self.m.set_phase("open")
        refs = [self.m.record_many([("tool_result", f"TOOL {tool}({json.dumps(args)}) -> {json.dumps(result)}")], tool_ok=True, via_word="cancel_if_refundable")[0]
                for tool, args, result in (("get_booking", {"booking_id": "BK-9"}, {"refundable": True}),
                                           ("cancel_booking", {"booking_id": "BK-9", "reason": "customer request"}, {"status": "cancelled"}))]
        self.m.set_phase("closed")
        self.define(checked, [{"params": {"booking_id": "BK-9"}, "refs": refs}])
        self.assertIn("You have 1 learned action word; new, and confirmed when it was tried for real: cancel_if_refundable. When", self.index())
        self.assertIn("(not used yet; confirmed its effect when it was tried for real; a tool;", self.index())
        self.session("one", None, {"confirmed": False})
        self.assertNotIn("tried for real", self.index(), "its use says more")

    def test_a_refused_word_change_says_what_would_do(self):
        with self.assertRaisesRegex(SomniError, "exactly source and tests; leave out gist"):
            self.dream({"op": "define_action", "source": CANCEL, "tests": TESTS, "salience": 1, "gist": "x"})
        self.define()
        revise = {"op": "revise_action", "source": CANCEL.replace("report what happened", "say what happened")}
        with self.assertRaisesRegex(SomniError, "source and optionally tests; leave out reason"):
            self.dream({**revise, "reason": "clearer"})
        with self.assertRaisesRegex(SomniError, "is named 'cancel_all', but its source defines cancel_if_refundable"):
            self.dream({**revise, "name": "cancel_all"})
        self.dream({**revise, "name": "cancel_if_refundable"})
        with self.assertRaisesRegex(SomniError, "leave runs out to retire it as redundant"):
            self.dream({"op": "retire_action", "name": "cancel_if_refundable", "reason": "unused", "runs": ["t000001"]})

    def test_a_word_that_says_it_had_no_effect_is_not_recommended(self):
        self.define()
        self.session("one", None, {"confirmed": False}, {"confirmed": False}, {"confirmed": True})
        self.assertNotIn("most reliable", self.index())

    def test_an_outcome_judges_only_its_own_run(self):
        one = self.m
        one.set_phase("open")
        use = lambda label=None: one.record_many([("tool_result", 'TOOL get_booking({"booking_id": "BK-1"}) -> {}')], tool_ok=True,  # noqa: E731
                                                 context={"run_label": label} if label else {})[0]
        said = lambda: one.record("ordinary_observation", "USER: next, please")  # noqa: E731
        said()
        early = use()
        said()
        late, a, b = use(), use("a"), use("b")
        fail, passed = one.record_outcome("no", verdict="fail"), one.record_outcome("yes", verdict="pass", run_label="a")
        verdicts = one.load().verdicts()
        self.assertEqual({ref: by["ref"] for ref, by in verdicts.items()}, {late: fail, a: passed}, "without a label, the last turn")
        self.assertFalse({early, b} & set(verdicts))
        second = one.record_outcome("on reflection, no", verdict="fail", run_label="a")
        self.assertEqual(one.load().verdicts()[a], {"ref": second, "verdict": "fail"})

    def test_the_same_word_under_another_name_is_refused(self):
        self.define()
        copy = CANCEL.replace("cancel_if_refundable", "inspect_then_cancel").replace("booking_id: str", "which: str").replace("booking_id=booking_id", "booking_id=which") \
            .replace('"booking_id": booking_id', '"booking_id": which').replace("Cancel a booking only when", "Look first, then cancel when")
        tests = [{**case, "params": {"which": case["params"]["booking_id"]}} for case in TESTS]
        with self.assertRaisesRegex(SomniError, "inspect_then_cancel does exactly what cancel_if_refundable does"):
            self.define(copy, tests)
        self.define(copy.replace('"not refundable"', '"kept"'), [{**t, "result": {"cancelled": True}} if "result" in t else t for t in tests])

    def test_sequences_from_failed_sessions_count_for_less(self):
        self.m.set_phase("open")
        for label, tools in (("bad", ("look", "jump")), ("bad", ("look", "jump")), ("good", ("look", "walk")), ("good", ("look", "walk"))):
            for tool in tools:
                self.m.record_many([("tool_result", f"TOOL {tool}({{}}) -> {{}}")], tool_ok=True, context={"run_label": label})
            self.m.record_many([("ordinary_observation", "USER: again")], context={"run_label": label})
        self.m.record_outcome("no", verdict="fail", run_label="bad")
        memory = self.m.load()
        found = A.candidates(memory.transcript, failed={ref for ref, by in memory.verdicts().items() if by["verdict"] == "fail"})
        self.assertEqual([(c["tools"], c.get("failed", 0)) for c in found[:2]], [(["look", "walk"], 0), (["look", "jump"], 2)])

    def test_a_word_without_failures_can_be_retired_as_redundant(self):
        self.define()
        dream = self.dream({"op": "retire_action", "name": "cancel_if_refundable", "reason": "superseded"})
        self.assertEqual(dream["actions"][0]["op"], "retire")

    # --- Learning isn't lost, and what doesn't work goes. ---

    CHECKED = CANCEL.replace('{"cancelled": result["status"] == "cancelled"}', '{"confirmed": result["status"] == "cancelled"}') \
        .replace('{"cancelled": False, "reason"', '{"reason"')
    BARE = [{k: v for k, v in case.items() if k != "result"} for case in TESTS]

    def test_a_word_known_to_work_is_not_dropped_as_redundant(self):
        self.define(self.CHECKED, self.BARE)
        other = self.CHECKED.replace("cancel_if_refundable", "cancel_and_say").replace('"not refundable"', '"kept"')
        self.define(other, self.BARE)
        worked = self.session("one", None, {"confirmed": True})[0]
        self.assertEqual(self.m.action_workbench()["cancel_if_refundable"]["proof"], [worked])
        retire = {"op": "retire_action", "name": "cancel_if_refundable"}
        with self.assertRaisesRegex(SomniError, f"known to work \\({worked}\\).*None of the others has worked yet, so keep it"):
            self.dream({**retire, "reason": "cancel_and_say covers it"})
        # The unproven one can go, and once the other has worked too, one of them can: but not each for the other.
        self.m.set_phase("open")
        self.m.record_many([("tool_result", 'TOOL cancel_and_say({"booking_id": "BK-1"}) -> {"confirmed": true}')], tool_ok=True,
                           word_stamp={"source": A.source_hash(self.m.load().action_words()["cancel_and_say"]["source"]), "somni": SOMNI_VERSION})
        self.m.set_phase("closed")
        with self.assertRaisesRegex(SomniError, "Name that word in reason; these have worked: cancel_and_say"):
            self.dream({**retire, "reason": "a duplicate"})
        with self.assertRaisesRegex(SomniError, "cancel_and_say is known to work"):
            self.dream({**retire, "reason": "cancel_and_say covers it"},
                       {"op": "retire_action", "name": "cancel_and_say", "reason": "cancel_if_refundable covers it"})
        self.dream({**retire, "reason": "cancel_and_say covers it"})
        self.assertEqual(list(self.m.load().action_words()), ["cancel_and_say"])
        self.assertEqual(self.m.dropped_words(), [], "it didn't fail")

    def test_a_word_goes_for_failures_since_it_last_worked(self):
        self.define()
        retire = {"op": "retire_action", "name": "cancel_if_refundable", "reason": "cancels nothing"}
        failed = self.session("one", "fail", {"cancelled": True})
        worked = self.session("two", "pass", {"cancelled": True})
        with self.assertRaisesRegex(SomniError, f"has worked since those failures \\({worked[0]}\\)"):
            self.dream({**retire, "runs": failed})
        self.session("three", "fail", {"cancelled": True})
        self.dream(retire)
        self.assertEqual(self.m.load().action_words(), {})

    def test_a_run_in_a_failed_session_proves_nothing(self):
        self.define(self.CHECKED, self.BARE)
        self.session("one", "fail", {"confirmed": True})
        self.session("two", "pass", {"confirmed": False})
        self.assertNotIn("proof", self.m.action_workbench()["cancel_if_refundable"])

    def test_dreams_see_the_version_that_worked(self):
        self.define()
        self.session("one", "pass", {"cancelled": True})
        self.dream({"op": "revise_action", "source": CANCEL.replace("report what happened", "say so")})
        self.assertNotIn("worked_before", self.m.action_workbench()["cancel_if_refundable"], "the same code")
        self.dream({"op": "revise_action", "source": CANCEL.replace('"not refundable"', '"kept"').replace("report what happened", "say so"), "tests": self.BARE})
        bench = self.m.action_workbench()["cancel_if_refundable"]
        self.assertNotIn("proof", bench)
        self.assertIn('"not refundable"', bench["worked_before"]["source"])

    def test_what_was_dropped_is_remembered_and_does_not_come_back(self):
        self.define()
        self.session("one", "fail", {"cancelled": True})
        copy = CANCEL.replace("cancel_if_refundable", "look_then_cancel")
        drop = {"op": "retire_action", "name": "cancel_if_refundable", "reason": "it asks, but nothing is cancelled."}
        define = {"op": "define_action", "source": copy, "tests": TESTS}
        with self.assertRaisesRegex(SomniError, "does exactly what cancel_if_refundable did, which was dropped"):
            self.dream(drop, define)  # not in the same pass either
        self.dream(drop)
        self.assertEqual([(w["name"], w["reason"], w["by_user"]) for w in self.m.dropped_words()],
                         [("cancel_if_refundable", "it asks, but nothing is cancelled.", False)])
        with self.assertRaisesRegex(SomniError, "which was dropped: it asks, but nothing is cancelled. Find steps that do"):
            self.dream(define)
        # A person may bring it back, and then it is an ordinary word again.
        (self.m.store / "actions" / "look_then_cancel.py").write_text(copy)
        self.m.sync_action_files()
        self.assertEqual(self.m.load().dropped_words(), [])
        self.dream({"op": "revise_action", "source": copy.replace("report what happened", "say so"), "tests": TESTS})

    def test_a_dream_does_not_bring_back_what_the_user_deleted(self):
        self.define()
        (self.m.store / "actions" / "cancel_if_refundable.py").unlink()
        self.m.sync_action_files()
        self.assertTrue(self.m.load().dropped_words()[0]["by_user"])
        with self.assertRaisesRegex(SomniError, "the user deleted that one. Leave it out"):
            self.define()

    def test_a_word_whose_tests_all_say_it_had_no_effect_is_refused(self):
        denied = CANCEL.replace('{"cancelled": result["status"] == "cancelled"}', '{"confirmed": result["status"] == "gone"}')
        with self.assertRaisesRegex(SomniError, "every test of cancel_if_refundable returns confirmed: false"):
            self.define(denied, self.BARE[:1])
        self.define(denied, self.BARE)  # one of these stops early and claims nothing

    def test_the_proof_that_a_word_works_is_not_forgotten(self):
        self.define(self.CHECKED, self.BARE)
        early = self.session("one", None, {"confirmed": True})[0]
        last = self.session("two", "pass", {"confirmed": True})[0]
        failed = self.session("three", "fail", {"confirmed": True})[0]
        protected = self.m.load()._forget_protected()
        self.assertIn(last, protected)
        self.assertFalse({early, failed} & protected, "the latest will do")


if __name__ == "__main__":
    unittest.main()
