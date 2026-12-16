#!/usr/bin/env python3
"""Somni: bounded, agent-owned layered memory with offline "dreaming".

Follows the hierarchy in "The components of agent memory" (L. Martin, Anthropic
Engineering, 2026-11-06, https://www.anthropic.com/research/components-of-agent-memory).

Layers (all under `<workspace>/somni-v1/`):

  transcript.jsonl  canonical, hash-chained, append-only record of what the agent
                    saw (observations, tool results) and said (its own output).
  segments/         sealed, immutable older parts of the transcript, notes and dream
                    logs; each chain runs on across its segments into the live file.
  notes.jsonl       agent-authored claims.  Every claim cites transcript records;
                    `verified` claims cite exact excerpts or stored images.
  images/           bounded, content-addressed attachments for tool results.
  wiki.jsonl        pages that gather what is known about one subject (the essay's
                    "representations"): markdown written by dreaming, each citing the
                    active claims it rests on and linking (with [[slug]] wikilinks)
                    only to pages that exist at the end of the pass.
  journal.jsonl     a daily journal: notes about one day (local time) written from that day's
                    whole transcript, each note citing the records it comes from.
  vault/            a readable Obsidian-style rendering of the wiki, regenerated after
                    every dream: one note per page with frontmatter and backlinks,
                    index.md, and claims.md with each claim's exact evidence quotes.
                    It is a view; edits there are not read back.
  dreams.jsonl      offline consolidation passes that add, correct (supersede) or
                    retract claims and write or drop pages, each bound to the
                    transcript head it reviewed.

`inject` renders a small index of pages and claims ranked for the current prompt;
`recall` and `recall_pages` retrieve full claims and pages. The store is stdlib-only, makes no
network calls, and reads nothing outside its workspace.  A trusted adapter must
append only text the agent itself already saw or produced.
"""

import argparse
import base64
import binascii
import datetime as _dt
from collections import Counter
from copy import deepcopy
from dataclasses import dataclass
import fcntl
import hashlib
import io
import json
import math
import os
import pathlib
import posixpath
import re
import secrets
import stat
import sys
import tempfile
from time import monotonic


STORE_DIR = "somni-v1"
SCHEMA = 1
ZERO_HASH = "0" * 64
MAX_RECORD_BYTES = 8_192
MAX_NOTE_BYTES = 4_096
MAX_GIST_BYTES = 160
MAX_INPUT_BYTES = 65_536
MAX_DREAM_OPERATIONS = 128  # one pass: settling a busy day's claims takes an operation each; its bytes are capped too
MAX_CLAIMS = 512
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
        return json.loads((pathlib.Path(__file__).resolve().parent.parent / "package.json").read_text())["version"]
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


def _quote_form(text, skip=()):
    """Text without markdown emphasis, line-number gutters and runs of whitespace, with each kept character's
    position in the original."""
    skipped = set()
    for match in skip:
        skipped.update(range(*match.span()))
    out, where, space = [], [], False
    for i, ch in enumerate(text.translate(QUOTE_CHARS)):
        if i in skipped or ch in QUOTE_MARKUP:
            continue
        if ch.isspace():
            space = bool(out)
            continue
        if space:
            out.append(" ")
            where.append(i)
            space = False
        out.append(ch)
        where.append(i)
    return "".join(out), where


def _locate_quote(text, quote):
    """The exact span of ``text`` that ``quote`` reproduces once tool formatting is set aside: line numbers from a
    read tool, markdown emphasis, line wraps, curly quotes. A dream quotes a document the way a person would; the
    claim keeps the record's own characters, so every later check (and a forgotten record's stub) matches exactly."""
    body, where = _quote_form(text, LINE_GUTTER.finditer(text))
    wanted, _ = _quote_form(quote, LINE_GUTTER.finditer(quote))
    wanted = wanted.strip()
    if len(wanted) < MIN_LOCATED_QUOTE:
        return None
    start = body.find(wanted)
    if start < 0 or body.find(wanted, start + 1) >= 0:
        return None
    span = text[where[start]:where[start + len(wanted) - 1] + 1]
    return span if span in text else None


SHOWN_ID = re.compile(r"t\d{6}|(?:p:)?n\d{6}|page:[a-z0-9][a-z0-9/-]*")
SHOWN_IN_INDEX = re.compile(r"^- (?:((?:p:)?n\d{6}) |page `([^`]+)`)", re.M)


class _Shown:
    """What a session has put in front of its agent: the index's claims and pages, recall and search results, the claims
    a dream is given. Each reply is recorded with what came since the last one (``ids``), and each dream pass with every
    memory the session has shown (``ever``), so a trace can follow a memory into what the agent said and dreamed."""

    def __init__(self):
        self.ids, self.ever, self.last = set(), set(), None

    def see(self, method, result):
        if isinstance(result, str) and method in ("record", "inject"):
            names = [claim or f"page:{page}" for claim, page in SHOWN_IN_INDEX.findall(result)]
        elif isinstance(result, dict) and method == "recent":
            names = [claim["id"] for claim in result.get("claims", ())]
        elif isinstance(result, list) and method in ("recall", "search", "claims", "day_lessons"):
            names = [hit.get("id") or (f"page:{hit['slug']}" if hit.get("slug") else None) for hit in result]
        else:
            return
        names = {name for name in names if isinstance(name, str) and SHOWN_ID.fullmatch(name)}
        self.ids |= names
        self.ever |= {name for name in names if not name.startswith("t")}

    def said(self, ref):
        self.ids, self.last = set(), ref


class SomniError(ValueError):
    """A refusal Somni means to give: the message says what to change."""


class StoreDamage(SomniError):
    """A log no longer matches its own hashes. Nothing a caller passed in explains it."""


def _check_evidence_kind(item):
    """Evidence may name its kind: a quote from the record's text, a stored image, or the record as a whole. What it
    names must be there. A quote or image that comes with another kind is checked all the same, so it isn't refused. The kind
    isn't stored: the fields already say it."""
    kind, ref = item["kind"], item["ref"]
    quote, image = item.get("quote") is not None, item.get("image_sha256") is not None
    if kind not in EVIDENCE_KINDS:
        raise MemoryError(f"evidence kind {kind!r} for {ref} must be one of {', '.join(EVIDENCE_KINDS)}")
    if kind == "quote" and not quote:
        raise MemoryError(f"evidence for {ref} is of kind quote but has none: copy the exact words from the record into "
                          '"quote", or, for an uncertain claim, cite the record alone')
    if kind == "image" and not image:
        raise MemoryError(f"evidence for {ref} is of kind image but names none: put the image's digest in "
                          '"image_sha256", or, for an uncertain claim, cite the record alone')


def _fault(exc):
    """The failure category of an error a request raised, or None when Somni refused the request on purpose."""
    if isinstance(exc, StoreDamage):
        return "somni_bug"
    if isinstance(exc, SomniError):
        return None
    if isinstance(exc, OSError):
        return "tool_error"  # a file, disk or endpoint that isn't there
    return "somni_bug"


@dataclass
class _VerifiedStore:
    files: dict
    checked_at: float
    accesses: int = 0


MemoryError = SomniError  # backwards-compatible name


def canonical(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), sort_keys=True)


def sha(value):
    data = value if isinstance(value, bytes) else canonical(value).encode("utf-8")
    return hashlib.sha256(data).hexdigest()


def _salt():
    """Random bytes in every log entry. The chain keeps an entry's hash after its text is gone, and a short text could be
    guessed and checked against that hash. The salt goes with the text, so the hash that stays says nothing."""
    return {"salt": secrets.token_hex(16)}


def _entry_identity(entry):
    """A stable link between copies when the salt must go. Independent of content and the chain."""
    return sha(["somni-entry", entry["salt"]]) if "salt" in entry else entry.get("entry_id")


def _without_salt(entry):
    identity = _entry_identity(entry)
    return {"entry_id": identity} if identity else {}


def token_estimate(value):
    size = len(value.encode("utf-8") if isinstance(value, str) else value)
    return (size + 3) // 4


# --- Time, strength and forgetting (see docs/memory-over-time.md) ---

DEFAULT_FORGET_DAYS = 30  # SOMNI_FORGET_AFTER_DAYS: reviewed records older than this keep only a stub
FORGET_KEEP_RECORDS = 120  # the newest records are never forgotten: the next dream's window (SOMNI_DREAM_RECORDS)
FORGET_GIST_CHARS = 160
FORGET_PER_PASS = 2000  # records one night may forget; the pass lists each stub's hash, so this bounds its size
FORGOTTEN_PREFIX = "[forgotten "
DEFAULT_DECAY = 0.5  # SOMNI_MEMORY_DECAY: ACT-R's base-level decay d (Anderson & Schooler, 1991)
FADING_BELOW = -0.5  # activation thresholds for the fuzzy strength labels
FAINT_BELOW = -1.5
CLAIM_MENTION = re.compile(r"(?<![A-Za-z0-9])n[0-9]{6}(?![0-9])")


