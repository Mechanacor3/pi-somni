#!/usr/bin/env python3
"""What Somni must not keep: secrets masked before they reach a log, and nothing guessable left of a forgotten record."""
import json
import os
import pathlib
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from somni import merge as M  # noqa: E402
from somni import store as S  # noqa: E402
from somni import privacy as P  # noqa: E402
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

    def test_quoted_passphrases_are_masked_as_one_value(self):
        for text in ('{"password": "a long test phrase 1234!", "port": 80}', "passphrase='a long test phrase'",
                     'the password is "a long test phrase"', r'password="a long \"test\" phrase"'):
            with self.subTest(text):
                masked, kinds = mask(text)
                self.assertEqual(kinds, ["secret"])
                self.assertNotIn(" phrase", masked)
                self.assertEqual(mask(masked), (masked, []))
        self.assertTrue(mask('{"password": "a long test phrase", "port": 80}')[0].endswith('", "port": 80}'))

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
        env = {"SOMNI_NOW": moment, "SOMNI_PRIVACY_KEEP": "", "SOMNI_PRIVACY_NEVER": "", "SOMNI_PRIVACY_SECRETS": "",
               "SOMNI_PRIVACY_FILTER": "", **settings}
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

    def request(self, method, **args):
        return S._handle_request(self.memory, method, args, writable=True, viewed=set())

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

    def test_secrets_can_be_hinted_at_or_kept_when_the_user_says_so(self):
        text = f"config.py line 3: {KEY}\nDB_PASSWORD=s3cr3t-Pa55"
        for mode, shown in (("hint", "config.py line 3: [API key sk-p…i9J0 removed]\nDB_PASSWORD=[secret removed]"),
                            ("keep", text), ("kep", "config.py line 3: [API key removed]\nDB_PASSWORD=[secret removed]")):
            with self.subTest(mode=mode):
                self.at("2026-01-01T09:00:00Z", SOMNI_PRIVACY_SECRETS=mode)
                ref, = self.say(text)
                self.assertEqual(self.memory.load().transcript[-1]["text"], f"USER: {shown}")
                self.dream({"op": "add", "text": f"Found: {text}", "status": "uncertain", "salience": 3, "evidence": [{"ref": ref}]})
                self.assertEqual(list(self.memory.load().claims.values())[-1]["text"], f"Found: {shown}")
                asks = S._handle_request(self.memory, "secrets_in", {"texts": [text, None]}, writable=True)
                self.assertEqual(asks, [] if mode == "keep" else ["API key", "secret"])
        self.assertEqual(mask(f"[API key sk-p…i9J0 removed] {KEY}", hint=True)[1], ["API key"])
        self.assertEqual(self.memory.secrets_held(), (1, 1), "the doctor counts what was kept")
        self.at("2026-01-01T09:00:00Z", SOMNI_PRIVACY_SECRETS="keep")
        self.memory.record_dream_failure({"cause": "other", "detail": f"401 for {KEY}", "kind": "dream"}, None)
        self.assertNotIn(KEY, (self.root / "project" / "somni-v1" / S.FAILURES_FILE).read_text())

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
        self.assertNotIn("lisinopril", self.on_disk("personal"))
        self.assertIn("I like short emails", self.on_disk("personal"))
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


