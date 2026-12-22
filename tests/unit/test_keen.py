#!/usr/bin/env python3
"""Keen Mind: the original words of forgotten records, kept beside the store, and erased with it."""
import json
import os
import pathlib
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from somni import amnesia as A  # noqa: E402
from tests.unit.support import patched  # noqa: E402
from somni import keen as K  # noqa: E402
from somni import store as S  # noqa: E402
from somni.memory.errors import _fault  # noqa: E402
from somni.store import SomniMemory  # noqa: E402

DAY0 = "2026-01-01T09:00:00Z"
DAY1 = "2026-01-02T09:00:00Z"
DAY40 = "2026-02-10T09:00:00Z"
URL = "https://docs.example.org/quickstart/v3#install-step-7"


def at(moment):
    return patch.dict(os.environ, {"SOMNI_NOW": moment})


class KeenStore(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.ws = pathlib.Path(tmp.name)
        self.m = SomniMemory.create(self.ws, "s", "l", "a")

    def record(self, moment, *texts, source="tool_result"):
        with at(moment):
            self.m.set_phase("open", allow_same=True)
            ids = self.m.record_many([(source, text) for text in texts])
            self.m.set_phase("closed")
        return ids

    def night(self, moment, *ops):
        with at(moment):
            last = self.m.load().transcript[-1]["id"]
            return self.m.dream({"schema": 1, "operations": list(ops) or [
                {"op": "add", "text": "A night passed.", "status": "uncertain", "salience": 1, "evidence": [{"ref": last}]}]})

    def old_day(self):
        texts = [f"Day-zero log line {i}: " + "detail " * 40 for i in range(5)]
        texts[2] = "USER: setup notes. " + "padding " * 40 + f"The quickstart we used is {URL}, bookmark it."
        return self.record(DAY0, *texts, source="ordinary_observation")

    def forget(self):
        with patched("FORGET_KEEP_RECORDS", 2):
            self.record(DAY40, "today 1", "today 2", "today 3")
            self.night(DAY40)
        return self.m.load()


class KeenTest(KeenStore):
    def test_a_forgotten_record_keeps_its_original_words_in_the_archive(self):
        refs = self.old_day()
        self.night(DAY0)
        self.assertEqual(K.sync(self.m)["added"], 5)
        memory = self.forget()
        stub = memory._records_by_id[refs[2]]
        self.assertIn("forgotten", stub)
        self.assertNotIn("#install-step-7", stub["text"])
        got, = K.get(memory, refs[2])
        self.assertIn(URL, got["text"])
        self.assertTrue(got["forgotten_by_somni"])
        self.assertEqual(got["sha256"], stub["forgotten"]["sha256"], "the stub names the original's hash")
        hit = K.search(memory, "quickstart bookmark")[0]
        self.assertEqual((hit["id"], hit["forgotten_by_somni"]), (refs[2], True))
        self.assertEqual(K.search(memory, '"install-step-7"')[0]["id"], refs[2])
        around = K.get(memory, refs[2], around=1)
        self.assertEqual([r["id"] for r in around], refs[1:4])
        self.assertEqual(K.stats(memory)["forgotten_held"], 5)

    def test_only_records_a_night_has_reviewed_and_not_left_out_go_in(self):
        refs = self.old_day()
        self.assertEqual(K.sync(self.m)["added"], 0, "no night has looked at them yet")
        self.night(DAY0, {"op": "skip", "ref": refs[2], "kind": "id"},
                   {"op": "add", "text": "Logs repeat.", "status": "uncertain", "salience": 1, "evidence": [{"ref": refs[0]}]})
        self.assertEqual(K.sync(self.m)["added"], 4)
        self.assertEqual(K.search(self.m, "quickstart"), [])
        self.assertEqual(K.stats(self.m)["waiting"], 0)
        more = self.record(DAY1, "a later line nobody reviewed")
        self.assertEqual(K.stats(self.m)["waiting"], 0)
        self.night(DAY1)
        self.assertEqual(K.stats(self.m)["waiting"], 1)
        self.assertEqual(K.sync(self.m)["added"], 1)
        self.assertEqual(K.get(self.m, more[0])[0]["text"], "a later line nobody reviewed")

    def test_a_record_left_out_later_is_dropped(self):
        refs = self.old_day()
        self.night(DAY0)
        K.sync(self.m)
        self.night(DAY1, {"op": "skip", "ref": refs[2], "kind": "id"})
        self.assertEqual(K.sync(self.m)["dropped"], 1)
        self.assertEqual(K.search(self.m, "quickstart"), [])

    def test_keep_days_drops_old_originals(self):
        self.old_day()
        self.record(DAY40, "a newer line")
        self.night(DAY40)
        out = K.sync(self.m, keep_days=10, now=S._parse_time(DAY40))
        self.assertEqual((out["held"], out["dropped"]), (1, 0))

    def test_amnesia_erases_from_the_archive_and_leaves_no_trace_in_its_file(self):
        refs = self.old_day()
        self.night(DAY0)
        memory = self.forget()
        K.sync(memory)
        A.erase(memory, [refs[2]])
        memory = SomniMemory(self.ws, "s").load()
        self.assertEqual(K.search(memory, "quickstart"), [])
        got, = K.get(memory, refs[2]) or [None]
        self.assertTrue(got is None or "quickstart" not in got["text"])
        for path in (self.ws / K.DIR).iterdir():
            data = path.read_bytes()
            self.assertNotIn(b"install-step-7", data, path.name)
            self.assertNotIn(b"quickstart", data, path.name)  # also gone from the search index's segments
        self.assertEqual(K.sync(memory)["added"], 0, "an erased record never comes back")

    def test_a_sync_drops_what_the_store_no_longer_holds(self):
        refs = self.old_day()
        self.night(DAY0)
        K.sync(self.m)
        with K.archive(self.ws) as db, db:  # an entry from another store, e.g. a copy restored over this one
            db.execute("INSERT INTO records VALUES ('x', 't999999', 999, NULL, 'tool_result', 'h', 'stray words', 'now')")
            db.execute("INSERT INTO words VALUES ('x', 'stray words')")
        self.assertEqual(K.sync(self.m)["dropped"], 1)
        self.assertEqual(K.search(self.m, "stray"), [])
        self.assertEqual(len(K.search(self.m, "detail")), 4)
        self.assertTrue(refs)

    def test_off_by_default_and_no_archive_until_a_sync(self):
        self.assertFalse(K.enabled({}))
        self.assertTrue(K.enabled({"SOMNI_KEEN_MIND": "1"}))
        self.old_day()
        self.assertEqual(K.search(self.m, "quickstart"), [])
        self.assertFalse((self.ws / K.DIR).exists())
        self.assertEqual(K.stats(self.m)["archive"], False)

    def test_doctor_reports_the_archive_and_a_leftover_one(self):
        from somni import doctor as D
        self.old_day()
        self.night(DAY0)
        K.sync(self.m)
        base = {"keen_mind.enabled": True, "keen_mind.keep_days": 0}
        report = D.Report()
        D.check_keen(report, base, self.m.load(), self.ws)
        self.assertTrue(any(item["level"] == "ok" and "5 original(s)" in item["message"] for item in report.items), report.items)
        report = D.Report()
        D.check_keen(report, {**base, "keen_mind.enabled": False}, self.m, self.ws)
        self.assertTrue(any("Keen Mind is off" in item["message"] for item in report.items), report.items)
        self.assertTrue(K.erase(self.ws))
        self.assertFalse(K.archive_path(self.ws).parent.exists())
        report = D.Report()
        D.check_keen(report, {**base, "keen_mind.enabled": False}, self.m, self.ws)
        self.assertEqual(report.items, [])

class BrokenArchive(KeenStore):
    """An archive that can't be used costs neither the session nor the records waiting for it."""

    def damage(self):
        path = K.archive_path(self.ws)
        path.parent.mkdir(exist_ok=True)
        path.write_bytes(b"not a database " * 100)

    def test_every_use_of_it_says_what_is_wrong(self):
        refs = self.old_day()
        self.night(DAY0)
        self.damage()
        calls = {"sync": lambda: K.sync(self.m), "stats": lambda: K.stats(self.m), "search": lambda: K.search(self.m, "detail"),
                 "get": lambda: K.get(self.m, refs[0]), "drop": lambda: K.drop(self.m),
                 "forget": lambda: K.forget_entries(self.ws, ["x"])}
        for name, call in calls.items():
            with self.subTest(name), self.assertRaisesRegex(S.SomniError, "is damaged: .*somni keen erase") as caught:
                call()
            self.assertEqual(_fault(caught.exception), "tool_error")
        K.erase(self.ws)
        self.assertEqual(K.sync(self.m)["held"], 5)

    def test_a_locked_archive_or_a_python_without_full_text_search_is_not_called_damaged(self):
        self.old_day()
        self.night(DAY0)
        K.sync(self.m)
        holder = sqlite3.connect(K.archive_path(self.ws), isolation_level=None)
        self.addCleanup(holder.close)
        holder.execute("BEGIN EXCLUSIVE")
        connect = sqlite3.connect
        with patch("sqlite3.connect", lambda path, timeout: connect(path, timeout=0.05)), \
                self.assertRaisesRegex(S.SomniError, "can't be used right now: database is locked"):
            K.sync(self.m)
        holder.execute("ROLLBACK")
        with patch.object(K, "SCHEMA", "CREATE VIRTUAL TABLE w USING fts99(text);"), \
                self.assertRaisesRegex(S.SomniError, "can't be used right now: no such module"):
            K.sync(self.m)

    def test_the_backend_answers_and_goes_on_recording(self):
        self.old_day()
        self.night(DAY0)
        self.damage()
        backend = subprocess.Popen(
            [sys.executable, "-I", str(ROOT / "somni/store.py"), "--workspace", str(self.ws), "--subject-id", "s", "serve", "--record"],
            env={**os.environ, "SOMNI_KEEN_MIND": "1"}, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
        requests = [{"id": 1, "method": "keen_sync", "args": {}}, {"id": 2, "method": "keen_exact", "args": {"query": "detail"}},
                    {"id": 3, "method": "keen_exact", "args": {"ref": "t000099"}}, {"id": 4, "method": "status", "args": {}}]
        out, _ = backend.communicate("".join(json.dumps(r) + "\n" for r in requests), timeout=30)
        replies = {r["id"]: r for r in map(json.loads, out.splitlines())}
        self.assertEqual([replies[i].get("category") for i in (1, 2, 3)], ["tool_error", "tool_error", None])
        self.assertIn("is damaged", replies[1]["error"])
        self.assertEqual(replies[3]["error"], "no record t000099")  # a refusal, not a fault in Somni
        self.assertEqual(replies[4]["result"]["transcript_count"], 5)
        self.assertEqual(backend.returncode, 0)

    def test_a_night_forgets_nothing_it_could_not_archive_first(self):
        refs = self.old_day()
        self.night(DAY0)
        self.record(DAY40, "today 1", "today 2", "today 3")
        with at(DAY40), patched("FORGET_KEEP_RECORDS", 2), patch.dict(os.environ, SOMNI_KEEN_MIND="1"):
            def night():
                return S._handle_request(self.m, "dream", {"proposal_json": '{"schema": 1, "operations": []}'}, writable=True,
                                         viewed=set())
            self.damage()
            self.assertIn("is damaged", night()["keen_problem"])
            self.assertNotIn("forgotten", self.m.load()._records_by_id[refs[2]])
            K.erase(self.ws)
            self.assertNotIn("keen_problem", night())
            self.assertIn("forgotten", self.m.load()._records_by_id[refs[2]])
            self.assertIn(URL, K.get(self.m, refs[2])[0]["text"])


if __name__ == "__main__":
    unittest.main()
