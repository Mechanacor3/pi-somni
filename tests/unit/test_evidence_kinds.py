#!/usr/bin/env python3
"""Evidence that names its kind (quote, image or record): checked on the way in, read back as before."""
import pathlib
import sys
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from somni.store import SomniError, SomniMemory  # noqa: E402
from tests.unit.test_new_features import PNG  # noqa: E402


class EvidenceKinds(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.ws = pathlib.Path(tmp.name)
        self.m = SomniMemory.create(self.ws, "s", "l", "a")
        self.m.set_phase("open", allow_same=True)
        self.said = self.m.record("ordinary_observation", "USER: The lift closes at 22:00 on weekdays.")
        self.seen = self.m.record("tool_result", "TOOL screenshot -> the sign by the lift",
                                  images=[{"data": PNG, "mimeType": "image/png"}], image_bytes=4096)
        self.said, self.seen = (r if isinstance(r, str) else r["id"] for r in (self.said, self.seen))
        self.digest = self.m.load()._records_by_id[self.seen]["images"][0]["sha256"]
        self.m.set_phase("closed")

    def dream(self, *evidence, status="verified"):
        self.m.dream({"schema": 1, "operations": [{"op": "add", "text": "The lift closes at 22:00.", "status": status,
                                                   "salience": 3, "evidence": list(evidence)}]})
        return list(SomniMemory(self.ws, "s").load().claims.values())[-1]["evidence"]

    def test_each_kind_resolves_and_is_stored_as_before(self):
        quote = {"ref": self.said, "quote": "closes at 22:00"}
        self.assertEqual(self.dream({**quote, "kind": "quote"}), [quote])
        self.assertEqual(self.dream({"ref": self.seen, "kind": "image", "image_sha256": self.digest[:8]}),
                         [{"ref": self.seen, "image_sha256": self.digest}])
        self.assertEqual(self.dream({"ref": self.said, "kind": "record"}, status="uncertain"), [{"ref": self.said}])
        self.assertEqual(self.dream(quote), [quote])  # no kind: the fields say it

    def test_a_quote_counts_whatever_kind_it_comes_with_and_is_still_checked(self):
        quote = {"ref": self.said, "quote": "closes at 22:00"}
        self.assertEqual(self.dream({**quote, "kind": "record"}), [quote])
        with self.assertRaisesRegex(SomniError, "must occur exactly"):
            self.dream({**quote, "kind": "record", "quote": "closes at 23:00"})

    def test_a_kind_whose_field_is_missing_says_how_to_fix_it(self):
        for item, reason in (
                ({"kind": "quote"}, 'of kind quote but has none: copy the exact words from the record into "quote"'),
                ({"kind": "image"}, 'of kind image but names none: put the image\'s digest in "image_sha256"'),
                ({"kind": "hearsay"}, "must be one of quote, image, record")):
            with self.subTest(item=item), self.assertRaises(SomniError) as refused:
                self.dream({"ref": self.said, **item}, status="uncertain")
            self.assertIn(reason, str(refused.exception))
            self.assertIn(self.said, str(refused.exception))

    def test_one_record_can_be_cited_for_its_words_and_for_its_image(self):
        words = {"ref": self.seen, "kind": "quote", "quote": "the sign by the lift"}
        picture = {"ref": self.seen, "kind": "image", "image_sha256": self.digest}
        both = [{"ref": self.seen, "quote": "the sign by the lift", "image_sha256": self.digest}]
        self.assertEqual(self.dream(words, picture), both)
        self.assertEqual(self.dream(picture, {"ref": self.seen, "kind": "record"}, words), both)
        with self.assertRaisesRegex(SomniError, "must occur exactly"):
            self.dream(picture, {**words, "quote": "a sign that is not there"})

    def test_a_dropped_image_drops_its_kind(self):
        self.m.dream({"schema": 1, "operations": [{"op": "add", "text": "There is a sign.", "status": "verified", "salience": 3,
                                                   "evidence": [{"ref": self.seen, "kind": "image", "image_sha256": self.digest}]}]},
                     partial=True, lenient_images=True, viewed_images=set())
        claim = SomniMemory(self.ws, "s").load().claims["n000001"]
        self.assertEqual((claim["status"], claim["evidence"]), ("uncertain", [{"ref": self.seen}]))


if __name__ == "__main__":
    unittest.main()