class Insisting(StoreCase):
    """Like git add -f: told it is left out, the user says to keep it anyway."""

    def note(self, text, ref, memory=None, **options):
        memory = memory or self.memory
        memory.load().set_phase("open")
        claim = memory.add_note(text, "uncertain", [{"ref": ref}], 3, insisted=True, **options)
        memory.set_phase("closed")
        return claim

    def test_it_is_an_ordinary_claim_that_dreams_cannot_drop_for_privacy(self):
        ref, = self.say("remember my divorce hearing is on 9 March")
        claim = self.note("The user's divorce hearing is on 9 March.", ref)
        retract = {"op": "retract", "claim_id": claim, "evidence": [{"ref": ref}]}
        with self.assertRaisesRegex(S.MemoryError, "insisted"):
            self.dream({**retract, "reason": "privacy"})
        self.assertNotIn("insisted", self.memory.note_log[0]["claim"], "the claim itself keeps its 0.11 form")
        self.dream({"op": "update", "claim_id": claim, "text": "The hearing moved to 12 March.", "status": "uncertain", "salience": 3,
                    "evidence": [{"ref": self.say("the hearing moved to 12 March")[0]}]})
        fresh = self.open("project")
        self.assertTrue(fresh.claims["n000002"]["insisted"], "what replaces it is kept at their word too")
        self.assertTrue(fresh.related_claims(fresh.transcript)[0]["insisted"])
        self.dream({**retract, "claim_id": "n000002", "reason": "the hearing was cancelled"})
        self.assertEqual(self.memory.load().claims["n000002"]["state"], "retracted", "other reasons still count")

    def test_the_user_is_not_told_again_that_it_is_left_out(self):
        ref, = self.say("remember I take lisinopril")
        self.note("Takes lisinopril.", ref)
        self.assertNotIn("skipped", S._dream_summary(self.dream(SKIP)))
        self.assertEqual(self.memory.load().privacy_review(), [])

    def test_a_secret_stays_in_that_claim_and_what_replaces_it_only(self):
        ref, = self.say(f"remember the door key {KEY}")
        self.memory.removed_secrets()
        claim = self.note(f"The door key is {KEY}.", ref)
        self.assertEqual(self.memory.removed_secrets(), {})
        other = KEY[:-4] + "Zz99"
        self.dream({"op": "correct", "claim_id": claim, "text": f"The front door key is {KEY}.", "evidence": [{"ref": ref}]},
                   {"op": "add", "text": f"A key is {KEY}.", "status": "uncertain", "salience": 3, "evidence": [{"ref": ref}]},
                   {"op": "correct", "claim_id": "n000002", "text": f"Keys: {KEY} and {other}.", "evidence": [{"ref": ref}]})
        texts = [c["text"] for c in self.memory.load().claims.values()]
        self.assertEqual(texts[1:3], [f"The front door key is {KEY}.", "A key is [API key removed]."])
        self.assertNotIn(other, self.on_disk())
        self.assertNotIn(KEY, (self.root / "project" / "somni-v1" / "transcript.jsonl").read_text())

    def test_keep_this_one_in_a_redream_counts_as_insisting(self):
        self.say("I'm allergic to peanuts")
        self.dream(SKIP)
        S._handle_request(self.memory, "dream", {"through": 1, "redreamed": ["t000001"], "once": ["t000001"],
                          "proposal_json": json.dumps({"schema": 1, "operations": [
                              {"op": "add", "text": "Allergic to peanuts.", "status": "uncertain", "salience": 3,
                               "evidence": [{"ref": "t000001"}]}]})}, writable=True, viewed=set())
        self.assertTrue(self.memory.load().claims["n000001"]["insisted"])

    def test_it_survives_a_merge_and_the_personal_store_and_is_never_shared(self):
        other = self.open("other")
        self.say("I work on the parser")
        ref, = self.say("remember I take lisinopril", memory=other)
        self.note("Takes lisinopril.", ref, memory=other)
        _, details = M.plan(self.memory.load(), other.load(), unrelated=True, label="laptop")
        M.apply(self.memory, other, details)
        self.assertTrue(self.memory.load().claims["n000001"]["insisted"])
        material = S._handle_request(self.memory, "share_material", {"topic": ""}, writable=True)
        self.assertNotIn("lisinopril", material["claims"])
        personal = self.open("personal")
        self.memory.set_phase("open")
        S._handle_request(self.memory, "note", {"text": "Takes lisinopril.", "status": "uncertain", "salience": 3, "scope": "personal",
                                                "evidence": [{"ref": "t000002"}], "insisted": True}, writable=True, personal=personal)
        self.assertTrue(personal.load().claims["n000001"]["insisted"])


