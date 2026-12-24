"""Names, bounds and patterns the rest of the memory shares. No code depends on their order."""

import json
import pathlib
import re

STORE_DIR = "somni-v1"
SCHEMA = 1
ZERO_HASH = "0" * 64
MAX_RECORD_BYTES = 8_192
MAX_NOTE_BYTES = 4_096
MAX_GIST_BYTES = 160
MAX_INPUT_BYTES = 65_536
MAX_DREAM_OPERATIONS = 128  # one pass: settling a busy day's claims takes an operation each; its bytes are capped too
MAX_CLAIMS = 4_096  # of every state: replaced and retracted claims stay as history. 512 before 0.14.2
MAX_TRANSCRIPT_RECORDS = 65_536
MAX_DREAM_PASSES = 4_096
MAX_LOG_BYTES = 16 * 1024 * 1024  # per file; long logs are sealed into segments well before this
SEGMENT_DIR = "segments"
SEGMENT_BYTES = 8 * 1024 * 1024  # seal a live log before an append takes it past this
SEGMENTED_LOGS = ("transcript.jsonl", "notes.jsonl", "dreams.jsonl")
MAX_INJECTION_BYTES = 8_192
DEFAULT_DREAM_RECORD_BYTES = 1_500
DEFAULT_DREAM_RECORDS = 120
DEFAULT_IMAGE_BYTES = 256 * 1024
MAX_IMAGE_BYTES = 2 * 1024 * 1024
MAX_IMAGE_INPUT = 4 * 1024 * 1024  # raw before optional downscaling
MAX_RECORD_IMAGES = 4
MAX_RECORD_CALLS = 64  # an action word's nested-call timings on its result record
MAX_CALL_MS = 86_400_000
MAX_IMAGE_STORE_BYTES = 64 * 1024 * 1024
MAX_BACKEND_REQUEST = 512 * 1024 + MAX_RECORD_IMAGES * ((MAX_IMAGE_INPUT + 2) // 3 * 4)
IMAGE_SUFFIX = {"image/png": "png", "image/jpeg": "jpg", "image/webp": "webp", "image/gif": "gif"}
SHA256 = re.compile(r"^[0-9a-f]{64}$")
# Per-store overrides (set once at create time, recorded in the manifest).
LIMIT_KEYS = {"max_transcript_records": 1_048_576, "max_claims": 4_096, "max_record_bytes": 32_768,
              "max_dream_passes": 1_048_576}
DEFAULT_INJECTION_BYTES = 4_096
SAFE_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
CLAIM_ID = re.compile(r"^n[0-9]{6}$")
SLUG_SEGMENT = r"[a-z0-9][a-z0-9-]{0,63}"
MAX_PAGE_DEPTH = 3  # a slug may be a path: folder/subfolder/page
SLUG_PATH = rf"{SLUG_SEGMENT}(?:/{SLUG_SEGMENT}){{0,{MAX_PAGE_DEPTH - 1}}}"
PAGE_SLUG = re.compile(rf"^{SLUG_PATH}$")
RESERVED_PAGES = frozenset({"index", "claims"})  # vault files Somni renders itself
LINK_STYLES = ("markdown", "wikilink")
MAX_PAGES = 512
MAX_PAGE_BYTES = 6_144
WIKILINK = re.compile(rf"\[\[({SLUG_PATH})(?:\|([^\]\n]{{1,160}}))?\]\]")
CLAIM_CITE = re.compile(r"\[(n[0-9]{6})\]")
VAULT_DIR = "vault"
JOURNAL_DIR = "journal"  # vault/journal/yyyy/mm/dd.md; no wiki page may live there
JOURNAL_DATE = re.compile(r"^[0-9]{4}-[0-9]{2}-[0-9]{2}$")
RECORD_CITE = re.compile(r"\[(t[0-9]{6})\]")
MAX_JOURNAL_BYTES = 8_192
JOURNAL_DAY_BYTES = 393_216  # what one journal pass reads of its day, about 100k tokens
JOURNAL_RECORD_MIN = 400  # each record's excerpt when the day is too long to read whole
MAX_JOURNAL_CLAIMS = 80
ACTIONS_DIR = "actions"
ACTION_OPS = frozenset({"define_action", "revise_action", "retire_action"})
MAX_ACTION_FILE_BYTES = 16384
ACTION_TOOLS_FILE = "action-tools.json"  # tool declarations seen in recording sessions; a cache, not evidence
SKIPPED_STUB = "left out for privacy"
ERASED_STUB = "erased by the user"
AMNESIA_READY = ".amnesia-ready"  # a checked rewrite of the logs that only has to be put in place (amnesia.py)
PRIVACY_ASKED = "privacy-asked.json"  # beside the logs, not part of them
EVIDENCE_KINDS = ("quote", "image", "record")
FAILURES_FILE = "dream-failures.jsonl"  # dream attempts that committed nothing; diagnostics, not evidence
FAILURE_CAUSES = ("provider_error", "no_submission", "all_rejected", "invalid_submission", "budget_exhausted",
                  "timeout", "other")
FAILURE_KINDS = ("dream", "wiki", "daydream", "deepsleep", "journal")
# Where a failure came from. A dream that ran and was refused, gave up or used its budget is an outcome, not a fault:
# its cause says so, and it has no category.
FAILURE_CATEGORIES = ("api_error", "tool_error", "somni_bug", "unknown")
FAILURE_STAGES = ("model", "read", "submit", "worker")  # waiting for the model, reading evidence, saving, a daydream's own Pi
CAUSE_CATEGORY = {"provider_error": "api_error", "timeout": "unknown", "other": "unknown"}
MAX_FAILURES_BYTES = 1 << 20  # past this the oldest half is dropped; the counts say how many were dropped
def _somni_version():
    try:
        return json.loads((pathlib.Path(__file__).resolve().parents[2] / "package.json").read_text())["version"]
    except (OSError, ValueError, KeyError, TypeError):
        return "unknown"


SOMNI_VERSION = _somni_version()  # stamped on word runs, so a dream can tell runs of older code
CACHE_FILE = "dream-cache.json"  # evidence reads of an unfinished dream, so a retry on the same records needn't repeat them
MAX_CACHE_READS = 32
MAX_CACHE_TEXT = 8_192
MAX_ACTION_TOOLS = 256
MAX_ACTION_TOOL_SCHEMA_BYTES = 4096
EVIDENCE_ID = re.compile(r"^t[0-9]{6}$")
SOURCES = {"ordinary_observation", "tool_result", "agent_output", "outcome"}
SESSIONS_DIR = ".somni-sessions"
PERSONAL = "p:"  # how personal claims and records are named in a project session: p:n000004, p:t000012
PERSONAL_SUBJECT = "personal"
_LOCAL_ID = re.compile(r"(?<![\w:])([nt]\d{6})\b")
MAX_STANDING = 12  # active standing claims: how the user wants work done, listed first in every index
# An outcome is evidence from outside the agent, added afterwards by a harness or a person: a grader's verdict, CI or
# test output, a review comment, the user's "that didn't work". Only `record_outcome` writes one, never a session.
OUTCOME_VERDICTS = ("pass", "fail", "mixed")
OUTCOME_SCAN = 400  # records before an outcome searched for the agent report it judges
OUTCOME_REPORT_CHARS = 400
SUCCESS_CLAIM = re.compile(r"\b(done|fixed|finished|completed?|succeed(?:s|ed)?|success(?:ful(?:ly)?)?|passe[sd]|"
                           r"(?:tests?|checks?|it) pass|works|resolved|solved)\b|\u2705|\u2713", re.I)
# "I can't confirm it is fixed" claims nothing. A denial reaches to the end of its clause; "no errors and it works" is fine.
CLAUSE_END = re.compile(r"[.!?;:\n\u2014]|,|\b(?:but|so|then)\b", re.I)
DENIAL = re.compile(r"\b(?:not|never|cannot|cant|unable|nothing|none|neither|nor|fail(?:s|ed)? to|if|whether|until|unless|"
                    r"(?:needs?|remains?|ha[sd]|have|left) to be)\b|n['\u2019]t\b|\b(?:no|without)\b(?!.*\band\b)", re.I | re.S)
STATUSES = {"verified", "uncertain"}
FILES = ("manifest.json", "state.json", "transcript.jsonl", "notes.jsonl", "dreams.jsonl", "memory.lock")
VERIFIED_FILES = (*FILES, "wiki.jsonl", "journal.jsonl", ".transaction.json", AMNESIA_READY)
FINGERPRINT_BYTES = 64 * 1024  # bound the cost of a quick check on every request
VERIFY_AFTER_ACCESSES = 128
VERIFY_AFTER_SECONDS = 60
LOG_STATE = {
    "transcript.jsonl": ("transcript_count", "transcript_head"),
    "notes.jsonl": ("note_events", "notes_head"),
    "dreams.jsonl": ("dream_count", "dreams_head"),
    "wiki.jsonl": ("wiki_events", "wiki_head"),
    "journal.jsonl": ("journal_events", "journal_head"),
}


LINE_GUTTER = re.compile(r"(?m)^[ \t]*\d+\t")  # the line numbers a read tool puts before each line
QUOTE_MARKUP = set("*_`")
QUOTE_CHARS = str.maketrans({"\u2018": "'", "\u2019": "'", "\u201c": '"', "\u201d": '"', "\u2013": "-", "\u2014": "-"})
MIN_LOCATED_QUOTE = 12


SHOWN_ID = re.compile(r"t\d{6}|(?:p:)?n\d{6}|page:[a-z0-9][a-z0-9/-]*")
FORGOTTEN_PREFIX = "[forgotten "


def _ref_number(ref):
    return int(ref[1:])
DEFAULT_DREAM_IMAGES = 16
MAX_DREAM_IMAGES = 64
