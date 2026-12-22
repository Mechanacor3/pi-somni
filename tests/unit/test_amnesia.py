#!/usr/bin/env python3
"""Amnesia: what the user erases is gone from every file, and no hash that is left can confirm a guess at it."""
import base64
import json
import os
import pathlib
import pty
import re
import select
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from somni import amnesia as A  # noqa: E402
from tests.unit.support import patched  # noqa: E402
from somni import merge as M  # noqa: E402
from somni import snapshot as N  # noqa: E402
from somni import store as S  # noqa: E402
from somni.store import SomniMemory  # noqa: E402
from tests.unit.test_merge import add, learn, say  # noqa: E402

PNG = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg==")
DAY = "2026-01-05T09:00:00Z"


def files(store):
    return {p.relative_to(store).as_posix(): p.read_bytes() for p in sorted(store.rglob("*")) if p.is_file()}


def holding(store, text):
    return [name for name, data in files(store).items() if text.encode().lower() in data.lower() or text.lower() in name.lower()]


class AmnesiaTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = pathlib.Path(tmp.name)
        patcher = mock.patch.dict(os.environ, {"SOMNI_NOW": DAY, "TZ": "UTC"})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.memory = self.make("a")

    def make(self, name, subject="pi"):
        (self.root / name).mkdir()
        return SomniMemory.create(self.root / name, subject, "l", name)

    def open(self, name="a"):
        return SomniMemory(self.root / name, "pi").load()

    def everywhere(self, skip=True):
        """One store with "zanzibar" in every kind of entry, and things around it that must survive."""
        m = self.memory
        say(m, "tests run with make check", "I'm going to Zanzibar in May", "deploys go out from main", "my sister's flat is blue")
        learn(m, add("Tests run with make check.", "t000001", "make check"),
              {**add("The user goes to Zanzibar in May.", "t000002", "Zanzibar in May"), "gist": "Zanzibar, May"},
              add("Deploys go out from main.", "t000003", "from main"),
              {**add("A trip and a deploy rule.", "t000003", "from main"),
               "evidence": [{"ref": "t000002", "quote": "going to Zanzibar"}, {"ref": "t000003", "quote": "from main"}]},
              add("The sister's flat is blue.", "t000004", "flat is blue"))
        learn(m, {"op": "merge", "claim_ids": ["n000003", "n000004"], "text": "Deploys go out from main, and a trip is planned.", "status": "verified", "salience": 3},
              {"op": "retract", "claim_id": "n000005", "reason": "only mattered for Zanzibar", "evidence": [{"ref": "t000002", "quote": "Zanzibar"}]},
              {"op": "page", "slug": "trips/zanzibar", "title": "Trip", "body": "In May [n000002]", "claims": ["n000002"]},
              {"op": "page", "slug": "work", "title": "Work", "body": "Old: before zanzibar [n000001]", "claims": ["n000001"]})
        learn(m, {"op": "page", "slug": "work", "title": "Work", "body": "make check [n000001]. See [[trips/zanzibar|the trip]].", "claims": ["n000001"]},
              *([{"op": "skip", "ref": "t000002", "kind": "health"}] if skip else []))
        m.write_journal("2026-01-05", "- Planned Zanzibar [t000002]")
        m.set_phase("open")
        m.record("tool_result", "TOOL screenshot -> the Zanzibar ticket", images=[{"mimeType": "image/png", "data": base64.b64encode(PNG).decode()}])
        m.set_phase("closed")
        (m.store / "dream-failures.jsonl").write_text('{"detail": "zanzibar"}\n')
        (m.store / "dream-cache.json").write_text('{"text": "zanzibar"}')
        return m.load()

    def erase_found(self, memory, query, keep=()):
        found = A.find(memory, query)
        A.erase(memory, [row["id"] for group in ("says", "built") for row in found[group] if row["id"] not in keep])
        return found

    def test_nothing_is_left_in_any_file_and_no_hash_can_confirm_a_guess(self):
        for sealed in (False, True):
            with self.subTest(sealed=sealed):
                if sealed:
                    self.memory = self.make("sealed")
                m = self.everywhere()
                if sealed:
                    with m._locked():
                        for name in S.SEGMENTED_LOGS:
                            m._seal(name)
                    say(m, "and one message after the seal")
                    m.load()
                self.assertGreater(len(holding(m.store, "zanzibar")), 6)
                old = set()  # every hash made from the erased message: its own, and all that follow it in a chain
                for log, first in ((m.transcript, 2), (m.note_log, 2), (m.dreams, 1), (m.wiki_log, 1), (m.journal_log, 1)):
                    old |= {S._record_hash(e) for e in log if e["seq"] >= first}
                old |= {c["provenance_sha256"] for c in m.claims.values() if "provenance_sha256" in c}
                old |= {d["sha256"] for r in m.transcript for d in r.get("images", ())}
                self.erase_found(m, "zanzibar")
                m = SomniMemory(m.workspace, "pi").load()
                self.assertEqual(holding(m.store, "zanzibar"), [])
                left = set(re.findall(r"[0-9a-f]{64}", "\n".join([*files(m.store), *(d.decode("utf-8", "ignore") for d in files(m.store).values())])))
                self.assertEqual(left & old, set())
                self.assertFalse((m.store / S.AMNESIA_READY).exists() or (m.store / A.STAGE).exists())

    def test_what_was_not_erased_is_still_there_and_the_memory_goes_on(self):
        m = self.everywhere()
        self.erase_found(m, "zanzibar", keep=["page:work"])  # its link names the other page
        self.assertEqual(holding(m.store, "zanzibar"), [], "nor in an older version of a page that stays")
        m = self.open()
        self.assertEqual(m.claims["n000001"]["text"], "Tests run with make check.")
        self.assertEqual((m.claims["n000001"]["state"], m.claims["n000001"]["status"]), ("active", "verified"))
        self.assertEqual(m.claims["n000002"]["state"], "retracted")
        self.assertIn("make check [n000001]. See (erased page).", m.pages["work"]["body"])
        self.assertNotIn("skipped", m.dreams[2], "nor what kind of thing it was")
        self.assertNotIn("erased by", m.inject(query="trip in May"))
        said = say(m, "deploys now need a sign-off")
        learn(m, add("Deploys need a sign-off.", said[0], "need a sign-off"))
        self.assertIn("Deploys need a sign-off.", [c["text"] for c in self.open().claims.values()])
        self.erase_found(m, "sign-off")  # and again
        self.assertEqual(holding(m.store, "sign-off"), [])
        self.assertEqual(self.open().claims["n000001"]["status"], "verified")

    def test_a_memory_the_user_keeps_loses_the_quote_and_is_checked_again(self):
        m = self.everywhere()
        A.erase(m, ["t000002", "n000002"])
        kept = self.open().claims["n000004"]
        self.assertEqual(kept["evidence"], [{"ref": "t000002"}, {"ref": "t000003", "quote": "from main"}])
        self.assertEqual((kept["status"], kept["check"]), ("uncertain", {"verdict": "not_checked"}))
        self.assertEqual(self.open().claims["n000005"]["retraction_reason"], "the reason rested on something you erased")

    def test_the_groups(self):
        m = self.everywhere()
        found = A.find(m, "zanzibar")
        ids = {group: [row["id"] for row in found[group]] for group in A.GROUPS}
        self.assertIn("t000002", ids["says"])
        self.assertIn("n000005", ids["says"], "its retraction's reason says it")
        self.assertIn("n000006", ids["built"], "merged from a claim that quotes it")
        self.assertNotIn("t000001", sum(ids.values(), []))
        by_day = A.find(m, since="2026-01-05", until="2026-01-05")
        self.assertEqual([r["id"] for r in by_day["says"] if r["id"][0] == "t"], [f"t00000{n}" for n in range(1, 6)])
        self.assertEqual(A.find(m, since="2026-01-06")["says"], [])
        named = A.find(m, "n000003")
        self.assertEqual([r["id"] for r in named["says"]], ["n000003", "t000003"], "a claim, and the message it comes from")
        with self.assertRaises(A.AmnesiaError):
            A.find(m, "n000099")

    def test_only_whole_words_are_ticked(self):
        say(self.memory, "seat 2 in May", "maybe seat 3", "the Mayor's allergies", "an allergy")
        ids = lambda query, group: [r["id"] for r in A.find(self.memory, query)[group]]  # noqa: E731
        self.assertEqual((ids("may", "says"), ids("may", "might")), (["t000001"], ["t000002", "t000003"]))
        self.assertEqual((ids("seat 2", "says"), ids("seat 2", "might")), (["t000001"], ["t000002"]))
        self.assertEqual(ids("allergies", "says"), ["t000003", "t000004"])

    def test_an_interruption_leaves_the_old_memory_or_the_new_one(self):
        self.everywhere()
        base = self.root / "base.tar.gz"
        N.snapshot(self.memory, base)
        real, outcomes = os.replace, set()
        for stop in range(40):
            place = self.root / f"crash{stop}"
            N.restore(base, place, SomniMemory)
            memory, calls = SomniMemory(place, "pi").load(), 0

            def replace(*args):
                nonlocal calls
                calls += 1
                if calls > stop:
                    raise KeyboardInterrupt
                return real(*args)
            nodes = [r["id"] for group in ("says", "built") for r in A.find(memory, "zanzibar")[group]]
            try:
                with mock.patch("os.replace", replace):
                    A.erase(memory, nodes)
            except KeyboardInterrupt:
                pass
            after = SomniMemory(place, "pi").load()
            erased = S._is_erased(after.claims["n000002"])
            outcomes.add(erased)
            if erased:
                self.assertEqual(holding(after.store, "zanzibar"), [], f"stopped at step {stop}")
            else:
                self.assertEqual(after.claims["n000002"]["text"], "The user goes to Zanzibar in May.")
            if calls <= stop:
                break
        self.assertEqual(outcomes, {True, False})

    def test_reopening_finishes_removing_images_and_vectors_after_an_interruption(self):
        m = self.everywhere()
        path = m._image_path(m.transcript[-1]["images"][0])
        cache = m.workspace / "embeddings.sqlite"
        cache.write_bytes(b"old search data")
        with mock.patch.dict(os.environ, {"SOMNI_EMBEDDINGS_URL": ""}):
            with mock.patch.object(A, "finish", side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
                A.erase(m, ["t000005"])
            reopened = SomniMemory(m.workspace, "pi", scheduled_verification=True).load()
            self.assertTrue(S._is_erased(reopened.transcript[-1]))
        self.assertFalse(path.exists())
        self.assertFalse(cache.exists())

    def test_a_failed_vector_cleanup_leaves_the_original_available_for_retry(self):
        say(self.memory, "a record to erase")
        cache = self.memory.workspace / "embeddings.sqlite"
        cache.write_bytes(b"invalid sqlite file")
        with mock.patch.dict(os.environ, {"SOMNI_EMBEDDINGS_URL": "unused", "SOMNI_EMBEDDINGS_CACHE": ""}):
            with self.assertRaisesRegex(OSError, "cannot remove search vectors"):
                A.erase(self.memory, ["t000001"])
        self.assertEqual(self.open().transcript[0]["text"], "USER: a record to erase")
        self.assertFalse((self.memory.store / A.STAGE).exists())

    def test_a_picture_still_in_use_survives(self):
        m = self.everywhere()
        path = m._image_path(m.transcript[-1]["images"][0])
        m.set_phase("open")
        m.record("tool_result", "another screenshot", images=[{"mimeType": "image/png", "data": base64.b64encode(PNG).decode()}])
        m.set_phase("closed")
        A.erase(m, ["t000005"])
        self.assertEqual(path.read_bytes(), PNG)

    def test_an_old_message_without_a_salt_can_not_be_guessed_either(self):
        with patched("_salt", dict):  # as before 0.12
            m = self.everywhere(skip=False)
            guess = S._record_hash(m.transcript[1])
            self.assertTrue(holding(m.store, guess))
        self.erase_found(m, "zanzibar")
        self.assertEqual(holding(m.store, guess), [])

    def test_an_action_word_goes_or_stays_without_the_tests_that_replay_it(self):
        from tests.unit.test_actions import CANCEL, ON, TESTS
        m = self.memory
        m.set_phase("open")
        for text in ('get_booking({"booking_id": "BK-1"}) -> {"booking_id": "BK-1", "refundable": true}',
                     'cancel_booking({"booking_id": "BK-1", "reason": "customer request"}) -> {"status": "cancelled"}',
                     'get_booking({"booking_id": "BK-2"}) -> {"booking_id": "BK-2", "refundable": false}'):
            m.record("tool_result", f"TOOL {text}", tool_ok=True)
        m.set_phase("closed")
        m.dream({"schema": 1, "operations": [{"op": "define_action", "source": CANCEL, "tests": TESTS}]}, actions=ON)
        self.assertEqual([r["id"] for r in A.find(m, "BK-2")["says"]], ["t000003", "word:cancel_if_refundable"])
        A.erase(m, ["t000003"])
        word = self.open().action_words()["cancel_if_refundable"]
        self.assertEqual((len(word["tests"]), word["evidence"]), (1, ["t000001", "t000002"]))
        self.assertEqual(holding(m.store, "BK-2"), [])
        A.erase(m, ["word:cancel_if_refundable"])
        self.assertEqual(self.open().action_words(), {})
        self.assertEqual(holding(m.store, "cancel_if_refundable"), [])

    def test_search_vectors_go_even_when_search_by_meaning_is_off(self):
        say(self.memory, "I'm going to Zanzibar")
        cache = self.root / "a" / "embeddings.sqlite"
        cache.write_bytes(b"keyed by a hash of the text")
        with mock.patch.dict(os.environ, {"SOMNI_EMBEDDINGS_URL": ""}):
            A.erase(self.memory, ["t000001"])
        self.assertFalse(cache.exists())

    # --- Other copies ---

    def fork(self):
        say(self.memory, "deploys go out from main", "I'm going to Zanzibar in May")
        learn(self.memory, add("Deploys go out from main.", "t000001", "from main"), add("The user goes to Zanzibar.", "t000002", "Zanzibar"))
        N.snapshot(self.memory, self.root / "fork.tar.gz")
        N.restore(self.root / "fork.tar.gz", self.root / "b", SomniMemory)
        return self.open("b")

    def merge(self, into, source, **options):
        return M.merge(self.root / into, "pi", self.root / source, label=source, **options)

    def test_same_second_different_messages_and_claims_are_not_the_same_entry(self):
        b = self.fork()
        for m, word in ((self.memory, "agate"), (b, "jasper")):
            ref, = say(m, word)
            learn(m, add(word, ref, word))
        self.erase_found(b, "jasper")
        preview = self.merge("a", "b", dry_run=True)
        self.assertEqual(preview["base"], {"records": 2, "note_events": 2})
        self.assertNotIn("erased", preview)
        self.merge("a", "b")
        a = self.open()
        self.assertEqual(a.transcript[2]["text"], "USER: agate")
        self.assertEqual(a.claims["n000003"]["text"], "agate")
        self.assertEqual(a.claims["n000003"]["state"], "active")

    def test_separate_imports_at_the_same_time_keep_their_own_erasure_history(self):
        b = self.fork()
        N.restore(self.root / "fork.tar.gz", self.root / "c", SomniMemory)
        say(self.memory, "only local")
        for m, word in ((b, "agate"), (self.open("c"), "jasper")):
            ref, = say(m, word)
            learn(m, add(word, ref, word))
        self.merge("a", "b")
        self.merge("a", "c")
        self.erase_found(self.open("c"), "jasper")
        self.merge("a", "c")
        a = self.open()
        self.assertEqual(a.transcript[3]["text"], "USER: agate")
        self.assertTrue(S._is_erased(a.transcript[4]))
        self.assertEqual(a.claims["n000003"]["text"], "agate")
        self.assertTrue(S._is_erased(a.claims["n000004"]))
        self.assertEqual(self.merge("a", "b")["result"], "up to date")

    def test_erasing_the_first_import_in_its_source_also_erases_its_claim_here(self):
        b = self.fork()
        say(self.memory, "only local")
        ref, = say(b, "jasper")
        learn(b, add("jasper", ref, "jasper"))
        self.merge("a", "b")
        self.erase_found(b, "jasper")
        self.merge("a", "b", forgetting="conflict")
        a = self.open()
        self.assertTrue(S._is_erased(a.transcript[3]))
        self.assertTrue(S._is_erased(a.claims["n000003"]))
        self.assertEqual(self.merge("a", "b")["result"], "up to date")

    def test_explicit_erasure_wins_even_when_ordinary_forgetting_would_conflict(self):
        b = self.fork()
        self.erase_found(b, "Zanzibar")
        self.merge("a", "b", forgetting="conflict")
        self.assertEqual(holding(self.open().store, "Zanzibar"), [])

    def test_a_privacy_stub_wins_over_a_short_message_on_merge(self):
        b = self.fork()
        say(self.memory, "only local")
        learn(b, {"op": "skip", "kind": "health", "ref": "t000002"}, now="2026-03-03T09:00:00Z")
        self.assertTrue(b._is_blank(b.load().transcript[1]))
        self.merge("a", "b")
        record = self.open().transcript[1]
        self.assertTrue(b._is_blank(record))
        self.assertNotIn("in May", record["text"])
        self.assertIn("Zanzibar", record["text"])  # a quote still needed by n000002

    def test_another_copy_can_not_bring_it_back(self):
        b = self.fork()
        said = say(b, "the hotel is booked", "staging is called heron", now="2026-01-06T09:00:00Z")
        learn(b, {"op": "update", "claim_id": "n000002", "text": "The user goes to Zanzibar, hotel booked.", "status": "uncertain",
                  "evidence": [{"ref": "t000002"}, {"ref": said[0]}]}, add("Staging is called heron.", said[1], "heron"),
              add("Pack for Zanzibar.", "t000002", "Zanzibar"), now="2026-01-06T10:00:00Z")
        self.erase_found(self.memory, "zanzibar")
        for forgetting in ("keep", "wins"):
            report = self.merge("a", "b", forgetting=forgetting)
            a = self.open()
            self.assertEqual(holding(a.store, "zanzibar"), [], forgetting)
            self.assertIn("Staging is called heron.", [c["text"] for c in a.claims.values()])
        self.assertEqual(report["result"], "up to date")
        self.assertEqual(len(a.transcript), 4, "the shared messages weren't copied in again")

    def test_erasing_reaches_a_copy_when_it_is_merged_there(self):
        b = self.fork()
        said = say(b, "staging is called heron")
        learn(b, add("Staging is called heron.", said[0], "heron"), add("Pack for Zanzibar.", "t000002", "Zanzibar"))
        self.erase_found(self.memory, "zanzibar")
        preview = self.merge("b", "a", dry_run=True)["erased"]
        self.assertEqual(preview["count"], 3)
        self.assertEqual(preview["ids"], ["n000002", "n000004", "t000002"])
        self.assertTrue(holding(b.store, "zanzibar"))
        self.merge("b", "a")
        b = self.open("b")
        self.assertEqual(holding(b.store, "zanzibar"), [])
        self.assertEqual([c["text"] for c in b.claims.values() if c["state"] == "active"],
                         ["Deploys go out from main.", "Staging is called heron."])
        self.assertEqual(self.merge("b", "a")["result"], "up to date")

    def test_merging_a_fork_again_after_either_side_erased_something_copies_nothing_twice(self):
        b = self.fork()
        say(self.memory, "a message only here")
        said = say(b, "staging is called heron", "lunch with Quentin", now="2026-01-06T09:00:00Z")
        learn(b, add("Staging is called heron.", said[0], "heron"), add("Lunch with Quentin.", said[1], "Quentin"), now="2026-01-06T10:00:00Z")
        self.merge("a", "b")
        count = len(self.open().transcript)
        self.erase_found(self.open(), "quentin")
        self.merge("a", "b")
        self.assertEqual(holding(self.memory.store, "quentin"), [])
        self.assertEqual(len(self.open().transcript), count)
        self.erase_found(b.load(), "heron")
        self.merge("a", "b")
        self.assertEqual(holding(self.memory.store, "heron"), [], "erased there, so also from the copy merged in here")
        self.assertEqual(len(self.open().transcript), count)

    def test_the_personal_copy_goes_too(self):
        (self.root / "home").mkdir()
        personal = S._open_personal(self.root / "home")
        say(self.memory, "tests run with make check", "I'm going to Zanzibar in May", "I prefer short answers")
        S._dream_layered(self.memory, personal, {"schema": 1, "operations": [
            {**add("The user goes to Zanzibar.", "t000002", "Zanzibar"), "scope": "personal"},
            {**add("The user prefers short answers.", "t000003", "short answers"), "scope": "personal"}]})
        old = {S._record_hash(r) for r in self.memory.load().transcript[1:]}
        answers = iter(["done", "ERASE"])
        shown = []
        self.assertEqual(A.converse(self.memory, personal, "t000002", ask=lambda _: next(answers), say=shown.append), 3)
        self.assertIn("p:n000001", "\n".join(shown))
        for memory in (self.memory, personal):
            self.assertEqual(holding(memory.store, "zanzibar"), [])
            self.assertEqual([h for h in old if holding(memory.store, h)], [])
        before = len(personal.load().transcript)
        S._dream_layered(self.memory, personal, {"schema": 1, "operations": [
            {**add("Short answers, please.", "t000003", "short answers"), "scope": "personal"}]})
        self.assertEqual(len(personal.load().transcript), before, "a record copied before is still recognised")

    # --- The terminal ---

    def test_the_user_ticks_what_goes(self):
        m = self.everywhere()
        found = A.find(m, "zanzibar")
        rows = [row["id"] for group in A.GROUPS for row in found[group]]
        ticked = len(found["says"]) + len(found["built"])
        shown = []
        answers = iter(["what?", "show 1", "1-2", "99", "done"])
        chosen = A.choose(found, lambda _: next(answers), shown.append)
        self.assertEqual(chosen, rows[2:ticked], "two unticked, and nothing from 'might'")
        self.assertIsNone(A.choose(found, lambda _: "quit", shown.append))
        before = files(m.store)
        answers = iter(["done", "erase"])
        self.assertEqual(A.converse(m, None, "zanzibar", ask=lambda _: next(answers), say=shown.append), 0)
        self.assertEqual(files(m.store), before, "ERASE has to be typed as it is")

    def command(self, *args):
        env = {**os.environ, "SOMNI_STORE": str(self.root / "a"), "HOME": str(self.root), "SOMNI_PERSONAL": "none"}
        return [sys.executable, str(ROOT / "bin" / "somni"), "amnesia", "--store", str(self.root / "a"), "--cwd", str(self.root), *args], env

    def test_only_a_terminal_can_start_it(self):
        self.everywhere()
        command, env = self.command("zanzibar")
        run = subprocess.run(command, env=env, input="done\nERASE\n", capture_output=True, text=True)
        self.assertEqual(run.returncode, 2)
        self.assertIn("a person has to run it", run.stderr)
        self.assertTrue(holding(self.memory.store, "zanzibar"))

    def terminal(self, *answers, args=("zanzibar",)):
        command, env = self.command(*args)
        ours, theirs = pty.openpty()
        process = subprocess.Popen(command, env=env, stdin=theirs, stdout=theirs, stderr=theirs, close_fds=True)
        os.close(theirs)
        output, waiting, deadline = "", list(answers), time.monotonic() + 60
        while time.monotonic() < deadline:
            if select.select([ours], [], [], 0.2)[0]:
                try:
                    output += os.read(ours, 65536).decode("utf-8", "replace")
                except OSError:
                    break
            elif process.poll() is not None:
                break
            if waiting and output.rstrip(" ").endswith((">", "go ahead:")):
                os.write(ours, waiting.pop(0).encode() + b"\n")
                output += "\n"
        os.close(ours)
        return process.wait(timeout=10), output

    def test_the_whole_command(self):
        self.everywhere()
        code, output = self.terminal("done", "ERASE")
        self.assertEqual(code, 0, output)
        self.assertIn("It can't reach:", output)
        self.assertIn("Erased", output)
        self.assertEqual(holding(self.memory.store, "zanzibar"), [])

    def test_not_while_pi_is_using_the_memory(self):
        self.everywhere()
        lease = S._Lease(self.memory)
        self.assertTrue(lease.acquire())
        code, output = self.terminal()
        lease.close()
        self.assertEqual(code, 2)
        self.assertIn("Close it first", output)


if __name__ == "__main__":
    unittest.main()