class Redreaming(StoreCase):
    def test_changing_the_setting_offers_the_skipped_records_again(self):
        self.say("I'm allergic to peanuts", "I like short emails")
        self.dream(SKIP)
        self.say("a newer message no dream has read")
        self.assertEqual(self.memory.load().redreamable(), [])
        self.at("2026-01-05T09:00:00Z", SOMNI_PRIVACY_KEEP="allergies")
        self.assertEqual(self.request("privacy")["redreamable"], 1)
        recent = self.request("recent", redream=["t000001"])
        self.assertEqual([r["id"] for r in recent["records"]], ["t000001"])
        self.assertEqual((recent["through"], recent["remaining"]), (2, 0))
        done = self.request("dream", through=2, redreamed=["t000001"], proposal_json=json.dumps({"schema": 1, "operations": [
            {"op": "add", "text": "Allergic to peanuts.", "status": "verified", "salience": 4,
             "evidence": [{"ref": "t000001", "quote": "allergic to peanuts"}]}]}))
        self.assertEqual(done["added_count"], 1)
        self.assertEqual(self.memory.load().skips(), {})
        self.assertEqual(self.request("dream_status")["undreamed"], 1, "the newer message still waits for its dream")

    def test_off_personal_store_keeps_an_allowed_personal_fact_in_the_project_on_redream(self):
        self.say("I'm allergic to peanuts")
        self.dream(SKIP)
        self.at("2026-01-05T09:00:00Z", SOMNI_PRIVACY_KEEP="allergies")
        result = self.request("dream", through=1, redreamed=["t000001"], proposal_json=json.dumps({"schema": 1, "operations": [
            {"op": "add", "scope": "personal", "text": "Allergic to peanuts.", "status": "uncertain",
             "evidence": [{"ref": "t000001"}]}]}))
        self.assertEqual((result["added_count"], result.get("personal_skipped", 0)), (1, 0))
        self.assertEqual(self.memory.load().redreamable(), [])
        self.assertEqual([c["text"] for c in self.memory.claims.values()], ["Allergic to peanuts."])

    def test_a_record_skipped_again_is_not_offered_again(self):
        self.say("My passport is X123")
        self.dream({**SKIP, "kind": "id"})
        self.at("2026-01-05T09:00:00Z", SOMNI_PRIVACY_KEEP="allergies")
        self.request("dream", through=1, redreamed=["t000001"],
                     proposal_json=json.dumps({"schema": 1, "operations": [{**SKIP, "kind": "id"}]}))
        self.assertEqual(self.memory.load().redreamable(), [])
        self.assertIn("t000001", self.memory.skips())

    def test_only_what_the_settings_allow_reaches_a_redream(self):
        self.say("I'm allergic to peanuts", "I see a therapist", "My passport is X123")
        self.dream(SKIP, {**SKIP, "ref": "t000002"}, {**SKIP, "ref": "t000003", "kind": "id"})
        self.assertEqual(self.request("allow_question", done=[])["refs"], [], "nothing changed")
        self.at("2026-01-05T09:00:00Z", SOMNI_PRIVACY_KEEP="my allergies, my Passport")
        ask = self.request("allow_question", done=[])
        self.assertEqual(ask["refs"], ["t000001", "t000002", "t000003"])
        self.assertIn("The user allowed: my allergies, my Passport", ask["prompt"])
        self.assertIn("## Message 2 (left out as: health)\nUSER: I see a therapist", ask["prompt"])
        reply = {"messages": [{"message": 1, "detail": "a nut allergy", "by": "my allergies"}, {"message": 2, "detail": "therapy", "by": None},
                              {"message": 9, "by": "my allergies"}]}
        out = self.request("allow_answer", refs=ask["refs"], reply=json.dumps(reply))
        self.assertEqual(out, {"allowed": {"t000001": "my allergies"}, "refused": ["t000002"], "rest": "your health and an ID or membership number"})
        memory = self.memory.load()
        self.assertEqual(memory.redreamable(), ["t000001", "t000003"], "the refused one is settled, the unanswered one still waits")
        self.assertEqual(memory.dreams[-1]["redreamed"], ["t000002"])
        self.assertIn("t000002", memory.skips())
        self.assertEqual(self.request("allow_question", done=["t000001"])["refs"], ["t000003"])

    def test_a_dream_cannot_quietly_overrule_what_the_user_allowed(self):
        self.say("I'm allergic to peanuts", "Ticket 88123 is open")
        self.dream(SKIP, {**SKIP, "ref": "t000002", "kind": "id"})
        os.environ["SOMNI_PRIVACY_KEEP"] = "my allergies"
        args = {"through": 2, "redreamed": ["t000001", "t000002"], "allowed": {"t000001": "my allergies", "t000002": "ordinary"}}
        submit = lambda *ops, **more: self.request("dream", **args, **more, proposal_json=json.dumps({"schema": 1, "operations": ops}))  # noqa: E731
        for ops in ([], [SKIP]):
            with self.assertRaisesRegex(S.MemoryError, r'allowed in t000001 \(allowed: "my allergies"\)\. Their own setting'):
                submit(*ops, check=True)
        add = {"op": "add", "text": "Allergic to peanuts.", "status": "uncertain", "salience": 3, "evidence": [{"ref": "t000001"}]}
        submit({**SKIP, "ref": "t000001"}, check=False)  # the last attempt is taken as it is
        args["redreamed"] = ["t000001"]
        self.assertEqual(submit(add, check=True)["added_count"], 1)

    def test_words_the_user_never_wrote_allow_nothing(self):
        answer = lambda by: P.allow_answers(json.dumps({"messages": [{"message": 1, "by": by}]}), ["t000001"],  # noqa: E731
                                            {"SOMNI_PRIVACY_KEEP": "my allergies, what I eat"})["t000001"]
        self.assertEqual([answer(by) for by in ("My allergies", "what i eat.", "ordinary", "my health", "all", "", None, 3)],
                         ["My allergies", "what i eat.", "ordinary", None, None, None, None, None])
        for reply in ("", "no idea", '{"messages": 4}', '{"messages": [{"message": 1}]}', "{"):
            self.assertEqual(P.allow_answers(reply, ["t000001"], {}), {})

    def test_after_a_night_the_days_skips_are_judged_once_and_only_if_something_is_allowed(self):
        def skip(ref, **args):
            self.request("dream", strict=True, proposal_json=json.dumps({"schema": 1, "operations": [{**SKIP, "ref": ref}]}), **args)
        self.say("I'm allergic to peanuts")
        skip("t000001")
        self.assertEqual(self.request("allow_question", dream="d000001")["refs"], [])
        self.assertEqual(self.memory.load().redreamable(), [], "nothing is allowed, so there is nothing to compare")
        os.environ["SOMNI_PRIVACY_KEEP"] = "allergies"
        self.say("I take lisinopril", "I take iron")
        skip("t000002", live=True)
        skip("t000003")
        self.assertEqual(self.request("allow_question", dream="d000003")["refs"], ["t000002", "t000003"], "the daydream's too")
        self.assertEqual(self.memory.load().redreamable(), ["t000001", "t000002", "t000003"], "also if the call fails")
        out = self.request("allow_answer", refs=["t000002", "t000003"],
                           reply='{"messages": [{"message": 1, "by": null}, {"message": 2, "by": null}]}')
        self.assertEqual((out["allowed"], out["rest"], self.memory.load().redreamable()), ({}, "your health", ["t000001"]))
        self.assertEqual(self.request("allow_question", dream="d000003")["refs"], [])

    def test_the_review_asks_about_each_of_the_users_own_messages_once(self):
        self.say("I take lisinopril", "My passport is X123", "Nice day")
        self.dream(SKIP, {**SKIP, "ref": "t000002", "kind": "id"})
        items = self.request("privacy_review")
        self.assertEqual([(i["ref"], i["about"], i["text"]) for i in items],
                         [("t000002", "an ID or membership number", "My passport is X123"), ("t000001", "your health", "I take lisinopril")])
        self.request("privacy_answer", asked=["t000002"])
        self.assertEqual([i["ref"] for i in self.request("privacy_review")], ["t000001"])
        self.assertEqual([r["id"] for r in self.request("recent", redream=["t000001"])["records"]], ["t000001"])
        with self.assertRaises(S.MemoryError):
            self.request("recent", redream=["t000003"])

    def test_erased_text_is_not_offered(self):
        self.say("I'm allergic to peanuts")
        self.dream(SKIP)
        self.at("2026-02-05T09:00:00Z")
        self.dream()
        self.at("2026-02-06T09:00:00Z", SOMNI_PRIVACY_KEEP="allergies")
        self.assertEqual(self.memory.load().redreamable(), [])


