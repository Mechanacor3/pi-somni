#!/usr/bin/env python3
"""Somni: bounded, agent-owned layered memory with offline "dreaming".

Follows the hierarchy in "The components of agent memory" (L. Martin, Anthropic
Engineering, 2026-11-06, https://www.anthropic.com/research/components-of-agent-memory).

Layers (all under `<workspace>/somni-v1/`):

  transcript.jsonl  canonical, hash-chained record of what the agent saw (observations,
                    tool results) and said (its own output). Old records fade to stubs
                    that keep the original's hash; `somni amnesia` erases on request.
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
`recall` and `recall_pages` retrieve full claims and pages. The store is stdlib-only.  It works
in its workspace and, when personal memory is on, in the personal one; the network is used
only if you set an embeddings endpoint.  A trusted adapter must append only text the agent
itself already saw or produced.

This file is the entry point: the command line, and the names other code imports.  The
memory itself is in somni/memory, one module per part.
"""

import pathlib
import sys

if __name__ == "__main__":
    # Run as a script, Python puts this folder on the path, where trace.py and config.py would hide other modules.
    _here = pathlib.Path(__file__).resolve().parent
    sys.path[:] = [entry for entry in sys.path if not entry or pathlib.Path(entry).resolve() != _here]
_root = str(pathlib.Path(__file__).resolve().parent.parent)
if _root not in sys.path:
    sys.path.insert(0, _root)

from somni.memory.errors import SomniError, _fault
from somni.memory.constants import (
    ACTIONS_DIR, AMNESIA_READY, DEFAULT_IMAGE_BYTES, ERASED_STUB, FAILURES_FILE, FORGOTTEN_PREFIX, IMAGE_SUFFIX,
    JOURNAL_RECORD_MIN, LOG_STATE, MAX_CLAIMS, MAX_DREAM_OPERATIONS, MAX_DREAM_PASSES, MAX_FAILURES_BYTES,
    MAX_IMAGE_INPUT, MAX_IMAGE_STORE_BYTES, MAX_JOURNAL_BYTES, MAX_LOG_BYTES, MAX_RECORD_BYTES, MAX_RECORD_IMAGES,
    MAX_STANDING, PERSONAL, PERSONAL_SUBJECT, SCHEMA, SEGMENTED_LOGS, SEGMENT_BYTES, SEGMENT_DIR, SHA256,
    SOMNI_VERSION, SOURCES, STORE_DIR, VAULT_DIR, VERIFY_AFTER_ACCESSES, VERIFY_AFTER_SECONDS, WIKILINK,
    ZERO_HASH, _ref_number,
)
from somni.memory.hashing import (
    _entry_identity, _is_erased, _record_hash, _salt, _without_salt, canonical, sha,
)
from somni.memory.clock import (
    FORGET_KEEP_RECORDS, FORGET_PER_PASS, _activation, _check_day, _env_number, _local_day, _now, _parse_time,
    _stamp, _strength_level, _today,
)
from somni.memory.siblings import _action_module, _embed_module
from somni.memory.files import (
    _append, _append_encoded, _atomic_json, _encode_log_record, _lock_file, _no_symlink, _read_json, _read_log,
    _read_regular, _sync_directory, _write_bytes_durable, _write_text_atomic,
)
from somni.memory.evidence import _loads_closed, _locate_quote, _resolve_digest, _strip_personal
from somni.memory.ranking import _STOP, _bm25, _page_excerpt, _stem, _terms, search_text
from somni.memory.storage import _safe_id, _validate_limits
from somni.memory.images import _image_bytes, _image_type
from somni.memory.transcript import _clip_record, _record_context
from somni.memory.words import _word_result
from somni.memory.dreams import _dream_summary
from somni.memory.recall import _validate_index_request
from somni.memory.memory import SomniMemory
from somni.memory.sessions import _Lease, _SessionSlot
from somni.memory.recent import DAYDREAM_OVERLAP, _recent
from somni.memory.personal import _dream_layered, _layered_index, _open_personal, _personal_ids
from somni.memory.requests import _action_try, _handle_request
from somni.memory.backend import _Shown
from somni.memory.cli import _input_json, main, outcome_arguments, parser, record_outcome_from_args

LayeredMemory = SomniMemory  # backwards-compatible names
MemoryError = SomniError


if __name__ == "__main__":
    raise SystemExit(main())
