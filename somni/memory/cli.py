"""The command line."""

import argparse
import base64
import json
import os
import pathlib
import sys

from .backend import _serve
from .constants import (
    DEFAULT_IMAGE_BYTES, DEFAULT_INJECTION_BYTES, MAX_IMAGE_INPUT, MAX_INPUT_BYTES, OUTCOME_VERDICTS, SOURCES,
)
from .errors import SomniError
from .files import _no_symlink, _read_regular
from .hashing import canonical
from .images import _image_type
from .memory import SomniMemory
from .personal import _dream_layered
from .recall import _validate_index_request
from .transcript import _record_context


def _input_json(memory, value):
    if value == "-":
        data = sys.stdin.buffer.read(MAX_INPUT_BYTES + 1)
        if len(data) > MAX_INPUT_BYTES:
            raise SomniError("stdin exceeds byte limit")
    else:
        relative = pathlib.PurePath(value)
        if relative.is_absolute() or ".." in relative.parts:
            raise SomniError("input path must be relative and confined to the attempt workspace")
        path = memory.workspace.joinpath(*relative.parts)
        _no_symlink(path)
        try:
            path.relative_to(memory.workspace)
        except ValueError as exc:
            raise SomniError("input path escapes attempt workspace") from exc
        data = _read_regular(path)
    try:
        return json.loads(data)
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise SomniError(f"invalid JSON input: {exc}") from exc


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
            raise SomniError(f"{path} is larger than {MAX_IMAGE_INPUT} bytes")
        mime = _image_type(data)
        if mime is None:
            raise SomniError(f"{path} is not a PNG, JPEG, WebP or GIF image")
        images.append({"type": "image", "mimeType": mime, "data": base64.b64encode(data).decode("ascii")})
    ref = memory.record_outcome(text.strip(), by=args.by, verdict=args.verdict, run_label=args.run_label,
                                tags=args.tag or None, images=images, image_bytes=args.image_bytes)
    stored = memory._records_by_id[ref]
    if args.image and len(stored.get("images", [])) < len(args.image):
        print(f"somni: {len(args.image) - len(stored.get('images', []))} image(s) not stored (too large for the image cap)",
              file=sys.stderr)
    return ref


def parser():
    ap = argparse.ArgumentParser(description='Somni: bounded, agent-owned layered memory with offline "dreaming".')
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
                raise SomniError("note input has invalid fields")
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
    except (SomniError, OSError, KeyError, json.JSONDecodeError) as exc:
        print(f"LAYERED_MEMORY_ERROR {exc}", file=sys.stderr)
        return 2
