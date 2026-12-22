"""What the store's small parts do today, one by one: the helpers and refusals the feature tests don't reach.

test_golden.py pins whole sessions; this file pins the pieces, so code can move between modules and a changed
piece still shows up by name.
"""

import base64
import contextlib
import io
import json
import os
import pathlib
import sys
import tempfile
import unittest
from types import SimpleNamespace
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from somni import store as S  # noqa: E402

PNG = b"\x89PNG\r\n\x1a\n" + b"\0" * 24


def image(data=PNG, mime="image/png"):
    return {"mimeType": mime, "data": base64.b64encode(data).decode()}


class Refusals(unittest.TestCase):
    def refuses(self, text, call, *args, **kwargs):
        with self.assertRaises(S.SomniError) as caught:
            call(*args, **kwargs)
        self.assertIn(text, str(caught.exception))


class TextAndTime(Refusals):
    def test_page_excerpt(self):
        body = "# Bake\n\nIntro line.\n\n## Steps\n\n1. Mix.\n2. Rest.\n\n## Notes\n\n" + "Long note. " * 20
        self.assertEqual(S._page_excerpt("short", 100), "short")
        self.assertEqual(S._page_excerpt(body, 20), "")
        self.assertEqual(S._page_excerpt(body, 100), "## Steps\n\n1. Mix.\n2. Rest.\n…")  # the procedure comes first
        plain = "# A\n\none\n\n# B\n\n" + "two " * 40
        self.assertEqual(S._page_excerpt(plain, 60), "# A\n\none\n…")  # whole sections only
        lines = "first line here\nsecond line here\n" + "third " * 30
        self.assertEqual(S._page_excerpt(lines, 50), "first line here\nsecond line here\n…")  # then whole lines
        self.assertEqual(S._page_excerpt("x" * 100, 30), "x" * 26 + "\n…")

    def test_clip_record(self):
        self.assertEqual(S._clip_record("abc", 3), "abc")
        self.assertEqual(S._clip_record("a" * 40, 20), "a" * 8 + " [truncated]")
        self.assertEqual(S._clip_record("a" * 40, 5), "!!!!!")

    def test_times(self):
        self.assertIsNone(S._parse_time(None))
        self.assertIsNone(S._parse_time("yesterday"))
        self.assertEqual(S._stamp(S._parse_time("2026-01-02T03:04:05")), "2026-01-02T03:04:05Z")
        self.assertEqual(S._stamp(S._parse_time("2026-01-02T03:04:05+02:00")), "2026-01-02T01:04:05Z")
        with mock.patch.dict(os.environ, SOMNI_NOW="soon"):
            self.refuses("SOMNI_NOW must be an ISO 8601 time", S._now)
        self.assertEqual(S._check_day("2026-02-28"), "2026-02-28")
        self.refuses("2026-02-30 is not a calendar date", S._check_day, "2026-02-30")
        self.refuses("a journal day is a date", S._check_day, "today")

    def test_env_number(self):
        for value, expected in (("", 5), ("7", 7), ("many", 5), ("nan", 5), ("-3", 0), ("99", 10)):
            with self.subTest(value), mock.patch.dict(os.environ, SOMNI_TEST_NUMBER=value):
                self.assertEqual(S._env_number("SOMNI_TEST_NUMBER", 5, 0, 10), expected)

    def test_loads_closed(self):
        self.assertEqual(S._loads_closed('{"a": [1, {"b": "}"}'), {"a": [1, {"b": "}"}]})
        for broken in ('{"a": [1}', '{"a": "open', '{"a": 1,', "nonsense", '{"a" 1, "b": {}'):
            with self.subTest(broken), self.assertRaises(ValueError):
                S._loads_closed(broken)

    def test_strip_personal(self):
        self.assertEqual(S._strip_personal(["p:n000001", "t000001", 3]), ["n000001", "t000001", 3])

    def test_word_result(self):
        match = SimpleNamespace(end=lambda: len("TOOL w("))
        self.assertEqual(S._word_result('TOOL w({"a": 1}) -> {"ok": true}', match), ({"a": 1}, '{"ok": true}', {"ok": True}))
        self.assertEqual(S._word_result('TOOL w({"a": 1}) -> done', match), ({"a": 1}, "done", None))
        self.assertEqual(S._word_result("TOOL w(cut off", match), (None, "cut off", None))

    def test_record_context(self):
        self.assertEqual(S._record_context("run", ["b", "a", "b"]), {"run_label": "run", "tags": ["a", "b"]})
        self.refuses("run label must be printable", S._record_context, "a\nb")
        for tags in ("tag", ["x"] * 9, ["x" * 97], [1]):
            with self.subTest(tags):
                self.refuses("tags must be an array", S._record_context, None, tags)

    def test_limits_and_ids(self):
        self.refuses("limits may only set", S._validate_limits, {"unknown": 1})
        self.assertEqual(S._safe_id("lineage-a", "lineage"), "lineage-a")
        self.refuses("invalid lineage", S._safe_id, "../up", "lineage")
        self.refuses("injection query must be text", S._validate_index_request, 1000, None)


