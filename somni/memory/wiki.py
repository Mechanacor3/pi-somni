"""Pages that gather what is known about one subject, and the readable vault."""

import datetime as _dt
import json
import os
import pathlib
import posixpath
import re

from .constants import (
    CLAIM_CITE, JOURNAL_DIR, MAX_PAGES, MAX_PAGE_BYTES, MAX_PAGE_DEPTH, PAGE_SLUG, RESERVED_PAGES, VAULT_DIR,
    WIKILINK,
)
from .errors import SomniError
from .files import _no_symlink, _write_text_atomic


def _journal_note(day):
    return f"{JOURNAL_DIR}/{day[:4]}/{day[5:7]}/{day[8:]}"


class Wiki:
    @classmethod
    def _replay_wiki(cls, events, claims):
        pages = {}
        for event in events:
            if event.get("op") == "page":
                page = event.get("page") or {}
                if not isinstance(page, dict) or not PAGE_SLUG.fullmatch(str(page.get("slug"))):
                    raise SomniError("invalid wiki page event")
                for ref in page.get("claims", []):
                    if ref not in claims:
                        raise SomniError("wiki page cites an unknown claim")
                pages[page["slug"]] = page
            elif event.get("op") == "drop_page":
                if event.get("slug") not in pages:
                    raise SomniError("wiki drop targets an unknown page")
                del pages[event["slug"]]
            else:
                raise SomniError("unknown wiki event")
        broken = next(cls._broken_wiki_links(pages), None)
        if broken:
            source, target = broken
            raise SomniError(f"wiki page {source!r} links to {target!r}, which does not exist")
        return pages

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
            raise SomniError("page operation needs slug, title, body, claims (and optional links)")
        slug, title, body = op["slug"], op["title"], op["body"]
        if not isinstance(slug, str) or not PAGE_SLUG.fullmatch(slug):
            raise SomniError(f"page slug must be lowercase-hyphenated segments ([a-z0-9][a-z0-9-]{{0,63}}), "
                              f"optionally a folder path such as topic/page, at most {MAX_PAGE_DEPTH} deep")
        if slug in RESERVED_PAGES:
            raise SomniError(f"page slug {slug!r} is reserved for the vault's own {slug}.md")
        if slug == JOURNAL_DIR or slug.startswith(JOURNAL_DIR + "/"):
            raise SomniError("the journal/ folder holds the daily journal; give the page another slug")
        if not isinstance(title, str) or not title.strip() or len(title) > 160:
            raise SomniError("page title must be 1-160 characters")
        if not isinstance(body, str) or not body.strip() or len(body.encode("utf-8")) > MAX_PAGE_BYTES:
            raise SomniError(f"page body must be 1-{MAX_PAGE_BYTES} bytes")
        if re.search(r"\bp:[nt]\d{6}\b", body):
            raise SomniError("a project page cannot cite personal memory")
        refs = op["claims"]
        if not isinstance(refs, list) or not all(isinstance(r, str) for r in refs):
            raise SomniError("page claims must be a list of claim ids")
        refs = list(dict.fromkeys(refs + CLAIM_CITE.findall(body)))  # inline [nXXXXXX] citations count too
        if len(refs) > 64:
            raise SomniError("a page may cite at most 64 claims")
        for ref in refs:
            if not isinstance(ref, str) or ref not in simulated_claims or simulated_claims[ref]["state"] != "active":
                raise SomniError(f"page cites {ref!r}, which is not an active claim")
        links = op.get("links", [])
        if not isinstance(links, list) or not all(isinstance(x, str) and PAGE_SLUG.fullmatch(x) for x in links):
            raise SomniError("page links must be a list of slugs")
        links = sorted(set(links) | {match[1] for match in WIKILINK.finditer(body)})
        if len(links) > 32:
            raise SomniError("a page may link to at most 32 other pages")
        if not refs and not links:
            raise SomniError("a page must cite at least one claim, or link other pages (a navigation page)")
        if slug not in simulated_pages and len(simulated_pages) >= MAX_PAGES:
            raise SomniError("page limit reached")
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
