"""Canonical JSON, hashes and the salt each log entry carries."""

import hashlib
import json
import secrets

from .constants import ERASED_STUB, FORGOTTEN_PREFIX, SHA256
from .errors import SomniError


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