class Images(Refusals):
    def test_type(self):
        for data, mime in ((PNG, "image/png"), (b"\xff\xd8\xff", "image/jpeg"), (b"GIF89a", "image/gif"),
                           (b"RIFF\0\0\0\0WEBP", "image/webp"), (b"BM", None)):
            self.assertEqual(S._image_type(data), mime)

    def test_bytes(self):
        self.assertEqual(S._image_bytes(image(), 100), ("image/png", PNG))
        self.assertEqual(S._image_bytes(image(b"\xff\xd8\xff", "image/jpg"), 100), ("image/jpeg", b"\xff\xd8\xff"))
        for bad in ("text", image(mime="image/bmp"), image(mime="image/gif"), {"mimeType": "image/png", "data": "%%%"}):
            with self.subTest(bad):
                self.assertIsNone(S._image_bytes(bad, 100))
        self.assertIsNone(S._image_bytes(image(), 10))

    def test_resize(self):
        class Picture:
            def __init__(self, width, height):
                self.size, self.width, self.height = (width, height), width, height

            __enter__ = lambda self: self
            __exit__ = lambda self, *_: None
            convert = lambda self, mode: self
            thumbnail = lambda self, size: None
            save = lambda self, output, kind, quality: output.write(b"\xff\xd8\xffsmall")

        def pillow(width, height):
            return SimpleNamespace(open=lambda _: Picture(width, height), DecompressionBombError=RuntimeError)
        self.assertEqual(S._image_bytes(image(), 100, (pillow(50, 50), 64)), ("image/png", PNG))
        self.assertEqual(S._image_bytes(image(), 100, (pillow(90, 50), 64)), ("image/jpeg", b"\xff\xd8\xffsmall"))
        self.assertIsNone(S._image_bytes(image(), 100, (pillow(9000, 9000), 64)))

        def broken(_):
            raise OSError("not an image")
        self.assertIsNone(S._image_bytes(image(), 100, (SimpleNamespace(open=broken, DecompressionBombError=RuntimeError), 64)))

    def test_digest(self):
        record = {"images": [{"sha256": "abcdef0123" + "0" * 54}, {"sha256": "abcdef0123" + "1" * 54}]}
        full = record["images"][1]["sha256"]
        self.assertEqual(S._resolve_digest(record, "t000001", full.upper()), full)
        self.assertEqual(S._resolve_digest(record, "t000001", full[:11]), full)
        self.refuses("matches several images on t000001", S._resolve_digest, record, "t000001", full[:10])
        self.refuses("t000001 has no image '7'", S._resolve_digest, record, "t000001", 7)
        self.refuses("t000001 has no stored images", S._resolve_digest, {}, "t000001", full)

    def test_descriptor(self):
        memory = object.__new__(S.SomniMemory)
        self.refuses("invalid stored image descriptor", memory._image_path, {"sha256": "../x", "mime": "image/png"})