class FilterOff(StoreCase):
    """privacy.filter: off, the user's "keep everything"."""

    def test_secrets_are_kept_unless_the_user_chose_otherwise(self):
        key = "sk-proj-abcdefghij0123456789"
        for settings, kept in (({"SOMNI_PRIVACY_FILTER": "0"}, True), ({"SOMNI_PRIVACY_FILTER": "off"}, False),
                               ({"SOMNI_PRIVACY_FILTER": "0", "SOMNI_PRIVACY_SECRETS": "mask"}, False)):
            with self.subTest(settings=settings):
                self.at("2026-01-01T09:00:00Z", **settings)
                name = f"p{len(list(self.root.iterdir()))}"
                self.say(f"the key is {key}", memory=self.open(name))
                self.assertEqual(key in self.on_disk(name), kept)

    def test_what_was_left_out_comes_back_without_asking_a_model(self):
        self.say("I take lisinopril", "I owe the bank 900")
        self.dream(SKIP, {**SKIP, "ref": "t000002", "kind": "money"}, strict=True)
        self.at("2026-01-02T09:00:00Z", SOMNI_PRIVACY_FILTER="0")
        self.assertEqual(self.memory.load().redreamable(), ["t000001", "t000002"])
        asked = self.request("allow_question")
        out = self.request("allow_answer", refs=asked["refs"], reply=asked["reply"])
        self.assertEqual((out["allowed"], out["refused"]), ({"t000001": "everything", "t000002": "everything"}, []))
        self.at("2026-01-02T09:00:00Z", SOMNI_PRIVACY_FILTER="0", SOMNI_PRIVACY_NEVER="my debts")
        asked = self.request("allow_question")
        self.assertNotIn("reply", asked, "something is off limits, so the messages have to be compared with that")
        self.assertIn("The user allowed: everything, except what is off limits", asked["prompt"])
        out = self.request("allow_answer", refs=asked["refs"],
                           reply='{"messages": [{"message": 1, "by": "all"}, {"message": 2, "by": null}]}')
        self.assertEqual((out["allowed"], out["refused"]), ({"t000001": "everything"}, ["t000002"]))

    def test_a_dream_that_still_leaves_something_out_is_told_while_it_can_fix_that(self):
        self.say("I take lisinopril")
        self.at("2026-01-01T10:00:00Z", SOMNI_PRIVACY_FILTER="0", SOMNI_PRIVACY_NEVER="my debts")
        pass_ = lambda **skip: json.dumps({"schema": 1, "operations": [{**SKIP, **skip}]})  # noqa: E731
        with self.assertRaisesRegex(S.MemoryError, "turned the privacy filter off, so nothing in t000001"):
            self.request("dream", proposal_json=pass_(), check=True)
        self.request("dream", proposal_json=pass_(kind="never"), check=True)
        self.assertEqual(self.memory.load().skips()["t000001"]["current"], True)

    def test_the_filter_itself_does_not_change_how_older_passes_compare(self):
        with_filter = P.fingerprint("salt", {"SOMNI_PRIVACY_KEEP": "tea"})
        self.assertEqual(P.fingerprint("salt", {"SOMNI_PRIVACY_KEEP": "tea", "SOMNI_PRIVACY_FILTER": "1"}), with_filter)
        off = {"SOMNI_PRIVACY_KEEP": "tea", "SOMNI_PRIVACY_FILTER": "0"}
        self.assertNotEqual(P.fingerprint("salt", off), with_filter)
        self.assertEqual(P.fingerprint("salt", off, strict=True), P.fingerprint("salt", off))


