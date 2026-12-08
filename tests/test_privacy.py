#!/usr/bin/env python3
"""What Somni must not keep: secrets masked before they reach a log, and nothing guessable left of a forgotten record."""
import json
import os
import pathlib
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from somni import merge as M  # noqa: E402
from somni import store as S  # noqa: E402
from somni.privacy import describe, guide, mask  # noqa: E402
from somni.store import SomniMemory, canonical, sha  # noqa: E402

# Built from parts, so a secret scanner reading this file finds no key.
KEY = "sk-" + "proj-" + "a1B2c3D4e5F6g7H8i9J0"
SECRET_TEXTS = {
    KEY: f"my key is {KEY}, keep it safe",
    "ghp_" + "Z9y8X7w6V5u4T3s2R1q0P9": "remote: " + "ghp_" + "Z9y8X7w6V5u4T3s2R1q0P9",
    "AKIA" + "ABCDEFGHIJ234567": 'aws_access_key_id = "' + "AKIA" + 'ABCDEFGHIJ234567"',
    "hunter2!": "USER: the admin password is hunter2!",
    "s3cr3t-Pa55": "DB_PASSWORD=s3cr3t-Pa55\nDB_HOST=db1",
    "q7w8e9r0t1": '{"client_secret": "q7w8e9r0t1", "port": 8080}',
    "p4ssw0rd": "postgres://app:p4ssw0rd@db.example:5432/app",
    "abcDEF123456": "curl -H 'Authorization: Bearer abcDEF123456' https://example.com",
    "MIIEow": "-----BEGIN RSA PRIVATE KEY-----\nMIIEow\nIBAAK\n-----END RSA PRIVATE KEY-----",
    "eyJhbGciOiJI.": "cookie=" + "eyJhbGciOiJI" + ".".join(["", "eyJzdWIiOjEy", "c2lnbmF0dXJl"]),
}
PLAIN = [
    "The password is required, and the token is missing.",
    "commit 3dfe979a1b2c3d4e5f60718293a4b5c6d7e8f901 fixes it",
    "sha256=5f3ec375179e20e2e94469e018189188f34e2e7e5f21cbecbd99fcfa648c1876",
    "Rotate the API key every 90 days. Secrets live in the vault; token usage was 1,200.",
    "password = get_password(user)", "token = load_token2(path)", "max_tokens: 4096", "the secret is to rest the dough",
    "https://example.com:8080/a@b", "Use `token: ${{ secrets.DEPLOY }}` in the workflow.", "tokens=1200", "t000123 says n000004",
]


class Masking(unittest.TestCase):
    def test_secrets_are_masked_and_the_rest_of_the_text_stays(self):
        for secret, text in SECRET_TEXTS.items():
            with self.subTest(text=text[:24]):
                out, kinds = mask(text)
                self.assertNotIn(secret, out)
                self.assertTrue(kinds)
                self.assertRegex(out, r"\[[A-Za-z ]+ removed\]")
                self.assertEqual(mask(out), (out, []), "masking twice changes nothing")
        self.assertEqual(mask(f"my key is {KEY}, keep it safe")[0], "my key is [API key removed], keep it safe")
        self.assertEqual(mask("DB_PASSWORD=s3cr3t-Pa55\nDB_HOST=db1")[0], "DB_PASSWORD=[secret removed]\nDB_HOST=db1")
        self.assertIn('"port": 8080}', mask('{"client_secret": "q7w8e9r0t1", "port": 8080}')[0])

    def test_ordinary_text_is_left_alone(self):
        for text in PLAIN:
            with self.subTest(text=text):
                self.assertEqual(mask(text), (text, []))