class Files(Refusals):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = pathlib.Path(temp.name).resolve()

    def test_read_regular(self):
        path = self.root / "f"
        path.write_bytes(b"12345")
        self.assertEqual(S._read_regular(path, 5), b"12345")
        self.refuses("no larger than 4 bytes", S._read_regular, path, 4)
        (self.root / "link").symlink_to(path)
        self.refuses("symlink is not allowed", S._read_regular, self.root / "link")

    def test_read_json_and_log(self):
        path = self.root / "f.json"
        path.write_text("{")
        self.refuses("invalid JSON file f.json", S._read_json, path)
        path.write_text('{"a":1}\n{"b":2}\n')
        self.assertEqual(S._read_log(path), [{"a": 1}, {"b": 2}])
        self.assertEqual(S._read_log(path, 8), [{"a": 1}])
        self.refuses("invalid transaction offset", S._read_log, path, 7)
        path.write_text('{"a": 1}\n')
        self.refuses("non-canonical f.json line 1", S._read_log, path)

    def test_atomic_writes_leave_nothing_behind_when_they_fail(self):
        path = self.root / "f.json"
        path.write_text("old")
        for write, value in ((S._atomic_json, {}), (S._write_text_atomic, "new"), (S._write_bytes_durable, b"new")):
            with self.subTest(write.__name__), mock.patch("os.replace", side_effect=OSError("disk")), \
                    self.assertRaises(OSError):
                write(path, value)
            self.assertEqual((path.read_text(), os.listdir(self.root)), ("old", ["f.json"]))

    def test_short_append(self):
        path = self.root / "log"
        path.touch()
        with mock.patch("os.write", return_value=0), self.assertRaisesRegex(OSError, "short append"):
            S._append_encoded(path, b"x")

    def test_lock_file(self):
        path = self.root / "lock"
        os.close(S._lock_file(path))
        with mock.patch("stat.S_ISREG", return_value=False):
            self.refuses("must be a regular file", S._lock_file, path)

    def test_store_lock_refuses_links(self):
        memory = S.SomniMemory.create(self.root, "s", "l", "a")
        lock = memory.store / "memory.lock"
        lock.unlink(missing_ok=True)
        lock.symlink_to(self.root / "elsewhere")
        self.refuses("memory.lock is a link", memory.load)

    def test_command_line_input(self):
        memory = SimpleNamespace(workspace=self.root)
        (self.root / "in.json").write_text('{"a": 1}')
        self.assertEqual(S._input_json(memory, "in.json"), {"a": 1})
        for path in ("/etc/hostname", "../in.json"):
            self.refuses("must be relative", S._input_json, memory, path)
        for text, answer in ((b"[1]", [1]), (b"[", None)):
            with mock.patch.object(sys, "stdin", SimpleNamespace(buffer=io.BytesIO(text))):
                if answer:
                    self.assertEqual(S._input_json(memory, "-"), answer)
                else:
                    self.refuses("invalid JSON input", S._input_json, memory, "-")


class Replay(Refusals):
    """A log that was edited by hand is refused on load, with a reason."""

    def note(self, claims, **event):
        return lambda: S.SomniMemory._replay_note(claims, event, {})

    def test_notes(self):
        active = {"n000001": {"id": "n000001", "state": "active"}}
        gone = {"n000001": {"id": "n000001", "state": "retracted"}}
        self.refuses("unknown note event", self.note({}, op="erase"))
        self.refuses("invalid or duplicate claim event", self.note({}, op="add", claim={"id": "n000009"}))
        self.refuses("promotion targets an invalid", self.note(gone, op="promote", claim_id="n000001", salience=3))
        self.refuses("promotion targets an invalid", self.note(active, op="promote", claim_id="n000001", salience=9))
        self.refuses("retraction targets an invalid", self.note(gone, op="retract", claim_id="n000001", reason="x"))
        self.refuses("retraction needs a reason", self.note(active, op="retract", claim_id="n000001", reason=" "))

    def test_wiki(self):
        page = {"slug": "bread", "claims": [], "links": ["butter"]}
        replay = S.SomniMemory._replay_wiki
        self.refuses("unknown wiki event", replay, [{"op": "burn"}], {})
        self.refuses("invalid wiki page event", replay, [{"op": "page", "page": {"slug": "No Good"}}], {})
        self.refuses("cites an unknown claim", replay, [{"op": "page", "page": {**page, "claims": ["n000001"]}}], {})
        self.refuses("wiki drop targets an unknown page", replay, [{"op": "drop_page", "slug": "bread"}], {})
        self.refuses("wiki page 'bread' links to 'butter'", replay, [{"op": "page", "page": page}], {})

    def test_journal(self):
        replay = S.SomniMemory._replay_journal
        entry = {"date": "2026-01-02", "records": ["t000001"]}
        self.assertEqual(replay([{"op": "entry", "entry": entry}], {"t000001": {}}), {"2026-01-02": entry})
        self.refuses("invalid journal event", replay, [{"op": "entry", "entry": {"date": "today"}}], {})
        self.refuses("journal entry cites an unknown record", replay, [{"op": "entry", "entry": entry}], {})