class BeforeSaving(StoreCase):
    """A daydream or journal entry asks what the user allows before it is saved."""

    def test_only_known_records_are_compared_and_nothing_is_written(self):
        self.say("I'm allergic to peanuts", "I owe the bank 900", "Lunch is at noon")
        skips = [{"ref": "t000001", "kind": "health"}, {"op": "skip", "ref": "t000002", "kind": "money"}, {"ref": "t000009", "kind": "id"},
                 {"ref": "t000003", "kind": "never"}, {"ref": ["t000003"], "kind": "id"}, "t000003"]
        self.assertEqual(self.request("allow_among", skips=skips)["refs"], [], "nothing is allowed")
        os.environ["SOMNI_PRIVACY_KEEP"] = "allergies"
        before = self.on_disk()
        asked = self.request("allow_among", skips=skips)
        self.assertEqual(asked["refs"], ["t000001", "t000002"])
        self.assertIn("left out as: money", asked["prompt"])
        out = self.request("allow_among", skips=skips, reply='{"messages": [{"message": 1, "by": "allergies"}, {"message": 2, "by": "money"}]}')
        self.assertEqual(out, {"allowed": {"t000001": "allergies"}}, "the user never said money")
        self.assertEqual(self.on_disk(), before)
        self.assertEqual(self.request("allow_among", skips="all")["refs"], [])


