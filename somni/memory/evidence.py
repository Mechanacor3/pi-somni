"""Matching what a claim cites with what a record says: quotes and image digests."""

import json
import re

from .constants import EVIDENCE_KINDS, LINE_GUTTER, MIN_LOCATED_QUOTE, PERSONAL, QUOTE_CHARS, QUOTE_MARKUP
from .errors import SomniError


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
    escaped = json.dumps(quote, ensure_ascii=False)[1:-1]  # a value in a JSON result, quoted as it reads
    if escaped != quote and escaped in text:
        return escaped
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


def _check_evidence_kind(item):
    """Evidence may name its kind: a quote from the record's text, a stored image, or the record as a whole. What it
    names must be there. A quote or image that comes with another kind is checked all the same, so it isn't refused. The kind
    isn't stored: the fields already say it."""
    kind, ref = item["kind"], item["ref"]
    quote, image = item.get("quote") is not None, item.get("image_sha256") is not None
    if kind not in EVIDENCE_KINDS:
        raise SomniError(f"evidence kind {kind!r} for {ref} must be one of {', '.join(EVIDENCE_KINDS)}")
    if kind == "quote" and not quote:
        raise SomniError(f"evidence for {ref} is of kind quote but has none: copy the exact words from the record into "
                          '"quote", or, for an uncertain claim, cite the record alone')
    if kind == "image" and not image:
        raise SomniError(f"evidence for {ref} is of kind image but names none: put the image's digest in "
                          '"image_sha256", or, for an uncertain claim, cite the record alone')


MIN_DIGEST_PREFIX = 6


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
        raise SomniError(f"{ref} has no stored images (image_sha256 {shown} cannot be cited there)")
    if len(matches) > 1:
        raise SomniError(f"image_sha256 prefix {shown} matches several images on {ref}: {', '.join(matches)}")
    raise SomniError(f"{ref} has no image {shown}; its image_sha256 values are: {', '.join(images)}")


def _require_viewed_images(evidence, viewed):
    if viewed is not None and any("image_sha256" in item and (item["ref"], item["image_sha256"]) not in viewed
                                  for item in evidence):
        raise SomniError("view the cited image in this dream first with somni_image")


def _strip_personal(value):
    if isinstance(value, str):
        return value[len(PERSONAL):] if value.startswith(PERSONAL) else value
    if isinstance(value, list):
        return [_strip_personal(item) for item in value]
    return value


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