class DreamEvidence(unittest.TestCase):
    def test_a_wrong_or_unviewed_image_keeps_the_citation(self):
        memory = object.__new__(S.SomniMemory)
        digest = "a" * 64
        memory._image_downgrades = []
        memory._records_by_id = {"t000001": {"images": [{"sha256": digest}]}}
        item = {"ref": "t000001", "image_sha256": digest, "kind": "seen"}
        op = {"op": "add", "status": "verified", "evidence": [item, {"ref": "t000002"}]}
        viewed = memory._lenient_image_evidence(op, {("t000001", digest)}, 0)
        self.assertEqual(viewed, op)
        unseen = memory._lenient_image_evidence(op, set(), 0)
        self.assertEqual(unseen["evidence"], [{"ref": "t000001"}, {"ref": "t000002"}])
        self.assertEqual(unseen["status"], "uncertain")
        self.assertEqual(memory._image_downgrades, [{"index": 0, "ref": "t000001", "reason": "image not viewed in this dream",
                                                      "status": "verified -> uncertain"}])
        self.assertEqual(memory._lenient_image_evidence("nonsense", set(), 0), "nonsense")


class CommandLine(unittest.TestCase):
    def test_an_error_is_one_line_and_exit_code_two(self):
        err = io.StringIO()
        with tempfile.TemporaryDirectory() as root, contextlib.redirect_stderr(err), \
                mock.patch.object(sys, "argv", ["store.py", "--workspace", root, "--subject-id", "s", "status"]):
            self.assertEqual(S.main(), 2)
        self.assertEqual(err.getvalue(), "LAYERED_MEMORY_ERROR somni memory is not initialized\n")

    def test_run_as_a_script(self):
        import subprocess
        with tempfile.TemporaryDirectory() as root:
            base = [sys.executable, "-I", "-B", str(ROOT / "somni" / "store.py"), "--workspace", root, "--subject-id", "s"]
            out = subprocess.run([*base, "init", "--lineage-id", "l", "--attempt-id", "a"], capture_output=True, text=True)
            self.assertEqual((out.returncode, out.stderr), (0, ""))
            self.assertTrue(out.stdout.startswith("LAYERED_MEMORY_INITIALIZED store="))
            out = subprocess.run([*base, "status", "--json"], capture_output=True, text=True)
            self.assertEqual(json.loads(out.stdout)["phase"], "closed")

    def test_imported_as_a_bare_module(self):
        """Tools that put somni/ itself on the path and `import store` keep working."""
        import subprocess
        code = (f"import sys; sys.path.insert(0, {str(ROOT / 'somni')!r}); import store; "
                "print(store.SomniMemory.__name__, callable(store._dream_summary))")
        out = subprocess.run([sys.executable, "-B", "-c", code], capture_output=True, text=True, cwd="/")
        self.assertEqual((out.stdout, out.stderr), ("SomniMemory True\n", ""))


if __name__ == "__main__":
    unittest.main()
