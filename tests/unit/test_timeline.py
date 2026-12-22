"""One local view of separate stores. No real home, network, model or aggregate database."""
import json
import os
import pathlib
import subprocess
import sys
import tempfile
import unittest

from somni import amnesia as A
from somni import store as S
from tests.unit.test_journal import Clock

ROOT = pathlib.Path(__file__).resolve().parents[2]
DAY = "2026-11-27"
NOW = DAY + "T10:00:00Z"


class TimelineTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = pathlib.Path(tmp.name)
        self.conf = self.home / ".config/somni/somni.conf"
        self.conf.parent.mkdir(parents=True)
        self.conf.write_text("journal:\n  projects:\n    - garden=~/garden\n    - shop=~/shop\n")
        self.garden, self.shop = self.project("garden"), self.project("shop")

    def project(self, name):
        path = self.home / name / ".pi/somni"
        path.mkdir(parents=True)
        memory = S.SomniMemory.create(path, "pi", "test", "journal")
        with Clock(NOW):
            memory.set_phase("open")
            memory.record("ordinary_observation", "USER: unrelated raw text")
            memory.write_journal(DAY, f"Worked on {name} [t000001].")
        return memory

    def cli(self, *args, note=None, code=0, **env):
        out = subprocess.run([sys.executable, "-I", "-B", str(ROOT / "bin/somni"), "journal", *args],
                             cwd=self.home / "garden", input=note, capture_output=True, text=True,
                             env={"PATH": os.environ["PATH"], "HOME": str(self.home), "SOMNI_NOW": NOW, "TZ": "UTC", **env})
        self.assertEqual(out.returncode, code, (out.stdout, out.stderr))
        return out.stdout

    def test_same_ids_are_local_and_rewrites_and_erasure_show_up_immediately(self):
        first = self.cli()
        self.assertIn("## garden\n\nWorked on garden [t000001]", first)
        self.assertIn("## shop\n\nWorked on shop [t000001]", first)
        self.assertNotIn("unrelated raw", first)
        self.assertFalse((self.home / ".somni").exists())
        with Clock(NOW):
            self.shop.write_journal(DAY, "Launched [t000001].")
            self.garden.record("agent_output", "later")
        days = json.loads(self.cli("--json"))["days"][DAY]
        self.assertEqual([d["status"] for d in days], ["stale", "current"])
        self.assertEqual(days[1]["version"], 2)
        self.assertNotIn("shop", self.cli("--project", "garden"))
        self.assertNotIn("garden", self.cli("--find", "launch"))
        self.assertNotIn("Launched", self.cli("yesterday"))
        self.assertIn("Launched", self.cli("--days", "2", SOMNI_NOW="2026-11-28T09:00:00Z"))
        A.erase(self.shop, ["journal:" + DAY])
        self.assertIn("Entry missing", self.cli())
        self.assertNotIn("Launched", self.cli())

    def test_reflections_are_append_only_private_masked_and_erasable(self):
        self.cli("--note", "-", note="A quiet morning. [n000001]")
        self.cli("--note", "-", note="Later. The password is " + "hunter2!")
        view = self.cli("--project", "personal")
        self.assertIn("A quiet morning. [n000001]\n\nLater.", view)
        self.assertNotIn("hunter2", view)
        memory = S._open_personal(self.home / ".somni").load()
        self.assertEqual((memory.transcript, memory.claims), ([], {}))
        self.assertNotIn("quiet morning", S._layered_index(self.shop.load(), memory, 4000))
        self.assertNotIn("quiet morning", self.cli("--project", "garden"))
        self.assertTrue(A.find(memory, "journal:" + DAY))
        A.erase(memory, ["journal:" + DAY])
        self.assertNotIn("quiet morning", self.cli())
        self.assertEqual(memory.load().journal, {})

    def test_project_config_cannot_enroll_a_journal_and_missing_stores_are_reported(self):
        self.conf.write_text("")
        (self.home / "garden/.pi/somni.conf").write_text("journal:\n  projects: [shop=~/shop]\n")
        self.assertNotIn("Worked on shop", self.cli())
        self.conf.write_text("journal:\n  projects: [garden=~/garden, absent=~/absent]\n")
        result = json.loads(self.cli("--json", code=1))
        self.assertTrue(result["warnings"][0].startswith("absent:"))
        self.assertEqual(result["days"][DAY][0]["project"], "garden")
        self.assertFalse((self.home / "absent").exists())

    def test_two_project_wikis_one_fact_and_one_private_day_work_together(self):
        personal = S._open_personal(self.home / ".somni")
        with Clock(NOW):
            for memory, schedule in ((self.garden, "Monday"), (self.shop, "Friday")):
                ref = memory.record("ordinary_observation", f"USER: Ship on {schedule}. I prefer brief summaries.")
                memory.set_phase("closed")
                ops = [{"op": "add", "text": f"Ship on {schedule}", "status": "verified",
                        "evidence": [{"ref": ref, "quote": f"Ship on {schedule}"}]},
                       {"op": "page", "slug": "shipping", "title": "Shipping", "claims": ["n000001"],
                        "body": f"Ship on {schedule} [n000001]."}]
                if memory is self.garden:
                    ops.append({"op": "add", "scope": "personal", "status": "verified", "standing": True,
                                "text": "Write brief summaries", "evidence": [{"ref": ref, "quote": "I prefer brief summaries"}]})
                S._dream_layered(memory, personal, {"schema": 1, "operations": ops})
                memory.write_journal(DAY, f"Chose {schedule} for shipping [{ref}].")
        self.cli("--note", "-", note="Private reflection about my week.")
        sections = json.loads(self.cli("--json"))["days"][DAY]
        self.assertEqual([r["project"] for r in sections], ["garden", "shop", "personal"])
        self.assertEqual([r["status"] for r in sections], ["current"] * 3)
        for memory, expected, other in ((self.garden, "Monday", "Friday"), (self.shop, "Friday", "Monday")):
            page, = S._handle_request(memory, "recall", {"query": "page:shipping", "limit": 1},
                                      writable=False, personal=personal)
            self.assertIn(expected, page["body"])
            self.assertNotIn(other, page["body"])
            index = S._layered_index(memory.load(), personal, 4000, query="shipping")
            self.assertIn("Write brief summaries", index)
            self.assertNotIn(other, index)
            self.assertNotIn("Private reflection", index)
        self.assertNotIn("Ship on", str(personal.load().transcript))

    def test_bad_destinations_dates_and_writes_are_refused(self):
        self.cli("--project", "other", code=2)
        self.cli("2026-11-31", code=2)
        self.cli("--note", "-", note=" ", code=2)
        self.cli("--note", "-", note="personal", SOMNI_PERSONAL="none", code=2)
        self.cli("2026-11-28", "--note", "-", note="personal", code=2)
        self.assertFalse((self.home / ".somni").exists())