def _parse_time(text):
    """An ISO 8601 time as an aware UTC datetime, or None."""
    if not isinstance(text, str) or not text.strip():
        return None
    try:
        moment = _dt.datetime.fromisoformat(text.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    return moment.replace(tzinfo=_dt.timezone.utc) if moment.tzinfo is None else moment.astimezone(_dt.timezone.utc)


def _now():
    """The current time. SOMNI_NOW fixes it, for tests and for benchmarks that simulate days."""
    value = os.environ.get("SOMNI_NOW", "")
    if value.strip():
        moment = _parse_time(value)
        if moment is None:
            raise SomniError("SOMNI_NOW must be an ISO 8601 time such as 2026-11-24T09:00:00Z")
        return moment
    return _dt.datetime.now(_dt.timezone.utc)


def _stamp(moment):
    return moment.astimezone(_dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _local_day(stamp):
    """The local calendar day (the machine's time zone, TZ) of a UTC timestamp, as YYYY-MM-DD."""
    moment = _parse_time(stamp)
    return moment.astimezone().date().isoformat() if moment else ""


def _today():
    return _now().astimezone().date().isoformat()


def _journal_note(day):
    return f"{JOURNAL_DIR}/{day[:4]}/{day[5:7]}/{day[8:]}"


def _check_day(day):
    if not isinstance(day, str) or not JOURNAL_DATE.fullmatch(day):
        raise SomniError("a journal day is a date such as 2026-11-27")
    try:
        _dt.date.fromisoformat(day)
    except ValueError:
        raise SomniError(f"{day} is not a calendar date") from None
    return day


def _env_number(name, default, low, high):
    try:
        value = float(os.environ.get(name, "") or default)
    except ValueError:
        return default
    return min(max(value, low), high) if math.isfinite(value) else default


def _forget_setting():
    """(days, problem) from SOMNI_FORGET_AFTER_DAYS. Forgetting can't be undone, so a value that isn't a number of
    days keeps every record (0) instead of falling back to the default, and says why."""
    text = os.environ.get("SOMNI_FORGET_AFTER_DAYS")
    if text is None or not text.strip():
        return DEFAULT_FORGET_DAYS, None
    try:
        days = float(text)
    except ValueError:
        days = math.nan
    if not math.isfinite(days) or days < 0:
        return 0, f"SOMNI_FORGET_AFTER_DAYS={text!r} is not a number of days; Somni keeps every record"
    return min(days, 36500), None


def _ref_number(ref):
    return int(ref[1:])


def _search_fields(record):
    return (record["text"], record.get("run_label", ""), *record.get("tags", []))


def search_text(record):
    """The text a record's search vectors are made from, and keyed by."""
    return " ".join(_search_fields(record))


def _is_erased(entry):
    """Whether a record or claim is the empty entry amnesia leaves in place of one the user erased."""
    prefix = len(FORGOTTEN_PREFIX) + 12 if "forgotten" in entry else 13
    return entry["text"][prefix:] == ERASED_STUB and entry["text"][0] == "["


def _record_hash(record):
    """A record's link in its chain. A forgotten record keeps the hash of the record it replaced."""
    forgotten = record.get("forgotten")
    if forgotten is None:
        return sha(record)
    if (not isinstance(forgotten, dict) or not SHA256.fullmatch(str(forgotten.get("sha256")))
            or not str(record.get("text", "")).startswith(FORGOTTEN_PREFIX)):
        raise SomniError(f"invalid forgotten record {record.get('id')!r}")
    return forgotten["sha256"]


def _activation(ages_days, decay, salience=3):
    """ACT-R base-level activation: ln(sum of t^-d) over the ages of a memory's uses, plus a salience term.

    Each use (an observation, a dream writing the claim, a later mention of it) adds to the sum and fades as a
    power of its age. A claim used often and lately is strong; one seen once, long ago, is faint."""
    total = sum(max(age, 1 / 24) ** -decay for age in ages_days)
    return math.log(total) + 0.25 * (salience - 3) if total > 0 else FAINT_BELOW - 1


def _strength_level(activation):
    return "fresh" if activation >= FADING_BELOW else "fading" if activation >= FAINT_BELOW else "faint"


MIN_DIGEST_PREFIX = 6
DEFAULT_DREAM_IMAGES = 16
MAX_DREAM_IMAGES = 64


def _word_stamp(memory, args):
    """{source, somni} for a word's own result record: which version of the word, on which Somni, made this run."""
    A = _action_module()
    match = A.RECORD.match(args.get("text", "")) if isinstance(args.get("text"), str) else None
    word = memory.load().action_words().get(match[1]) if match else None
    return {"source": A.source_hash(word["source"]), "somni": SOMNI_VERSION} if word else None


def _word_result(text, match):
    """(args, result text, parsed result or None) of a recorded `TOOL name(args) -> result` line."""
    try:
        args, end = json.JSONDecoder().raw_decode(text, match.end())
        body = text[end + 5:] if text.startswith(") -> ", end) else text[end:]
    except ValueError:
        args, body = None, text[match.end():]
    try:
        value = json.loads(body)
    except ValueError:
        value = None
    return args, body, value


def _op_name(operation):
    return operation.get("op", "?") if isinstance(operation, dict) else type(operation).__name__


def _resolve_digest(record, ref, digest):
    """The full SHA-256 of the image on `record` that `digest` names: the digest itself or a unique prefix of it.

    Otherwise the error lists the digests the record actually has, so the caller can fix the citation in one step.
    """
    images = [image["sha256"] for image in record.get("images", [])]
    text = digest.strip().lower() if isinstance(digest, str) else ""
    if text in images:
        return text
    matches = [full for full in images if len(text) >= MIN_DIGEST_PREFIX and re.fullmatch(r"[0-9a-f]+", text)
               and full.startswith(text)]
    if len(matches) == 1:
        return matches[0]
    raw = digest if isinstance(digest, str) else repr(digest)
    shown = repr(raw if len(raw) <= 16 else raw[:16] + "...")
    if not images:
        raise MemoryError(f"{ref} has no stored images (image_sha256 {shown} cannot be cited there)")
    if len(matches) > 1:
        raise MemoryError(f"image_sha256 prefix {shown} matches several images on {ref}: {', '.join(matches)}")
    raise MemoryError(f"{ref} has no image {shown}; its image_sha256 values are: {', '.join(images)}")


def _call_timings(calls):
    """Validate an action word's nested-call timings: [{tool, ok, start_ms, ms}], in call order."""
    if not isinstance(calls, list) or len(calls) > MAX_RECORD_CALLS:
        raise MemoryError(f"call timings must be a list of at most {MAX_RECORD_CALLS}")
    out = []
    for call in calls:
        if (not isinstance(call, dict) or set(call) != {"tool", "ok", "start_ms", "ms"}
                or not isinstance(call["tool"], str) or not 0 < len(call["tool"]) <= 128 or type(call["ok"]) is not bool
                or any(type(call[k]) is not int or not 0 <= call[k] <= MAX_CALL_MS for k in ("start_ms", "ms"))):
            raise MemoryError("each call timing is {tool, ok, start_ms, ms} with non-negative integer milliseconds")
        out.append({"tool": call["tool"], "ok": call["ok"], "start_ms": call["start_ms"], "ms": call["ms"]})
    return out


def _record_context(run_label=None, tags=None):
    def label(value):
        return (isinstance(value, str) and value.strip() and value.isprintable()
                and len(value.encode("utf-8")) <= 96)

    if run_label is not None and not label(run_label):
        raise MemoryError("run label must be printable text up to 96 bytes")
    if tags is not None and (not isinstance(tags, list) or len(tags) > 8 or not all(map(label, tags))):
        raise MemoryError("tags must be an array of up to 8 printable strings, each up to 96 bytes")
    return {**({"run_label": run_label} if run_label else {}), **({"tags": sorted(set(tags))} if tags else {})}


def _clip_record(text, max_bytes, marker=b" [truncated]"):
    data = text.encode("utf-8")
    if len(data) <= max_bytes:
        return text
    if max_bytes <= len(marker):
        return "!" * max_bytes
    return data[:max_bytes - len(marker)].decode("utf-8", errors="ignore") + marker.decode()


def _image_type(data):
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if data.startswith((b"GIF87a", b"GIF89a")):
        return "image/gif"
    if data.startswith(b"RIFF") and data[8:12] == b"WEBP":
        return "image/webp"
    return None


def _image_bytes(image, max_bytes, resize=None):
    if not isinstance(image, dict):
        return None
    mime, encoded = image.get("mimeType"), image.get("data")
    if mime == "image/jpg":
        mime = "image/jpeg"
    if (not isinstance(mime, str) or mime not in IMAGE_SUFFIX or not isinstance(encoded, str)
            or len(encoded) > (MAX_IMAGE_INPUT + 2) // 3 * 4):
        return None
    try:
        data = base64.b64decode(encoded, validate=True)
    except (ValueError, binascii.Error):
        return None
    if len(data) > MAX_IMAGE_INPUT or _image_type(data) != mime:
        return None
    if resize:
        pillow, max_edge = resize
        try:
            with pillow.open(io.BytesIO(data)) as original:
                if max(original.size) > max_edge or len(data) > max_bytes:
                    if original.width * original.height > 24_000_000:
                        return None
                    preview = original.convert("RGB")
                    preview.thumbnail((max_edge, max_edge))
                    output = io.BytesIO()
                    preview.save(output, "JPEG", quality=80)
                    mime, data = "image/jpeg", output.getvalue()
        except (OSError, ValueError, SyntaxError, pillow.DecompressionBombError):
            return None
    return (mime, data) if len(data) <= max_bytes else None


def _require_viewed_images(evidence, viewed):
    if viewed is not None and any("image_sha256" in item and (item["ref"], item["image_sha256"]) not in viewed
                                  for item in evidence):
        raise MemoryError("view the cited image in this dream first with somni_image")


def _user_words(record):
    """A record of the user's own words: a message in the owning session or a peer session (session:LABEL), not a
    contributor's prompt (a sub-agent's "user" is the agent that started it). Source and tags survive forgetting, so this holds on reload."""
    return record.get("source") == "ordinary_observation" and not any(
        tag == "contributor" or tag.startswith("contributor:") for tag in record.get("tags", []))


def _require_claim_capacity(existing_count, limit=None):
    if existing_count >= (MAX_CLAIMS if limit is None else limit):
        raise MemoryError("claim limit reached; seal the bounded attempt")


def _validate_limits(limits):
    if not isinstance(limits, dict) or set(limits) - set(LIMIT_KEYS):
        raise MemoryError(f"limits may only set {sorted(LIMIT_KEYS)}")
    for key, value in limits.items():
        if type(value) is not int or not 1 <= value <= LIMIT_KEYS[key]:
            raise MemoryError(f"limit {key} must be an integer in 1..{LIMIT_KEYS[key]}")
    return dict(sorted(limits.items()))


def _safe_id(value, label):
    if not isinstance(value, str) or not SAFE_ID.fullmatch(value):
        raise MemoryError(f"invalid {label}")
    return value


def _no_symlink(path):
    current = pathlib.Path(path)
    while True:
        if os.path.lexists(current) and current.is_symlink():
            raise MemoryError(f"symlink is not allowed: {current}")
        if current.parent == current:
            return
        current = current.parent


def _read_regular(path, limit=MAX_INPUT_BYTES):
    _no_symlink(path)
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(path, flags)
    try:
        file_stat = os.fstat(fd)
        if not stat.S_ISREG(file_stat.st_mode) or file_stat.st_size > limit:
            raise MemoryError(f"input must be a regular file no larger than {limit} bytes")
        data = os.read(fd, limit + 1)
        if len(data) > limit:
            raise MemoryError("input exceeds byte limit")
        return data
    finally:
        os.close(fd)


def _seeded_only(store):
    """True when the store folder holds nothing but a human-seeded actions/ folder."""
    store = pathlib.Path(store)
    if store.is_symlink() or not store.is_dir():
        return False
    entries = list(store.iterdir())
    return (len(entries) == 1 and entries[0].name == ACTIONS_DIR
            and entries[0].is_dir() and not entries[0].is_symlink())


def _write_text_atomic(path, text):
    _no_symlink(path)
    fd, temporary = tempfile.mkstemp(prefix=".tmp-", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def _atomic_json(path, value, *, create=False):
    encoded = (json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True) + "\n").encode("utf-8")
    if create:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0), 0o600)
        with os.fdopen(fd, "wb") as handle:
            handle.write(encoded)
            handle.flush()
            os.fsync(handle.fileno())
        return
    fd, temporary = tempfile.mkstemp(prefix=".state-", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(encoded)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
        _sync_directory(path.parent)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def _write_bytes_durable(path, data):
    _no_symlink(path)
    fd, temporary = tempfile.mkstemp(prefix=".tmp-", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
        _sync_directory(path.parent)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def _sync_directory(path):
    fd = os.open(path, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _encode_log_record(value):
    return (canonical(value) + "\n").encode("utf-8")


def _preflight_append(path, encoded_records):
    encoded_size = sum(len(encoded) for encoded in encoded_records)
    fd = os.open(path, os.O_WRONLY | os.O_APPEND | getattr(os, "O_NOFOLLOW", 0))
    try:
        size = os.fstat(fd).st_size
        if size + encoded_size > MAX_LOG_BYTES:
            raise MemoryError(f"{path.name} reached its {MAX_LOG_BYTES}-byte bound")
        return size
    finally:
        os.close(fd)


def _append_encoded(path, encoded):
    fd = os.open(path, os.O_WRONLY | os.O_APPEND | getattr(os, "O_NOFOLLOW", 0))
    try:
        view = memoryview(encoded)
        while view:
            written = os.write(fd, view)
            if written <= 0:
                raise OSError("short append to memory log")
            view = view[written:]
        os.fsync(fd)
    finally:
        os.close(fd)


def _append(path, value):
    encoded = _encode_log_record(value)
    _preflight_append(path, [encoded])
    _append_encoded(path, encoded)


def _read_json(path):
    try:
        return json.loads(_read_regular(path).decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError, OSError) as exc:
        raise MemoryError(f"invalid JSON file {path.name}: {exc}") from exc


def _read_log(path, committed_size=None):
    data = _read_regular(path, limit=MAX_LOG_BYTES)
    if committed_size is not None:
        if committed_size > len(data) or (committed_size and data[committed_size - 1] != 10):
            raise MemoryError(f"invalid transaction offset for {path.name}")
        data = data[:committed_size]
    records = []
    for number, raw in enumerate(data.splitlines(), 1):
        try:
            text = raw.decode("utf-8")
            value = json.loads(text)
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise MemoryError(f"invalid {path.name} line {number}") from exc
        if canonical(value).encode("utf-8") != raw:
            raise MemoryError(f"non-canonical {path.name} line {number}")
        records.append(value)
    return records


USAGE_KEYS = ("input", "output", "cacheRead", "cacheWrite", "totalTokens", "cost", "calls", "duration_ms")


def _usage(value):
    """Model usage reported with a dream pass: known non-negative numbers only."""
    if value is None:
        return None
    if not isinstance(value, dict) or set(value) - set(USAGE_KEYS):
        raise MemoryError(f"usage may only report {', '.join(USAGE_KEYS)}")
    out = {}
    for key, number in value.items():
        if isinstance(number, bool) or not isinstance(number, (int, float)) or number != number or not 0 <= number < 1e12:
            raise MemoryError(f"usage {key} must be a non-negative number")
        out[key] = round(number, 6) if key == "cost" else int(number)
    return out


class _Horizon(dict):
    """Records visible to a daydream, with the last ID it may cite."""
    horizon = None


class SomniMemory:
    _image_downgrades = None  # a list while a lenient-image dream pass is being prepared

    def __init__(self, workspace, subject_id, *, scheduled_verification=False):
        raw = pathlib.Path(workspace)
        _no_symlink(raw)
        self.workspace = raw.resolve(strict=True)
        self.store = self.workspace / STORE_DIR
        _no_symlink(self.store)
        self.subject_id = _safe_id(subject_id, "subject id")
        self._scheduled_verification = scheduled_verification
        self._verified = None

    @classmethod
    def create(cls, workspace, subject_id, lineage_id, attempt_id, limits=None):
        memory = cls(workspace, subject_id)
        limits = _validate_limits(limits) if limits else None
        if _seeded_only(memory.store):
            pass  # a human seeded action word files before the first session
        elif memory.store.exists() or os.path.lexists(memory.store):
            raise MemoryError(f"create-only store already exists: {memory.store}")
        else:
            memory.store.mkdir(mode=0o700)
        manifest = {
            "schema": SCHEMA,
            "condition": "somni-v1",
            "subject_id": _safe_id(subject_id, "subject id"),
            "lineage_id": _safe_id(lineage_id, "lineage id"),
            "attempt_id": _safe_id(attempt_id, "attempt id"),
        }
        if limits:
            manifest["limits"] = limits
        state = {
            "schema": SCHEMA, "phase": "closed", "transcript_count": 0,
            "transcript_head": ZERO_HASH, "note_events": 0, "notes_head": ZERO_HASH,
            "next_claim": 1, "dream_count": 0, "dreams_head": ZERO_HASH,
        }
        _atomic_json(memory.store / "manifest.json", manifest, create=True)
        _atomic_json(memory.store / "state.json", state, create=True)
        for name in ("transcript.jsonl", "notes.jsonl", "dreams.jsonl", "memory.lock"):
            fd = os.open(memory.store / name, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            os.close(fd)
        memory.load()
        return memory

    def _locked(self):
        class Lock:
            def __enter__(inner):
                path = self.store / "memory.lock"
                if path.is_symlink():
                    raise MemoryError("unsafe store file: memory.lock is a link")
                if not path.is_file():
                    raise MemoryError(f"{self.store} has no memory.lock: was it copied file by file? Copy tools "
                                      "often skip empty files. Move stores with `somni snapshot` and "
                                      "`somni restore`, or create an empty memory.lock there.")
                fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | getattr(os, "O_NOFOLLOW", 0))
                try:
                    if not stat.S_ISREG(os.fstat(fd).st_mode):
                        raise MemoryError("unsafe store file: memory.lock")
                    fcntl.flock(fd, fcntl.LOCK_EX)
                except (OSError, MemoryError):
                    os.close(fd)
                    raise
                inner.fd = fd
                return inner

            def __exit__(inner, *_):
                fcntl.flock(inner.fd, fcntl.LOCK_UN)
                os.close(inner.fd)
        return Lock()

    def _limit(self, key):
        limits = (getattr(self, "manifest", None) or {}).get("limits") or {}
        if key in limits:
            return limits[key]
        return {"max_transcript_records": MAX_TRANSCRIPT_RECORDS, "max_claims": MAX_CLAIMS,
                "max_record_bytes": MAX_RECORD_BYTES, "max_dream_passes": MAX_DREAM_PASSES}[key]

    def load(self):
        if not self.store.is_dir():
            raise MemoryError("somni memory is not initialized")
        _no_symlink(self.store)
        with self._locked():
            return self._load_locked()

    def _fingerprints(self, names):
        _no_symlink(self.store)
        files = {}
        for name in names:
            try:
                info = (self.store / name).lstat()
            except FileNotFoundError:
                files[name] = None
            else:
                # Two same-size writes in one filesystem tick can have identical metadata, especially
                # on tmpfs. Check short live logs by content too. Large logs still get scheduled audits.
                digest = None
                if name in LOG_STATE and stat.S_ISREG(info.st_mode) and 0 < info.st_size <= FINGERPRINT_BYTES:
                    digest = sha(_read_regular(self.store / name, FINGERPRINT_BYTES))
                files[name] = (info.st_dev, info.st_ino, info.st_mode, info.st_size, info.st_mtime_ns, info.st_ctime_ns, digest)
        return files

    def _load_locked(self, *, force=False):
        if not self._scheduled_verification:
            return self._verify_locked()
        current = self._fingerprints(VERIFIED_FILES)
        snapshot = self._verified
        if (not force and snapshot is not None and current == snapshot.files
                and snapshot.accesses < VERIFY_AFTER_ACCESSES
                and monotonic() - snapshot.checked_at < VERIFY_AFTER_SECONDS):
            snapshot.accesses += 1
            return self

        self._verified = None
        self._verify_locked()
        # Recovery can truncate logs and clear the journal. The next access takes
        # a fresh snapshot of the recovered files.
        if current[".transaction.json"] is None and current[AMNESIA_READY] is None:
            if self._fingerprints(VERIFIED_FILES) != current:
                raise MemoryError("store changed during verification")
            self._verified = _VerifiedStore(current, monotonic())
        return self

    def _verify_locked(self):
        for name in FILES:
            path = self.store / name
            if not os.path.lexists(path) or path.is_symlink() or not path.is_file():
                raise MemoryError(f"missing or unsafe store file: {name}")
        manifest = _read_json(self.store / "manifest.json")
        if manifest.get("schema") != SCHEMA or manifest.get("subject_id") != self.subject_id:
            raise MemoryError("subject identity does not match this memory store")
        _validate_limits(manifest.get("limits") or {})
        self.manifest = manifest
        if os.path.lexists(self.store / AMNESIA_READY):
            self.__dict__.pop("_segment_cache", None)
            self._image_store_bytes = None
            _amnesia_module().finish(self.store)  # erasing was interrupted after it was decided
        state = _read_json(self.store / "state.json")
        journal = self.store / ".transaction.json"
        if os.path.lexists(journal):
            self._recover_transaction(journal, state)
        transcript = self._read_chain("transcript.jsonl", state)
        notes = self._read_chain("notes.jsonl", state)
        dreams = self._read_chain("dreams.jsonl", state)
        self._check_chain(transcript, "transcript", state["transcript_count"], state["transcript_head"])
        self._check_chain(notes, "notes", state["note_events"], state["notes_head"])
        self._check_chain(dreams, "dreams", state["dream_count"], state["dreams_head"])
        self._check_forgotten(transcript, dreams)
        wiki_path = self.store / "wiki.jsonl"
        wiki = _read_log(wiki_path) if os.path.lexists(wiki_path) else []
        self._check_chain(wiki, "wiki", state.get("wiki_events", 0), state.get("wiki_head", ZERO_HASH))
        diary_path = self.store / "journal.jsonl"
        diary = _read_log(diary_path) if os.path.lexists(diary_path) else []
        self._check_chain(diary, "journal", state.get("journal_events", 0), state.get("journal_head", ZERO_HASH))
        records = {record["id"]: record for record in transcript}
        claims = self._replay_notes(notes, records, self._limit("max_claims"))
        expected_next = max([int(key[1:]) for key in claims] + [0]) + 1
        if state.get("next_claim") != expected_next or state.get("phase") not in {"open", "closed"}:
            raise MemoryError("state counters are inconsistent")
        self.manifest, self.state = manifest, state
        self.transcript, self.note_log, self.dreams, self.claims = transcript, notes, dreams, claims
        self._records_by_id = records
        self._image_store_bytes = None
        self.wiki_log = wiki
        self.pages = self._replay_wiki(wiki, claims)
        self.journal_log = diary
        self.journal = self._replay_journal(diary, records)
        if os.path.lexists(journal):
            self._clear_transaction(journal)
        return self

    # --- Segments: long logs are sealed into immutable, hash-checked files; the chain runs across them. ---

    def _segments(self, name, state=None):
        segments = ((state or self.state).get("segments") or {}).get(name, [])
        if not isinstance(segments, list):
            raise MemoryError("invalid segment list in state")
        return segments

    def _sealed_records(self, name, state):
        cache = self.__dict__.setdefault("_segment_cache", {})
        records = []
        for segment in self._segments(name, state):
            if not (isinstance(segment, dict) and isinstance(segment.get("file"), str)
                    and re.fullmatch(r"[a-z]+-[0-9]{6}\.jsonl", segment["file"])):
                raise MemoryError("invalid segment entry in state")
            path = self.store / SEGMENT_DIR / segment["file"]
            _no_symlink(path)
            try:
                info = path.lstat()
            except FileNotFoundError:
                raise MemoryError(f"missing sealed segment {segment['file']}") from None
            key = (segment["file"], info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns, segment["sha256"])
            if cache.get(segment["file"], (None,))[0] != key:
                data = _read_regular(path, MAX_LOG_BYTES)
                if sha(data) != segment["sha256"]:
                    raise MemoryError(f"sealed segment {segment['file']} does not match its recorded hash")
                part = _read_log(path)
                if len(part) != segment["count"] or (part and _record_hash(part[-1]) != segment["head"]):
                    raise MemoryError(f"sealed segment {segment['file']} does not match state")
                cache[segment["file"]] = (key, part)
            records.extend(cache[segment["file"]][1])
        return records

    def _read_chain(self, name, state):
        sealed = self._sealed_records(name, state)
        live_path = self.store / name
        live = _read_log(live_path)
        segments = self._segments(name, state)
        count_key, _ = LOG_STATE[name]
        if segments and len(sealed) == state[count_key] and live and len(live) == segments[-1]["count"] \
                and sha(_read_regular(live_path, MAX_LOG_BYTES)) == segments[-1]["sha256"]:
            # A seal was interrupted after state recorded the segment: finish truncating the live log.
            fd = os.open(live_path, os.O_WRONLY | getattr(os, "O_NOFOLLOW", 0))
            try:
                os.ftruncate(fd, 0)
                os.fsync(fd)
            finally:
                os.close(fd)
            live = []
        return sealed + live

    def _seal(self, name):
        """Move the live log into segments/ and start an empty live log, without breaking the chain."""
        live_path = self.store / name
        data = _read_regular(live_path, MAX_LOG_BYTES)
        if not data:
            return
        folder = self.store / SEGMENT_DIR
        _no_symlink(folder)
        folder.mkdir(mode=0o700, exist_ok=True)
        segments = self._segments(name)
        count_key, head_key = LOG_STATE[name]
        file = self._next_segment_file(name)
        fd, temporary = tempfile.mkstemp(prefix=".tmp-", dir=folder)
        try:
            with os.fdopen(fd, "wb") as handle:
                handle.write(data)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temporary, folder / file)
        finally:
            if os.path.exists(temporary):
                os.unlink(temporary)
        _sync_directory(folder)
        snapshot, self._verified = self._verified, None
        live_count = self.state[count_key] - sum(segment["count"] for segment in segments)
        state = deepcopy(self.state)
        state.setdefault("segments", {}).setdefault(name, []).append(
            {"file": file, "count": live_count, "head": self.state[head_key], "sha256": sha(data)})
        self.state = state
        self._save_state()
        fd = os.open(live_path, os.O_WRONLY | getattr(os, "O_NOFOLLOW", 0))
        try:
            os.ftruncate(fd, 0)
            os.fsync(fd)
        finally:
            os.close(fd)
        self._accept_local_write(snapshot, ("state.json", name))

    def _next_segment_file(self, name, taken=()):
        prefix = name.split(".")[0]
        folder = self.store / SEGMENT_DIR
        names = [*(segment["file"] for segment in self._segments(name)), *taken,
                 *(os.listdir(folder) if folder.is_dir() else [])]
        numbers = [int(match[1]) for file in names if (match := re.fullmatch(rf"{prefix}-([0-9]{{6}})\.jsonl", file))]
        return f"{prefix}-{max(numbers, default=0) + 1:06d}.jsonl"

    # --- Forgetting: reviewed, old transcript records keep a stub (gist and cited quotes) and their chain hash. ---

    def _forget_protected(self, tonight=()):
        """Records that keep their full text: those an action word's tests or self-tests replay, including words
        tonight's pass defines (``tonight``: its prepared operations)."""
        events = [event for dream in self.dreams for event in dream.get("actions", ())]
        events += [body for op, body in tonight if op == "action"]
        return {ref for event in events for ref in re.findall(r"t[0-9]{6}", canonical(event))}

    def _cited_quotes(self, tonight=()):
        """{record id: quotes any claim or retraction cites}, including tonight's prepared operations, which a dream
        may cite from any record it read: a stub keeps them all, so replaying the notes still checks them."""
        return self._cited("quote", tonight)

    def _cited_images(self, tonight=()):
        return self._cited("image_sha256", tonight)

    def _cited(self, field, tonight):
        quotes = {}
        evidence = [((e.get("claim") or {}).get("evidence") if e.get("op") == "add" else e.get("evidence")) or []
                    for e in self.note_log]
        evidence += [body.get("evidence") or [] for op, body in tonight if op in ("add", "retract")]
        for items in evidence:
            for item in items:
                if item.get(field):
                    quotes.setdefault(item["ref"], set()).add(item[field])
        return quotes

    def _forgettable(self, after_days, now, tonight=()):
        """Records tonight's pass may forget, oldest first. Called before the pass commits: it counts as the night."""
        if after_days <= 0:
            return []
        keep = int(_env_number("SOMNI_DREAM_RECORDS", FORGET_KEEP_RECORDS, 1, FORGET_KEEP_RECORDS))
        keep = min(keep, FORGET_KEEP_RECORDS)
        end = len(self.transcript) - keep
        cutoff = now - _dt.timedelta(days=after_days)
        protected = self._forget_protected(tonight)
        out = []
        for record in self.transcript[:max(0, end)]:
            moment = _parse_time(record.get("at"))
            if "forgotten" not in record and record["id"] not in protected and moment is not None and moment <= cutoff:
                out.append(record)
                if len(out) == FORGET_PER_PASS:
                    break
        return out

    @staticmethod
    def _stub(record, quotes, now):
        gist = " ".join(record["text"].split())
        if len(gist) > FORGET_GIST_CHARS:
            gist = gist[:FORGET_GIST_CHARS].rstrip() + " …"
        text = f"{FORGOTTEN_PREFIX}{_stamp(now)[:10]}] {gist}"
        kept = [quote for quote in sorted(quotes) if quote not in text]
        if kept:
            text += " | quotes kept: " + " … ".join(kept)
        if len(text.encode("utf-8")) >= len(record["text"].encode("utf-8")):
            return None  # nothing to gain
        return {**{key: value for key, value in record.items() if key != "salt"}, **_without_salt(record), "text": text,
                "forgotten": {"sha256": sha(record), "at": _stamp(now),
                                                     "bytes": len(record["text"].encode("utf-8"))}}

    def skips(self):
        """{record id: {"kinds", "at", "current"}}: what dreams left out for privacy. ``current`` is False when the
        privacy setting has changed since the record was last looked at with it."""
        P, out = _privacy_module(), {}
        for dream in self.dreams:
            if "privacy" not in dream:
                continue
            current = P.fingerprint(dream.get("salt", "")) == dream["privacy"]
            for ref in dream.get("redreamed", ()):
                out.pop(ref, None)
            for body in dream.get("skipped", ()):
                entry = out.setdefault(body["ref"], {"kinds": [], "at": dream["at"], "current": current})
                entry["current"] = current
                if body["kind"] not in entry["kinds"]:
                    entry["kinds"].append(body["kind"])
        return out

    def redreamable(self):
        """Skipped records whose text is still whole and that the user's privacy setting may now allow."""
        return [ref for ref, skip in self.skips().items() if not skip["current"] and ref in self._records_by_id
                and "forgotten" not in self._records_by_id[ref]]

    @staticmethod
    def _is_blank(record):
        """Nothing of the record's own text is left: skipped for privacy and old, or erased by the user."""
        return "forgotten" in record and (record["text"][len(FORGOTTEN_PREFIX) + 12:].startswith(SKIPPED_STUB)
                                          or _is_erased(record))

    def secrets_held(self):
        """(messages, active claims) that hold what looks like a secret: from before masking, or while it was turned down.
        Claims the user insisted on don't count."""
        mask = _privacy_module().mask
        return (sum(bool(mask(record["text"])[1]) for record in self.transcript),
                sum(bool(mask(claim["text"])[1]) for claim in self.claims.values()
                    if claim["state"] == "active" and not claim.get("insisted")))

    def _insisted_refs(self):
        return {item["ref"] for claim in self.claims.values() if claim["state"] == "active" and claim.get("insisted")
                for item in claim["evidence"]}

    def privacy_review(self, limit=3):
        """The latest things dreams left out that the user hasn't been asked about, with the text while it is whole."""
        asked = {*self._privacy_asked(), *self._insisted_refs()}
        out = []
        for ref, skip in sorted(self.skips().items(), key=lambda item: item[0], reverse=True):
            record = self._records_by_id.get(ref)
            # What the user said themselves: a reply that repeats it would only ask the same question twice.
            if ref in asked or record is None or "forgotten" in record or not record["text"].startswith("USER:"):
                continue
            out.append({"ref": ref, "at": record.get("at"), "kinds": skip["kinds"],
                        "about": _privacy_module().describe(skip["kinds"]), "text": record["text"][5:].strip()[:600]})
            if len(out) == limit:
                break
        return out

    def _privacy_asked(self):
        try:
            value = json.loads(_read_regular(self.store / PRIVACY_ASKED, MAX_INPUT_BYTES))
        except (OSError, ValueError, MemoryError):
            return []
        return [ref for ref in value if isinstance(ref, str)] if isinstance(value, list) else []

    def privacy_asked(self, refs):
        """Remember that the user answered about these records (IDs only), so they aren't asked again."""
        with self._locked():
            self._load_locked()
            known = [ref for ref in refs if isinstance(ref, str) and ref in self._records_by_id]
            kept = list(dict.fromkeys([*self._privacy_asked(), *known]))[-2000:]
            _write_bytes_durable(self.store / PRIVACY_ASKED, canonical(kept).encode("utf-8"))

    def _blank(self, record, quotes, now, images=()):
        """The stub of a record skipped for privacy: no opening words, however short it was, and no images. What a claim
        cites stays (quotes, images), since that claim was kept on purpose."""
        text = f"{FORGOTTEN_PREFIX}{_stamp(now)[:10]}] {SKIPPED_STUB}"
        kept = sorted(quote for quote in quotes if quote not in text)
        if kept:
            text += " | quotes kept: " + " … ".join(kept)
        before = record.get("forgotten")
        cited = [descriptor for descriptor in record.get("images", ()) if descriptor["sha256"] in images]
        return {**{key: value for key, value in record.items() if key not in ("salt", "images")},
                **_without_salt(record), "text": text,
                **({"images": cited} if cited else {}), "forgotten": {"sha256": _record_hash(record), "at": _stamp(now),
                              "bytes": before["bytes"] if before else len(record["text"].encode("utf-8"))}}

    def _plan_forgetting(self, tonight=()):
        """{seq: stub} for tonight's night pass, which lists each stub's hash before any record is rewritten.

        A record is forgotten when it is older than SOMNI_FORGET_AFTER_DAYS (default 30; 0, or a value that isn't a
        number of days, keeps everything), it is outside the newest SOMNI_DREAM_RECORDS (the next dream's window), and
        no action word's tests replay it. The stub keeps the start of the text and every quote a claim cites from it;
        the chain keeps the original record's hash. At most FORGET_PER_PASS records go per night."""
        after_days, _ = _forget_setting()
        now = _now()
        quotes = self._cited_quotes(tonight)
        planned = {}
        for record in self._forgettable(after_days, now, tonight):
            stub = self._stub(record, quotes.get(record["id"], ()), now)
            if stub is not None:
                planned[record["seq"]] = stub
        if after_days > 0:
            # What privacy left out goes completely once it is that old, also when it is short or among the newest.
            cutoff, protected = now - _dt.timedelta(days=after_days), self._forget_protected(tonight)
            images = self._cited_images(tonight)
            for ref in [*self.skips(), *(body["ref"] for op, body in tonight if op == "skip")]:
                record = self._records_by_id.get(ref)
                moment = _parse_time(record.get("at")) if record else None
                if moment is not None and moment <= cutoff and ref not in protected and not self._is_blank(record):
                    planned[record["seq"]] = self._blank(record, quotes.get(ref, ()), now, images.get(ref, ()))
        return planned

    @staticmethod
    def _check_forgotten(transcript, dreams):
        """Every stub must be one a committed night pass listed, so editing a stub's text is caught like any edit."""
        listed = {}
        for dream in dreams:
            for seq, digest in (dream.get("forgot") or {}).items():
                listed.setdefault(seq, set()).add(digest)
        for record in transcript:
            if "forgotten" in record and sha(record) not in listed.get(str(record["seq"]), ()):
                raise StoreDamage(f"forgotten record {record['id']} does not match the night pass that forgot it")

    def _write_forgotten(self, replaced):
        """Rewrite the transcript with tonight's stubs. Called with the lock held, after the pass that lists them.

        A last check first: a stub is written only if it still holds every quote now cited from its record and no
        word's tests replay it. A stub the pass listed but that isn't written leaves the record whole."""
        quotes, protected = self._cited_quotes(), self._forget_protected()
        images = self._cited_images()
        replaced = {seq: stub for seq, stub in replaced.items()
                    if stub["id"] not in protected and all(q in stub["text"] for q in quotes.get(stub["id"], ()))
                    and images.get(stub["id"], set()) <= {d["sha256"] for d in stub.get("images", ())}}
        if not replaced:
            return 0
        originals = {seq: self.transcript[seq - 1] for seq in replaced}
        try:
            self._rewrite_transcript(replaced)
        except (MemoryError, OSError):
            # Never leave a store that won't load: put the original records back. They match the chain as they did.
            self._rewrite_transcript(originals)
            return 0
        self._drop_copies(originals.values())
        return len(replaced)

    def _drop_copies(self, originals):
        """What the forgotten records left outside the logs: image files no record names now, and search vectors."""
        kept = {descriptor["sha256"] for record in self.transcript for descriptor in record.get("images", ())}
        for record in originals:
            for descriptor in record.get("images", ()):
                if descriptor["sha256"] not in kept:
                    self._image_path(descriptor).unlink(missing_ok=True)
                    self._image_store_bytes = None  # counted again when the next image is stored
        _embed_module().drop(self, [search_text(record) for record in originals])

    def _rewrite_transcript(self, replaced):
        """Replace records ({seq: record}) in the live log and sealed segments, then reload and verify the store."""
        name = "transcript.jsonl"
        folder = self.store / SEGMENT_DIR
        segments, written, retired, offset = [], [], [], 0
        for segment in self._segments(name):
            first, offset = offset, offset + segment["count"]
            if not any(first < seq <= offset for seq in replaced):
                segments.append(segment)
                continue
            data = b"".join(_encode_log_record(replaced.get(r["seq"], r)) for r in self.transcript[first:offset])
            file = self._next_segment_file(name, written)
            _write_bytes_durable(folder / file, data)
            written.append(file)
            retired.append(segment["file"])
            segments.append({**segment, "file": file, "sha256": sha(data)})
        self._verified = None
        if any(seq > offset for seq in replaced):
            # The live log holds no file hash, and every record keeps its chain hash, so replacing it is one atomic step.
            data = b"".join(_encode_log_record(replaced.get(r["seq"], r)) for r in self.transcript[offset:])
            _write_bytes_durable(self.store / name, data)
        if retired:
            state = deepcopy(self.state)
            state["segments"][name] = segments
            self.state = state
            self._save_state()
            for file in retired:
                (folder / file).unlink(missing_ok=True)
            _sync_directory(folder)
        self.__dict__.pop("_segment_cache", None)
        self._load_locked(force=True)

    def forgotten_counts(self):
        forgotten = [record for record in self.transcript if "forgotten" in record]
        return {"records": len(forgotten), "bytes_dropped": sum(record["forgotten"]["bytes"]
                                                                - len(record["text"].encode("utf-8")) for record in forgotten)}

    def _recover_transaction(self, journal, state):
        pending = _read_json(journal)
        if not isinstance(pending, dict) or set(pending) != {"before", "after", "offsets"}:
            raise MemoryError("invalid memory transaction")
        offsets = pending["offsets"]
        if not isinstance(offsets, dict) or not offsets or any(
            name not in LOG_STATE or type(size) is not int or not 0 <= size <= MAX_LOG_BYTES
            for name, size in offsets.items()
        ):
            raise MemoryError("invalid memory transaction offsets")
        if state == pending["after"]:
            return  # state commit succeeded; load verifies the new logs before cleanup
        if state != pending["before"]:
            raise MemoryError("memory transaction does not match state")
        # Verify all committed prefixes before removing any interrupted append.
        for name, size in offsets.items():
            count, head = LOG_STATE[name]
            prefix = self._sealed_records(name, state) + _read_log(self.store / name, size)
            self._check_chain(prefix, name, state.get(count, 0), state.get(head, ZERO_HASH))
        for name, size in offsets.items():
            fd = os.open(self.store / name, os.O_WRONLY | getattr(os, "O_NOFOLLOW", 0))
            try:
                os.ftruncate(fd, size)
                os.fsync(fd)
            finally:
                os.close(fd)

    def _clear_transaction(self, journal):
        journal.unlink()
        _sync_directory(self.store)

    @staticmethod
    def _check_chain(records, label, count, head):
        if len(records) != count:
            raise StoreDamage(f"{label} length does not match state")
        previous = ZERO_HASH
        for index, record in enumerate(records, 1):
            if record.get("seq") != index or record.get("prev_sha256") != previous:
                raise StoreDamage(f"broken {label} chain at record {index}")
            previous = _record_hash(record)
        if previous != head:
            raise StoreDamage(f"{label} head does not match state")

    @staticmethod
    def _validate_evidence(evidence, records, status=None):
        if not isinstance(evidence, list) or not evidence or len(evidence) > 16:
            raise MemoryError("every claim needs 1-16 evidence references")
        normalized = []
        seen = set()
        for item in evidence:
            if not isinstance(item, dict) or set(item) - {"ref", "kind", "quote", "image_sha256"}:
                raise MemoryError("evidence must contain ref and optional kind, quote or image_sha256")
            ref, quote = item.get("ref"), item.get("quote")
            if not isinstance(ref, str) or not EVIDENCE_ID.fullmatch(ref):
                raise MemoryError(f"evidence reference {ref!r} is not a transcript ID such as t000123")
            if "kind" in item:
                _check_evidence_kind(item)
            if ref not in records:
                horizon = getattr(records, "horizon", None)
                raise MemoryError(f"evidence reference {ref!r} is after this pass's snapshot ({horizon})"
                                  if horizon and ref > horizon else f"evidence reference {ref!r} is not in the transcript")
            if quote is not None and isinstance(quote, str) and quote and quote not in records[ref]["text"]:
                quote = _locate_quote(records[ref]["text"], quote) or quote
            if quote is not None and (not isinstance(quote, str) or not quote or quote not in records[ref]["text"]):
                raise MemoryError(f"evidence quote for {ref} must occur exactly in that record")
            digest = item.get("image_sha256")
            if ref in seen:
                # A record cited twice: its first quote and first image stand, and one of each can stand together.
                first = next(n for n in normalized if n["ref"] == ref)
                if quote is not None:
                    first.setdefault("quote", quote)
                if digest is not None and "image_sha256" not in first:
                    first["image_sha256"] = _resolve_digest(records[ref], ref, digest)
                continue
            if "image_sha256" in item:
                digest = _resolve_digest(records[ref], ref, digest)
            normalized.append({"ref": ref, **({"quote": quote} if quote is not None else {}),
                               **({"image_sha256": digest} if digest is not None else {})})
            seen.add(ref)
        if status == "verified" and not all("quote" in item or "image_sha256" in item for item in normalized):
            raise MemoryError("verified claims require an exact quote or stored image for every evidence reference")
        return normalized

    @staticmethod
    def _claim_context(evidence, records):
        cited = [records[item["ref"]] for item in evidence]
        labels = sorted({r["run_label"] for r in cited if "run_label" in r})
        tags = sorted({tag for r in cited for tag in r.get("tags", [])})
        return {**({"run_labels": labels} if labels else {}), **({"tags": tags} if tags else {})}

    @classmethod
    def _replay_notes(cls, events, transcript, max_claims=None):
        claims = {}
        for event in events:
            cls._replay_note(claims, event, transcript, max_claims)
        return claims

    @classmethod
    def _replay_note(cls, claims, event, transcript, max_claims=None):
        """Apply one note event to ``claims``, checking it."""
        op = event.get("op")
        if op == "add":
            _require_claim_capacity(len(claims), max_claims)
            claim = event.get("claim")
            expected_id = f"n{len(claims) + 1:06d}"
            if not isinstance(claim, dict) or claim.get("id") != expected_id:
                raise MemoryError("invalid or duplicate claim event")
            cls._validate_claim(claim, transcript, claims)
            claims[claim["id"]] = {**claim, "state": "active", **({"created_at": event["at"]} if "at" in event else {}),
                                   **({"check": event["check"]} if isinstance(event.get("check"), dict) else {}),
                                   **cls._insisted(claim, claims, event.get("insisted") is True)}
            replaced = claim.get("replaces")
            if replaced:
                if replaced not in claims or claims[replaced]["state"] != "active":
                    raise MemoryError("correction replaces a non-active claim")
                cls._supersede(claims, claim)
        elif op == "promote":
            claim_id, salience = event.get("claim_id"), event.get("salience")
            if claim_id not in claims or claims[claim_id]["state"] != "active" or type(salience) is not int or not 1 <= salience <= 5:
                raise MemoryError("promotion targets an invalid claim or salience")
            claims[claim_id]["salience"] = salience
            if "at" in event:  # a dream that promotes a claim has used it: a rehearsal
                claims[claim_id]["rehearsed_at"] = [*claims[claim_id].get("rehearsed_at", []), event["at"]]
        elif op == "retract":
            claim_id = event.get("claim_id")
            if (not isinstance(claim_id, str) or not CLAIM_ID.fullmatch(claim_id)
                    or claim_id not in claims or claims[claim_id]["state"] != "active"):
                raise MemoryError("retraction targets an invalid or non-active claim")
            if not isinstance(event.get("reason"), str) or not event["reason"].strip():
                raise MemoryError("retraction needs a reason")
            cls._validate_evidence(event.get("evidence"), transcript)
            claims[claim_id]["state"] = "retracted"
            claims[claim_id]["retraction_reason"] = event["reason"]
        else:
            raise MemoryError("unknown note event operation")

    @staticmethod
    def _insisted(claim, claims, now=False):
        """Whether the user said "remember it anyway" about this claim, or about one it replaces or merges. The mark is on
        the log event, not in the claim, so an older Somni still opens the memory."""
        parents = [claim.get("replaces"), *claim.get("merged_from", ())]
        return {"insisted": True} if now or any(claims.get(p, {}).get("insisted") for p in parents if p) else {}

    @staticmethod
    def _supersede(claims, claim):
        """Retire the claim that ``claim`` replaces. A correction says it was wrong (superseded); an update says the
        world changed, so the old claim stays true of its time (past), until the first newer record that shows it."""
        old = claims[claim["replaces"]]
        old["superseded_by"] = claim["id"]
        if claim.get("change") != "changed":
            old["state"] = "superseded"
            return
        newest_old = max(_ref_number(item["ref"]) for item in old["evidence"])
        old["state"] = "past"
        old["until_ref"] = min((item["ref"] for item in claim["evidence"] if _ref_number(item["ref"]) > newest_old),
                               key=_ref_number)

    @classmethod
    def _replay_wiki(cls, events, claims):
        pages = {}
        for event in events:
            if event.get("op") == "page":
                page = event.get("page") or {}
                if not isinstance(page, dict) or not PAGE_SLUG.fullmatch(str(page.get("slug"))):
                    raise MemoryError("invalid wiki page event")
                for ref in page.get("claims", []):
                    if ref not in claims:
                        raise MemoryError("wiki page cites an unknown claim")
                pages[page["slug"]] = page
            elif event.get("op") == "drop_page":
                if event.get("slug") not in pages:
                    raise MemoryError("wiki drop targets an unknown page")
                del pages[event["slug"]]
            else:
                raise MemoryError("unknown wiki event")
        broken = next(cls._broken_wiki_links(pages), None)
        if broken:
            source, target = broken
            raise MemoryError(f"wiki page {source!r} links to {target!r}, which does not exist")
        return pages

    @staticmethod
    def _replay_journal(events, records):
        entries = {}
        for event in events:
            entry = event.get("entry") if event.get("op") == "entry" else None
            if not isinstance(entry, dict) or not JOURNAL_DATE.fullmatch(str(entry.get("date"))):
                raise MemoryError("invalid journal event")
            if any(ref not in records for ref in entry.get("records", [])):
                raise MemoryError("journal entry cites an unknown record")
            entries[entry["date"]] = entry
        return entries

    # --- The daily journal: notes about one day, from that day's whole transcript (see docs/journal.md). ---

    def records_of_day(self, day):
        return [r for r in self.transcript if _local_day(r["at"]) == day and not _is_erased(r)]

    def journal_day(self, day, budget=JOURNAL_DAY_BYTES):
        """What a journal pass reads: the day's records (whole, or evenly clipped when the day is long), the claims
        dreamed from it or written that day, and the entry it would replace. `day` may be "today" or "yesterday"."""
        if day in ("today", "yesterday"):
            moment = _now().astimezone() - _dt.timedelta(days=day == "yesterday")
            day = moment.date().isoformat()
        _check_day(day)
        with self._locked():
            self._load_locked()
            records = self.records_of_day(day)
            size = sum(len(r["text"].encode("utf-8")) for r in records)
            cap = None if size <= budget else max(JOURNAL_RECORD_MIN, budget // max(1, len(records)))
            excerpts = [r if cap is None else {**r, "text": _clip_record(r["text"], cap, b" [excerpt truncated]")}
                        for r in records]
            ids = {r["id"] for r in records}
            claims = [{"id": c["id"], "text": c["text"], "state": c["state"], "status": c["status"]}
                      for c in self.claims.values()
                      if _local_day(c.get("created_at", "")) == day or any(e["ref"] in ids for e in c["evidence"])]
            return {"date": day, "today": _today(), "records": excerpts, "clipped_to": cap, "bytes": size,
                    "claims": claims[-MAX_JOURNAL_CLAIMS:], "entry": self.journal.get(day)}

    def journal_days(self, limit=7):
        """Past days (local time) that have records, newest first, up to `limit`: whether each has a journal entry and
        whether records were added to that day after it was written."""
        if type(limit) is not int or not 1 <= limit <= 366:
            raise MemoryError("journal day limit must be 1-366")
        with self._locked():
            self._load_locked()
            today, last = _today(), {}
            for record in self.transcript:
                day = _local_day(record["at"])
                if day and day < today and not _is_erased(record):
                    last[day] = record["seq"]
            out = []
            for day in sorted(last, reverse=True)[:limit]:
                entry = self.journal.get(day)
                out.append({"date": day, "journal": entry is not None,
                            "stale": entry is not None and entry["through"] < last[day]})
            return out

    def write_journal(self, day, body):
        """Write (or rewrite) the journal entry for `day`. Its notes cite the records they come from as [tXXXXXX], and
        every cited record must be from that day; [nXXXXXX] cites a claim."""
        _check_day(day)
        if not isinstance(body, str) or not body.strip():
            raise MemoryError("a journal entry needs a body: notes about the day")
        if re.search(r"\bp:[nt]\d{6}\b", body):
            raise MemoryError("a project journal cannot cite personal memory")
        body = self._mask(body.strip())
        if len(body.encode("utf-8")) > MAX_JOURNAL_BYTES:
            raise MemoryError(f"a journal entry is at most {MAX_JOURNAL_BYTES} bytes")
        with self._locked():
            self._load_locked()
            if day > _today():
                raise MemoryError(f"{day} hasn't happened yet (today is {_today()})")
            if self.journal.get(day, {}).get("reflection"):
                raise MemoryError("a sourced entry cannot replace a personal reflection")
            records = {r["id"]: r for r in self.records_of_day(day)}
            if not records:
                raise MemoryError(f"nothing was recorded on {day} (days are local time)")
            cited = list(dict.fromkeys(RECORD_CITE.findall(body)))
            if not cited:
                raise MemoryError("cite the records each note comes from, as [t000123]; an entry must cite at least "
                                  "one record from its day")
            for ref in cited:
                if ref not in records:
                    other = self._records_by_id.get(ref)
                    raise MemoryError(f"{ref} is from {_local_day(other['at'])}, not {day}" if other
                                      else f"{ref} is not a record in this memory")
            claims = list(dict.fromkeys(CLAIM_CITE.findall(body)))
            for ref in claims:
                if ref not in self.claims:
                    raise MemoryError(f"{ref} is not a claim in this memory")
            uncited = [line for line in body.splitlines() if line.strip() and not line.lstrip().startswith("#")
                       and not RECORD_CITE.search(line) and not CLAIM_CITE.search(line)]
            previous = self.journal.get(day)
            entry = {"date": day, "body": body, "records": cited, "claims": claims,
                     "through": max(r["seq"] for r in records.values()),
                     "version": previous["version"] + 1 if previous else 1}
            return self._save_journal(entry, len(records), len(uncited))

    def reflect(self, day, text):
        """A user-authored journal entry. Only the local journal command calls this, never a dream or note tool."""
        _check_day(day)
        if self.subject_id != PERSONAL_SUBJECT or day > _today() or not text.strip():
            raise MemoryError("a reflection needs personal memory, a day through today and some text")
        with self._locked():
            self._load_locked()
            previous = self.journal.get(day)
            if previous and not previous.get("reflection"):
                raise MemoryError("this personal day already has a sourced entry")
            body = ((previous["body"] + "\n\n") if previous else "") + self._mask(text.strip())
            if len(body.encode("utf-8")) > MAX_JOURNAL_BYTES:
                raise MemoryError(f"a day's reflections can be at most {MAX_JOURNAL_BYTES} bytes")
            entry = {"date": day, "body": body, "records": [], "claims": [], "reflection": True,
                     "through": self.state["transcript_count"], "version": previous["version"] + 1 if previous else 1}
            return self._save_journal(entry, 0, 0)

    def _save_journal(self, entry, record_count, uncited):
        day = entry["date"]
        seq = self.state.get("journal_events", 0) + 1
        event = {"schema": SCHEMA, "seq": seq, "op": "entry", "entry": entry, "at": _stamp(_now()),
                 "prev_sha256": self.state.get("journal_head", ZERO_HASH), **_salt()}
        path = self.store / "journal.jsonl"
        if not os.path.lexists(path):
            os.close(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600))
        self._commit_logs({"journal.jsonl": [_encode_log_record(event)]},
                          {**self.state, "journal_events": seq, "journal_head": sha(event)})
        self._load_locked(force=True)
        self.write_vault()
        return {"date": day, "version": entry["version"], "records_that_day": record_count,
                "records_cited": len(entry["records"]), "claims_cited": len(entry["claims"]), "uncited_lines": uncited,
                "path": f"{VAULT_DIR}/{_journal_note(day)}.md"}

    @staticmethod
    def _broken_wiki_links(pages):
        for slug, page in pages.items():
            for target in page["links"]:
                if target not in pages:
                    yield slug, target

    @staticmethod
    def _validate_page(op, simulated_claims, simulated_pages):
        allowed = {"op", "slug", "title", "body", "claims", "links"}
        if set(op) - allowed or not {"slug", "title", "body", "claims"} <= set(op):
            raise MemoryError("page operation needs slug, title, body, claims (and optional links)")
        slug, title, body = op["slug"], op["title"], op["body"]
        if not isinstance(slug, str) or not PAGE_SLUG.fullmatch(slug):
            raise MemoryError(f"page slug must be lowercase-hyphenated segments ([a-z0-9][a-z0-9-]{{0,63}}), "
                              f"optionally a folder path such as topic/page, at most {MAX_PAGE_DEPTH} deep")
        if slug in RESERVED_PAGES:
            raise MemoryError(f"page slug {slug!r} is reserved for the vault's own {slug}.md")
        if slug == JOURNAL_DIR or slug.startswith(JOURNAL_DIR + "/"):
            raise MemoryError("the journal/ folder holds the daily journal; give the page another slug")
        if not isinstance(title, str) or not title.strip() or len(title) > 160:
            raise MemoryError("page title must be 1-160 characters")
        if not isinstance(body, str) or not body.strip() or len(body.encode("utf-8")) > MAX_PAGE_BYTES:
            raise MemoryError(f"page body must be 1-{MAX_PAGE_BYTES} bytes")
        if re.search(r"\bp:[nt]\d{6}\b", body):
            raise MemoryError("a project page cannot cite personal memory")
        refs = op["claims"]
        if not isinstance(refs, list) or not all(isinstance(r, str) for r in refs):
            raise MemoryError("page claims must be a list of claim ids")
        refs = list(dict.fromkeys(refs + CLAIM_CITE.findall(body)))  # inline [nXXXXXX] citations count too
        if len(refs) > 64:
            raise MemoryError("a page may cite at most 64 claims")
        for ref in refs:
            if not isinstance(ref, str) or ref not in simulated_claims or simulated_claims[ref]["state"] != "active":
                raise MemoryError(f"page cites {ref!r}, which is not an active claim")
        links = op.get("links", [])
        if not isinstance(links, list) or not all(isinstance(x, str) and PAGE_SLUG.fullmatch(x) for x in links):
            raise MemoryError("page links must be a list of slugs")
        links = sorted(set(links) | {match[1] for match in WIKILINK.finditer(body)})
        if len(links) > 32:
            raise MemoryError("a page may link to at most 32 other pages")
        if not refs and not links:
            raise MemoryError("a page must cite at least one claim, or link other pages (a navigation page)")
        if slug not in simulated_pages and len(simulated_pages) >= MAX_PAGES:
            raise MemoryError("page limit reached")
        version = simulated_pages[slug]["version"] + 1 if slug in simulated_pages else 1
        return {"slug": slug, "title": title.strip(), "body": body.strip(), "claims": refs, "links": links, "version": version}

    def write_vault(self):
        """Render the wiki as a vault of markdown notes (deterministic; a view, never read back).

        A slug like ``topic/page`` becomes ``topic/page.md``.  Links render as relative markdown
        links (``[Title](../topic/page.md)``), which GitLab wikis and Obsidian both follow, or as
        Obsidian ``[[wikilinks]]`` with SOMNI_LINK_STYLE=wikilink.
        """
        vault = self.store / VAULT_DIR
        _no_symlink(vault)
        vault.mkdir(mode=0o700, exist_ok=True)
        markdown = os.environ.get("SOMNI_LINK_STYLE", "markdown") != "wikilink"
        claims = self.claims
        backlinks = {}
        for page in self.pages.values():
            for link in page["links"]:
                backlinks.setdefault(link, []).append(page["slug"])

        def link(source, target, label, anchor=None):
            """A link written in note `source` (a slug, or index/claims) to note `target`."""
            if not markdown:
                return f"[[{target}{'#' + anchor if anchor else ''}|{label}]]"
            path = posixpath.relpath(f"{target}.md", posixpath.dirname(f"{source}.md") or ".")
            text = label.replace("\\", "\\\\").replace("[", "\\[").replace("]", "\\]")
            return f"[{text}]({path}{'#' + anchor if anchor else ''})"

        def title(slug):
            return self.pages[slug]["title"] if slug in self.pages else slug

        def body_md(source, text, refs):
            text = CLAIM_CITE.sub(lambda m: link(source, "claims", m.group(1), m.group(1))
                                  if m.group(1) in refs else m.group(0), text)
            if markdown:
                text = WIKILINK.sub(lambda m: link(source, m.group(1), m.group(2) or title(m.group(1))), text)
            return text

        files = {}
        for slug, page in sorted(self.pages.items()):
            fm = ["---", f"title: {json.dumps(page['title'], ensure_ascii=False)}", f"version: {page['version']}",
                  "claims: [" + ", ".join(page["claims"]) + "]", "tags: [somni]", "---", ""]
            lines = fm + [f"# {page['title']}", "", body_md(slug, page["body"], set(page["claims"])), ""]
            if page["links"]:
                lines += ["## See also", ""] + [f"- {link(slug, l, title(l))}" for l in page["links"] if l in self.pages] + [""]
            if backlinks.get(slug):
                lines += ["## Backlinks", ""] + [f"- {link(slug, b, title(b))}" for b in sorted(backlinks[slug])] + [""]
            lines += ["## Evidence", ""]
            for ref in page["claims"]:
                c = claims.get(ref)
                state = "" if c and c["state"] == "active" else f" (**{c['state'] if c else 'missing'}**)"
                lines.append(f"- {link(slug, 'claims', ref, ref)}{state}: {c['text'] if c else ''}")
            files[f"{slug}.md"] = "\n".join(lines) + "\n"

        for day, entry in sorted(self.journal.items()):
            note = _journal_note(day)
            text = entry["body"] if entry.get("reflection") else CLAIM_CITE.sub(lambda m: link(note, "claims", m.group(1), m.group(1))
                                  if m.group(1) in claims else m.group(0), entry["body"])
            weekday = _dt.date.fromisoformat(day).strftime("%A")
            fm = ["---", f"title: \"Journal {day}\"", f"date: {day}", f"version: {entry['version']}",
                  "records: [" + ", ".join(entry["records"]) + "]", "claims: [" + ", ".join(entry["claims"]) + "]",
                  "tags: [somni, journal]", "---", ""]
            files[f"{note}.md"] = "\n".join(fm + [f"# {weekday}, {day}", "", text, ""]) + "\n"

        tree = {"pages": [], "folders": {}}
        for slug, page in self.pages.items():
            node = tree
            for part in slug.split("/")[:-1]:
                node = node["folders"].setdefault(part, {"pages": [], "folders": {}})
            node["pages"].append(slug)

        def tree_lines(node, depth=0):
            out = [f"{'  ' * depth}- {link('index', slug, title(slug))}"
                   for slug in sorted(node["pages"], key=lambda slug: (title(slug).casefold(), slug))]
            for name, sub in sorted(node["folders"].items()):
                out += [f"{'  ' * depth}- {name}/", *tree_lines(sub, depth + 1)]
            return out

        index = ["---", "title: Index", "tags: [somni, index]", "---", "", "# Index", "",
                 f"{len(self.pages)} pages, {sum(c['state'] == 'active' for c in claims.values())} active claims. "
                 f"Pages trace to {link('index', 'claims', 'claims')} and their transcript quotes and images.", ""]
        index += tree_lines(tree)
        if self.journal:
            days = sorted(self.journal, reverse=True)
            index += ["", "## Journal", "", f"{len(days)} day(s), newest first.", ""]
            index += [f"- {link('index', _journal_note(day), day)}" for day in days[:31]]
        files["index.md"] = "\n".join(index) + "\n"
        transcript = {r["id"]: r for r in self.transcript}
        cl = ["---", "title: Claims", "tags: [somni, claims]", "---", "", "# Claims", "",
              "Each `verified` claim cites an exact excerpt or a stored image for each record.", ""]
        cited_by = {}
        for slug, page in self.pages.items():
            for ref in page["claims"]:
                cited_by.setdefault(ref, []).append(slug)
        for cid, c in sorted(claims.items()):
            cl += [f"## {cid}", "", f"{c['text']}", "",
                   f"- state: {c['state']}; status: {c['status']}; salience: {c['salience']}"]
            if c.get("check"):
                verdict = {"full": "the evidence supports all of it", "partial": "the evidence supports part of it",
                           "conflicting": "something disagrees with it"}.get(c["check"].get("verdict"), "not checked yet")
                cl.append(f"- second look: {verdict}" + (f". {c['check']['reason']}" if c["check"].get("reason") else ""))
            if c.get("run_labels"):
                cl.append("- runs: " + ", ".join(c["run_labels"]))
            if c.get("tags"):
                cl.append("- tags: " + ", ".join(c["tags"]))
            if c.get("replaces"):
                verb = "updates (the world changed)" if c.get("change") == "changed" else "supersedes"
                cl.append(f"- {verb} {link('claims', 'claims', c['replaces'], c['replaces'])}")
            if c["state"] == "past":
                until = self.record_time(c.get("until_ref"))
                cl.append(f"- true until {until[:10] if until else c.get('until_ref')} "
                          f"({link('claims', 'claims', c['superseded_by'], c['superseded_by'])} is current)")
            if c.get("merged_from"):
                parents = ", ".join(link("claims", "claims", ref, ref) for ref in c["merged_from"])
                cl.extend([f"- merged from {parents}", f"- provenance SHA-256: `{c['provenance_sha256']}`"])
            if cited_by.get(cid):
                cl.append("- used by: " + ", ".join(link("claims", s, title(s)) for s in sorted(cited_by[cid])))
            for ev in c["evidence"]:
                rec = transcript.get(ev["ref"], {})
                quote = ev.get("quote")
                content = f"> {quote}" if quote else rec.get("text", "")[:200]
                if "image_sha256" in ev:
                    name = self._image_path(self._image_descriptor(ev["ref"], ev["image_sha256"])).name
                    content = f"[image](../images/{name})" + (f" {content}" if quote else "")
                cl.append(f"- {ev['ref']} ({rec.get('source', '?')}): {content}")
            cl.append("")
        files["claims.md"] = "\n".join(cl) + "\n"

        for folder, dirs, names in os.walk(vault, topdown=False):
            for name in names:
                path = pathlib.Path(folder) / name
                if name.endswith(".md") and path.relative_to(vault).as_posix() not in files:
                    path.unlink()
            if pathlib.Path(folder) != vault and not os.listdir(folder):
                os.rmdir(folder)
        for name, text in files.items():
            target = vault / name
            folder = vault
            for part in pathlib.PurePosixPath(name).parts[:-1]:
                folder = folder / part
                _no_symlink(folder)
                folder.mkdir(mode=0o700, exist_ok=True)
            if target.exists() and target.read_text(encoding="utf-8") == text:
                continue
            _write_text_atomic(target, text)
        return sorted(files)

    def stale_pages(self):
        """Pages citing claims that are no longer active (input for gap-filling)."""
        return {slug: [c for c in page["claims"] if self.claims[c]["state"] != "active"]
                for slug, page in self.pages.items() if any(self.claims[c]["state"] != "active" for c in page["claims"])}

    @staticmethod
    def _validate_standing(claim, records, existing):
        """A standing claim says how the user wants work done in every session, so it must rest on the user's own
        words, and only a few can be active at once."""
        if claim["standing"] is not True:
            raise MemoryError("standing is true or left out")
        if not any(_user_words(records[item["ref"]]) for item in claim["evidence"]):
            raise MemoryError("a standing claim must cite the user's own words (a USER message), not only what the "
                              "agent did or said")
        leaving = {claim.get("replaces"), *claim.get("merged_from", [])}
        count = sum(1 for c in existing.values()
                    if c["state"] == "active" and c.get("standing") and c["id"] not in leaving)
        if count >= MAX_STANDING:
            raise MemoryError(f"standing limit reached ({MAX_STANDING} active): merge or retract one, or add this "
                              f"one without standing")

    @classmethod
    def _validate_claim(cls, claim, records, existing):
        required = {"id", "text", "status", "salience", "evidence", "links"}
        merge_fields = {"merged_from", "provenance_sha256"}
        if (not isinstance(claim, dict) or not required.issubset(claim)
                or set(claim) - (required | {"gist", "replaces", "change", "run_labels", "tags", "standing"} | merge_fields)):
            raise MemoryError("claim has invalid fields")
        text = claim["text"]
        if not isinstance(text, str) or not text.strip() or len(text.encode("utf-8")) > MAX_NOTE_BYTES:
            raise MemoryError("claim text is empty or too large")
        if "gist" in claim:
            gist = claim["gist"]
            if (not isinstance(gist, str) or not gist.strip() or not gist.isprintable()
                    or len(gist.encode("utf-8")) > MAX_GIST_BYTES):
                raise MemoryError(f"claim gist must be one printable line of up to {MAX_GIST_BYTES} UTF-8 bytes")
        if not isinstance(claim["status"], str) or claim["status"] not in STATUSES:
            raise MemoryError(f"claim status must be one of {', '.join(sorted(STATUSES))}; got {claim['status']!r}")
        if type(claim["salience"]) is not int or not 1 <= claim["salience"] <= 5:
            raise MemoryError(f"claim salience must be an integer from 1 to 5; got {claim['salience']!r}")
        cls._validate_evidence(claim["evidence"], records, claim["status"])
        context = {key: claim[key] for key in ("run_labels", "tags") if key in claim}
        if context != cls._claim_context(claim["evidence"], records):
            raise MemoryError("claim run labels or tags do not match its evidence")
        if not isinstance(claim["links"], list) or len(claim["links"]) > 16:
            raise MemoryError("claim links are invalid")
        for link in claim["links"]:
            if not isinstance(link, str) or not CLAIM_ID.fullmatch(link) or link not in existing:
                raise MemoryError("claim link is invalid")
        if "standing" in claim:
            cls._validate_standing(claim, records, existing)
        if "replaces" in claim:
            replaced = claim["replaces"]
            if (not isinstance(replaced, str) or not CLAIM_ID.fullmatch(replaced)
                    or replaced not in existing or existing[replaced]["state"] != "active"):
                raise MemoryError("replacement target is invalid or non-active")
        if "change" in claim:
            if claim["change"] != "changed" or "replaces" not in claim:
                raise MemoryError('change must be "changed" and needs a replaced claim')
            newest_old = max(_ref_number(item["ref"]) for item in existing[claim["replaces"]]["evidence"])
            if not any(_ref_number(item["ref"]) > newest_old for item in claim["evidence"]):
                raise MemoryError(f"an update needs evidence newer than {claim['replaces']}'s newest record "
                                  f"(t{newest_old:06d}): the change has to show in a later record. If the old claim "
                                  f"was wrong rather than out of date, use correct")
        if claim.keys() & merge_fields:
            parents = cls._merge_parents(claim.get("merged_from"), existing)
            if ("replaces" in claim or claim["merged_from"] != parents or claim["links"] != parents
                    or claim["evidence"] != cls._merge_evidence(parents, existing)):
                raise MemoryError("merged claim must use its canonical parents and evidence")
            if claim.get("provenance_sha256") != cls._merge_digest(claim, records, existing):
                raise MemoryError("merged claim provenance hash does not match its parents and content")

    @staticmethod
    def _merge_parents(claim_ids, existing):
        if (not isinstance(claim_ids, list) or not 2 <= len(claim_ids) <= 16
                or any(not isinstance(ref, str) or not CLAIM_ID.fullmatch(ref) for ref in claim_ids)
                or len(set(claim_ids)) != len(claim_ids)):
            raise MemoryError("merge requires 2-16 distinct claim IDs")
        if any(ref not in existing or existing[ref]["state"] != "active" for ref in claim_ids):
            raise MemoryError("merge requires active parent claims")
        return sorted(claim_ids)

    @staticmethod
    def _merge_evidence(parents, existing):
        evidence = {}
        for ref in parents:
            for citation in existing[ref]["evidence"]:
                rid = citation["ref"]
                previous = evidence.get(rid, {})
                best = previous if previous and (previous.get("quote") or not citation.get("quote")) else citation
                image = previous.get("image_sha256") or citation.get("image_sha256")
                evidence[rid] = {**best, **({"image_sha256": image} if image else {})}
        return [evidence[ref] for ref in sorted(evidence)]

    @classmethod
    def _merge_digest(cls, claim, records, existing):
        def parent_hash(parent):
            if "provenance_sha256" in parent:
                return parent["provenance_sha256"]
            evidence = [
                {**ref, "record_sha256": _record_hash(records[ref["ref"]])}
                for ref in sorted(parent["evidence"], key=lambda ref: ref["ref"])
            ]
            return sha({
                "schema": SCHEMA, "kind": "claim", "text": parent["text"], "status": parent["status"],
                "evidence": evidence, "links": sorted(parent["links"]), "replaces": parent.get("replaces"),
            })

        return sha({
            "schema": SCHEMA, "kind": "merge", "text": claim["text"], "status": claim["status"],
            "parents": [[ref, parent_hash(existing[ref])] for ref in claim["merged_from"]],
        })

    def _save_state(self):
        _atomic_json(self.store / "state.json", self.state)

    def _accept_local_write(self, snapshot, names):
        if snapshot is not None:
            snapshot.files.update(self._fingerprints(names))
            self._verified = snapshot

    def _commit_logs(self, entries, next_state):
        for name, values in entries.items():
            if name in SEGMENTED_LOGS and (self.store / name).stat().st_size + sum(map(len, values)) > SEGMENT_BYTES:
                self._seal(name)
                next_state = {**next_state, "segments": self.state["segments"]}
        journal = self.store / ".transaction.json"
        offsets = {name: _preflight_append(self.store / name, values) for name, values in entries.items()}
        snapshot, self._verified = self._verified, None
        _atomic_json(journal, {"before": self.state, "after": next_state, "offsets": offsets})
        for name, values in entries.items():
            _append_encoded(self.store / name, b"".join(values))
        self.state = next_state
        self._save_state()
        self._clear_transaction(journal)
        self._accept_local_write(snapshot, ("state.json", *entries))

    def set_phase(self, phase, *, allow_same=False):
        if not isinstance(phase, str) or phase not in {"open", "closed"}:
            raise MemoryError("phase must be open or closed")
        with self._locked():
            self._load_locked()
            if self.state["phase"] == phase:
                if allow_same:
                    return
                raise MemoryError(f"session is already {phase}")
            snapshot, self._verified = self._verified, None
            self.state["phase"] = phase
            self._save_state()
            self._accept_local_write(snapshot, ("state.json",))

    def _image_path(self, descriptor):
        digest = descriptor["sha256"]
        if not isinstance(digest, str) or not SHA256.fullmatch(digest) or descriptor["mime_type"] not in IMAGE_SUFFIX:
            raise MemoryError("invalid stored image descriptor")
        return self.store / "images" / f"{digest}.{IMAGE_SUFFIX[descriptor['mime_type']]}"

    def _read_image(self, descriptor):
        data = _read_regular(self._image_path(descriptor), MAX_IMAGE_BYTES)
        if len(data) != descriptor["bytes"] or sha(data) != descriptor["sha256"]:
            raise MemoryError("stored image does not match its transcript digest")
        return data

    def _store_image(self, mime, data):
        descriptor = {"sha256": sha(data), "mime_type": mime, "bytes": len(data)}
        path = self._image_path(descriptor)
        _no_symlink(path)
        if path.exists():
            self._read_image(descriptor)
            return descriptor
        if not path.parent.exists():
            path.parent.mkdir(mode=0o700)
            _sync_directory(self.store)
        if self._image_store_bytes is None:
            self._image_store_bytes = sum(entry.lstat().st_size for entry in path.parent.iterdir())
        if self._image_store_bytes + len(data) > MAX_IMAGE_STORE_BYTES:
            return None
        fd, tmp = tempfile.mkstemp(prefix=".image-", dir=path.parent)
        try:
            with os.fdopen(fd, "wb") as handle:
                handle.write(data)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(tmp, path)
            self._image_store_bytes += len(data)
            _sync_directory(path.parent)
        finally:
            if os.path.exists(tmp):
                os.unlink(tmp)
        return descriptor

    def _image_descriptor(self, ref, digest):
        record = self._records_by_id.get(ref)
        if record is None:
            raise MemoryError(f"transcript record {ref!r} does not exist")
        full = _resolve_digest(record, ref, digest)
        return next(descriptor for descriptor in record["images"] if descriptor["sha256"] == full)

    def image(self, ref, digest):
        descriptor = self._image_descriptor(ref, digest)
        data = self._read_image(descriptor)
        return {"type": "image", "mimeType": descriptor["mime_type"], "data": base64.b64encode(data).decode("ascii")}

    def _check_cited_images(self, evidence):
        for item in evidence:
            if "image_sha256" in item:
                self._read_image(self._image_descriptor(item["ref"], item["image_sha256"]))

    def record(self, source, text, **kwargs):
        return self.record_many([(source, text)], **kwargs)[0]

    _removed = ()  # the kinds of secret masked since the session last asked

    def _mask(self, text):
        """Text without secrets, whatever it is about to be written to."""
        P = _privacy_module()
        mode = P.secrets_mode()
        if not isinstance(text, str) or mode == "keep":
            return text
        text, kinds = P.mask(text, hint=mode == "hint")
        if kinds:
            self._removed = [*self._removed, *kinds]
        return text

    def _mask_operation(self, operation, insisted=False):
        """A dream operation with its secrets masked, except in a claim the user insisted on: a pass that corrects or
        merges such a claim may carry over what it says."""
        removed = self._removed
        masked = _privacy_module().mask_operation(operation, self._mask)
        if masked == operation:
            return masked
        if not insisted:
            merged = operation.get("claim_ids")
            parents = [operation.get("claim_id"), *(merged if isinstance(merged, list) else [])]
            texts = [claim["text"] for p in parents if isinstance(p, str) and (claim := self.claims.get(p)) and claim.get("insisted")]
            mask = _privacy_module().mask
            if not texts or any(mask(operation[key], allowed=texts)[1] for key in ("text", "gist")
                                if isinstance(operation.get(key), str)):
                return masked
        self._removed = removed  # it was kept, so there is nothing to report
        return {**masked, **{key: operation[key] for key in ("text", "gist") if key in operation}}

    def removed_secrets(self):
        """{kind: how many} masked since this was last called."""
        removed, self._removed = self._removed, ()
        return {kind: removed.count(kind) for kind in sorted(set(removed))}

    def record_many(self, items, *, context=None, images=(), omitted_images=0, clip=False,
                    image_bytes=DEFAULT_IMAGE_BYTES, resize=None, tool_ok=None, calls=None, via_word=None,
                    word_stamp=None, outcome=None, shown=None, after=None):
        """Append several (source, text) records under one lock.

        `shown` lists the memories and records an agent's reply had been shown since `after`, its session's last reply
        (see trace.py).

        `calls` ([{tool, ok, start_ms, ms}]) times an action word's nested calls on the word's own result.
        """
        items = [(source, self._mask(text)) for source, text in items]
        if not items:
            return []
        if calls is not None:
            calls = _call_timings(calls)
            if len(items) != 1 or items[0][0] != "tool_result":
                raise MemoryError("call timings require one tool result")
        if via_word is not None and (not isinstance(via_word, str) or not re.fullmatch(r"[a-z][a-z0-9_]{0,39}", via_word)
                                     or len(items) != 1 or items[0][0] != "tool_result"):
            raise MemoryError("via_word names the action word that made one tool call")
        if (shown or after) and (len(items) != 1 or items[0][0] != "agent_output"
                                 or not all(isinstance(i, str) and SHOWN_ID.fullmatch(i) for i in [*(shown or ()), *([after] if after else [])])):
            raise MemoryError("shown lists the IDs one agent reply had in view")
        context = _record_context(**(context or {}))
        if tool_ok is not None and (type(tool_ok) is not bool or len(items) != 1 or items[0][0] != "tool_result"):
            raise MemoryError("tool status requires one tool result")
        if len(images) > MAX_RECORD_IMAGES or type(omitted_images) is not int or omitted_images < 0:
            raise MemoryError("invalid tool result image list or omission count")
        if type(image_bytes) is not int or not 0 <= image_bytes <= MAX_IMAGE_BYTES:
            raise MemoryError(f"image byte cap must be 0..{MAX_IMAGE_BYTES}")
        for source, text in items:
            if not isinstance(source, str) or source not in SOURCES:
                raise MemoryError("invalid transcript source")
        is_outcome = items[0][0] == "outcome"
        if any(source == "outcome" for source, _ in items) and (len(items) != 1 or not isinstance(outcome, dict)):
            raise MemoryError("outcomes are recorded one at a time, with record_outcome")
        if outcome is not None and not is_outcome:
            raise MemoryError("outcome details need an outcome record")
        with self._locked():
            self._load_locked()
            max_bytes = self._limit("max_record_bytes")
            if any(not isinstance(text, str) or not text.strip() or (not clip and len(text.encode("utf-8")) > max_bytes)
                   for _, text in items):
                raise MemoryError("transcript text is empty or too large")
            if self.state["phase"] != "open" and not is_outcome:  # an outcome arrives after the session, often
                raise MemoryError("recording requires an open subject session")
            if self.state["transcript_count"] + len(items) > self._limit("max_transcript_records"):
                raise MemoryError("transcript record limit reached; seal the bounded attempt")
            if (images or omitted_images) and (len(items) != 1 or items[0][0] not in ("tool_result", "outcome")):
                raise MemoryError("images can only attach to one tool result or outcome at a time")
            attachments = []
            for image in images:
                decoded = _image_bytes(image, image_bytes, resize)
                stored = self._store_image(*decoded) if decoded else None
                if stored:
                    attachments.append(stored)
                else:
                    omitted_images += 1
            seq, head, encoded, ids, records = self.state["transcript_count"], self.state["transcript_head"], [], [], []
            at = _stamp(_now())
            for source, text in items:
                seq += 1
                record = {"schema": SCHEMA, "seq": seq, "id": f"t{seq:06d}", "source": source, "at": at,
                          "text": _clip_record(text, max_bytes) if clip else text, "prev_sha256": head, **_salt(), **context}
                if clip and record["text"] != text:
                    record["original_text_bytes"] = len(text.encode("utf-8"))
                if tool_ok is not None:
                    record["tool_ok"] = tool_ok
                if calls:
                    record["calls"] = calls
                if via_word:
                    record["via_word"] = via_word
                if word_stamp:
                    record["word"] = word_stamp
                if shown:
                    record["shown"] = sorted(set(shown))
                if after:
                    record["after"] = after
                if is_outcome:
                    record["outcome"] = outcome
                if attachments:
                    record["images"] = attachments
                if omitted_images:
                    record["omitted_images"] = omitted_images
                head = sha(record)
                encoded.append(_encode_log_record(record))
                ids.append(record["id"])
                records.append(record)
            self._commit_logs({"transcript.jsonl": encoded}, {
                **self.state, "transcript_count": seq, "transcript_head": head,
            })
            self.transcript.extend(records)
            self._records_by_id.update(zip(ids, records))
        return ids

    def _plan_excerpts(self, records, origin, operations):
        """Stage just the cited words. The original hash still connects a copy to its source for amnesia."""
        if not origin or len(origin) > 1024:
            raise MemoryError("import origin must be a store path")
        quotes, known = {}, {}
        for op in operations:
            for item in op.get("evidence", []):
                if not item["ref"].startswith(PERSONAL):
                    words = quotes.setdefault(item["ref"], [])
                    if item.get("quote") and item["quote"] not in words:
                        words.append(item["quote"])
        for r in self.transcript:
            if r.get("imported", {}).get("from") == origin and not _is_erased(r):
                known.setdefault(r["imported"]["sha256"], []).append(r)
        seq, head, added, mapping = self.state["transcript_count"], self.state["transcript_head"], [], {}
        for ref, words in sorted(quotes.items()):
            original = records[ref]
            digest = _record_hash(original)
            previous = next((r for r in known.get(digest, []) if all(q in r["text"] for q in words)), None)
            if previous:
                mapping[ref] = previous["id"]
                continue
            seq += 1
            text = "\n…\n".join(words) or "[source cited without a quote]"
            if _user_words(original) and not text.startswith("USER: "):
                text = "USER: " + text
            if len(text.encode()) > self._limit("max_record_bytes"):
                raise MemoryError("personal excerpts are too long, cite shorter quotes")
            copy = {"schema": SCHEMA, "seq": seq, "id": f"t{seq:06d}", "source": original["source"],
                    "at": original.get("at", _stamp(_now())), "text": self._mask(text), "prev_sha256": head, **_salt(),
                    **({"tags": ["contributor"]} if original["source"] == "ordinary_observation" and not _user_words(original) else {}),
                    "imported": {"from": origin, "ref": ref, "sha256": digest}}
            head = sha(copy)
            added.append(copy)
            mapping[ref] = copy["id"]
        if seq > self._limit("max_transcript_records"):
            raise MemoryError("transcript record limit reached")
        mapped = [{**op, "evidence": [{**item, "ref": mapping.get(item["ref"], _strip_personal(item["ref"]))}
                                      for item in op["evidence"]]} if "evidence" in op else op for op in operations]
        return mapped, mapping, added, {"records": [_encode_log_record(r) for r in added], "count": seq, "head": head,
                                        "bound": seq, "bound_head": head}

    def record_outcome(self, text, *, by=None, verdict=None, run_label=None, tags=None, images=(),
                       image_bytes=DEFAULT_IMAGE_BYTES, resize=None):
        """Record what happened from outside the agent: a verdict, CI or test output, a review, the user's report.

        Works with or without an open session. ``run_label`` names the run it concerns, matching that run's records
        (SOMNI_RUN_LABEL); ``by`` says who reported it (grader, ci, reviewer, user); ``verdict`` is pass, fail or mixed.
        """
        details = {}
        if by is not None:
            if not isinstance(by, str) or not by.strip() or not by.isprintable() or len(by.encode("utf-8")) > 40:
                raise MemoryError("outcome 'by' must be printable text up to 40 bytes, such as ci, grader or reviewer")
            details["by"] = by.strip()
        if verdict is not None:
            if verdict not in OUTCOME_VERDICTS:
                raise MemoryError(f"outcome verdict must be one of {', '.join(OUTCOME_VERDICTS)}")
            details["verdict"] = verdict
        return self.record_many([("outcome", text)], context={"run_label": run_label, "tags": tags}, images=images,
                                image_bytes=image_bytes, resize=resize, outcome=details)[0]

    def outcome_report(self, record):
        """The agent's report an outcome judges: in the same run (or, with no run label, among unlabelled records),
        before the outcome, the last agent output that claims success, else the last agent output. None if none."""
        position = record["seq"] - 1
        label = record.get("run_label")
        last = claimed = None
        for earlier in reversed(self.transcript[max(0, position - OUTCOME_SCAN):position]):
            if earlier.get("run_label") != label:
                continue
            if earlier["source"] == "outcome":
                if last or claimed:
                    break  # an earlier outcome already judged what came before it
                continue
            if earlier["source"] != "agent_output":
                continue
            last = last or earlier
            if SUCCESS_CLAIM.search(earlier["text"]):
                claimed = earlier
                break
        chosen = claimed or last
        if chosen is None:
            return None
        text = chosen["text"]
        return {"ref": chosen["id"], "text": text[:OUTCOME_REPORT_CHARS] + (" …" if len(text) > OUTCOME_REPORT_CHARS else ""),
                "claimed_success": claimed is not None,
                "overclaim": claimed is not None and record.get("outcome", {}).get("verdict") == "fail"}

    def outcome_counts(self):
        outcomes = [r for r in self.transcript if r["source"] == "outcome"]
        if not outcomes:
            return {"records": 0}
        verdicts = Counter(r.get("outcome", {}).get("verdict", "none") for r in outcomes)
        reports = [self.outcome_report(r) for r in outcomes]
        evidence = {item["ref"] for claim in self.claims.values() if claim["state"] == "active" for item in claim["evidence"]}
        return {"records": len(outcomes), "by_verdict": dict(sorted(verdicts.items())),
                "overclaims": sum(bool(report and report["overclaim"]) for report in reports),
                "cited_by_active_claims": sum(r["id"] in evidence for r in outcomes)}

    def outcome_refs(self, claim):
        return [item["ref"] for item in claim["evidence"]
                if self._records_by_id.get(item["ref"], {}).get("source") == "outcome"]

    def undreamed_outcomes(self):
        reviewed = self.dreams[-1]["transcript_count"] if self.dreams else 0
        return [r for r in self.transcript[reviewed:] if r["source"] == "outcome"]

    def add_note(self, text, status, evidence, salience=3, links=None, *, gist=None, standing=False, insisted=False):
        """Save a claim during a session. ``insisted``: the user was told it is sensitive, off limits or a secret, and
        said to remember it anyway. It is then saved as worded, as an ordinary cited claim that says so."""
        with self._locked():
            self._load_locked()
            if self.state["phase"] != "open":
                raise MemoryError("agent notes require an open subject session")
            note = self._mask_operation({"text": text, "gist": gist, "evidence": evidence}, insisted)
            return self._append_claim(note["text"], status, note["evidence"], salience, links or [], None, gist=note["gist"],
                                      standing=standing, insisted=insisted)

    def _append_claim(self, text, status, evidence, salience, links, replaces, *, gist=None, standing=False, insisted=False):
        _require_claim_capacity(len(self.claims), self._limit("max_claims"))
        claim_id = f"n{self.state['next_claim']:06d}"
        claim = {"id": claim_id, "text": text, "status": status, "salience": salience,
                 "evidence": evidence, "links": links}
        if gist is not None:
            claim["gist"] = gist
        if standing:
            claim["standing"] = standing
        if replaces is not None:
            claim["replaces"] = replaces
        claim["evidence"] = self._validate_evidence(evidence, self._records_by_id, status)
        claim.update(self._claim_context(claim["evidence"], self._records_by_id))
        self._validate_claim(claim, self._records_by_id, self.claims)
        self._check_cited_images(claim["evidence"])
        event = {"schema": SCHEMA, "seq": self.state["note_events"] + 1, "op": "add", "claim": claim,
                 "at": _stamp(_now()), "prev_sha256": self.state["notes_head"], **_salt(),
                 **({"insisted": True} if insisted else {})}
        self._commit_logs({"notes.jsonl": [_encode_log_record(event)]}, {
            **self.state, "note_events": event["seq"], "notes_head": sha(event),
            "next_claim": self.state["next_claim"] + 1,
        })
        self.note_log.append(event)
        self.claims[claim_id] = {**claim, "state": "active", "created_at": event["at"],
                                 **self._insisted(claim, self.claims, bool(insisted))}
        if replaces is not None:
            self._supersede(self.claims, claim)
        return claim_id

    def dream(self, proposal, partial=False, *, allow_empty=False, viewed_images=None, actions=None,
              snapshot=None, usage=None, lenient_images=False, backlog=False, check=False, shown=None,
              redreamed=(), insisted=(), checks=None, dry=False, strict=False, personal_skipped=0,
              personal_deferred=(), personal_reviewed=()):
        """Apply one offline consolidation pass.

        By default the pass is all-or-nothing.  With ``partial=True`` an operation
        that fails validation is skipped and listed in the pass record's
        ``rejected`` field (index and reason), so a model-authored pass keeps its
        valid operations and the rejection itself becomes part of the trace.  At
        least one operation must still be accepted.

        ``actions`` enables action-word operations: ``{"allow": names or None,
        "reserved": session tool names, "author": "dream" or "human"}``.

        ``snapshot`` (a transcript count H) makes this a live pass, a daydream: it may run
        while a session keeps recording, may cite only records 1..H, and is bound to the
        transcript head at H rather than the current head.

        ``backlog`` with ``snapshot`` H makes this one pass of a night that works through a backlog in order: it
        reviewed records up to H only, so the next pass starts there. It is not a daydream (not ``live``).

        ``lenient_images`` keeps a citation's {ref} when only its image digest is wrong or unviewed,
        downgrading a verified claim that is left without proof; the pass lists each downgrade.

        ``redreamed`` lists records an earlier pass skipped for privacy that this one looked at again. ``insisted`` lists
        those of them whose detail the user said to keep whatever the settings say, or is True for a note they insisted on.

        ``checks`` is {operation index: verdict} from the claim check (claimcheck.py): a claim without full support is saved
        as uncertain, with the verdict. ``dry`` validates the pass and saves nothing.

        ``personal_skipped`` counts changes omitted with personal memory off. A daydream whose parent uses
        personal memory defers only record IDs for a later night to review.

        ``strict``: the dreamer wasn't told what the user's privacy settings allow, so what it skipped is still to be judged.
        """
        if not isinstance(proposal, dict) or proposal.get("schema") != SCHEMA or set(proposal) != {"schema", "operations"}:
            raise MemoryError(f'a dream proposal is exactly {{"schema": {SCHEMA}, "operations": [...]}}; '
                              f"got {'keys ' + ', '.join(sorted(map(str, proposal))) if isinstance(proposal, dict) else type(proposal).__name__}")
        operations = proposal["operations"]
        minimum = 0 if allow_empty else 1
        if not isinstance(operations, list) or not minimum <= len(operations) <= MAX_DREAM_OPERATIONS:
            got = f"this one has {len(operations)}" if isinstance(operations, list) else f"got {type(operations).__name__}"
            raise MemoryError(f"a dream proposal takes {minimum}-{MAX_DREAM_OPERATIONS} operations; {got}. "
                              "Keep the most useful ones")
        self.load()
        operations = [self._mask_operation(operation, insisted is True) for operation in operations]
        checks = checks or {}
        operations = [{**op, "status": "uncertain"} if i in checks and checks[i]["verdict"] != "full" else op
                      for i, op in enumerate(operations)]
        proposal = {**proposal, "operations": operations}
        usage = _usage(usage)
        proposal_bytes = canonical(proposal).encode("utf-8")
        if len(proposal_bytes) > MAX_INPUT_BYTES:
            raise MemoryError("dream proposal exceeds byte limit")
        with self._locked():
            self._load_locked()
            if snapshot is None and self.state["phase"] != "closed":
                raise MemoryError("dreaming is offline-only; close the subject session first")
            if snapshot is not None:
                if type(snapshot) is not int or not 0 < snapshot <= self.state["transcript_count"]:
                    raise MemoryError(f"snapshot must be a transcript count in 1..{self.state['transcript_count']}")
            if self.state["dream_count"] >= self._limit("max_dream_passes"):
                raise MemoryError("dream pass limit reached; seal the bounded attempt")
            records = self._records_by_id
            if snapshot is not None:
                # Evidence is limited to the snapshot: records after H do not exist for this pass.
                self._records_by_id = _Horizon({r["id"]: r for r in self.transcript[:snapshot]})
                self._records_by_id.horizon = self.transcript[snapshot - 1]["id"]
            self._image_downgrades = [] if lenient_images else None
            try:
                prepared, next_claim, rejected = self._prepare_dream(operations, partial, viewed_images, actions)
                downgrades = self._image_downgrades or []
            finally:
                self._records_by_id = records
                self._image_downgrades = None
            if not prepared and operations:
                listed = "; ".join(f"op {r['index']} ({_op_name(operations[r['index']])}): {r['reason']}" for r in rejected)
                raise MemoryError(f"nothing committed: all {len(operations)} operation(s) were rejected. {listed[:1500]}")
            if check and rejected:  # attempts remain: let the dream fix the rejected operations instead of losing them
                listed = "; ".join(f"op {r['index']} ({_op_name(operations[r['index']])}): {r['reason']}" for r in rejected)
                raise MemoryError(f"nothing committed: {len(rejected)} of {len(operations)} operation(s) were rejected. "
                                  f"Fix them and resubmit the whole pass. {listed[:1500]}")
            if dry:
                return None
            refused = {r["index"] for r in rejected}  # every other operation prepared exactly one change, in order
            kept = [i for i in range(len(operations)) if i not in refused]
            checked = {body["id"]: checks[i] for i, (op, body) in zip(kept, prepared) if op == "add" and i in checks}
            # Sleep prunes: a night pass forgets old raw detail. It lists each stub's hash, then the stubs are written.
            night = snapshot is None and (actions or {}).get("author", "dream") == "dream"
            forget = self._plan_forgetting(prepared) if night else {}
            self._commit_dream(proposal_bytes, prepared, next_claim, rejected,
                               author=(actions or {}).get("author", "dream"), snapshot=snapshot, usage=usage, shown=shown,
                               backlog=backlog, redreamed=redreamed, checks=checked, strict=strict,
                               insisted={body["id"] for op, body in prepared if op == "add" and (insisted is True or any(
                                   item["ref"] in insisted for item in body["evidence"]))},
                               personal_skipped=personal_skipped, personal_deferred=personal_deferred,
                               personal_reviewed=personal_reviewed, downgrades=downgrades,
                               forgot={str(seq): sha(stub) for seq, stub in forget.items()})
            self._load_locked(force=True)
            if forget:
                self._write_forgotten(forget)
            if self.dreams[-1].get("actions"):
                self.write_action_files(self.dreams[-1]["actions"])
            if self.pages or os.path.isdir(self.store / VAULT_DIR):
                self.write_vault()
            return self.dreams[-1]

    def _prepare_dream(self, operations, partial, viewed_images, actions):
        # Removing a broken wiki operation can expose another broken link or an
        # earlier page version. Rebuild the simulation before checking again.
        link_rejections = {}
        while True:
            simulated = {key: dict(value) for key, value in self.claims.items()}
            words = None
            pages = self.pages.copy()
            page_changes = {}
            prepared = []
            rejected = link_rejections.copy()
            next_claim = self.state["next_claim"]
            if self._image_downgrades is not None:
                self._image_downgrades = []
            for index, operation in enumerate(operations):
                if index in rejected:
                    continue
                try:
                    # Valid scopes have already been routed and stripped by _dream_layered.
                    if isinstance(operation, dict) and "scope" in operation:
                        raise MemoryError("scope must be project or personal and agree with claim targets")
                    if isinstance(operation, dict) and isinstance(operation.get("op"), str) and operation["op"] in ACTION_OPS:
                        if actions is None:
                            raise MemoryError("action words are disabled (SOMNI_ACTIONS=1 enables them)")
                        if words is None:
                            words = self.action_words()
                        prepared.append(("action", self._prepare_action(operation, words, actions)))
                        continue
                    if self._image_downgrades is not None:
                        operation = self._lenient_image_evidence(operation, viewed_images, index)
                    next_claim = self._prepare_dream_op(operation, simulated, pages, prepared, next_claim, viewed_images)
                except (MemoryError, OSError) as exc:
                    if not partial or "claim limit reached" in str(exc):
                        raise
                    rejected[index] = str(exc)[:300]
                    continue
                if operation["op"] in {"page", "drop_page"}:
                    page_changes[operation["slug"]] = (index, operation["op"])

            conflict = self._wiki_link_conflict(pages, page_changes)
            if conflict is None:
                return prepared, next_claim, [{"index": index, "reason": rejected[index]} for index in sorted(rejected)]
            index, reason = conflict
            if not partial:
                raise MemoryError(reason)
            link_rejections[index] = reason

    def _prepare_action(self, operation, words, actions):
        A = _action_module()
        kind = operation["op"]
        try:
            if kind == "retire_action":
                body = A.check_retire(operation, words)
                if actions.get("author") != "human":  # a human deleting the file needs no evidence
                    self._check_retire_evidence(body, words[body["name"]])
                del words[body["name"]]
                return {"op": "retire", **body}
            if kind == "define_action":
                if set(operation) != {"op", "source", "tests"}:
                    raise MemoryError("define_action needs exactly source and tests")
                source, tests, replacing = A.normalize(operation["source"]), operation["tests"], None
            else:
                if not {"op", "source"} <= set(operation) <= {"op", "source", "tests"}:
                    raise MemoryError("revise_action needs source and optionally tests")
                source = A.normalize(operation["source"])
                replacing = A.parse(source)["name"]
                if replacing not in words:
                    raise MemoryError(f"revise_action targets unknown action word {replacing}")
                tests = operation.get("tests", words[replacing]["tests"])
            word, dropped = A.build(source, tests, self._records_by_id, words, allow=actions.get("allow"),
                                    reserved=set(actions.get("reserved", ())), replacing=replacing,
                                    lenient=actions.get("author") == "human",
                                    catalog=A.namespace(self.action_tool_catalog(), words))
        except (ValueError, TypeError, KeyError, RecursionError) as exc:
            raise MemoryError(str(exc)[:600]) from exc
        words[word["name"]] = word
        return {"op": "define" if replacing is None else "revise", **word,
                **({"dropped_tests": dropped} if dropped else {})}

    def _wiki_link_conflict(self, pages, page_changes):
        blocked_drop = None
        for source, target in self._broken_wiki_links(pages):
            drop_index, op = page_changes.get(target, (None, None))
            if op != "drop_page":
                return page_changes[source][0], f"page {source!r} links to {target!r}, which does not exist at the end of the pass"
            # Resolve broken writes first. Removing one can make the drop valid.
            if blocked_drop is None:
                blocked_drop = drop_index, f"cannot drop {target!r}: page {source!r} would still link to it"
        return blocked_drop

    def _lenient_image_evidence(self, operation, viewed_images, index):
        """With lenient image evidence, keep a citation's {ref} when only its image is wrong or unviewed.

        A verified claim whose item is left with neither quote nor image becomes uncertain.  Each change
        is recorded so the pass shows what was downgraded.
        """
        if not isinstance(operation, dict) or not isinstance(operation.get("evidence"), list):
            return operation
        evidence, changes = [], []
        for item in operation["evidence"]:
            if not isinstance(item, dict) or "image_sha256" not in item or not isinstance(item.get("ref"), str):
                evidence.append(item)
                continue
            record = self._records_by_id.get(item["ref"])
            try:
                full = _resolve_digest(record or {}, item["ref"], item["image_sha256"])
                problem = None if viewed_images is None or (item["ref"], full) in viewed_images else "image not viewed in this dream"
            except MemoryError as exc:
                problem = str(exc)
            if problem is None:
                evidence.append(item)
                continue
            evidence.append({key: value for key, value in item.items() if key not in ("image_sha256", "kind")})
            changes.append({"index": index, "ref": item["ref"], "reason": problem[:200]})
        if not changes:
            return operation
        operation = {**operation, "evidence": evidence}
        if operation.get("status") == "verified" and any("quote" not in item and "image_sha256" not in item
                                                         for item in evidence if isinstance(item, dict)):
            operation["status"] = "uncertain"
            changes[-1]["status"] = "verified -> uncertain"
        self._image_downgrades.extend(changes)
        return operation

    def _prepare_dream_op(self, operation, simulated, pages, prepared, next_claim, viewed_images):
        if not isinstance(operation, dict):
            raise MemoryError("dream operation must be an object")
        op = operation.get("op")
        if not isinstance(op, str):
            raise MemoryError("dream operation type is invalid")
        if op == "page":
            page = self._validate_page(operation, simulated, pages)
            prepared.append(("page", page))
            pages[page["slug"]] = page
            return next_claim
        if op == "skip":
            kinds = _privacy_module().KINDS
            if set(operation) != {"op", "ref", "kind"} or operation["kind"] not in list(kinds):
                raise MemoryError(f'skip is {{"op":"skip","ref":"t000012","kind":...}} with a kind of {", ".join(kinds)}, and nothing else')
            if not isinstance(operation["ref"], str) or operation["ref"] not in self._records_by_id:
                raise MemoryError(f"skip names {operation['ref']!r}, which is not a record this pass can see")
            prepared.append(("skip", {"ref": operation["ref"], "kind": operation["kind"]}))
            return next_claim
        if op == "promote":
            if set(operation) != {"op", "claim_id", "salience"}:
                raise MemoryError("promote needs exactly claim_id and salience")
            claim_id, salience = operation["claim_id"], operation["salience"]
            if claim_id not in simulated or simulated[claim_id]["state"] != "active":
                raise MemoryError("promote targets an invalid or non-active claim")
            if type(salience) is not int or not simulated[claim_id]["salience"] < salience <= 5:
                raise MemoryError("promote must raise salience (up to 5)")
            prepared.append(("promote", {"claim_id": claim_id, "salience": salience}))
            simulated[claim_id]["salience"] = salience
            return next_claim
        if op == "drop_page":
            slug = operation.get("slug")
            if set(operation) != {"op", "slug", "reason"} or not isinstance(slug, str) or slug not in pages:
                raise MemoryError("drop_page needs an existing slug and a reason")
            if not isinstance(operation["reason"], str) or not operation["reason"].strip():
                raise MemoryError("drop_page needs a reason")
            prepared.append(("drop_page", {"slug": slug, "reason": operation["reason"]}))
            del pages[slug]
            return next_claim
        if op in {"add", "correct", "update", "merge"}:
            _require_claim_capacity(len(simulated), self._limit("max_claims"))
            allowed = {"op", "text", "gist", "status", "salience", "standing"}
            allowed |= {"claim_ids"} if op == "merge" else {"evidence", "links"}
            replacing = op in {"correct", "update"}
            if replacing:
                allowed.add("claim_id")
            if op == "merge":
                unproved = operation.get("status") == "verified" and not all(
                    item.get("quote") or item.get("image_sha256")
                    for item in self._merge_evidence(self._merge_parents(operation.get("claim_ids"), simulated), simulated))
                if unproved or "evidence" in operation:
                    raise MemoryError("a merge keeps the evidence of its claims and takes none of its own"
                                      + (". Theirs isn't all exact quotes, so this one can't be verified" if unproved else "")
                                      + f". Leave evidence out{' and use status uncertain' if unproved else ''}, or correct one of the "
                                      "claims with the quotes you have and retract the others")
            if set(operation) - allowed:
                raise MemoryError(f"{op} has unknown field(s): {', '.join(sorted(map(str, set(operation) - allowed)))}; "
                                  f"it takes {', '.join(sorted(allowed - {'op'}))}")
            if replacing and "claim_id" not in operation:
                raise MemoryError(f"{op} needs the claim_id of the claim it replaces")
            replaces = operation.get("claim_id") if replacing else None
            if replacing and (not isinstance(replaces, str) or not CLAIM_ID.fullmatch(replaces)
                    or replaces not in simulated or simulated[replaces]["state"] != "active"):
                raise MemoryError(f"{'correction' if op == 'correct' else 'update'} targets an invalid or non-active claim")
            claim_id = f"n{next_claim:06d}"
            status = operation.get("status")
            if status is None and replaces is not None:
                # An update or correction that leaves out status keeps the old claim's, if its evidence still proves it.
                proved = all(isinstance(item, dict) and (item.get("quote") or item.get("image_sha256"))
                             for item in operation.get("evidence") or [None])
                status = simulated[replaces]["status"] if proved else "uncertain"
            claim = {"id": claim_id, "text": operation.get("text"), "status": status,
                     "salience": operation.get("salience", 3), "evidence": operation.get("evidence"),
                     "links": operation.get("links", [])}
            if "gist" in operation:
                claim["gist"] = operation["gist"]
            # A corrected, updated or merged preference stays standing unless the operation says standing: false.
            inherited = any(simulated[parent].get("standing") for parent in
                            ([replaces] if replaces else operation.get("claim_ids", []) if op == "merge" else [])
                            if isinstance(parent, str) and parent in simulated)
            standing = operation.get("standing", inherited)
            if standing is not True and standing is not False:
                raise MemoryError("standing must be true or false")
            if standing:
                claim["standing"] = True
            if replaces is not None:
                claim["replaces"] = replaces
            if op == "update":
                claim["change"] = "changed"
            if op == "merge":
                parents = self._merge_parents(operation.get("claim_ids"), simulated)
                claim.update(merged_from=parents, links=parents, evidence=self._merge_evidence(parents, simulated))
                claim["status"] = operation.get("status", "uncertain")
                claim["provenance_sha256"] = self._merge_digest(claim, self._records_by_id, simulated)
            evidence = self._validate_evidence(claim["evidence"], self._records_by_id, claim["status"])
            if op != "merge":
                claim["evidence"] = evidence
            claim.update(self._claim_context(evidence, self._records_by_id))
            self._validate_claim(claim, self._records_by_id, simulated)
            self._check_cited_images(evidence)
            if op != "merge":
                _require_viewed_images(evidence, viewed_images)
            prepared.append(("add", claim))
            simulated[claim_id] = {**claim, "state": "active", **self._insisted(claim, simulated)}
            if replaces:
                self._supersede(simulated, claim)
            next_claim += 1
        elif op == "retract":
            if set(operation) != {"op", "claim_id", "reason", "evidence"}:
                expected = {"op", "claim_id", "reason", "evidence"}
                missing, extra = sorted(expected - set(operation)), sorted(map(str, set(operation) - expected))
                raise MemoryError("retract takes exactly claim_id, reason and evidence"
                                  + (f"; missing {', '.join(missing)}" if missing else "")
                                  + (f"; unknown {', '.join(extra)}" if extra else ""))
            claim_id = operation["claim_id"]
            if (not isinstance(claim_id, str) or not CLAIM_ID.fullmatch(claim_id)
                    or claim_id not in simulated or simulated[claim_id]["state"] != "active"):
                raise MemoryError("retraction targets an invalid or non-active claim")
            if not isinstance(operation["reason"], str) or not operation["reason"].strip():
                raise MemoryError("retraction needs a reason")
            if simulated[claim_id].get("insisted") and operation["reason"].strip().lower().startswith("privacy"):
                raise MemoryError(f"the user insisted on keeping {claim_id}: privacy is no reason to retract it")
            evidence = self._validate_evidence(operation["evidence"], self._records_by_id)
            self._check_cited_images(evidence)
            _require_viewed_images(evidence, viewed_images)
            prepared.append(("retract", {"claim_id": claim_id, "reason": operation["reason"], "evidence": evidence}))
            simulated[claim_id]["state"] = "retracted"
        else:
            raise MemoryError("unknown dream operation")
        return next_claim

    def _commit_dream(self, proposal_bytes, prepared, next_claim, rejected, *, author="dream", snapshot=None, usage=None, shown=None,
                      downgrades=(), forgot=None, backlog=False, merge=None, redreamed=(), insisted=(), checks=None, strict=False,
                      personal_skipped=0, personal_deferred=(), personal_reviewed=()):
        """Commit one pass. ``insisted`` holds the IDs of new claims the user said to keep anyway, ``checks`` {ID: verdict}. ``merge`` (somni/merge.py) is {"records": encoded imported records, "count", "head": the
        transcript after them, "bound" and "bound_head": where the pass reviewed through, "report": what it records}: the
        imported records, the claim changes and the pass are then one atomic commit."""
        words = [body for op, body in prepared if op == "action"]
        known = {(ref, kind) for ref, skip in self.skips().items() for kind in skip["kinds"]}
        kept = self._insisted_refs()  # the user has already been told, and answered
        skipped = []
        for op, body in prepared:
            if op == "skip" and body not in skipped:
                skipped.append(body)
        prepared = [(op, body) for op, body in prepared if op not in ("action", "skip")]
        wiki_events = []
        wiki_seq, wiki_head = self.state.get("wiki_events", 0), self.state.get("wiki_head", ZERO_HASH)
        for op, body in prepared:
            if op in ("page", "drop_page"):
                wiki_seq += 1
                event = {"schema": SCHEMA, "seq": wiki_seq, "op": op, "prev_sha256": wiki_head, **_salt(),
                         **({"page": body} if op == "page" else body)}
                wiki_events.append(event)
                wiki_head = sha(event)
        page_ops = len(prepared) - len([1 for op, _ in prepared if op not in ("page", "drop_page")])
        prepared = [(op, body) for op, body in prepared if op not in ("page", "drop_page")]
        note_events = []
        note_seq = self.state["note_events"]
        notes_head = self.state["notes_head"]
        at = _stamp(_now())
        for op, body in prepared:
            note_seq += 1
            event = {"schema": SCHEMA, "seq": note_seq, "op": op, "at": at,
                     "prev_sha256": notes_head, **_salt(), **({"claim": body} if op == "add" else body),
                     **({"insisted": True} if op == "add" and body["id"] in insisted else {}),
                     **({"check": checks[body["id"]]} if checks and op == "add" and body["id"] in checks else {})}
            note_events.append(event)
            notes_head = sha(event)
        pass_number = self.state["dream_count"] + 1
        count = self.state["transcript_count"] if snapshot is None else snapshot
        head = self.state["transcript_head"] if snapshot is None else _record_hash(self.transcript[snapshot - 1])
        if merge is not None:
            count, head = merge["bound"], merge["bound_head"]
        dream = {"schema": SCHEMA, "seq": pass_number, "transcript_count": count, "at": at,
                 "transcript_head": head, "operation_count": len(prepared),
                 "input_bytes": len(proposal_bytes),
                 "input_tokens_estimate": token_estimate(proposal_bytes), "prev_sha256": self.state["dreams_head"], **_salt()}
        merged = sum(op == "add" and "merged_from" in body for op, body in prepared)
        dream["added_count"] = sum(op == "add" for op, _ in prepared) - merged
        dream["merged_count"] = merged
        if added := [body["id"] for op, body in prepared if op == "add"]:
            dream["added_ids"] = added  # the claims this pass created, so a session can show them
        if words:
            dream["actions"] = words
            dream["operation_count"] += len(words)
        if author != "dream":
            dream["author"] = author
        if snapshot is not None and backlog:
            dream["backlog"] = True  # one pass of a backlog: it reviewed records up to its snapshot only
        elif snapshot is not None:
            dream["live"] = True  # a daydream: committed while recording continued past its snapshot
        if downgrades:
            dream["image_downgrades"] = list(downgrades)
        if personal_skipped:
            dream["personal_skipped"] = personal_skipped
        if personal_deferred:
            dream["personal_deferred"] = sorted(personal_deferred)
        if personal_reviewed:
            dream["personal_reviewed"] = sorted(personal_reviewed)
        if skipped or redreamed:
            dream["privacy"] = _privacy_module().fingerprint(dream["salt"], strict=strict)
        if skipped:
            dream["skipped"] = skipped  # sensitive details left out: the record and the kind, never the detail
            dream["operation_count"] += len(skipped)
            if news := sorted({body["kind"] for body in skipped if (body["ref"], body["kind"]) not in known
                               and body["ref"] not in kept}):
                dream["skipped_new"] = news  # what the user hasn't been told about yet
        if redreamed:
            dream["redreamed"] = sorted(redreamed)
        if forgot:
            dream["forgot"] = forgot  # {seq: sha256 of the stub} for the records this night forgets
        if usage:
            dream["usage"] = usage  # what the dreaming model reported spending, up to this submission
        if shown is not None:
            dream["shown"] = sorted(shown)  # the memories the dreamer had in view (see trace.py)
        if wiki_events:
            dream["page_operations"] = len(wiki_events)
            dream["operation_count"] += page_ops
        if rejected:
            dream["rejected"] = rejected
        if merge is not None and "report" in merge:
            dream["merge"] = merge["report"]
        note_bytes = [_encode_log_record(event) for event in note_events]
        wiki_bytes = [_encode_log_record(event) for event in wiki_events]
        entries = {}
        if note_bytes:
            entries["notes.jsonl"] = note_bytes
        if wiki_bytes:
            wiki_path = self.store / "wiki.jsonl"
            if not os.path.lexists(wiki_path):
                os.close(os.open(wiki_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600))
            entries["wiki.jsonl"] = wiki_bytes
        entries["dreams.jsonl"] = [_encode_log_record(dream)]
        if merge is not None and merge["records"]:
            entries = {"transcript.jsonl": merge["records"], **entries}
        self._commit_logs(entries, {
            **self.state, "note_events": note_seq, "notes_head": notes_head, "next_claim": next_claim,
            "dream_count": pass_number, "dreams_head": sha(dream),
            **({"wiki_events": wiki_seq, "wiki_head": wiki_head} if wiki_bytes else {}),
            **({"transcript_count": merge["count"], "transcript_head": merge["head"]} if merge is not None else {}),
        })

    # --- Time and strength ---

    def _mentions(self):
        """{claim id: [times a later record named it]}: an agent's use of a memory (retrieval practice)."""
        cached = self.__dict__.get("_mention_cache")
        if cached is None or cached[0] is not self.transcript or cached[1] > len(self.transcript):
            cached = [self.transcript, 0, {}]
        for record in self.transcript[cached[1]:]:
            if "n0" in record["text"] and record.get("at"):
                for claim_id in set(CLAIM_MENTION.findall(record["text"])):
                    cached[2].setdefault(claim_id, []).append(record["at"])
        cached[1] = len(self.transcript)
        self._mention_cache = cached
        return cached[2]

    def _uses(self, claim):
        """The times a claim was used: its evidence records, its writing and promotions, later mentions of it."""
        records = self._records_by_id
        times = [records[item["ref"]].get("at") for item in claim["evidence"] if item["ref"] in records]
        times += [claim.get("created_at"), *claim.get("rehearsed_at", []), *self._mentions().get(claim["id"], [])]
        return [moment for moment in map(_parse_time, times) if moment is not None]

    def strength(self, claim, now=None):
        """How available a claim is now: ACT-R activation, a fuzzy label and when it was last used."""
        uses = self._uses(claim)
        if not uses:
            return {"activation": 0.0, "level": "fresh"}
        now = now or _now()
        decay = _env_number("SOMNI_MEMORY_DECAY", DEFAULT_DECAY, 0.0, 1.0)  # 0: by number of uses, no clock
        activation = _activation([(now - moment).total_seconds() / 86400 for moment in uses], decay, claim["salience"])
        return {"activation": round(activation, 3), "level": _strength_level(activation), "last_used": _stamp(max(uses)),
                "first_seen": _stamp(min(uses))}

    def record_time(self, ref):
        record = self._records_by_id.get(ref)
        return record.get("at") if record else None

    def history(self, claim):
        """The versions a claim updated, newest first: each was true until the record that showed the change."""
        versions = []
        current = claim
        while current.get("change") == "changed" and current.get("replaces") in self.claims and len(versions) < 8:
            old = self.claims[current["replaces"]]
            versions.append({"id": old["id"], "text": old.get("gist", old["text"]), "until_ref": old.get("until_ref"),
                             "until": self.record_time(old.get("until_ref"))})
            current = old
        return versions

    def describe_time(self, claim, now=None):
        """A short clause about a claim's age and history: empty for a fresh claim with no history.

        A faded claim gets a neutral "as of <date>", and "faint" only once it is faint. In a benchmark, labelling every
        week-old claim "fading" sent the agent to the files instead of using it, and made dreams write "verify before
        relying" into claims."""
        parts = []
        strength = self.strength(claim, now)
        if strength["level"] != "fresh":
            parts.append(f"as of {strength['last_used'][:10]}" + ("; faint" if strength["level"] == "faint" else ""))
        history = self.history(claim)
        if history:
            since = history[0]["until"]
            parts.append(f"since {since[:10] if since else history[0]['until_ref']}; before that: {history[0]['text'][:120]}")
        return "; ".join(parts)

    def related_claims(self, records, limit=12):
        """Active claims that share terms with ``records``: what a dream should check those records against."""
        active = [claim for claim in self.claims.values() if claim["state"] == "active"]
        if not active or not records:
            return []
        text = " ".join(record["text"] for record in records[-60:])[:20000]
        docs = [_terms(" ".join([claim["text"], *_claim_labels(claim)])) for claim in active]
        now = _now()
        hits = [claim for _, claim in _bm25(docs, active, text)[:limit]]
        # Every standing claim comes too, so the dream updates or merges a preference instead of adding a near-duplicate.
        standing = [claim for claim in active if claim.get("standing") and claim not in hits]
        return [{"id": claim["id"], "text": claim["text"], "status": claim["status"],
                 "refs": [item["ref"] for item in claim["evidence"]], "strength": self.strength(claim, now),
                 **({"standing": True} if claim.get("standing") else {}),
                 **({"insisted": True} if claim.get("insisted") else {}),
                 **({"history": history} if (history := self.history(claim)) else {})}
                for claim in standing + hits]

    def claims_by_id(self, ids):
        """The active claims among ``ids``, in that order."""
        if not isinstance(ids, list) or len(ids) > 64 or not all(isinstance(i, str) for i in ids):
            raise MemoryError("claim ids must be a list of up to 64 strings")
        return [{"id": i, "text": c["text"], "status": c["status"], "refs": [e["ref"] for e in c["evidence"]]}
                for i in ids if (c := self.claims.get(i)) and c["state"] == "active"]

    def rivals(self, text, limit=2):
        """Active claims on the same subject as ``text``: they share at least a third of its words, or three of them."""
        words = set(_terms(text))
        active = [claim for claim in self.claims.values() if claim["state"] == "active"]
        docs = [_terms(claim["text"]) for claim in active]
        near = [(doc, claim) for doc, claim in zip(docs, active) if len(words & set(doc)) >= min(3, max(1, (len(words) + 2) // 3))]
        return [claim for _, claim in _bm25([doc for doc, _ in near], [claim for _, claim in near], text)[:limit]]

    def unchecked_claims(self, limit=12):
        """What the claim check left for tonight's dream: claims it couldn't look at, and those it doubted in the last
        offline pass, with its reason. A doubt is raised once; after that the claim is an ordinary uncertain one."""
        last = next((set(d.get("added_ids", [])) for d in reversed(self.dreams)
                     if not d.get("live") and not d.get("redreamed") and d.get("author") not in ("merge", "amnesia")), set())
        doubts = {claim["id"]: claim["check"].get("reason", "") for claim in self.claims.values()
                  if claim["state"] == "active" and (verdict := claim.get("check", {}).get("verdict"))
                  and (verdict == "not_checked" or verdict != "full" and claim["id"] in last)}
        return [{**claim, "doubt": doubts[claim["id"]]} for claim in self.claims_by_id(list(doubts)[-limit:])]

    def personal_pending(self):
        """Daydream evidence still waiting for a night with access to personal memory."""
        pending = set()
        for dream in self.dreams:
            pending.update(dream.get("personal_deferred", ()))
            pending.difference_update(dream.get("personal_reviewed", ()))
        return sorted(ref for ref in pending if (r := self._records_by_id.get(ref))
                      and "forgotten" not in r and not _is_erased(r))

    def day_lessons(self, limit=64):
        """Unverified claims that daydreams added since the last offline dream: tonight's dream checks them."""
        ids = []
        for dream in reversed(self.dreams):
            if dream.get("author") == "merge":
                continue
            if dream.get("redreamed"):
                continue
            if not dream.get("live"):
                break
            ids = dream.get("added_ids", []) + ids
        return [c for c in self.claims_by_id(ids[-limit:]) if c["status"] == "uncertain"]

    def merge_conflicts(self, limit=32):
        """Claims merges brought in beside a version of their own (both sides changed one claim) and that are both
        still active: the next dream settles each. Merges since the last ordinary dream."""
        out = []
        for dream in reversed(self.dreams):
            if dream.get("author") != "merge":
                break
            for conflict in (dream.get("merge") or {}).get("conflicts", []):
                ours, theirs = self.claims.get(conflict.get("ours")), self.claims.get(conflict.get("imported_as"))
                if conflict.get("kind") != "both_changed" or not ours:
                    continue
                current = ours
                while current["state"] != "active" and current.get("superseded_by") in self.claims:
                    current = self.claims[current["superseded_by"]]
                if current["state"] != "active" or (theirs is not None and theirs["state"] != "active"):
                    continue
                out.append({"from": dream["merge"].get("from"), "detail": conflict.get("detail", ""),
                            "ours": {"id": current["id"], "text": current["text"]},
                            **({"theirs": {"id": theirs["id"], "text": theirs["text"]}} if theirs else {})})
        return out[:limit]

    def search(self, query, limit=20):
        if not isinstance(query, str) or not query.strip() or len(query) > 256 or not 1 <= limit <= 50:
            raise MemoryError("invalid search query or limit")
        if EVIDENCE_ID.fullmatch(query.strip()):
            record = self._records_by_id.get(query.strip())
            if record is not None:
                return [record]
        text = query.strip()
        quoted = len(text) > 2 and text[0] == text[-1] == '"'
        needle = (text[1:-1] if quoted else query).casefold()

        fields = _search_fields
        exact = {record["seq"] for record in self.transcript if any(needle in value.casefold() for value in fields(record))}
        if quoted:  # an exact phrase, as asked: newest first, since a limit should cut the oldest
            return [record for record in reversed(self.transcript) if record["seq"] in exact][:limit]
        # Words, ranked: records holding the whole query come first, then BM25 over each record's words, newer
        # winning ties. Agents search in words ("Series B announcement approval"), which rarely appear together verbatim.
        cache = self.__dict__.setdefault("_search_terms", {})  # seq -> (fields, terms): a session searches often

        def terms(record):
            key = fields(record)
            hit = cache.get(record["seq"])
            if hit is None or hit[0] != key:  # forgetting replaces a record's text
                hit = cache[record["seq"]] = (key, _terms(" ".join(key)))
            return hit[1]

        ranked = {record["seq"]: score for score, record in
                  _bm25([terms(record) for record in self.transcript], self.transcript, query)}
        meaning = _embed_module().rank(self, self.transcript, search_text, query)
        if meaning is not None:  # fuse word and meaning rankings by reciprocal rank
            words = {seq: position for position, seq in
                     enumerate(sorted(ranked, key=lambda s: (ranked[s], s), reverse=True))}
            ranked = {seq: (1 / (60 + words[seq]) if seq in words else 0.0) +
                      (1 / (60 + meaning[seq]) if seq in meaning else 0.0) for seq in {*words, *meaning}}
        hits = [record for record in self.transcript if record["seq"] in exact or record["seq"] in ranked]
        hits.sort(key=lambda r: (r["seq"] in exact, ranked.get(r["seq"], 0.0), r["seq"]), reverse=True)
        return hits[:limit]

    def recall(self, query, limit=3):
        """Rank active claims for ``query``: lexical BM25 over claim text, then salience.

        Deterministic and local.  Returns claim dicts (with ``score``), best first.
        """
        if not isinstance(query, str) or not query.strip() or len(query) > 2_000 or not 1 <= limit <= 50:
            raise MemoryError("invalid recall query or limit")
        # Past claims (true until the world changed) are recalled too, ranked below current ones, so a question
        # about how things were can be answered. Corrected and retracted claims are not: they were wrong.
        candidates = [claim for claim in self.claims.values() if claim["state"] in ("active", "past")]
        if not candidates:
            return []
        if CLAIM_ID.fullmatch(query.strip()):
            candidates = [claim for claim in candidates if claim["id"] == query.strip()]
        contexts = {claim["id"]: _claim_labels(claim) for claim in candidates}
        docs = [_terms(" ".join([claim["text"], *contexts[claim["id"]]])) for claim in candidates]
        scores = {claim["id"]: score for score, claim in _bm25(docs, candidates, query)}
        phrase = query.strip().casefold()
        hits = []
        for claim in candidates:
            score = scores.get(claim["id"], 0) * (1 + 0.1 * claim["salience"]) * (1 if claim["state"] == "active" else 0.5)
            exact = claim["id"] == query.strip() or any(phrase == label.casefold() for label in contexts[claim["id"]])
            if exact or score:
                hits.append((exact, score, claim))
        hits.sort(key=lambda item: (-item[0], -item[1], -item[2]["salience"], item[2]["id"]))
        now = _now()
        out = []
        for _, score, claim in hits[:limit]:
            extra = {"strength": self.strength(claim, now)}
            if outcomes := self.outcome_refs(claim):
                extra["outcome_evidence"] = outcomes
            if claim["state"] == "past":
                extra["until"] = self.record_time(claim.get("until_ref"))
            elif history := self.history(claim):
                extra["history"] = history
            out.append({**claim, **extra, "score": round(score, 4)})
        return out

    def recall_pages(self, query, limit=3):
        """Rank wiki pages for ``query`` with BM25 over title and body (title counted twice)."""
        if not isinstance(query, str) or not query.strip() or not 1 <= limit <= 50:
            raise MemoryError("invalid recall query or limit")
        stale = self.stale_pages()
        pages = [page for slug, page in self.pages.items() if slug not in stale]
        if not pages:
            return []
        docs = [_terms(f"{p['title']} {p['title']} {p['body']}") for p in pages]
        return [{**page, "score": round(score, 4)} for score, page in _bm25(docs, pages, query)[:limit]]

    def _index_ranks(self, claims, pages, query):
        prompt = " ".join(query.casefold().split())
        labels = {claim["id"]: _claim_labels(claim) for claim in claims}
        matches = {}
        for label in {label for values in labels.values() for label in values}:
            phrase = " ".join(label.casefold().split())
            # Match a whole context label inside a longer prompt. Give more specific phrases precedence.
            if phrase in prompt and re.search(rf"(?<!\w){re.escape(phrase)}(?!\w)", prompt):
                matches[label] = len(phrase.split())
        claim_docs = [_terms(" ".join([c["text"], *labels[c["id"]]])) for c in claims]
        claim_scores = {c["id"]: score for score, c in _bm25(claim_docs, claims, prompt)}
        now = _now()
        activation = {c["id"]: self.strength(c, now)["activation"] for c in claims}
        # A relevant memory that has faded ranks a little lower: ACT-R's retrieval probability scales its score.
        available = {key: 1 / (1 + math.exp(-(value - FAINT_BELOW) / 0.4)) for key, value in activation.items()}
        claim_ranks = {
            c["id"]: (max((matches.get(label, 0) for label in labels[c["id"]]), default=0),
                      claim_scores.get(c["id"], 0) * (1 + 0.1 * c["salience"]) * (0.6 + 0.4 * available[c["id"]]),
                      activation[c["id"]], max(_ref_number(item["ref"]) for item in c["evidence"]), c["salience"], c["id"])
            for c in claims
        }
        page_docs = [_terms(f"{p['title']} {p['title']} {p['slug']} {p['body']}") for p in pages]
        page_scores = {p["slug"]: score for score, p in _bm25(page_docs, pages, prompt)}
        page_ranks = {}
        for page in pages:
            cited = [claim_ranks[ref] for ref in page["claims"]]
            salience = sum(rank[4] for rank in cited) / (len(cited) or 1)
            page_ranks[page["slug"]] = (max((rank[0] for rank in cited), default=0),
                                       page_scores.get(page["slug"], 0) * (1 + 0.1 * salience),
                                       max((rank[2] for rank in cited), default=FAINT_BELOW - 1), salience)
        return claim_ranks, page_ranks

    def action_words(self):
        """The current lexicon: define/revise/retire events from every committed pass, in order."""
        return _action_module().fold(event for dream in self.dreams for event in dream.get("actions", ()))

    def _cache_key(self, kind, head=None):
        if kind not in FAILURE_KINDS:
            raise MemoryError(f"dream kind must be one of {', '.join(FAILURE_KINDS)}")
        transcript_head = self.state["transcript_head"] if head is None else _record_hash(self.transcript[head - 1])
        # A committed pass changes dream_count, so a cache never outlives the attempt it belongs to.
        return {"kind": kind, "transcript_head": transcript_head, "dream_count": self.state["dream_count"]}

    def cache_dream_read(self, read, head=None):
        """Keep one evidence read of the current dream: {kind, tool, args, text, images?: [{ref, sha256}]}."""
        if not isinstance(read, dict) or set(read) - {"kind", "tool", "args", "text", "images"}:
            raise MemoryError("a cached dream read is {kind, tool, args, text, images?}")
        tool, text, images = read.get("tool"), read.get("text"), read.get("images", [])
        if not isinstance(tool, str) or not re.fullmatch(r"somni_[a-z_]{1,40}", tool) or not isinstance(text, str):
            raise MemoryError("a cached dream read needs a Somni tool name and its result text")
        if not isinstance(images, list) or len(images) > MAX_RECORD_IMAGES or not all(
                isinstance(i, dict) and set(i) == {"ref", "sha256"} and isinstance(i["ref"], str)
                and EVIDENCE_ID.fullmatch(i["ref"]) and isinstance(i["sha256"], str) and SHA256.fullmatch(i["sha256"])
                for i in images):
            raise MemoryError("cached dream images are [{ref, sha256}]")
        args = read.get("args")
        if len(canonical(args).encode("utf-8")) > 2_000:
            args = {"omitted": "arguments over 2000 bytes"}
        with self._locked():
            self._load_locked()
            key = self._cache_key(read.get("kind"), head)
            path = self.store / CACHE_FILE
            _no_symlink(path)
            cache = self._read_cache()
            if cache.get("key") != key:
                cache = {"key": key, "started": _dt.datetime.now(_dt.timezone.utc).isoformat(timespec="seconds"), "reads": []}
            entry = {"tool": tool, "args": args, "text": _clip_record(text, MAX_CACHE_TEXT, b" [cached excerpt truncated]"),
                     **({"images": images} if images else {})}
            if entry not in cache["reads"]:
                cache["reads"] = (cache["reads"] + [entry])[-MAX_CACHE_READS:]
            cache["updated"] = _dt.datetime.now(_dt.timezone.utc).isoformat(timespec="seconds")
            _write_text_atomic(path, json.dumps(cache, ensure_ascii=False) + "\n")
        return len(cache["reads"])

    def _read_cache(self):
        try:
            cache = json.loads((self.store / CACHE_FILE).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        return cache if isinstance(cache, dict) and isinstance(cache.get("reads"), list) else {}

    def cached_dream_reads(self, kind, max_age_seconds=3600, head=None):
        """The reads an interrupted attempt made on these same records, if it was recent enough; else []."""
        if type(max_age_seconds) is not int or not 0 <= max_age_seconds <= 7 * 86400:
            raise MemoryError("max_age_seconds must be 0-604800")
        self.load()
        cache = self._read_cache()
        if not max_age_seconds or cache.get("key") != self._cache_key(kind, head):
            return []
        try:  # age from the latest read, so an attempt that keeps reading stays fresh
            updated = _dt.datetime.fromisoformat(cache.get("updated") or cache["started"])
        except (KeyError, TypeError, ValueError):
            return []
        if (_dt.datetime.now(_dt.timezone.utc) - updated).total_seconds() > max_age_seconds:
            return []
        return cache["reads"]

    def clear_dream_cache(self):
        try:
            (self.store / CACHE_FILE).unlink()
        except FileNotFoundError:
            pass

    def record_dream_failure(self, failure, context=None):
        """Log a dream attempt that committed nothing: its cause, where a fault came from, and what it had used.

        The log sits beside the hash-chained logs, not in them: it describes the dreamer, not the subject.
        """
        if not isinstance(failure, dict) or set(failure) - {"cause", "kind", "category", "stage", "detail", "reads",
                                                            "submissions", "images"}:
            raise MemoryError("a dream failure is {cause, kind, category?, stage?, detail?, reads?, submissions?, images?}")
        if failure.get("cause") not in FAILURE_CAUSES or failure.get("kind") not in FAILURE_KINDS:
            raise MemoryError(f"dream failure cause must be one of {', '.join(FAILURE_CAUSES)} "
                              f"and kind one of {', '.join(FAILURE_KINDS)}")
        category, stage = failure.get("category", CAUSE_CATEGORY.get(failure["cause"])), failure.get("stage")
        if category not in (None, *FAILURE_CATEGORIES) or stage not in (None, *FAILURE_STAGES):
            raise MemoryError(f"dream failure category must be one of {', '.join(FAILURE_CATEGORIES)} "
                              f"and stage one of {', '.join(FAILURE_STAGES)}")
        detail = failure.get("detail", "")
        if not isinstance(detail, str):
            raise MemoryError("dream failure detail must be text")
        entry = {"at": _dt.datetime.now(_dt.timezone.utc).isoformat(timespec="seconds"), "cause": failure["cause"],
                 "kind": failure["kind"], **({"category": category} if category else {}),
                 **({"stage": stage} if stage else {}), 
                 # This log gets pasted into bug reports, so it is masked whatever privacy.secrets says.
                 "detail": " ".join(_privacy_module().mask(detail)[0].split())[:500]}
        for key in ("reads", "submissions", "images"):
            value = failure.get(key, 0)
            if type(value) is not int or not 0 <= value <= 10_000:
                raise MemoryError(f"dream failure {key} must be a count")
            entry[key] = value
        with self._locked():
            self._load_locked()
            entry["transcript_count"] = self.state["transcript_count"]
            if (context or {}).get("run_label") is not None:
                entry["run_label"] = str(context["run_label"])[:200]
            path = self.store / FAILURES_FILE
            _no_symlink(path)
            line = json.dumps(entry, ensure_ascii=False, sort_keys=True) + "\n"
            if path.exists() and path.stat().st_size + len(line) > MAX_FAILURES_BYTES:
                # Keep the newest half; a header line carries the count of every entry dropped so far.
                old = self._failure_rows(path.read_text(encoding="utf-8").splitlines())
                kept = old["entries"][len(old["entries"]) // 2:]
                header = {"dropped": old["dropped"] + len(old["entries"]) - len(kept)}
                _write_text_atomic(path, "".join(json.dumps(row, ensure_ascii=False, sort_keys=True) + "\n"
                                                 for row in [header, *kept]))
            with open(path, "a", encoding="utf-8") as handle:
                handle.write(line)
                handle.flush()
                os.fsync(handle.fileno())
        return entry

    @staticmethod
    def _failure_rows(rows):
        out = {"dropped": 0, "entries": []}
        for row in rows:
            try:
                value = json.loads(row)
            except ValueError:
                continue
            if isinstance(value, dict) and set(value) == {"dropped"} and type(value["dropped"]) is int:
                out["dropped"] += value["dropped"]
            elif isinstance(value, dict) and value.get("cause") in FAILURE_CAUSES:
                out["entries"].append(value)
        return out

    def dream_failures(self):
        """Counts of failed dream attempts by cause, kind and category, with the latest one. An entry written before
        categories existed gets the one its cause implies."""
        path = self.store / FAILURES_FILE
        if not path.is_file():
            return {"total": 0, "by_cause": {}, "by_kind": {}, "by_category": {}}
        rows = self._failure_rows(path.read_text(encoding="utf-8").splitlines())
        by_cause, by_kind, by_category = {}, {}, {}
        for entry in rows["entries"]:
            by_cause[entry["cause"]] = by_cause.get(entry["cause"], 0) + 1
            by_kind[entry.get("kind", "dream")] = by_kind.get(entry.get("kind", "dream"), 0) + 1
            category = entry.get("category", CAUSE_CATEGORY.get(entry["cause"]))
            if category:
                category = category if category in FAILURE_CATEGORIES else "unknown"  # a newer Somni's
                by_category[category] = by_category.get(category, 0) + 1
        return {"total": len(rows["entries"]) + rows["dropped"], "by_cause": dict(sorted(by_cause.items())),
                "by_kind": dict(sorted(by_kind.items())), "by_category": dict(sorted(by_category.items())),
                **({"dropped": rows["dropped"]} if rows["dropped"] else {}),
                **({"last": rows["entries"][-1]} if rows["entries"] else {})}

    def record_action_tools(self, tools):
        """Remember the tools a recording session can call, so later dreams (which may run
        without those tools, e.g. without an MCP server) can write words for them."""
        A = _action_module()
        A.require(isinstance(tools, list) and len(tools) <= MAX_ACTION_TOOLS, f"at most {MAX_ACTION_TOOLS} tools")
        catalog = self._read_action_tools()
        seen = {}
        for tool in tools:
            A.require(isinstance(tool, dict) and isinstance(tool.get("name"), str)
                      and re.fullmatch(r"[A-Za-z_][\w.-]{0,127}", tool["name"]), "each tool needs a valid name")
            if tool["name"].startswith(A.RESERVED_PREFIX):
                continue
            schema = tool.get("parameters") if isinstance(tool.get("parameters"), dict) else {}
            if A.size(schema) > MAX_ACTION_TOOL_SCHEMA_BYTES:
                schema = {"omitted": f"schema over {MAX_ACTION_TOOL_SCHEMA_BYTES} bytes"}
            description = tool.get("description") if isinstance(tool.get("description"), str) else ""
            seen[tool["name"]] = {"description": " ".join(description.split())[:A.MAX_DESCRIPTION],
                                  "parameters": schema}
        if all(catalog.get(name) == entry for name, entry in seen.items()):
            return len(catalog)
        # The latest declaration wins; the least recently declared tools fall off first.
        merged = {name: entry for name, entry in catalog.items() if name not in seen} | seen
        merged = dict(list(merged.items())[-MAX_ACTION_TOOLS:])
        _write_text_atomic(self.store / ACTION_TOOLS_FILE, json.dumps(merged, ensure_ascii=False, indent=1) + "\n")
        return len(merged)

    def _read_action_tools(self):
        path = self.store / ACTION_TOOLS_FILE
        try:
            _no_symlink(path)
            data = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
        except (OSError, ValueError):
            return {}
        return data if isinstance(data, dict) else {}

    def action_tool_catalog(self):
        """Tools that task sessions could call: recorded declarations, plus any other tool
        named in the transcript's tool results (without a schema).  Words are excluded."""
        A = _action_module()
        words = self.action_words()
        catalog = {name: {**entry, "declared": True} for name, entry in self._read_action_tools().items()
                   if isinstance(entry, dict) and name not in words}
        for record in self.transcript:
            match = record.get("source") == "tool_result" and A.RECORD.match(record.get("text", ""))
            if match and match[1] not in catalog and match[1] not in words \
                    and not match[1].startswith(A.RESERVED_PREFIX):
                catalog[match[1]] = {"description": "", "parameters": {}, "declared": False}
        return catalog

    def word_runs(self, names, *, per_word=3, scan=4000):
        """The most recent runs of each named word in the transcript, newest first.

        A run of an older version of the word, or on an older Somni, is marked `stale` with the reason.
        """
        A = _action_module()
        words = self.action_words()
        recent = {name: [] for name in names}
        for record in reversed(self.transcript[-scan:]):
            match = record.get("source") == "tool_result" and A.RECORD.match(record.get("text", ""))
            if not match or match[1] not in recent or len(recent[match[1]]) >= per_word:
                continue
            args, body, value = _word_result(record["text"], match)
            # Convention: a word returns a top-level boolean `confirmed` when a read-back proved its effect (or not).
            confirmed = value.get("confirmed") if isinstance(value, dict) else None
            stale = self._run_staleness(record, words.get(match[1]))
            recent[match[1]].append({"ref": record["id"], "ok": record.get("tool_ok") is not False, "args": args,
                                     "result": body[:300], "confirmed": confirmed if isinstance(confirmed, bool) else None,
                                     **({"calls": record["calls"]} if record.get("calls") else {}),
                                     **({"stale": stale} if stale else {})})
        return recent

    @staticmethod
    def _run_staleness(record, word):
        """Why a word run no longer describes the current word on the current Somni, or None."""
        stamp = record.get("word")
        if not isinstance(stamp, dict):
            return "unstamped run (recorded before runs carried versions)"
        if word is not None and stamp.get("source") != _action_module().source_hash(word["source"]):
            return "older source of this word"
        if stamp.get("somni") != SOMNI_VERSION:
            return f"older Somni ({stamp.get('somni')})"
        return None

    def _check_retire_evidence(self, body, word):
        """A dream may retire a word for failing only on failures of its current source on the current Somni."""
        runs = {run["ref"]: run for run in self.word_runs([body["name"]], per_word=64, scan=len(self.transcript))[body["name"]]}
        failing = {ref: run for ref, run in runs.items() if not run["ok"] or run["confirmed"] is False}
        current = {ref for ref, run in failing.items() if "stale" not in run}
        cited = body.get("runs", [])
        for ref in cited:
            if ref not in runs:
                raise MemoryError(f"{ref} is not a recorded run of {body['name']}")
        if cited:
            if not current & set(cited):
                why = "; ".join(f"{ref}: {runs[ref].get('stale') or 'it succeeded'}" for ref in cited)
                raise MemoryError(f"retire_action for {body['name']} cites no failing run of its current source on the current "
                                  f"Somni ({why}). Those failures may be fixed already: revise the word, or keep it")
        elif failing and not current:
            raise MemoryError(f"{body['name']}'s failed runs ({', '.join(sorted(failing))}) are all from older code "
                              f"({runs[min(failing)].get('stale')}). Those failures may be fixed already: revise the word, "
                              "keep it, or cite a failing run of the current version")
        if not cited and current:
            body["runs"] = sorted(current)[-8:]

    def word_use(self, *, labels=50):
        """How often the agent used its words: word calls (ok, failed, confirmed, unconfirmed), calls a word made,
        and direct calls to the tools words wrap, in total and by run label (the most recent `labels`)."""
        A = _action_module()
        words = self.action_words()
        names = set(words) | {event["name"] for dream in self.dreams for event in dream.get("actions", ())
                              if isinstance(event.get("name"), str)}
        if not names:
            return None
        wrapped = {tool for word in words.values() for tool in word["uses"]} - names
        blank = {"word_calls": 0, "word_failed": 0, "confirmed": 0, "unconfirmed": 0, "calls_made_by_words": 0,
                 "direct_calls_to_wrapped_tools": 0}
        total, by_label = dict(blank), {}
        results = [r for r in self.transcript if r.get("source") == "tool_result"]
        nested = set()
        for i, record in enumerate(results):
            # Older records lack via_word; a word's timing list says how many of the records before it were its calls.
            if record.get("calls") and not any("via_word" in r for r in results[max(0, i - len(record["calls"])):i]):
                nested.update(range(max(0, i - len(record["calls"])), i))
        for i, record in enumerate(results):
            match = A.RECORD.match(record.get("text", ""))
            if not match:
                continue
            name = match[1]
            counts = [total, by_label.setdefault(record["run_label"], dict(blank))] if record.get("run_label") else [total]
            if record.get("via_word") or i in nested:
                key = "calls_made_by_words"
            elif name in names:
                key = "word_calls"
            elif name in wrapped:
                key = "direct_calls_to_wrapped_tools"
            else:
                continue
            for count in counts:
                count[key] += 1
            if key != "word_calls":
                continue
            ok = record.get("tool_ok") is not False
            _, _, value = _word_result(record["text"], match)
            confirmed = value.get("confirmed") if isinstance(value, dict) else None
            for count in counts:
                count["word_failed"] += not ok
                if ok and confirmed is True:
                    count["confirmed"] += 1
                elif ok and confirmed is False:
                    count["unconfirmed"] += 1
        calls = total["word_calls"] + total["direct_calls_to_wrapped_tools"]
        return {**total, "word_share": round(total["word_calls"] / calls, 3) if calls else None,
                "by_run_label": dict(list(by_label.items())[-labels:])}

    def action_workbench(self, *, runs=3, scan=4000):
        """What a dream needs to write or repair words: each word's tests, links, and recent runs."""
        A = _action_module()
        words = self.action_words()
        recent = self.word_runs(words, per_word=runs, scan=scan)
        out = {}
        for name, word in words.items():
            uses, used_by = A.dependencies(name, words)
            out[name] = {"tests": word["tests"], "selftests": word.get("selftests", []), "uses_words": uses,
                         "used_by": used_by, "runs": recent[name]}
        return out

    def write_action_files(self, events=None):
        """Render words as editable files in somni-v1/actions/.

        Words a pass changed are rewritten (all words when the folder is new).  Other files
        get fresh generated headers (e.g. a new "used by") only when their source still
        matches the stored word, so a human edit that has not been synced is never overwritten.
        """
        A = _action_module()
        folder = self.store / ACTIONS_DIR
        _no_symlink(folder)
        words = self.action_words()
        if not os.path.isdir(folder):
            if not words:
                return
            os.mkdir(folder, 0o700)
            events = [{"op": "define", "name": name} for name in words]
        changed = set()
        for event in events or ():
            path = folder / f"{event['name']}.py"
            if event["op"] == "retire":
                if os.path.isfile(path):
                    os.unlink(path)
            elif event["name"] in words:
                _write_text_atomic(path, A.render(words[event["name"]], words))
                changed.add(event["name"])
        for name, word in words.items():
            path = folder / f"{name}.py"
            if name in changed or path.is_symlink() or not path.is_file():
                continue
            text = path.read_text(encoding="utf-8")
            fresh = A.render(word, words)
            if text != fresh and A.source_of(text) == word["source"]:
                _write_text_atomic(path, fresh)

    def sync_action_files(self, *, reserved=(), allow=None):
        """Record human edits to somni-v1/actions/ as a pass authored by "human".

        A changed file revises its word, a new file defines one, and a deleted file
        retires one.  Edits must pass the syntax policy; tests they break are dropped
        and listed in the pass.  Returns the pass, or None when nothing changed.
        """
        A = _action_module()
        self.load()
        folder = self.store / ACTIONS_DIR
        if not os.path.isdir(folder):
            self.write_action_files()
            return None
        words = self.action_words()
        operations = []
        _no_symlink(folder)
        for path in sorted(folder.glob("*.py")):
            if path.is_symlink() or not path.is_file() or path.stat().st_size > MAX_ACTION_FILE_BYTES:
                raise MemoryError(f"{path.name} must be a regular file of at most {MAX_ACTION_FILE_BYTES} bytes")
            source = A.source_of(path.read_text(encoding="utf-8"))
            if path.stem not in words:
                operations.append({"op": "define_action", "source": source, "tests": []})
            elif source != words[path.stem]["source"]:
                operations.append({"op": "revise_action", "source": source})
        for name in sorted(words):
            if not os.path.exists(folder / f"{name}.py"):
                operations.append({"op": "retire_action", "name": name, "reason": "file deleted by a human"})
        if not operations:
            return None
        return self.dream({"schema": SCHEMA, "operations": operations[:MAX_DREAM_OPERATIONS]}, partial=True,
                          actions={"author": "human", "reserved": reserved, "allow": allow})

    def _index_words(self, names, query, budget):
        A = _action_module()
        python = {kind: name for name, kind in A.ANNOTATIONS.items()}
        lexicon = self.action_words()
        words = [lexicon[name] for name in dict.fromkeys(names) if name in lexicon]
        # Most relevant to the prompt first, then the words with the most recent evidence.
        words.sort(key=lambda w: max(w.get("evidence") or [""]), reverse=True)
        if query.strip():
            scores = {id(w): score for score, w in
                      _bm25([_terms(f"{w['name']} {w['name']} {w['description']}") for w in words], words, query)}
            words.sort(key=lambda w: scores.get(id(w), 0), reverse=True)
        lines = []
        runs = self.word_runs([w["name"] for w in words], per_word=10)
        # Agents tend to use words only when told to, so the section opens with an instruction, and names the
        # words whose recent runs all succeeded (confirmed effects first).
        reliable = []
        for word in words:
            done = runs[word["name"]]
            if len(done) >= 2 and all(run["ok"] for run in done):
                confirmed = sum(run["confirmed"] is True for run in done)
                reliable.append((confirmed, len(done), word["name"],
                                 f"{confirmed}/{len(done)} confirmed" if confirmed else f"{len(done)}/{len(done)} ok"))
        reliable.sort(reverse=True)
        best = "; most reliable: " + ", ".join(f"{name} ({score})" for _, _, name, score in reliable[:3]) if reliable else ""
        intro = (f"You have {len(words)} learned action word{'s' if len(words) != 1 else ''}{best}. When one fits the "
                 "next step, call it instead of making its tool calls one by one: it runs the whole sequence in one turn.\n")
        for word in words[:5]:
            declared = A.parse(word["source"])["params"]  # stored params are key-sorted; show the declared order
            params = ", ".join(f"{key}: {python.get(kind, kind)}" for key, kind in declared.items())
            evidence = word.get("evidence") or []
            proof = f"; replays {evidence[0]}..{evidence[-1]}" if len(evidence) > 1 else \
                f"; replays {evidence[0]}" if evidence else "; edited by a human, no tests"
            used_by = A.dependencies(word["name"], lexicon)[1]
            also = f"; used by {', '.join(used_by)}" if used_by else ""
            # The run record keeps a word that works in use after an unrelated failure.
            done = runs[word["name"]]
            failed = sum(not run["ok"] for run in done)
            yes = sum(run["ok"] and run["confirmed"] is True for run in done)
            no = sum(run["ok"] and run["confirmed"] is False for run in done)
            checked = f" ({yes} confirmed, {no} unconfirmed)" if yes or no else ""
            record = (f"last {len(done)} run{'s' if len(done) != 1 else ''}: {len(done) - failed} ok{checked}, {failed} failed"
                      + ("" if not failed else f" (latest {'ok' if done[0]['ok'] else 'failed'})")) if done else "not run yet"
            line = (f"- word `{word['name']}({params})`: {word['description'][:200]} "
                    f"({record}; a tool; calls {', '.join(word['uses'])}{proof}{also})\n")
            size = len(line.encode("utf-8"))
            if size > budget:
                break
            if not lines:
                if size + len(intro.encode("utf-8")) > budget:
                    break
                lines.append(intro)
                budget -= len(intro.encode("utf-8"))
            lines.append(line)
            budget -= size
        return lines

    def inject(self, max_bytes=DEFAULT_INJECTION_BYTES, *, query="", words=None, prefix=""):
        """The bounded index injected before each agent turn.  ``words`` names the action
        words registered as tools in this session; up to five are listed, ranked by the query."""
        _validate_index_request(max_bytes, query)
        header = "# Subject memory index\nClaims are interpretations. Use evidence IDs to inspect the transcript.\n"
        active = [claim for claim in self.claims.values() if claim["state"] == "active"]
        now = _now()
        timing = {claim["id"]: self.describe_time(claim, now) for claim in active}
        if any(timing.values()):
            header += ("Dates say when a memory was last seen or used, or since when it holds. It is still the latest "
                       "you know unless something newer says otherwise: answer with it and give its date.\n")
        lines = [header]
        remaining = max_bytes - len(header.encode("utf-8"))
        standing_lines, shown = self._index_standing(active, timing, remaining // 3, prefix)
        lines += standing_lines
        remaining -= sum(len(line.encode("utf-8")) for line in standing_lines)
        active = [claim for claim in active if claim["id"] not in shown]
        outcome_lines = self._index_outcomes(remaining // 4)
        lines += outcome_lines
        remaining -= sum(len(line.encode("utf-8")) for line in outcome_lines)
        if words:
            word_lines = self._index_words(words, query, min(remaining // 4, 1536))
            lines += word_lines
            remaining -= sum(len(line.encode("utf-8")) for line in word_lines)
        page_budget = remaining // 2
        stale = self.stale_pages()
        pages = [page for slug, page in sorted(self.pages.items()) if slug not in stale]
        page_ranks = {}
        if query.strip():
            claim_ranks, page_ranks = self._index_ranks(active, pages, query)
            pages.sort(key=lambda page: page_ranks[page["slug"]], reverse=True)
            active.sort(key=lambda claim: claim_ranks[claim["id"]], reverse=True)
        else:
            now = _now()
            strength = {claim["id"]: self.strength(claim, now)["activation"] for claim in active}
            active.sort(key=lambda claim: (-claim["salience"], -strength[claim["id"]], claim["id"]))

        included_body = False
        for page in pages:
            line = f"- page `{page['slug']}`: {page['title']}\n"
            size = len(line.encode("utf-8"))
            if size > page_budget:
                continue
            rank = page_ranks.get(page["slug"], (0, 0))
            if not included_body and (rank[0] or rank[1]):
                excerpt = _page_excerpt(page["body"], page_budget - size - 3)
                if excerpt:
                    line += f"\n{excerpt}\n\n"
                    size = len(line.encode("utf-8"))
                    included_body = True
            lines.append(line)
            page_budget -= size
            remaining -= size

        omitted = 0
        for claim in active:
            refs = ",".join(prefix + item["ref"] for item in claim["evidence"])
            labels = ", ".join(_claim_labels(claim))
            context = f" (context: {labels[:160]})" if labels else ""
            text = claim.get("gist", claim["text"])
            when = f" ({timing[claim['id']]})" if timing[claim["id"]] else ""
            backed = ", outcome-backed" if self.outcome_refs(claim) else ""
            line = (f"- {prefix}{claim['id']} [{claim['status']}{backed}; salience={claim['salience']}; evidence={refs}] "
                    f"{text}{when}{context}\n")
            size = len(line.encode("utf-8"))
            if size > remaining:
                omitted += 1
                continue
            lines.append(line)
            remaining -= size
        if omitted:
            suffix = f"- … {omitted} additional active claims omitted; use somni_recall for more.\n"
            if len(suffix.encode("utf-8")) <= remaining:
                lines.append(suffix)
        return "".join(lines)

    @staticmethod
    def _index_standing(active, timing, budget, prefix):
        """Lines for standing claims, listed whatever the query: how the user wants work done shouldn't depend on the
        prompt mentioning it. Returns the lines and the IDs shown; one that doesn't fit stays in the ranked list."""
        standing = sorted((c for c in active if c.get("standing")), key=lambda c: (-c["salience"], c["id"]))
        if not standing:
            return [], set()
        lines = ["How the user wants work done (standing; follow these without being reminded, unless the user now "
                 "says otherwise):\n"]
        used, shown = len(lines[0].encode("utf-8")), set()
        for claim in standing:
            refs = ",".join(prefix + item["ref"] for item in claim["evidence"])
            when = f" ({timing[claim['id']]})" if timing.get(claim["id"]) else ""
            line = f"- {prefix}{claim['id']} [standing; evidence={refs}] {claim.get('gist', claim['text'])}{when}\n"
            size = len(line.encode("utf-8"))
            if used + size > budget:
                continue
            lines.append(line)
            used += size
            shown.add(claim["id"])
        return (lines, shown) if shown else ([], set())

    def _index_outcomes(self, budget, limit=3, chars=160):
        """Lines for the newest outcomes no dream has reviewed yet, so the next session sees them before a dream."""
        pending = self.undreamed_outcomes()[-limit:]
        if not pending:
            return []
        lines = ["Outcomes since the last dream (from outside the agent; about whether work succeeded they outrank its "
                 "own reports):\n"]
        for record in reversed(pending):
            details = record.get("outcome", {})
            labels = "; ".join(filter(None, [details.get("by"), details.get("verdict"),
                                             record.get("run_label") and f"run: {record['run_label'][:40]}"]))
            text = " ".join(record["text"].split())
            report = self.outcome_report(record)
            said = ""
            if report and report["overclaim"]:
                said = f" (the agent had reported success in {report['ref']})"
            lines.append(f"- {record['id']} [{labels or 'outcome'}] {text[:chars]}{'…' if len(text) > chars else ''}{said}\n")
        used = 0
        kept = []
        for line in lines:
            size = len(line.encode("utf-8"))
            if used + size > budget:
                break
            kept.append(line)
            used += size
        return kept if len(kept) > 1 else []

    def metrics(self):
        transcript_bytes = sum(len((canonical(item) + "\n").encode("utf-8")) for item in self.transcript)
        note_bytes = sum(len((canonical(item) + "\n").encode("utf-8")) for item in self.note_log)
        dream_input = sum(item["input_bytes"] for item in self.dreams)
        return {
            "transcript_records": len(self.transcript), "transcript_bytes": transcript_bytes,
            "transcript_tokens_estimate": token_estimate(b"x" * transcript_bytes),
            "note_events": len(self.note_log), "active_claims": sum(c["state"] == "active" for c in self.claims.values()),
            "note_bytes": note_bytes, "note_tokens_estimate": token_estimate(b"x" * note_bytes),
            "dream_passes": len(self.dreams), "dream_input_bytes": dream_input,
            "wiki_pages": len(self.pages), "wiki_links": sum(len(p["links"]) for p in self.pages.values()),
            "journal_days": len(self.journal), "journal_last": max(self.journal, default=None),
            "dream_input_tokens_estimate": sum(item["input_tokens_estimate"] for item in self.dreams),
            "local_memory_processing_usd": 0,
        }

    def status(self):
        active = {status: 0 for status in sorted(STATUSES)}
        for claim in self.claims.values():
            if claim["state"] == "active":
                active[claim["status"]] += 1
        return {
            "phase": self.state["phase"], "transcript_count": self.state["transcript_count"],
            "undreamed": self.state["transcript_count"] - (self.dreams[-1]["transcript_count"] if self.dreams else 0),
            "undreamed_turns": sum(r["source"] == "ordinary_observation" and r["text"].startswith("USER:")
                                   and not any(t == "contributor" or t.startswith("contributor:") for t in r.get("tags", ()))
                                   for r in self.transcript[self.dreams[-1]["transcript_count"] if self.dreams else 0:]),
            "transcript_head": self.state["transcript_head"], "active_claims_by_status": active,
            "claim_count": len(self.claims), "dream_count": self.state["dream_count"],
            "last_pass": _dream_summary(self.dreams[-1]) if self.dreams else None,
            "action_words": sorted(self.action_words()),
            "segments": {name.split(".")[0]: len(self._segments(name)) for name in SEGMENTED_LOGS},
            "transcript_live_records": self.state["transcript_count"]
            - sum(segment["count"] for segment in self._segments("transcript.jsonl")),
            "limits": {key: self._limit(key) for key in LIMIT_KEYS},
            "dream_failures": self.dream_failures(),
            "forgotten": self.forgotten_counts(),
            "forgetting": {"after_days": (forget := _forget_setting())[0], **({"problem": forget[1]} if forget[1] else {})},
            "claims_by_strength": dict(Counter(self.strength(claim)["level"] for claim in self.claims.values()
                                               if claim["state"] == "active")),
            "past_claims": sum(claim["state"] == "past" for claim in self.claims.values()),
            "outcomes": self.outcome_counts(),
            "journal": {"days": len(self.journal), "last": max(self.journal, default=None)},
            **({"word_use": use} if (use := self.word_use()) else {}),
        }

    def report(self):
        metrics = self.metrics()
        lines = [
            "# Somni memory report", "",
            f"- Subject: `{self.manifest['subject_id']}`",
            f"- Lineage / attempt: `{self.manifest['lineage_id']}` / `{self.manifest['attempt_id']}`",
            f"- Transcript: {metrics['transcript_records']} records, {metrics['transcript_bytes']} bytes, ~{metrics['transcript_tokens_estimate']} tokens",
            f"- Notes: {metrics['active_claims']} active claims / {metrics['note_events']} events, {metrics['note_bytes']} bytes, ~{metrics['note_tokens_estimate']} tokens",
            f"- Dreaming: {metrics['dream_passes']} passes, {metrics['dream_input_bytes']} input bytes, ~{metrics['dream_input_tokens_estimate']} input tokens",
            "- Local memory processing cost: $0 (external model-review cost is not known to this store)", "",
            "## Current claims", "",
        ]
        for claim in sorted(self.claims.values(), key=lambda item: item["id"]):
            refs = ", ".join(item["ref"] for item in claim["evidence"])
            lines.append(f"- **{claim['id']}** [{claim['state']}; {claim['status']}; evidence: {refs}] {claim['text']}")
            if claim.get("retraction_reason"):
                lines.append(f"  Retraction: {claim['retraction_reason']}")
        if not self.claims:
            lines.append("- No claims.")
        if self.pages:
            lines.extend(["", "## Wiki pages", ""])
            for page in sorted(self.pages.values(), key=lambda p: p["slug"]):
                lines.append(f"### {page['title']} (`{page['slug']}`, v{page['version']}; claims: {', '.join(page['claims'])})")
                lines.extend(["", page["body"], ""])
        lines.extend(["", "## Evidence transcript", ""])
        for record in self.transcript:
            lines.append(f"- **{record['id']}** `{record['source']}` — {record['text']}")
        if not self.transcript:
            lines.append("- No transcript records.")
        lines.extend(["", "Verified describes the evidence check. Assess semantic proof from the cited excerpts and images.", ""])
        return "\n".join(lines)


_STOP = frozenset("""a an and are as at be by can do does for from has have if in into is it its of on or
that the their then this to was were when which while will with you your i me my we our they them""".split())


def _claim_labels(claim):
    return claim.get("run_labels", []) + claim.get("tags", [])


def _page_excerpt(body, max_bytes):
    if len(body.encode("utf-8")) <= max_bytes:
        return body
    marker = "\n…"
    remaining = max_bytes - len(marker.encode("utf-8"))
    if remaining < 24:
        return ""
    headings = list(re.finditer(r"(?m)^ {0,3}(#{1,6})[ \t]+([^\n]+)", body))
    for number, heading in enumerate(headings):
        if re.match(r"(?:procedure|steps|workflow)\b", heading[2], re.IGNORECASE):
            end = next((h.start() for h in headings[number + 1:] if len(h[1]) <= len(heading[1])), len(body))
            body = body[heading.start():end]
            break
    sections = re.split(r"(?m)(?=^ {0,3}#{1,6}[ \t]+)", body)
    sections = [section.strip() for section in sections if section.strip()]
    excerpt = []
    for section in sections:
        size = len(section.encode("utf-8")) + (2 if excerpt else 0)
        if size > remaining:
            break
        excerpt.append(section)
        remaining -= size
    if not excerpt:
        prefix = sections[0].encode("utf-8")[:remaining].decode("utf-8", errors="ignore")
        complete_lines, _, _ = prefix.rpartition("\n")
        if complete_lines and not re.fullmatch(r"#{1,6}[ \t]+[^\n]*", complete_lines.strip()):
            prefix = complete_lines
        excerpt.append(prefix.rstrip())
    return "\n\n".join(excerpt) + marker


def _bm25(docs, items, query):
    q_terms = set(_terms(query))
    if not docs or not q_terms:
        return []
    avg = (sum(len(d) for d in docs) / len(docs)) or 1.0
    counts = [Counter(d) for d in docs]
    df = Counter(term for doc in counts for term in doc.keys() & q_terms)
    scored = []
    for item, doc, frequencies in zip(items, docs, counts):
        score = 0.0
        norm = 1.2 * (0.25 + 0.75 * len(doc) / avg)
        for term in sorted(frequencies.keys() & q_terms):
            tf = frequencies[term]
            idf = math.log(1 + (len(docs) - df[term] + 0.5) / (df[term] + 0.5))
            score += idf * tf * 2.2 / (tf + norm)
        if score > 0:
            scored.append((score, item))
    scored.sort(key=lambda x: -x[0])
    return scored


_SUFFIXES = ("ations", "ation", "ings", "ing", "edly", "ed", "ies", "es", "s")


def _stem(term):
    """Tiny suffix stripper so cancel/cancelled/cancellation(s) and refund/refunds/refunded match."""
    for suffix in _SUFFIXES:
        if term.endswith(suffix) and len(term) - len(suffix) >= 3:
            term = term[: -len(suffix)] + ("y" if suffix == "ies" else "")
            break
    if len(term) > 3 and term[-1] == term[-2] and term[-1] not in "aeiouslz":
        term = term[:-1]
    if len(term) > 3 and term.endswith("ll"):
        term = term[:-1]
    return term


def _terms(text):
    return [_stem(t) for t in re.findall(r"[a-z0-9]+", text.casefold()) if t not in _STOP and len(t) > 1]


LayeredMemory = SomniMemory  # backwards-compatible name


def _lock_file(path):
    fd = os.open(path, os.O_CREAT | os.O_RDWR | getattr(os, "O_NOFOLLOW", 0), 0o600)
    if not stat.S_ISREG(os.fstat(fd).st_mode):
        os.close(fd)
        raise MemoryError(f"the Somni lock {path.name} must be a regular file")
    return fd


class _Lease:
    """The recording lease: the session holding it owns the store's phase, dreams, daydreams and action words. A
    session that couldn't take it at start can take it later, once its owner has gone (``acquire``)."""

    def __init__(self, memory):
        self.fd = _lock_file(memory.workspace / ".somni-session.lock")
        self.held = False

    def acquire(self):
        if not self.held:
            try:
                fcntl.flock(self.fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                self.held = True
            except BlockingIOError:
                pass
        return self.held

    def close(self):
        os.close(self.fd)


class _SessionSlot:
    """One lock file per recording session under .somni-sessions/, held for the session's life, so a session can
    tell whether others are still recording (and the last one out closes the phase). A file nobody holds is stale."""

    def __init__(self, memory, label):
        self.folder = memory.workspace / SESSIONS_DIR
        self.folder.mkdir(mode=0o700, exist_ok=True)
        _no_symlink(self.folder)
        safe = re.sub(r"[^A-Za-z0-9_-]", "", label or "")[:36]
        self.path = self.folder / f"{os.getpid()}-{safe or 'session'}.lock"
        self.fd = _lock_file(self.path)
        fcntl.flock(self.fd, fcntl.LOCK_EX)

    def others(self):
        count = 0
        for path in self.folder.glob("*.lock"):
            if path == self.path or path.is_symlink():
                continue
            try:
                fd = os.open(path, os.O_RDWR | getattr(os, "O_NOFOLLOW", 0))
            except OSError:
                continue
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                path.unlink(missing_ok=True)  # stale: its session has gone
            except BlockingIOError:
                count += 1
            finally:
                os.close(fd)
        return count

    def close(self):
        self.path.unlink(missing_ok=True)
        os.close(self.fd)


def _loads_closed(text):
    """json.loads, for a model that lost count of its brackets: when the text ends after a complete value and only closing
    brackets are missing, they are added. Anything else wrong with it stays an error."""
    try:
        return json.loads(text)
    except ValueError:
        opened, quoted, escaped = [], False, False
        for char in text:
            if quoted:
                quoted, escaped = escaped or char != '"', not escaped and char == "\\"
            elif char == '"':
                quoted = True
            elif char in "[{":
                opened.append("]" if char == "[" else "}")
            elif char in "]}" and (not opened or opened.pop() != char):
                raise
        if quoted or not opened or text.rstrip()[-1:] not in ("}", "]"):
            raise
        try:
            return json.loads(text + "".join(reversed(opened)))
        except ValueError:
            pass
        raise


def _dream_summary(dream):
    # Legacy passes didn't record which note events belonged to them.
    default = 0 if dream["operation_count"] == dream.get("page_operations", 0) else None
    return {"id": f"d{dream['seq']:06d}", "added_count": dream.get("added_count", default),
            **({"action_count": len(dream["actions"])} if dream.get("actions") else {}),
            **({"broken_dependents": broken} if (broken := {k: v for e in dream.get("actions", ())
                                                           for k, v in e.get("broken_dependents", {}).items()}) else {}),
            **({"rejected": dream["rejected"]} if dream.get("rejected") else {}),
            **({"image_downgrades": dream["image_downgrades"]} if dream.get("image_downgrades") else {}),
            **({"live": True} if dream.get("live") else {}),
            **({"backlog": True} if dream.get("backlog") else {}),
            **({"usage": dream["usage"]} if dream.get("usage") else {}),
            **({"added_ids": dream["added_ids"]} if dream.get("added_ids") else {}),
            **({"personal_skipped": dream["personal_skipped"]} if dream.get("personal_skipped") else {}),
            **({"personal_deferred": dream["personal_deferred"]} if dream.get("personal_deferred") else {}),
            **({"skipped": _privacy_module().describe(dream["skipped_new"])} if dream.get("skipped_new") else {}),
            "merged_count": dream.get("merged_count", default), "rejected_count": len(dream.get("rejected", [])),
            "operation_count": dream["operation_count"], "transcript_count": dream["transcript_count"],
            **({"at": dream["at"]} if dream.get("at") else {}),
            "transcript_head": dream["transcript_head"]}


ALLOW_RECORDS = 32  # left-out records judged against the privacy settings in one call
DAYDREAM_OVERLAP = 8  # records before the last pass's head that a daydream sees again, for context


def _recent(memory, include_images, viewed, *, record_limit=DEFAULT_DREAM_RECORDS,
            record_bytes=DEFAULT_DREAM_RECORD_BYTES, head=None, related=False, backlog=False, refs=None, personal=False):
    """The records a dream reviews: the newest `record_limit` up to the head. A daydream (`head` set) starts a few
    records before the last pass's head instead, so it doesn't resend records earlier passes already reviewed.

    With `backlog`, a night dream facing more unreviewed records than it can take reviews the oldest of them first,
    and says how far it got (`through`, a transcript count to bind its pass to) and how many wait (`remaining`).

    With `refs`, it reviews those records only, all of which an earlier pass has already reviewed."""
    if type(record_limit) is not int or not 1 <= record_limit <= DEFAULT_DREAM_RECORDS:
        raise MemoryError(f"dream record limit must be 1-{DEFAULT_DREAM_RECORDS}")
    if type(record_bytes) is not int or not 64 <= record_bytes <= MAX_RECORD_BYTES:
        raise MemoryError(f"dream record excerpt must be 64-{MAX_RECORD_BYTES} bytes")
    records = memory.transcript if head is None else memory.transcript[:head]
    reviewed = None
    chunk = {}
    last = memory.dreams[-1]["transcript_count"] if memory.dreams else 0
    if refs is not None:
        records = [memory._records_by_id[ref] for ref in sorted(refs)]
        chunk = {"through": last, "remaining": max(0, len(records) - record_limit)}
        records = records[:record_limit]
    elif head is None and backlog and personal and (pending := memory.personal_pending()):
        # Spend the normal window on deferred sources first. Never rewind the main review cursor or
        # silently advance it past new records displaced by those sources.
        review = pending[:record_limit]
        free = record_limit - len(review)
        through = min(len(records), last + free)
        chunk = {"personal_review": review}
        remaining = len(pending) - len(review) + len(records) - through
        if remaining:
            chunk.update(through=through, remaining=remaining)
        selected = set(review)
        for r in reversed(records[:through]):
            if len(selected) >= record_limit:
                break
            selected.add(r["id"])
        records = [memory._records_by_id[ref] for ref in sorted(selected)]
    elif head is None and backlog and len(records) - last > record_limit:
        start = max(0, last - DAYDREAM_OVERLAP)
        if start:
            reviewed = records[start - 1]["id"]
        through = last + record_limit
        chunk = {"through": through, "remaining": len(records) - through}
        records = records[start:through]
    if head is not None and memory.dreams:
        start = min(max(0, memory.dreams[-1]["transcript_count"] - DAYDREAM_OVERLAP), max(0, len(records) - DAYDREAM_OVERLAP))
        if start:
            reviewed = records[start - 1]["id"]  # this record and those before it were reviewed by earlier passes
        records = records[start:]
    if not chunk:
        records = records[-record_limit:]
    attachments = []
    budget = 1024 * 1024
    viewed.clear()
    if include_images:
        for record in reversed(records):
            for descriptor in record.get("images", []):
                ref, digest = record["id"], descriptor["sha256"]
                if (ref, digest) in viewed or descriptor["bytes"] > budget:
                    continue
                try:
                    image = memory.image(ref, digest)
                except (MemoryError, OSError):
                    continue  # Keep the text and descriptor available for inspection.
                attachments.append({"ref": ref, "sha256": digest, "image": image})
                viewed.add((ref, digest))
                budget -= descriptor["bytes"]
                if len(attachments) == MAX_RECORD_IMAGES:
                    break
            if len(attachments) == MAX_RECORD_IMAGES:
                break
    excerpts = [{**r, "text": _clip_record(r["text"], record_bytes, b" [excerpt truncated]"),
                 **({"report": report} if r["source"] == "outcome" and (report := memory.outcome_report(r)) else {})}
                for r in records]
    claims = memory.related_claims(records) if related else []
    return {"records": excerpts, "attachments": attachments, **({"reviewed_through": reviewed} if reviewed else {}),
            **({"claims": claims} if claims else {}), **chunk}


def _action_module():
    root = str(pathlib.Path(__file__).resolve().parent.parent)
    if root not in sys.path:
        sys.path.insert(0, root)
    from somni import actions
    return actions


def _embed_module():
    _action_module()  # puts the package on sys.path
    from somni import embed
    return embed


def _privacy_module():
    _action_module()  # puts the package on sys.path
    from somni import privacy
    return privacy


def _amnesia_module():
    _action_module()  # puts the package on sys.path
    from somni import amnesia
    return amnesia


def _claimcheck_module():
    _action_module()  # puts the package on sys.path
    from somni import claimcheck
    return claimcheck


def _trace_module():
    _action_module()  # puts the package on sys.path
    from somni import trace
    return trace


def _share_module():
    _action_module()  # puts the package on sys.path
    from somni import share
    return share


def _package_version():
    try:
        return json.loads((pathlib.Path(__file__).resolve().parent.parent / "package.json").read_text())["version"]
    except (OSError, ValueError, KeyError):
        return "unknown"


def _handle_request(memory, method, args, *, writable, context=None, image_bytes=DEFAULT_IMAGE_BYTES,
                    resize=None, viewed=None, actions=False, daydream=None, contributor=False, peer=False, personal=None,
                    shown=None):
    if daydream is not None and method in {"phase", "record", "note", "wiki", "action_tools", "share"}:
        raise MemoryError("a daydream may only read memory and submit its pass")
    # A second Pi on the store may append records: a contributor (such as a sub-agent) or a peer (another session of
    # the user's, which may also save notes). The owner keeps the phase, dreams and the wiki.
    if method in {"phase", "record", "note", "dream", "dream_check", "recent", "wiki", "journal"} and not writable \
            and not (contributor and method == "record") and not (peer and method == "note"):
        raise MemoryError("Somni memory changes require the session that owns recording")
    if method == "phase":
        memory.set_phase(args["phase"], allow_same=True)
    elif method == "record":
        if args.get("source") == "outcome":
            raise MemoryError("a session can't record an outcome: outcomes come from outside the agent (somni outcome)")
        index_bytes = args.get("index_bytes")
        query = args.get("query", "")
        if index_bytes is not None:
            _validate_index_request(index_bytes, query)
        images, omitted = args.get("images", []), args.get("omitted_images", 0)
        if not isinstance(images, list):
            raise MemoryError("invalid tool result image list")
        ref = memory.record(args["source"], args["text"], context=context, images=images, omitted_images=omitted,
                            clip=True, image_bytes=image_bytes, resize=resize, tool_ok=args.get("tool_ok"),
                            calls=args.get("calls"), via_word=args.get("via_word"),
                            **({"shown": shown.ids, "after": shown.last} if shown and args["source"] == "agent_output" else {}),
                            word_stamp=_word_stamp(memory, args) if actions and args.get("word") is True else None)
        if shown and args["source"] == "agent_output":
            shown.said(ref)
        return ref if index_bytes is None else _layered_index(memory, personal, index_bytes, query=query,
                                                              words=_index_word_names(args) if actions else None)
    elif method == "note":
        if len(canonical(args).encode("utf-8")) > MAX_INPUT_BYTES:
            raise MemoryError("note input exceeds byte limit")
        if args.get("scope") == "personal":
            # A note about the user, for every project: a one-operation pass in the personal store.
            op = {"op": "add", "text": args["text"], "status": args["status"], "salience": args["salience"],
                  "evidence": args["evidence"], "scope": "personal",
                  **({"gist": args["gist"]} if "gist" in args else {}),
                  **({"standing": True} if args.get("standing") else {})}
            if personal is None:
                raise MemoryError("personal memory is off in this session")
            _, layered = _dream_layered(memory, personal, {"schema": 1, "operations": [op]}, project_pass=False,
                                        insisted=args.get("insisted") is True or ())
            if layered["rejected"] or not layered["personal"]:
                raise MemoryError(layered["rejected"][0]["reason"] if layered["rejected"] else "personal note not saved")
            return PERSONAL + layered["personal"]["added_ids"][0]
        if args.get("scope") not in (None, "project"):
            raise MemoryError('scope is "personal" or "project"')
        return memory.add_note(args["text"], args["status"], args["evidence"], args["salience"], gist=args.get("gist"),
                               standing=args.get("standing", False), insisted=args.get("insisted") is True)
    elif method in ("dream", "dream_check"):  # dream_check validates the pass and returns what the claim check should ask
        proposal = args["proposal_json"]
        if not isinstance(proposal, str) or len(proposal.encode()) > MAX_INPUT_BYTES:
            raise MemoryError("dream proposal exceeds byte limit")
        options = None
        if actions:
            options = _dream_actions(args)
            options["reserved"] = sorted(set(options["reserved"]) | set(memory.load().action_tool_catalog()))
        try:
            parsed = _loads_closed(proposal)
        except ValueError as exc:
            raise MemoryError(f"proposal_json is not valid JSON ({exc}); nothing committed") from None
        if args.get("wiki_only") and isinstance(parsed, dict) and isinstance(parsed.get("operations"), list):
            if any(not isinstance(op, dict) or op.get("op") not in ("page", "drop_page") or _is_personal(op)
                   for op in parsed["operations"]):
                raise MemoryError("a wiki pass only writes project pages")
        if args.get("redreamed") and args.get("check") is True and isinstance(args.get("allowed"), dict):
            operations = parsed.get("operations") if isinstance(parsed, dict) else None
            cited = {item.get("ref") for op in operations or [] if isinstance(op, dict) and op.get("op") in ("add", "correct", "update")
                     for item in (op.get("evidence") if isinstance(op.get("evidence"), list) else []) if isinstance(item, dict)}
            # The settings check has compared them with the user's words: the dreamer doesn't get to overrule that unasked.
            if left := [f'{ref} (allowed: "{by}")' for ref, by in args["allowed"].items() if by != "ordinary" and ref not in cited]:
                raise MemoryError(f"nothing committed: no operation adds what the user allowed in {', '.join(left)}. Their own setting "
                                  "comes before every rule about private details. Add each, citing its record. If a claim already "
                                  "holds it, submit the same again")
        # A deep-sleep run commits while its session keeps recording: a live pass bound to the current head.
        live = memory.load().state["transcript_count"] if args.get("live") is True and writable and daydream is None else None
        through = args.get("through") if daydream is None else None
        if through is not None:  # one pass of a backlog: bound to the records it reviewed
            if type(through) is not int or not 0 < through <= memory.load().state["transcript_count"]:
                raise MemoryError("through must be a transcript count")
            live = through
        both = personal if daydream is None else None
        review = args.get("personal_review") or []
        if review and (both is None or args.get("wiki_only") or args.get("redreamed") or not isinstance(review, list)
                       or len(review) > DEFAULT_DREAM_RECORDS or not all(isinstance(ref, str) for ref in review)
                       or not set(review).issubset(memory.load().personal_pending())):
            raise MemoryError("personal review must name pending daydream records")
        checks = None
        if method == "dream_check" or "claim_check" in args:
            C = _claimcheck_module()
            operations = parsed.get("operations") if isinstance(parsed, dict) else None
            operations = operations if isinstance(operations, list) else []
            if both is not None:
                both.load()
            passed = memory.__dict__.setdefault("_checks_passed", set())
            # Leave gaps so verdicts keep their original operation indexes. Never ask about an unsavable personal fact.
            refile = both is None and not (daydream is not None and args.get("defer_personal") is True)
            candidates = operations if both is not None else [None if _is_personal(op) and not (refile and _refiles(op)) else op
                                                              for op in operations]
            asked = _claim_question(memory, both, candidates, passed)
            if method == "dream_check":
                if asked["numbers"]:  # don't spend a model call on a pass that will be refused anyway
                    mine = [op for op in operations if not _is_personal(op) or (refile and _refiles(op))]
                    memory.dream({**parsed, "operations": [{k: v for k, v in op.items() if k != "scope"} if isinstance(op, dict) else op
                                                           for op in mine]}, partial=True, check=args.get("check") is True,
                                 allow_empty=True, viewed_images=viewed, actions=options, dry=True,
                                 snapshot=daydream if daydream is not None else live, lenient_images=args.get("lenient_images") is True)
                return {"n": len(asked["numbers"]), "system": C.SYSTEM, "prompt": asked["prompt"], "images": asked["images"]}
            checks = C.answers(args["claim_check"], asked["numbers"])
            checks = {i: {**v, **({"reason": memory._mask(v["reason"])} if "reason" in v else {})} for i, v in checks.items()}
            passed.update(C.key(operations[i]) for i, v in checks.items() if v["verdict"] == "full")
            checks.update({i: {"verdict": "full"} for i, op in enumerate(operations)
                           if i not in checks and isinstance(op, dict) and C.key(op) in passed})
        night = method == "dream" and daydream is None and not args.get("wiki_only")
        if night:
            _keen_sync(memory, personal)  # before tonight's forgetting can turn a record into a stub
        dream, layered = _dream_layered(memory, both, parsed, partial=True, **({"checks": checks} if checks else {}),
                                        check=args.get("check") is True,
                                        allow_empty=True, viewed_images=viewed, actions=options,
                                        defer_personal=daydream is not None and args.get("defer_personal") is True,
                                        personal_reviewed=review,
                                        snapshot=daydream if daydream is not None else live, usage=args.get("usage"),
                                        lenient_images=args.get("lenient_images") is True,
                                        **({"shown": shown.ever} if shown else {}),
                                        **({"strict": True} if args.get("strict") is True else {}),
                                        **({"redreamed": _redreamed(memory, args["redreamed"]),
                                            "insisted": _redreamed(memory, args.get("once") or [])} if args.get("redreamed") else {}),
                                        **({"backlog": True} if through is not None else {}))
        memory.clear_dream_cache()
        memory.__dict__.pop("_checks_passed", None)
        if night:
            _keen_sync(memory, personal)  # tonight's privacy verdicts: what may join, and what must leave
        summary = {**dream, **_dream_summary(dream)}
        if layered:
            mine = layered["personal"]
            summary["rejected"] = layered["rejected"]
            summary["rejected_count"] = len(layered["rejected"])
            if mine:
                summary["personal"] = {**_dream_summary(mine), "added_ids": [PERSONAL + i for i in mine.get("added_ids", [])]}
                summary["added_count"] = (summary.get("added_count") or 0) + (mine.get("added_count") or 0)
        return summary
    elif method == "inject":
        return _layered_index(memory.load(), personal, args["index_bytes"], query=args.get("query", ""),
                              words=_index_word_names(args) if actions else None)
    elif method == "search":
        query = args["query"]
        if isinstance(query, str) and query.strip().startswith(PERSONAL):
            if personal is None:
                raise MemoryError("personal memory is off in this session")
            return [_personal_record(r) for r in personal.load().search(query.strip()[len(PERSONAL):], args["limit"])]
        return memory.load().search(query, args["limit"])
    elif method == "keen_sync" and writable and daydream is None:
        return _keen_sync(memory, personal, strict=True)
    elif method == "keen_exact":
        return _keen_exact(memory, personal, args)
    elif method == "claims":
        return memory.load().claims_by_id(args.get("ids", []))
    elif method == "unchecked_claims":
        return memory.load().unchecked_claims() + ([_personal_claim(c) for c in personal.load().unchecked_claims()]
                                                   if personal is not None else [])
    elif method == "day_lessons":
        return memory.load().day_lessons()
    elif method == "merge_conflicts":
        return memory.load().merge_conflicts()
    elif method == "recall":
        return _layered_recall(memory, personal, args["query"], args["limit"], args.get("scope", "both"))
    elif method == "action_list" and actions:
        return [{key: word[key] for key in ("name", "description", "params", "uses", "source")}
                for word in memory.load().action_words().values()]
    elif method == "action_tools" and actions:
        if not writable:
            raise MemoryError("Somni memory changes require the session that owns recording")
        return memory.load().record_action_tools(args.get("tools"))
    elif method == "status":
        return memory.load().status()
    elif method == "action_catalog" and actions:
        A = _action_module()
        catalog = memory.load().action_tool_catalog()
        live = args.get("live") or []
        if not (isinstance(live, list) and len(live) <= MAX_ACTION_TOOLS and all(isinstance(t, dict) for t in live)):
            raise MemoryError("live must be a list of tool declarations")
        for tool in live:
            if isinstance(tool.get("name"), str):
                catalog[tool["name"]] = {"description": str(tool.get("description") or "")[:A.MAX_DESCRIPTION],
                                         "parameters": tool.get("parameters") if isinstance(tool.get("parameters"), dict)
                                         else {}, "declared": True, "live": True}
        for tool, entry in catalog.items():
            entry["signature"] = A.signature(tool, entry["parameters"] if entry["declared"] else None,
                                             entry["description"] or ("" if entry["declared"] else
                                                                      "seen in the transcript; see its recorded calls"))
        return catalog
    elif method == "action_workbench" and actions:
        return memory.load().action_workbench()
    elif method == "action_try" and actions:
        return _action_try(memory.load(), args)
    elif method == "action_candidates" and actions:
        memory.load()
        return _action_module().candidates(memory.transcript, memory.action_words())
    elif method == "action_step" and actions:
        words = memory.load().action_words()
        if args.get("name") not in words:
            raise MemoryError(f"unknown action word {args.get('name')}")
        A = _action_module()
        # Declared tools only: transcript-derived names change while a word runs, and dir() must replay identically.
        return A.step(A.shared_runtime(words), words[args["name"]], args["params"], args["history"],
                      max_calls=args.get("max_calls", A.MAX_CALLS),
                      catalog=A.namespace(memory._read_action_tools(), words))
    elif method == "action_draft_step" and actions:
        # Deep sleep: step a draft word (not yet stored) against the session's real tools, as action_step does a word.
        A = _action_module()
        words = memory.load().action_words()
        source = A.normalize(args.get("source"))
        draft = {**A.parse(source), "source": source}
        merged = {**words, draft["name"]: draft}
        return A.step(A.shared_runtime(merged), draft, args["params"], args["history"],
                      max_calls=args.get("max_calls", A.MAX_CALLS), catalog=A.namespace(memory._read_action_tools(), merged))
    elif method in ("share_material", "share"):
        S = _share_module()
        memory.load()
        if personal is not None:
            personal.load()
        try:
            if method == "share_material":
                topic = args.get("topic") or ""
                if not isinstance(topic, str) or len(topic) > 2_000:
                    raise MemoryError("topic must be text up to 2000 characters")
                return S.material(memory, personal, topic, record_hash=_record_hash, personal_claim=_personal_claim)
            return S.build(memory, personal, args.get("proposal"), record_hash=_record_hash, personal_prefix=PERSONAL,
                           version=_package_version(), cwd=args.get("cwd") or memory.workspace,
                           deny=args.get("deny") or "", home=args.get("home"))
        except S.ShareError as exc:
            raise MemoryError(str(exc)) from None
    elif method == "dream_status":  # light: read every turn for the status line
        memory.load()
        last = memory.dreams[-1] if memory.dreams else None
        tail = memory.transcript[last["transcript_count"] if last else 0:]
        dreamt = next((d for d in reversed(memory.dreams) if d.get("author") != "merge"), None)  # a merge isn't a dream
        return {"undreamed": len(tail), "last_at": dreamt.get("at") if dreamt else None,
                "undreamed_turns": sum(r["source"] == "ordinary_observation" and r["text"].startswith("USER:") and
                                       not any(t == "contributor" or t.startswith("contributor:") for t in r.get("tags", ()))
                                       for r in tail)}
    elif method == "records_since":
        memory.load()
        start = args.get("count")
        if type(start) is not int or not 0 <= start <= memory.state["transcript_count"]:
            raise MemoryError("count must be a transcript count")
        return memory.transcript[start:start + 64]
    elif method == "privacy":
        P = _privacy_module()
        return {"guide": P.guide(skips=args.get("skips") is not False, strict=args.get("strict") is True), "redreamable": len(memory.load().redreamable())}
    elif method == "allow_question":  # may what was left out come in? After a night with `dream`, else before a re-dream
        P, skips = _privacy_module(), memory.load().skips()
        if args.get("dream"):
            # What it skipped, and what the day's daydreams skipped in records it reviewed.
            tonight = [d for d in memory.dreams if f"d{d['seq']:06d}" == args["dream"]]
            for earlier in reversed(memory.dreams[:tonight[0]["seq"] - 1] if tonight else []):
                if not earlier.get("live"):
                    break
                tonight.append(earlier)
            refs = sorted({body["ref"] for d in tonight for body in d.get("skipped", ())}) if P.policy()[0] else []
            refs = [ref for ref in refs if ref in skips and not skips[ref]["current"]]
        else:
            refs = sorted(set(memory.redreamable()) - set(args.get("done") or []))
        items = [(memory._records_by_id[ref], skips[ref]["kinds"]) for ref in refs
                 if ref in skips and ref not in memory._insisted_refs() and "forgotten" not in memory._records_by_id[ref]][:ALLOW_RECORDS]
        return {"refs": [record["id"] for record, _ in items], "system": P.ALLOW_SYSTEM, "prompt": P.allow_question(items)}
    elif method == "allow_answer":
        if not writable or daydream is not None:
            raise MemoryError("Somni memory changes require the session that owns recording")
        P, refs = _privacy_module(), _redreamed(memory.load(), args["refs"])
        found, skips = P.allow_answers(args["reply"], refs), memory.skips()
        refused = [ref for ref in refs if ref in found and not found[ref]]
        # Those looked at with changed settings are marked as still left out, without a dream reading them.
        again = [{"op": "skip", "ref": ref, "kind": kind} for ref in refused if not skips[ref]["current"]
                 for kind in skips[ref]["kinds"] if kind != "never" or P.policy()[1]]
        if stale := sorted({op["ref"] for op in again}):
            memory.dream({"schema": 1, "operations": again}, snapshot=memory.dreams[-1]["transcript_count"], backlog=True, redreamed=stale)
        return {"allowed": {ref: by for ref, by in found.items() if by}, "refused": refused,
                "rest": P.describe({kind for ref in refs if not found.get(ref) for kind in skips[ref]["kinds"]})}
    elif method == "secrets_in":  # what a note would have masked, so the session can ask the user first
        P = _privacy_module()
        return [] if P.secrets_mode() == "keep" else sorted({kind for text in args.get("texts", []) if isinstance(text, str)
                                                             for kind in P.mask(text)[1]})
    elif method == "privacy_review":
        return memory.load().privacy_review()
    elif method == "privacy_answer":  # the user answered /somni-doctor privacy; their settings may have changed
        if not writable or daydream is not None:
            raise MemoryError("Somni memory changes require the session that owns recording")
        for key, name in (("keep", "SOMNI_PRIVACY_KEEP"), ("never", "SOMNI_PRIVACY_NEVER")):
            if isinstance(args.get(key), str):
                os.environ[name] = args[key]
        memory.privacy_asked(args.get("asked") or [])
        return True
    elif method == "privacy_news":  # what was masked since the last time the session asked
        removed = [m.removed_secrets() for m in (memory, personal) if m is not None]
        return {kind: max(r.get(kind, 0) for r in removed) for kind in sorted({k for r in removed for k in r})}
    elif method == "recent":
        redream = args.get("redream") is not None and daydream is None
        recent = _recent(memory.load(), args.get("include_images", False), viewed,
                         record_limit=args.get("record_limit", DEFAULT_DREAM_RECORDS),
                         record_bytes=args.get("record_bytes", DEFAULT_DREAM_RECORD_BYTES), head=daydream,
                         backlog=daydream is None and args.get("backlog") is True,
                         related=args.get("related") is True, personal=personal is not None,
                         refs=_whole(memory, args["redream"]) if redream else None)
        if personal is not None and daydream is None and args.get("related") is True:
            # The night dream sees the personal claims these records touch (and every personal standing one), so it
            # updates them instead of adding near-duplicates.
            records = [memory._records_by_id[r["id"]] for r in recent["records"] if r["id"] in memory._records_by_id]
            recent["claims"] = [*recent.get("claims", []),
                                *(_personal_claim(c) for c in personal.load().related_claims(records))]
            recent["personal"] = True
        return recent
    elif method == "image":
        ref = args["ref"]
        memory.load()
        digest = memory._image_descriptor(ref, args["sha256"])["sha256"]
        if args.get("during_dream"):
            cap = args.get("max_images", DEFAULT_DREAM_IMAGES)
            if type(cap) is not int or not 0 <= cap <= MAX_DREAM_IMAGES:
                raise MemoryError(f"max_images must be 0-{MAX_DREAM_IMAGES}")
            if len(viewed) >= cap and (ref, digest) not in viewed:
                raise MemoryError(f"this dream reached its image limit ({cap} images). Cite the images you have "
                                  "already viewed, use text quotes, or submit the pass now")
            viewed.add((ref, digest))
        image = memory.image(ref, digest)
        return {"sha256": digest, "image": image} if args.get("resolve") else image
    elif method == "dream_images":
        return len(viewed)
    elif method == "dream_failure":
        return memory.record_dream_failure(args, context)
    elif method == "dream_cache_put":
        return memory.cache_dream_read(args, head=daydream)
    elif method == "dream_cache_take":
        return memory.cached_dream_reads(args.get("kind"), args.get("max_age_seconds", 3600), head=daydream)
    elif method == "journal_day":
        return memory.journal_day(args["date"])
    elif method == "journal_days":
        return memory.journal_days(args.get("limit", 7))
    elif method == "journal":
        return memory.write_journal(args["date"], args["body"])
    elif method == "wiki":
        # With python -I, explicitly add this package's root for the formatter.
        root = str(pathlib.Path(__file__).resolve().parent.parent)
        if root not in sys.path:
            sys.path.insert(0, root)
        from somni.dream import WIKI_LINK_GUIDE, _uncovered, page_guide, render_pages

        viewed.clear()
        memory.load()
        uncovered = _uncovered(memory)[:120]
        return {
            "pages": render_pages(memory), "guide": f"{page_guide(args.get('page_guide'))} {WIKI_LINK_GUIDE}", "n": len(uncovered),
            "claims": "\n".join(f"[{claim['id']}] {claim['text']}" for claim in uncovered),
        }
    else:
        raise MemoryError(f"unknown Somni backend method: {method}")


def _action_try(memory, args):
    """Dry-run the action gate (or inspect rpc) for a dream; nothing is committed."""
    A = _action_module()
    words = memory.action_words()
    space = A.namespace(memory.action_tool_catalog(), words)
    if args.get("inspect"):
        return {"inspect": A.inspect(args["inspect"], space)}
    options = _dream_actions(args)
    try:
        source = A.normalize(args.get("source"))
        name = A.parse(source)["name"]
        replacing = name if name in words else None
        tests = args.get("tests")
        if tests is None:
            tests = words[name]["tests"] if replacing else []
        report = []
        word, _ = A.build(source, tests, memory._records_by_id, words, allow=options["allow"],
                          reserved=set(options["reserved"]) | set(memory.action_tool_catalog()),
                          replacing=replacing, catalog=space, report=report)
    except (ValueError, TypeError, KeyError, RecursionError) as exc:
        return {"ok": False, "error": str(exc)[:800]}
    return {"ok": True, "would": "revise" if replacing else "define", "name": word["name"],
            "params": word["params"], "uses": word["uses"], "evidence": word["evidence"], "results": report,
            **({"broken_dependents": word["broken_dependents"]} if word.get("broken_dependents") else {})}


def _index_word_names(args):
    names = args.get("action_words") or []
    if not (isinstance(names, list) and len(names) <= 64 and all(isinstance(n, str) for n in names)):
        raise MemoryError("action_words must be a list of at most 64 tool names")
    return names


def _dream_actions(args):
    allow = args.get("action_allow")
    if allow is not None and not (isinstance(allow, list) and all(isinstance(n, str) for n in allow)):
        raise MemoryError("action_allow must be a list of tool names")
    reserved = args.get("tools", [])
    if not (isinstance(reserved, list) and all(isinstance(n, str) for n in reserved)):
        raise MemoryError("tools must be a list of tool names")
    return {"author": "dream", "allow": allow, "reserved": reserved}


def _serve(memory, record, *, context, image_bytes, image_max_edge, actions=False, daydream=False,
           session_label=None, peer=False, personal_path=None):
    def reply(request_id, **fields):
        print(json.dumps({"id": request_id, **fields}), flush=True)

    resize = None
    if not 0 <= image_bytes <= MAX_IMAGE_BYTES or not 0 <= image_max_edge <= 4096:
        raise MemoryError(f"image byte cap must be 0..{MAX_IMAGE_BYTES} and max edge must be 0..4096")
    if image_bytes and image_max_edge:
        try:
            from PIL import Image
        except ImportError as exc:
            raise MemoryError("SOMNI_IMAGE_MAX_EDGE requires Pillow in SOMNI_PYTHON") from exc
        resize = (Image, image_max_edge)
    viewed = set()
    shown = _Shown() if (record or daydream) and os.environ.get("SOMNI_TRACE_SHOWN") == "1" else None
    if daydream:
        # A daydream backend takes no lease: the live session keeps recording. It reads up to the head
        # it saw at start and may write only its dream pass, under the store lock, bound to that head.
        memory = SomniMemory(memory.workspace, memory.subject_id, scheduled_verification=True)
        memory.load()
        head = memory.state["transcript_count"]
        if not head:
            raise MemoryError("nothing to daydream about: the transcript is empty")
        # Facing a backlog, a daydream reviews its oldest records first: the next one continues from there.
        head = min(head, (memory.dreams[-1]["transcript_count"] if memory.dreams else 0) + DEFAULT_DREAM_RECORDS)
        reply(0, result={"writable": True, "daydream_head": head})
        while line := sys.stdin.buffer.readline(MAX_BACKEND_REQUEST + 1):
            if len(line) > MAX_BACKEND_REQUEST:
                raise MemoryError("Somni backend request exceeds byte limit")
            request_id = None
            try:
                request = json.loads(line)
                request_id = request["id"]
                result = _handle_request(memory, request["method"], request["args"], writable=True, context=context,
                                         image_bytes=image_bytes, resize=resize, viewed=viewed, actions=actions,
                                         daydream=head, shown=shown)
                if shown:
                    shown.see(request["method"], result)
                reply(request_id, result=result)
            except (ValueError, OSError, KeyError, TypeError, RecursionError, OverflowError) as exc:
                category = _fault(exc)
                reply(request_id, error=str(exc) if isinstance(exc, SomniError) else f"{type(exc).__name__}: {exc}",
                      **({"category": category} if category else {}))
        return
    personal = _open_personal(personal_path, scheduled_verification=True) if personal_path else None
    lease = _Lease(memory)
    slot = _SessionSlot(memory, session_label) if record else None
    try:
        owner = lease.acquire()
        if owner and (not os.path.lexists(memory.store) or _seeded_only(memory.store)):
            SomniMemory.create(memory.workspace, memory.subject_id, "pi", "session")
        memory = SomniMemory(memory.workspace, memory.subject_id, scheduled_verification=True)
        synced = None
        if owner and record and actions:
            memory.load()
            if memory.state["phase"] == "closed":
                try:
                    synced = memory.sync_action_files()
                    synced = synced and {**_dream_summary(synced), "author": "human"}
                except (ValueError, OSError) as exc:
                    synced = {"error": str(exc)[:600]}
        if owner and record:
            memory.set_phase("open", allow_same=True)
        else:
            memory.load()
        base_context = context

        def role():
            """This session's part: owner, or (when another session owns recording) a peer or a contributor whose
            records are tagged with its session, so dreams can tell them apart."""
            nonlocal context
            joined = bool(record and not owner)
            is_peer = joined and peer
            if joined:
                tag = f"{'session' if peer else 'contributor'}:{session_label}" if session_label else \
                    ("session" if peer else "contributor")
                context = _record_context(base_context.get("run_label"), [*base_context.get("tags", []), tag][-8:])
            else:
                context = base_context
            return {"writable": owner, **({"contributor": True} if joined else {}), **({"peer": True} if is_peer else {}),
                    **({"others": slot.others()} if slot else {}), **({"personal": True} if personal else {})}

        result = role()
        reply(0, result={**result, **({"action_sync": synced} if synced else {})})
        while line := sys.stdin.buffer.readline(MAX_BACKEND_REQUEST + 1):
            if len(line) > MAX_BACKEND_REQUEST:
                raise MemoryError("Somni backend request exceeds byte limit")
            request_id = None
            try:
                request = json.loads(line)
                request_id = request["id"]
                if request["method"] == "role":
                    # Take over recording if its owner has gone: the phase it left open stays open for this session.
                    if record and not owner and lease.acquire():
                        owner = True
                        memory.set_phase("open", allow_same=True)
                    reply(request_id, result=role())
                    continue
                result = _handle_request(memory, request["method"], request["args"], writable=owner, context=context,
                                         image_bytes=image_bytes, resize=resize, viewed=viewed,
                                         actions=actions, contributor=bool(record and not owner),
                                         peer=bool(record and not owner and peer), personal=personal, shown=shown)
                if shown:
                    shown.see(request["method"], result)
                reply(request_id, result=result)
            except (ValueError, OSError, KeyError, TypeError, RecursionError, OverflowError) as exc:
                category = _fault(exc)
                reply(request_id, error=str(exc) if isinstance(exc, SomniError) else f"{type(exc).__name__}: {exc}",
                      **({"category": category} if category else {}))
    finally:
        # The last session out closes the phase. While others record, the owner leaves it open for them, and one of
        # them takes the lease over at its next turn.
        if record and slot is not None:
            if (owner or lease.acquire()) and slot.others() == 0:
                memory.set_phase("closed", allow_same=True)
            slot.close()
        lease.close()


def _personal_ids(text):
    return _LOCAL_ID.sub(lambda m: PERSONAL + m[1], text)


def _open_personal(path, *, scheduled_verification=False):
    """The personal store: one memory of the user shared by all their projects. It records no sessions itself;
    dreams copy into it the records its claims cite. A serving backend verifies its chains on a schedule, as it
    does the project's, instead of on every turn's index."""
    workspace = pathlib.Path(path).expanduser()
    workspace.mkdir(mode=0o700, parents=True, exist_ok=True)
    memory = SomniMemory(workspace, PERSONAL_SUBJECT)
    if not os.path.lexists(memory.store):
        SomniMemory.create(workspace, PERSONAL_SUBJECT, "personal", "personal")
    return SomniMemory(workspace, PERSONAL_SUBJECT, scheduled_verification=scheduled_verification)


def _layered_index(memory, personal, max_bytes, *, query="", words=None):
    """The project's index with a personal section after its header: personal standing preferences first, then the
    personal claims that best match the prompt, in up to a third of the space, named with p: IDs."""
    if personal is None:
        return memory.inject(max_bytes, query=query, words=words)
    section = ""
    budget = max_bytes // 3
    if budget >= 256 and any(c["state"] == "active" for c in personal.load().claims.values()):
        lines = personal.inject(budget, query=query, prefix=PERSONAL).splitlines(keepends=True)
        body = [line for line in lines if line.startswith(("- ", "How the user wants"))]
        if body:
            section = ("From the user's personal memory (shared by all their projects; IDs start with p:):\n"
                       + "".join(body))
            while section and len(section.encode("utf-8")) > budget:
                section = section[:section.rstrip("\n").rfind("\n") + 1]
    project = memory.inject(max_bytes - len(section.encode("utf-8")), query=query, words=words)
    if not section:
        return project
    lines = project.splitlines(keepends=True)
    head = 0
    while head < len(lines) and lines[head].startswith(("# Subject memory index", "Claims are interpretations", "Dates say")):
        head += 1
    return "".join(lines[:head]) + section + "".join(lines[head:])


def _personal_record(record):
    return {**{k: record[k] for k in ("source", "at", "text", "forgotten") if k in record},
            "id": PERSONAL + record["id"]}


def _personal_claim(claim):
    """Qualify references only. A literal ID in a quote must remain exactly as the user wrote it."""
    out = {**claim, "personal": True}
    for key in ("id", "until_ref", "replaces", "superseded_by"):
        if out.get(key):
            out[key] = PERSONAL + out[key]
    for key in ("links", "merged_from", "claims", "outcome_evidence", "refs"):
        if key in out:
            out[key] = [PERSONAL + ref for ref in out[key]]
    if "evidence" in out:
        out["evidence"] = [{**item, "ref": PERSONAL + item["ref"]} for item in out["evidence"]]
    if "history" in out:
        out["history"] = [_personal_claim(c) for c in out["history"]]
    return out


def _layered_recall(memory, personal, query, limit, scope):
    """Interleave independently ranked results. IDs are local to one store, even in a combined search."""
    if (scope not in ("both", "personal", "project") or not isinstance(query, str) or len(query) > 2000
            or type(limit) is not int or not 1 <= limit <= 50):
        raise MemoryError("recall needs text, a limit and scope project, personal or both")
    query = query.strip()
    if query.startswith("page:"):
        if scope == "personal":
            raise MemoryError("wiki pages belong to the project")
        slug = query[5:]
        page = memory.load().pages.get(slug)
        return [page] if page and slug not in memory.stale_pages() else []
    if query.startswith(PERSONAL):
        if scope == "project":
            raise MemoryError("a p: reference is personal")
        scope, query = "personal", _strip_personal(query)
    elif CLAIM_ID.fullmatch(query) and scope == "both":
        scope = "project"
    if scope == "personal" and personal is None:
        raise MemoryError("personal memory is off in this session")

    local, mine = [], []
    if scope != "personal":
        memory.load()
        if not CLAIM_ID.fullmatch(query):
            local = memory.recall_pages(query, limit)
        local += memory.recall(query, limit)
    if personal is not None and scope != "project":
        mine = [_personal_claim(c) for c in personal.load().recall(query, limit)]
    return [layer[i] for i in range(limit) for layer in (local, mine) if i < len(layer)][:limit]


def _whole(memory, refs):
    """Skipped records that may be dreamed again, while their text is whole."""
    return [ref for ref in _redreamed(memory, refs) if "forgotten" not in memory._records_by_id[ref]]


def _redreamed(memory, refs):
    known = memory.skips()
    if not isinstance(refs, list) or not all(isinstance(ref, str) and ref in known for ref in refs):
        raise MemoryError("redreamed lists records an earlier pass skipped")
    return refs


def _strip_personal(value):
    if isinstance(value, str):
        return value[len(PERSONAL):] if value.startswith(PERSONAL) else value
    if isinstance(value, list):
        return [_strip_personal(item) for item in value]
    return value


def _keen_module():
    _action_module()  # puts the package on sys.path
    from somni import keen
    return keen


def _keen_sync(memory, personal, strict=False):
    """Keen Mind's archive (somni/keen.py) catches up with the project's store and the personal one. Off unless enabled.
    Around a dream it never fails the dream (``strict`` False): the next sync catches up."""
    K = _keen_module()
    if not K.enabled():
        return None
    keep = int(_env_number("SOMNI_KEEN_MIND_KEEP_DAYS", 0, 0, 36500))
    out = {}
    for name, store in (("project", memory), ("personal", personal)):
        if store is None:
            continue
        try:
            out[name] = K.sync(store, keep_days=keep)
        except Exception as exc:  # noqa: BLE001 - an archive problem mustn't cost a night's dream
            if strict:
                raise
            out[name] = {"error": str(exc)[:300]}
    return out


def _keen_exact(memory, personal, args):
    """``somni_exact``: a record's original words (``ref``, ``around``), or a ranked search of the originals (``query``)."""
    K = _keen_module()
    if not K.enabled():
        raise MemoryError("Keen Mind is off (keen_mind.enabled)")
    ref = args.get("ref")
    if isinstance(ref, str) and ref.strip():
        ref = ref.strip()
        if ref.startswith(PERSONAL):
            if personal is None:
                raise MemoryError("personal memory is off in this session")
            return [{**r, "id": PERSONAL + r["id"]} for r in K.get(personal, ref[len(PERSONAL):], int(args.get("around") or 0))]
        return K.get(memory, ref, int(args.get("around") or 0))
    query, limit = args.get("query"), int(args.get("limit") or 8)
    filters = {key: args.get(key) for key in ("since", "until", "source") if isinstance(args.get(key), str) and args.get(key)}
    hits = K.search(memory, query, limit, **filters) if args.get("scope") != "personal" else []
    if personal is not None and args.get("scope") != "project":
        mine = [{**r, "id": PERSONAL + r["id"]} for r in K.search(personal, query, limit, **filters)]
        hits = [hit for pair in zip(hits, mine) for hit in pair] + hits[len(mine):] + mine[len(hits):]  # both rankings, taking turns
    return hits[:limit]


def _is_personal(op):
    if not isinstance(op, dict):
        return False
    targets = [op.get("claim_id"), *(op["claim_ids"] if isinstance(op.get("claim_ids"), list) else [])]
    return op.get("scope") == "personal" or any(isinstance(t, str) and t.startswith(PERSONAL) for t in targets)


def _refiles(op):
    """A personal fact that a session without personal memory keeps in the project instead, as 0.12 did: scope
    "personal" and no p: target. Changes to p: claims can't be applied there and are skipped."""
    if not isinstance(op, dict) or op.get("scope") != "personal":
        return False
    targets = [op.get("claim_id"), *(op["claim_ids"] if isinstance(op.get("claim_ids"), list) else [])]
    return not any(isinstance(t, str) and t.startswith(PERSONAL) for t in targets)


def _claim_question(memory, personal, operations, passed):
    """What the claim check asks about these operations. The trace graph is built once per store, and only when needed."""
    T, graphs = _trace_module(), {}

    def sources(store, claim_id):
        graph = graphs.get(id(store)) or graphs.setdefault(id(store), T.Graph(store, "likely"))
        return [row for row in T.sources(store, claim_id, "likely", graph=graph) if row["kind"] == "record"]

    return _claimcheck_module().question(memory, personal, operations, lambda store, text, n: store.rivals(text, n), sources, passed)


def _personal_operation(memory, personal, op, snapshot):
    """Check both namespaces before assigning any new personal IDs."""
    if op.get("op") not in ("add", "update", "correct", "retract", "promote", "merge"):
        raise MemoryError("only claims belong in personal memory")
    op = dict(op)
    for key in ("claim_id", "claim_ids", "links"):
        if key in op:
            ids = [op[key]] if key == "claim_id" else op[key]
            if not isinstance(ids, list) or any(not isinstance(i, str) or not i.startswith(PERSONAL) for i in ids):
                raise MemoryError("personal targets and links need p: IDs, never mix stores")
            op[key] = _strip_personal(op[key])
    if "evidence" in op:
        items = op["evidence"]
        if not isinstance(items, list) or not 1 <= len(items) <= 16:
            raise MemoryError("expected 1-16 personal evidence references")
        normalized, sources = {}, []
        for item in items:
            if not isinstance(item, dict) or not isinstance(item.get("ref"), str) or "image_sha256" in item:
                raise MemoryError("cite a text record for a personal fact")
            ref = item["ref"]
            mine = ref.startswith(PERSONAL)
            records = personal._records_by_id if mine else memory._records_by_id
            local = _strip_personal(ref)
            if local not in records or _is_erased(records[local]) or (not mine and snapshot is not None and records[local]["seq"] > snapshot):
                raise MemoryError(f"evidence reference {ref!r} missing or outside this pass")
            valid, = memory._validate_evidence([{**item, "ref": local}], records)
            # Match _validate_evidence: keep only the first quote per source before staging any excerpts.
            if ref not in normalized:
                normalized[ref] = {**valid, "ref": ref}
                sources.append(records[local])
            elif "quote" in valid:
                normalized[ref].setdefault("quote", valid["quote"])
        op["evidence"] = list(normalized.values())
        if op["op"] == "update" and isinstance(op.get("claim_id"), str) and (old := personal.claims.get(op["claim_id"])):
            # Import order can differ from event order when another project catches up on old sessions.
            prior = [personal._records_by_id[item["ref"]] for item in old["evidence"]]
            cutoff = max(r.get("at", "") for r in prior)

            def origin(record):
                return record["imported"]["sha256"] if "imported" in record else _record_hash(record)

            origins = {origin(r) for r in prior}
            if not any(r.get("at", "") >= cutoff and origin(r) not in origins for r in sources):
                raise MemoryError("a personal update needs new evidence dated at least as recently as the old fact")
    return op


def _personal_pass(memory, personal, operations, project, rejected, options):
    """Commit accepted excerpts and claims together under one personal-store lock."""
    checks, insisted = options.get("checks") or {}, options.get("insisted", ())
    with personal._locked():
        personal._load_locked()
        if personal.state["phase"] != "closed" or personal.state["dream_count"] >= personal._limit("max_dream_passes"):
            raise MemoryError("personal memory is open or at its dream pass limit")
        pending = {}
        for i, op in operations:
            try:
                op = _personal_operation(memory, personal, op, options.get("snapshot"))
                if i in checks and checks[i]["verdict"] != "full":
                    op["status"] = "uncertain"
                pending[i] = personal._mask_operation(op, insisted is True)
            except MemoryError as exc:
                rejected.append({"index": i, "reason": f"personal: {str(exc)[:290]}"})
        while pending:
            if rejected and (options.get("check") or not options.get("partial")):
                raise MemoryError("nothing committed: " + rejected[0]["reason"])
            mapped, copies, added, imports = personal._plan_excerpts(memory._records_by_id, str(memory.store), pending.values())
            skips = [{**op, "ref": copies[op["ref"]]} for _, op in project if isinstance(op, dict)
                     and op.get("op") == "skip" and isinstance(op.get("ref"), str) and op["ref"] in copies]
            ops = mapped + skips[:MAX_DREAM_OPERATIONS - len(mapped)]
            records = personal._records_by_id
            personal._records_by_id = {**records, **{r["id"]: r for r in added}}
            personal._image_downgrades = None
            try:
                prepared, next_claim, errors = personal._prepare_dream(ops, True, None, None)
            finally:
                personal._records_by_id = records
            indexes = list(pending)
            for error in errors:
                if error["index"] >= len(indexes):
                    raise MemoryError(error["reason"])
                i = indexes[error["index"]]
                rejected.append({"index": i, "reason": "personal: " + error["reason"]})
                del pending[i]
            if errors:
                continue  # rebuild without any words quoted only by rejected operations
            proposal = canonical({"schema": SCHEMA, "operations": ops}).encode()
            if len(proposal) > MAX_INPUT_BYTES:
                raise MemoryError("personal proposal exceeds byte limit")
            if options.get("dry"):
                return {}
            checked = {body["id"]: checks[i] for i, (op, body) in zip(indexes, prepared) if op == "add" and i in checks}
            allowed = True if insisted is True else {copies[r] for r in insisted if r in copies}
            keep = {body["id"] for op, body in prepared if op == "add" and
                    (allowed is True or any(item["ref"] in allowed for item in body["evidence"]))}
            forget = personal._plan_forgetting(prepared)
            personal._commit_dream(proposal, prepared, next_claim, [], merge=imports, checks=checked, insisted=keep,
                                   forgot={str(seq): sha(stub) for seq, stub in forget.items()})
            personal._load_locked(force=True)
            if forget:
                personal._write_forgotten(forget)
            if personal.pages or os.path.isdir(personal.store / VAULT_DIR):
                personal.write_vault()
            return personal.dreams[-1]


def _dream_layered(memory, personal, parsed, *, project_pass=True, defer_personal=False, **options):
    """Separate project documentation from personal facts. Only the project records a review of the session."""
    operations = parsed.get("operations") if isinstance(parsed, dict) else None
    if (not isinstance(operations, list) or len(operations) > MAX_DREAM_OPERATIONS
            or parsed.get("schema") != SCHEMA or set(parsed) != {"schema", "operations"}):
        return memory.dream(parsed, **options), None
    # Without personal memory (and no parent night to hand them to), personal facts are kept in the project.
    refile = personal is None and project_pass and not defer_personal
    project_ops, personal_ops = [], []
    for index, op in enumerate(operations):
        if not isinstance(op, dict):
            project_ops.append((index, op))
            continue
        mine = _is_personal(op) and not (refile and _refiles(op))
        if op.get("scope") not in (None, "personal", "project") or (_is_personal(op) and op.get("scope") == "project"):
            # Reject in the ordinary simulation so a final partial attempt can still save its valid neighbours.
            project_ops.append((index, op))
            continue
        op = {key: value for key, value in op.items() if key != "scope"}
        (personal_ops if mine else project_ops).append((index, op))
    if not personal_ops:
        return memory.dream({**parsed, "operations": [op for _, op in project_ops]}, **options), None
    checks = options.get("checks") or {}
    project_checks = {n: checks[i] for n, (i, _) in enumerate(project_ops) if i in checks}
    project = {"schema": SCHEMA, "operations": [op for _, op in project_ops]}
    if personal is None:
        if not project_pass:
            raise MemoryError("personal memory is off in this session")
        # A skipped personal operation is not a failed project validation. Keep the review boundary even
        # on an all-personal pass, but leave privacy skips eligible for a future re-dream.
        cited = {item["ref"] for _, op in personal_ops if isinstance(op.get("evidence"), list)
                 for item in op["evidence"] if isinstance(item, dict) and isinstance(item.get("ref"), str)}
        if options.get("redreamed"):
            options["redreamed"] = [ref for ref in options["redreamed"] if ref not in cited]
        deferred = set()
        if defer_personal and options.get("snapshot"):
            memory.load()
            deferred = {ref for ref in cited if (r := memory._records_by_id.get(ref)) and r["seq"] <= options["snapshot"]
                        and "forgotten" not in r and not _is_erased(r)}
        committed = memory.dream(project, **{**options, "checks": project_checks, "allow_empty": True,
                                             "personal_deferred": deferred, "personal_skipped": 0 if deferred else len(personal_ops)})
        rejected = [{"index": project_ops[r["index"]][0], "reason": r["reason"]}
                    for r in (committed or {}).get("rejected", [])]
        return committed, {"personal": None, "rejected": rejected}
    memory.load()
    if project_pass:
        try:
            memory.dream(project, **{**options, "allow_empty": True, "dry": True, "checks": project_checks})
        except MemoryError as exc:
            if options.get("check") or not str(exc).startswith("nothing committed"):
                raise
    rejected = []
    personal_pass = _personal_pass(memory, personal, personal_ops, project_ops, rejected, options)
    if rejected and (options.get("check") or not options.get("partial")):
        raise MemoryError("nothing committed: " + rejected[0]["reason"])
    if personal_pass is None and not project_ops:
        raise MemoryError(f"nothing committed: all {len(personal_ops)} personal operation(s) were rejected. "
                          + "; ".join(f"op {r['index']}: {r['reason']}" for r in rejected)[:1500])
    layered = {"personal": personal_pass}
    if not project_pass:  # a daytime personal note: the project's session is still open
        return None, {**layered, "rejected": rejected}
    if options.get("dry"):
        return None, {**layered, "rejected": rejected}
    options["checks"] = project_checks
    try:
        committed = memory.dream(project, **{**options, "allow_empty": True})
        rejected += [{"index": project_ops[r["index"]][0], "reason": r["reason"]} for r in committed.get("rejected", [])]
    except MemoryError as exc:
        if personal_pass is None or not str(exc).startswith("nothing committed"):
            raise
        # The personal operations stand. Commit an empty project pass so the records count as reviewed.
        rejected += [{"index": index, "reason": f"project: {str(exc)[:290]}"} for index, _ in project_ops]
        committed = memory.dream({"schema": 1, "operations": []}, **{**options, "allow_empty": True, "checks": None})
    return committed, {**layered, "rejected": sorted(rejected, key=lambda r: r["index"])}


def _validate_index_request(bound, query=""):
    if type(bound) is not int or not 256 <= bound <= MAX_INJECTION_BYTES:
        raise MemoryError(f"injection bound must be 256-{MAX_INJECTION_BYTES} bytes")
    if not isinstance(query, str):
        raise MemoryError("injection query must be text")


def _input_json(memory, value):
    if value == "-":
        data = sys.stdin.buffer.read(MAX_INPUT_BYTES + 1)
        if len(data) > MAX_INPUT_BYTES:
            raise MemoryError("stdin exceeds byte limit")
    else:
        relative = pathlib.PurePath(value)
        if relative.is_absolute() or ".." in relative.parts:
            raise MemoryError("input path must be relative and confined to the attempt workspace")
        path = memory.workspace.joinpath(*relative.parts)
        _no_symlink(path)
        try:
            path.relative_to(memory.workspace)
        except ValueError as exc:
            raise MemoryError("input path escapes attempt workspace") from exc
        data = _read_regular(path)
    try:
        return json.loads(data)
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise MemoryError(f"invalid JSON input: {exc}") from exc


def outcome_arguments(ap):
    text = ap.add_mutually_exclusive_group(required=True)
    text.add_argument("--text", help="what happened, in the reporter's words (- reads stdin)")
    text.add_argument("--text-file", help="read the text from a file")
    ap.add_argument("--verdict", choices=OUTCOME_VERDICTS, help="pass, fail or mixed")
    ap.add_argument("--by", help="who reported it: ci, grader, reviewer, user, ...")
    ap.add_argument("--run-label", help="the run it concerns (that run's SOMNI_RUN_LABEL)")
    ap.add_argument("--tag", action="append", default=[], help="a tag for the record (repeatable)")
    ap.add_argument("--image", action="append", default=[], help="an image of the end state (PNG, JPEG, WebP or GIF; repeatable)")
    ap.add_argument("--image-bytes", type=int, default=DEFAULT_IMAGE_BYTES, help=argparse.SUPPRESS)
    return ap


def record_outcome_from_args(memory, args):
    """`outcome` from the command line; returns the new record's ID."""
    if args.text_file is not None:
        text = pathlib.Path(args.text_file).read_text(encoding="utf-8")
    else:
        text = sys.stdin.read() if args.text == "-" else args.text
    images = []
    for path in args.image:
        data = pathlib.Path(path).read_bytes()
        if len(data) > MAX_IMAGE_INPUT:
            raise MemoryError(f"{path} is larger than {MAX_IMAGE_INPUT} bytes")
        mime = _image_type(data)
        if mime is None:
            raise MemoryError(f"{path} is not a PNG, JPEG, WebP or GIF image")
        images.append({"type": "image", "mimeType": mime, "data": base64.b64encode(data).decode("ascii")})
    ref = memory.record_outcome(text.strip(), by=args.by, verdict=args.verdict, run_label=args.run_label,
                                tags=args.tag or None, images=images, image_bytes=args.image_bytes)
    stored = memory._records_by_id[ref]
    if args.image and len(stored.get("images", [])) < len(args.image):
        print(f"somni: {len(args.image) - len(stored.get('images', []))} image(s) not stored (too large for the image cap)",
              file=sys.stderr)
    return ref


def parser():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--workspace", required=True)
    ap.add_argument("--subject-id", required=True)
    commands = ap.add_subparsers(dest="command", required=True)
    init = commands.add_parser("init"); init.add_argument("--lineage-id", required=True); init.add_argument("--attempt-id", required=True)
    commands.add_parser("session-open"); commands.add_parser("session-close")
    serve = commands.add_parser("serve", help=argparse.SUPPRESS)
    serve.add_argument("--actions", action="store_true")
    serve.add_argument("--daydream", action="store_true", help="read-only except for one live dream pass; no lease")
    serve.add_argument("--record", action="store_true")
    serve.add_argument("--run-label")
    serve.add_argument("--tags", default="[]")
    serve.add_argument("--session-label", help="tag for this session's records when another session owns recording")
    serve.add_argument("--personal", help="the personal store's workspace (one memory of the user for all projects)")
    serve.add_argument("--peer", action="store_true", help="when another session owns recording, record as the user's "
                       "own session (tag session:LABEL; may save notes) rather than as a contributor such as a sub-agent")
    serve.add_argument("--image-bytes", type=int, default=DEFAULT_IMAGE_BYTES)
    serve.add_argument("--image-max-edge", type=int, default=0)
    record = commands.add_parser("record"); record.add_argument("--source", choices=sorted(SOURCES - {"outcome"}), required=True); record.add_argument("--text", required=True)
    record.add_argument("--inject-max-bytes", type=int, help="emit the updated index instead of the record ID")
    record.add_argument("--run-label", default=os.environ.get("SOMNI_RUN_LABEL") or None,
                        help="the run this record belongs to (default: SOMNI_RUN_LABEL)")
    record.add_argument("--tag", action="append", default=[], help="a tag for the record (repeatable)")
    outcome_arguments(commands.add_parser("outcome", help="record an outcome from outside the agent"))
    note = commands.add_parser("note"); note.add_argument("--input", required=True, help="claim JSON relative to workspace, or - for stdin")
    dream = commands.add_parser("dream"); dream.add_argument("--input", required=True, help="proposal JSON relative to workspace, or - for stdin")
    search = commands.add_parser("search"); search.add_argument("query"); search.add_argument("--limit", type=int, default=20)
    inject = commands.add_parser("inject"); inject.add_argument("--max-bytes", type=int, default=DEFAULT_INJECTION_BYTES)
    inject.add_argument("--query", default="", help="rank the index for a prompt")
    commands.add_parser("report"); commands.add_parser("metrics")
    commands.add_parser("status").add_argument("--json", action="store_true", help="emit the machine-readable status")
    return ap


def main():
    args = parser().parse_args()
    try:
        if args.command == "init":
            memory = SomniMemory.create(args.workspace, args.subject_id, args.lineage_id, args.attempt_id)
            print(f"LAYERED_MEMORY_INITIALIZED store={memory.store}")
            return 0
        memory = SomniMemory(args.workspace, args.subject_id)
        if args.command == "serve":
            _serve(memory, args.record, context=_record_context(args.run_label, json.loads(args.tags)),
                   image_bytes=args.image_bytes, image_max_edge=args.image_max_edge,
                   actions=args.actions, daydream=args.daydream, session_label=args.session_label, peer=args.peer,
                   personal_path=args.personal)
        elif args.command == "session-open":
            memory.set_phase("open"); print("LAYERED_MEMORY_SESSION_OPEN")
        elif args.command == "session-close":
            memory.set_phase("closed"); print("LAYERED_MEMORY_SESSION_CLOSED")
        elif args.command == "record":
            bound = args.inject_max_bytes
            if bound is not None:
                _validate_index_request(bound)
            record = memory.record(args.source, args.text,
                                   context={"run_label": args.run_label, "tags": args.tag or None})
            if bound is None:
                print(record)
            else:
                sys.stdout.write(memory.inject(bound))
        elif args.command == "outcome":
            print(record_outcome_from_args(memory, args))
        elif args.command == "note":
            claim = _input_json(memory, args.input)
            if not isinstance(claim, dict) or set(claim) - {"text", "gist", "status", "evidence", "salience", "links",
                                                            "standing"}:
                raise MemoryError("note input has invalid fields")
            print(memory.add_note(claim.get("text"), claim.get("status"), claim.get("evidence"), claim.get("salience", 3),
                                  claim.get("links", []), gist=claim.get("gist"), standing=claim.get("standing", False)))
        elif args.command == "dream":
            record, _ = _dream_layered(memory, None, _input_json(memory, args.input))
            print(canonical(record))
        elif args.command == "search":
            print(json.dumps(memory.load().search(args.query, args.limit), ensure_ascii=False, indent=2, sort_keys=True))
        elif args.command == "inject":
            sys.stdout.write(memory.load().inject(args.max_bytes, query=args.query))
        elif args.command == "report":
            sys.stdout.write(memory.load().report())
        elif args.command == "metrics":
            print(json.dumps(memory.load().metrics(), indent=2, sort_keys=True))
        elif args.command == "status":
            print(json.dumps(memory.load().status(), ensure_ascii=False, sort_keys=True, indent=None if args.json else 2))
        return 0
    except (MemoryError, OSError, KeyError, json.JSONDecodeError) as exc:
        print(f"LAYERED_MEMORY_ERROR {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