class StoreCase(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = pathlib.Path(folder.name)
        self.at("2026-01-01T09:00:00Z")
        self.memory = self.open("project")

    def at(self, moment, **settings):
        """Set the time and the privacy settings for what follows."""
        env = {"SOMNI_NOW": moment, "SOMNI_PRIVACY_KEEP": "", "SOMNI_PRIVACY_NEVER": "", **settings}
        patcher = patch.dict(os.environ, env)
        patcher.start()
        self.addCleanup(patcher.stop)

    def open(self, name):
        folder = self.root / name
        if folder.exists():
            return SomniMemory(folder, "pi").load()
        folder.mkdir()
        memory = SomniMemory.create(folder, "pi", "lineage", name)
        memory.set_phase("closed", allow_same=True)
        return memory

    def say(self, *texts, memory=None):
        memory = memory or self.memory
        memory.load()
        memory.set_phase("open", allow_same=True)
        refs = [memory.record("ordinary_observation", f"USER: {text}") for text in texts]
        memory.set_phase("closed")
        return refs

    def dream(self, *operations, memory=None, **options):
        return (memory or self.memory).dream({"schema": 1, "operations": list(operations)}, allow_empty=True, **options)

    def on_disk(self, name="project"):
        return b"".join(p.read_bytes() for p in sorted((self.root / name).rglob("*")) if p.is_file()).decode("utf-8", "replace")


class MaskingInTheStore(StoreCase):
    def test_no_log_ever_holds_a_secret(self):
        ref, = self.say(f"deploy with {KEY} on Fridays")
        self.assertIn("[API key removed] on Fridays", self.memory.load().transcript[0]["text"])
        self.assertEqual(self.memory.removed_secrets(), {"API key": 1})
        self.assertEqual(self.memory.removed_secrets(), {}, "reported once")
        self.memory.set_phase("open")
        self.memory.add_note(f"The key is {KEY}", "uncertain", [{"ref": ref}], 3, gist=f"key {KEY}")
        self.memory.set_phase("closed")
        self.dream({"op": "add", "text": f"Deploys use {KEY}.", "status": "uncertain", "salience": 3, "evidence": [{"ref": ref}]},
                   {"op": "retract", "claim_id": "n000001", "reason": f"says {KEY}", "evidence": [{"ref": ref}]})
        self.memory.write_journal("2026-01-01", f"- Deployed with {KEY} [{ref}]")
        self.memory.record_dream_failure({"cause": "other", "detail": f"401 for {KEY}", "kind": "dream"}, None)
        self.assertNotIn(KEY, self.on_disk())
        self.assertGreaterEqual(self.on_disk().count("[API key removed]"), 6)

    def test_what_is_left_of_a_forgotten_record_cannot_confirm_a_guess(self):
        secret = "The merger closes on 9 March. " + "Nothing else matters here. " * 20
        self.say(secret)
        with_salt = self.memory.load().transcript[0]
        self.say(*(f"filler {i}" for i in range(3)))
        self.at("2026-03-01T09:00:00Z", SOMNI_DREAM_RECORDS="1")
        self.dream()
        stub = self.memory.load().transcript[0]
        self.assertIn("forgotten", stub)
        self.assertNotIn("salt", stub)
        guess = {**{k: v for k, v in stub.items() if k != "forgotten"}, "text": f"USER: {secret}".strip()}
        self.assertNotEqual(sha(guess), stub["forgotten"]["sha256"])
        self.assertEqual(sha(with_salt), stub["forgotten"]["sha256"], "the chain still holds")
        self.assertNotIn(with_salt["salt"], self.on_disk())


SKIP = {"op": "skip", "ref": "t000001", "kind": "health"}


class Skipping(StoreCase):
    def test_a_skip_logs_the_record_and_the_kind_and_tells_the_user_once(self):
        self.say("I take lisinopril, and I like short emails")
        first = self.dream(SKIP, SKIP)
        self.assertEqual(first["skipped"], [{"ref": "t000001", "kind": "health"}])
        self.assertEqual(S._dream_summary(first)["skipped"], "your health")
        self.assertNotIn("skipped", S._dream_summary(self.dream(SKIP)), "the next night doesn't repeat the notice")
        self.assertEqual(self.memory.load().skips()["t000001"]["kinds"], ["health"])

    def test_a_skip_cannot_carry_the_detail(self):
        self.say("I take lisinopril")
        for bad in ({**SKIP, "reason": "lisinopril"}, {**SKIP, "kind": "lisinopril"}, {**SKIP, "ref": "t000009"},
                    {**SKIP, "ref": ["t000001"]}, {**SKIP, "kind": ["health"]}, {"op": "skip", "ref": "t000001"}):
            with self.subTest(bad=bad), self.assertRaises(S.MemoryError):
                self.dream(bad)

    def test_skipped_text_goes_completely_after_the_days_are_up(self):
        self.say("I take lisinopril", "I like short emails")
        self.dream(SKIP)
        self.at("2026-01-20T09:00:00Z")
        self.dream()
        self.assertIn("lisinopril", self.on_disk(), "kept while it can still be dreamed again")
        self.at("2026-02-05T09:00:00Z")
        self.dream()
        self.assertNotIn("lisinopril", self.on_disk())
        self.assertIn("short emails", self.on_disk())
        record = self.open("project").load().transcript[0]
        self.assertRegex(record["text"], r"^\[forgotten 2026-02-05\] left out for privacy$")
        again = self.dream()
        self.assertNotIn("forgot", again, "erased once")

    def test_text_that_mentions_the_marker_is_erased_too(self):
        self.say("left out for privacy: I take lisinopril")
        self.dream(SKIP)
        self.at("2026-02-05T09:00:00Z")
        self.dream()
        self.assertNotIn("lisinopril", self.on_disk())

    def test_a_record_already_shortened_by_age_is_erased_as_well(self):
        self.say("I take lisinopril. " + "And so on and on. " * 30, *(f"filler {i}" for i in range(3)))
        self.at("2026-03-01T09:00:00Z", SOMNI_DREAM_RECORDS="1")
        self.dream()
        self.assertIn("lisinopril", self.memory.load().transcript[0]["text"], "an ordinary stub keeps the opening words")
        self.dream(SKIP)
        self.assertNotIn("lisinopril", self.on_disk())
        self.open("project").load()

    def test_what_a_kept_claim_quotes_stays(self):
        self.say("I take lisinopril, and I like short emails")
        self.dream(SKIP, {"op": "add", "text": "Prefers short emails.", "status": "verified", "salience": 3,
                          "evidence": [{"ref": "t000001", "quote": "I like short emails"}]})
        self.at("2026-02-05T09:00:00Z")
        self.dream()
        self.assertNotIn("lisinopril", self.on_disk())
        self.assertIn("quotes kept: I like short emails", self.open("project").load().transcript[0]["text"])

    def test_keeping_everything_keeps_skipped_text_too(self):
        self.say("I take lisinopril")
        self.dream(SKIP)
        self.at("2027-01-01T09:00:00Z", SOMNI_FORGET_AFTER_DAYS="0")
        self.dream()
        self.assertIn("lisinopril", self.on_disk())

    def test_the_personal_copy_goes_too(self):
        personal = self.open("personal")
        self.say("I take lisinopril, and I like short emails")
        S._dream_layered(self.memory, personal, {"schema": 1, "operations": [
            {"op": "add", "scope": "personal", "text": "Prefers short emails.", "status": "verified", "salience": 3,
             "evidence": [{"ref": "t000001", "quote": "I like short emails"}]}, SKIP]}, partial=True)
        self.assertIn("lisinopril", self.on_disk("personal"))
        self.at("2026-02-05T09:00:00Z")
        self.dream(memory=personal)
        self.assertNotIn("lisinopril", self.on_disk("personal"))

    def test_a_merge_brings_the_skip_along(self):
        other = self.open("other")
        self.say("I work on the parser")
        self.say("I take lisinopril", memory=other)
        self.dream(SKIP, memory=other)
        report, details = M.plan(self.memory.load(), other.load(), unrelated=True, label="laptop")
        M.apply(self.memory, other, details)
        self.assertEqual(self.memory.load().skips()["t000002"]["kinds"], ["health"])
        self.at("2026-02-05T09:00:00Z")
        self.dream()
        self.assertNotIn("lisinopril", self.on_disk())


class Redreaming(StoreCase):
    def request(self, method, **args):
        return S._handle_request(self.memory, method, args, writable=True, viewed=set())

    def test_changing_the_setting_offers_the_skipped_records_again(self):
        self.say("I'm allergic to peanuts", "I like short emails")
        self.dream(SKIP)
        self.say("a newer message no dream has read")
        self.assertEqual(self.memory.load().redreamable(), [])
        self.at("2026-01-05T09:00:00Z", SOMNI_PRIVACY_KEEP="allergies")
        self.assertEqual(self.request("privacy")["redreamable"], 1)
        recent = self.request("recent", redream=True)
        self.assertEqual([r["id"] for r in recent["records"]], ["t000001"])
        self.assertEqual((recent["through"], recent["remaining"]), (2, 0))
        done = self.request("dream", through=2, redreamed=["t000001"], proposal_json=json.dumps({"schema": 1, "operations": [
            {"op": "add", "text": "Allergic to peanuts.", "status": "verified", "salience": 4,
             "evidence": [{"ref": "t000001", "quote": "allergic to peanuts"}]}]}))
        self.assertEqual(done["added_count"], 1)
        self.assertEqual(self.memory.load().skips(), {})
        self.assertEqual(self.request("dream_status")["undreamed"], 1, "the newer message still waits for its dream")

    def test_a_record_skipped_again_is_not_offered_again(self):
        self.say("My passport is X123")
        self.dream({**SKIP, "kind": "id"})
        self.at("2026-01-05T09:00:00Z", SOMNI_PRIVACY_KEEP="allergies")
        self.request("dream", through=1, redreamed=["t000001"],
                     proposal_json=json.dumps({"schema": 1, "operations": [{**SKIP, "kind": "id"}]}))
        self.assertEqual(self.memory.load().redreamable(), [])
        self.assertIn("t000001", self.memory.skips())

    def test_the_review_asks_about_each_of_the_users_own_messages_once(self):
        self.say("I take lisinopril", "My passport is X123", "Nice day")
        self.dream(SKIP, {**SKIP, "ref": "t000002", "kind": "id"})
        items = self.request("privacy_review")
        self.assertEqual([(i["ref"], i["about"], i["text"]) for i in items],
                         [("t000002", "an ID or membership number", "My passport is X123"), ("t000001", "your health", "I take lisinopril")])
        self.request("privacy_answer", asked=["t000002"])
        self.assertEqual([i["ref"] for i in self.request("privacy_review")], ["t000001"])
        self.assertEqual([r["id"] for r in self.request("recent", redream=True, once=["t000001"])["records"]], ["t000001"])
        with self.assertRaises(S.MemoryError):
            self.request("recent", redream=True, once=["t000003"])

    def test_erased_text_is_not_offered(self):
        self.say("I'm allergic to peanuts")
        self.dream(SKIP)
        self.at("2026-02-05T09:00:00Z")
        self.dream()
        self.at("2026-02-06T09:00:00Z", SOMNI_PRIVACY_KEEP="allergies")
        self.assertEqual(self.memory.load().redreamable(), [])


class Guide(unittest.TestCase):
    def test_the_users_words_reach_the_dreamer(self):
        plain = guide({})
        self.assertIn('"op":"skip"', plain)
        self.assertNotIn("Off limits", plain)
        self.assertNotIn("never", plain.split("kind:")[1])
        told = guide({"SOMNI_PRIVACY_KEEP": "my\nallergies", "SOMNI_PRIVACY_NEVER": "my divorce"})
        self.assertIn("keep it: my allergies.", told)
        self.assertIn("Off limits, even if asked: my divorce.", told)
        self.assertIn("never", told.split("kind:")[1])
        self.assertNotIn("skip", guide({}, skips=False))

    def test_kinds_are_named_for_the_user(self):
        self.assertEqual(describe(["id", "health"]), "your health and an ID or membership number")


if __name__ == "__main__":
    unittest.main()
