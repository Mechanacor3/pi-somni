"""A busy day leaves many claims to settle: one night's pass must be able to settle them all."""
import pathlib
import sys
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from somni.store import MAX_DREAM_OPERATIONS, SomniError, SomniMemory  # noqa: E402


class BusyNightTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.ws = pathlib.Path(tmp.name)
        self.m = SomniMemory.create(self.ws, "s", "l", "a")
        self.m.set_phase("open")
        self.n = 50
        self.m.record_many([("ordinary_observation", f"USER: item {i} lives on shelf {i + 100}") for i in range(self.n)])
        self.m.dream({"schema": 1, "operations": [
            {"op": "add", "text": f"Item {i} is on shelf {i + 100}.", "status": "uncertain", "salience": 3,
             "evidence": [{"ref": f"t{i + 1:06d}"}]} for i in range(self.n)]}, snapshot=self.n)
        self.m.set_phase("closed")

    def test_one_pass_settles_every_claim_and_reloads(self):
        ids = [c["id"] for c in self.m.load().claims.values()]
        self.m.dream({"schema": 1, "operations": [
            {"op": "correct", "claim_id": cid, "text": f"The user keeps item {i} on shelf {i + 100}.", "status": "verified",
             "salience": 3, "evidence": [{"ref": f"t{i + 1:06d}", "quote": f"item {i} lives on shelf {i + 100}"}]}
            for i, cid in enumerate(ids)]})
        active = [c for c in SomniMemory(self.ws, "s").load().claims.values() if c["state"] == "active"]
        self.assertEqual(len(active), self.n)
        self.assertEqual({c["status"] for c in active}, {"verified"})

    def test_too_many_operations_says_how_many(self):
        op = {"op": "add", "text": "x", "status": "uncertain", "salience": 3, "evidence": [{"ref": "t000001"}]}
        with self.assertRaisesRegex(SomniError, f"0-{MAX_DREAM_OPERATIONS} operations; this one has {MAX_DREAM_OPERATIONS + 1}"):
            self.m.dream({"schema": 1, "operations": [op] * (MAX_DREAM_OPERATIONS + 1)}, allow_empty=True)


if __name__ == "__main__":
    unittest.main()