class Guide(unittest.TestCase):
    def test_with_the_filter_off_nothing_is_too_private_but_what_is_off_limits(self):
        off = {"SOMNI_PRIVACY_FILTER": "0"}
        for options in ({}, {"strict": True}, {"skips": False}, {"skips": False, "strict": True, "listed": True}):
            with self.subTest(options=options):
                told = guide(off, **options)
                self.assertIn("wants everything remembered", told)
                self.assertNotIn("skip", told)
                self.assertNotIn("left_out", told)
                self.assertIn("The one exception is what they put off limits themselves: my divorce.", guide({**off, "SOMNI_PRIVACY_NEVER": "my divorce"}, **options))
        self.assertIn('"kind":"never"', guide({**off, "SOMNI_PRIVACY_NEVER": "my divorce"}))

    def test_the_journal_names_what_it_leaves_out_when_the_settings_may_allow_it(self):
        strict = {"skips": False, "strict": True}
        self.assertNotIn("left_out", guide({}, **strict))
        told = guide({"SOMNI_PRIVACY_KEEP": "allergies"}, **strict, listed=True)
        self.assertIn('{"ref":"t000012","kind":"health"} to left_out', told)
        self.assertNotIn("allergies.", told, "a writer that reads of exceptions makes more of its own")

    def test_the_users_words_reach_the_dreamer(self):
        plain = guide({})
        self.assertIn('"op":"skip"', plain)
        self.assertNotIn("off limits", plain)
        self.assertNotIn("has allowed", plain)
        self.assertNotIn("never", plain.split("kind:")[1])
        told = guide({"SOMNI_PRIVACY_KEEP": "my\nallergies", "SOMNI_PRIVACY_NEVER": "my divorce"})
        self.assertIn("The user has allowed these, so keep them like any other fact, even where that list covers them: my allergies.", told)
        self.assertTrue(told.endswith("Don't skip what the user has allowed (my allergies): add it. "))
        self.assertIn("off limits, whatever else is said here: my divorce.", told)
        self.assertIn("never", told.split("kind:")[1])
        self.assertEqual(guide({"SOMNI_PRIVACY_KEEP": "allergies"}, strict=True), plain)
        self.assertNotIn("skip", guide({}, skips=False))
        self.assertIn("gist that names it without the value", guide({"SOMNI_PRIVACY_SECRETS": "keep"}))

    def test_kinds_are_named_for_the_user(self):
        self.assertEqual(describe(["id", "health"]), "your health and an ID or membership number")


if __name__ == "__main__":
    unittest.main()
