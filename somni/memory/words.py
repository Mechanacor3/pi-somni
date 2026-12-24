"""Action words: their proposals, runs, files and place in the index."""

import json
import os
import re

from .constants import (
    ACTIONS_DIR, ACTION_TOOLS_FILE, MAX_ACTION_FILE_BYTES, MAX_ACTION_TOOLS, MAX_ACTION_TOOL_SCHEMA_BYTES,
    MAX_DREAM_OPERATIONS, SCHEMA, SOMNI_VERSION,
)
from .errors import SomniError
from .files import _no_symlink, _write_text_atomic
from .ranking import _bm25, _terms
from .siblings import _action_module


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


OLD_SOURCE = "older source of this word"


class Words:
    def _prepare_action(self, operation, words, actions, tonight=()):
        A = _action_module()
        kind = operation["op"]
        try:
            if kind == "retire_action":
                body = A.check_retire(operation, words)
                if actions.get("author") != "human":  # a human deleting the file needs no evidence
                    self._check_retire_evidence(body, words)
                del words[body["name"]]
                return {"op": "retire", **body}
            # The name is in the source; saying it as well, as retire_action does, is fine if it is the same one.
            needs = {"op", "source", "tests"} if kind == "define_action" else {"op", "source"}
            operation = {key: value for key, value in operation.items() if key != "salience"}  # claims have one; a word needs none
            extra = sorted(map(str, set(operation) - {"op", "source", "tests", "name"}))
            if extra or not needs <= set(operation):
                raise SomniError(("define_action needs exactly source and tests" if kind == "define_action" else
                                  "revise_action needs source and optionally tests")
                                 + (f"; leave out {', '.join(extra)}" if extra else ""))
            source = A.normalize(operation["source"])
            defined = A.parse(source)["name"] if "name" in operation or kind == "revise_action" else None
            if "name" in operation and operation["name"] != defined:
                raise SomniError(f"{kind} is named {operation['name']!r}, but its source defines {defined}")
            replacing = defined if kind == "revise_action" else None
            if replacing is not None and replacing not in words:
                raise SomniError(f"revise_action targets unknown action word {replacing}")
            tests = operation["tests"] if "tests" in operation else words[replacing]["tests"]
            report = []
            word, dropped = A.build(source, tests, self._records_by_id, words, allow=actions.get("allow"),
                                    reserved=set(actions.get("reserved", ())), replacing=replacing,
                                    lenient=actions.get("author") == "human",
                                    catalog=A.namespace(self.action_tool_catalog(), words), report=report)
            if actions.get("author") != "human":
                self.check_not_dropped(word, tonight)
                self.check_answers(word["name"], report)
        except (ValueError, TypeError, KeyError, RecursionError) as exc:
            raise SomniError(str(exc)[:600]) from exc
        words[word["name"]] = word
        return {"op": "define" if replacing is None else "revise", **word,
                **({"dropped_tests": dropped} if dropped else {})}

    def action_words(self):
        """The current lexicon: define/revise/retire events from every committed pass, in order."""
        return _action_module().fold(event for dream in self.dreams for event in dream.get("actions", ()))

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
        words, verdicts, same = self.action_words(), self.verdicts(), self._same_code(names)
        recent = {name: [] for name in names}
        for record in reversed(self.transcript[-scan:]):
            match = record.get("source") == "tool_result" and A.RECORD.match(record.get("text", ""))
            if not match or match[1] not in recent or len(recent[match[1]]) >= per_word:
                continue
            args, body, value = _word_result(record["text"], match)
            # Convention: a word returns a top-level boolean `confirmed` when a read-back proved its effect (or not).
            confirmed = value.get("confirmed") if isinstance(value, dict) else None
            stale = self._run_staleness(record, words.get(match[1]), same[match[1]])
            recent[match[1]].append({"ref": record["id"], "ok": record.get("tool_ok") is not False, "args": args,
                                     "result": body[:300], "confirmed": confirmed if isinstance(confirmed, bool) else None,
                                     **({"calls": record["calls"]} if record.get("calls") else {}),
                                     **({"judged": verdicts[record["id"]]} if record["id"] in verdicts else {}),
                                     **({"stale": stale} if stale else {})})
        return recent

    def word_verdicts(self, names):
        """{word: {"pass": n, "fail": n, "mixed": n}}: how outcomes judged the runs (sessions) that used each word's current
        code. A failed session doesn't prove that every word in it is bad; a word that only ever ran in failed ones
        deserves a look, however smoothly its calls went."""
        A = _action_module()
        verdicts, same, seen = self.verdicts(), self._same_code(names), {name: {} for name in names}
        for record in self.transcript:
            if record["id"] in verdicts and (match := A.RECORD.match(record.get("text", ""))) and match[1] in seen \
                    and isinstance(record.get("word"), dict) and record["word"].get("source") in same[match[1]]:
                judged = verdicts[record["id"]]
                seen[match[1]][judged["ref"]] = judged["verdict"]
        return {name: {verdict: list(by.values()).count(verdict) for verdict in ("pass", "fail", "mixed")}
                for name, by in seen.items() if by}

    def word_doubts(self):
        """{word: why its name and description may promise more than it does}, for words no judged session speaks for:
        those that ran only in sessions judged failed, under this name or as an exact copy, and those not used yet that
        were taken only from such sessions."""
        words, verdicts = self.action_words(), self.verdicts()
        if not words or not verdicts:
            return {}
        A = _action_module()
        does = {name: A.steps_of(word["source"]) for name, word in words.items()}
        code = {A.source_hash(source): A.steps_of(source) for source in
                {event["source"] for dream in self.dreams for event in dream.get("actions", ()) if event.get("source")}}
        judged = {}  # steps: {outcome: verdict}
        for ref, by in verdicts.items():
            stamp = self._records_by_id[ref].get("word")
            if isinstance(stamp, dict) and stamp.get("source") in code:
                judged.setdefault(code[stamp["source"]], {})[by["ref"]] = by["verdict"]
        out = {}
        for name, word in words.items():
            seen = list(judged.get(does[name], {}).values())
            taken = [verdicts.get(ref, {}).get("verdict") for ref in word.get("evidence", ())]
            if seen and set(seen) == {"fail"}:
                copies = [other for other in words if other != name and does[other] == does[name]]
                out[name] = (f"was used in {len(seen)} session{'s' * (len(seen) != 1)} judged failed and none that passed"
                             + (f" (counting {', '.join(copies)}, the same code)" if copies else ""))
            elif not seen and taken and set(taken) == {"fail"}:
                out[name] = "was taken from a session judged failed, and no session judged since has used it"
        return out

    def word_proof(self):
        """{what a word does (steps_of): the runs that show it works, oldest first}, for every version in the log: runs that
        confirmed their effect, or that a session judged passed used, and the live try a word was built from. A run in a
        session judged failed proves nothing, whatever it returned."""
        A, verdicts = _action_module(), self.verdicts()
        out, code = {}, {}
        for dream in self.dreams:
            for event in dream.get("actions", ()):
                if event.get("source"):
                    steps = code.setdefault(A.source_hash(event["source"]), A.steps_of(event["source"]))
                    if event.get("tried") and event.get("evidence"):
                        out.setdefault(steps, set()).add(event["evidence"][-1])
        for record in self.transcript if code else ():
            stamp, match = record.get("word"), A.RECORD.match(record.get("text", ""))
            if not match or not isinstance(stamp, dict) or stamp.get("source") not in code or record.get("tool_ok") is False:
                continue
            verdict = verdicts.get(record["id"], {}).get("verdict")
            _, _, value = _word_result(record["text"], match)
            confirmed = value.get("confirmed") if isinstance(value, dict) else None
            if verdict != "fail" and (confirmed is True or verdict == "pass" and confirmed is not False):
                out.setdefault(code[stamp["source"]], set()).add(record["id"])
        return {steps: sorted(refs) for steps, refs in out.items()}

    def proof_records(self):
        """The latest record that shows each current word works, and each earlier version of it: a night keeps these in full.
        Without them a word that proved itself would look like one that never did."""
        A = _action_module()
        words = self.action_words()
        if not words:
            return set()
        does = {A.steps_of(event["source"]) for dream in self.dreams for event in dream.get("actions", ())
                if event.get("source") and event["name"] in words}
        return {refs[-1] for steps, refs in self.word_proof().items() if steps in does}

    def dropped_words(self, tonight=()):
        """Words retired for failing, and those the user deleted, newest first: {name, description, reason, by_user, steps}.
        One whose steps are a current word again is left out. ``tonight``: this pass's word changes so far."""
        A = _action_module()
        current, out = {}, {}
        events = [(event, dream.get("author") == "human") for dream in self.dreams for event in dream.get("actions", ())]
        for event, human in [*events, *((event, False) for event in tonight)]:
            name = event["name"]
            if event["op"] != "retire":
                current[name] = event
            elif (word := current.pop(name, None)) and (human or event.get("runs")):
                steps = A.steps_of(word["source"])
                out.pop(steps, None)
                out[steps] = {"name": name, "description": word["description"], "reason": event["reason"], "by_user": human, "steps": steps}
        kept = {A.steps_of(word["source"]) for word in current.values()}
        return [word for steps, word in out.items() if steps not in kept][::-1]

    def check_not_dropped(self, word, tonight=()):
        """A dream can't bring back what was dropped for failing under a new name, unless a live try confirmed it now."""
        steps = _action_module().steps_of(word["source"])
        for old in self.dropped_words(tonight):
            if old["steps"] == steps and old["by_user"]:
                raise SomniError(f"{word['name']} does exactly what {old['name']} did, and the user deleted that one. Leave it out")
            if old["steps"] == steps and not word.get("tried"):
                raise SomniError(f"{word['name']} does exactly what {old['name']} did, which was dropped: {old['reason'][:200]} Find steps "
                                 "that do have the effect, or save what is known about it as a claim")

    def told_then(self, refs):
        """What the user was told in the turn that made these calls: the agent's last words before the next prompt, or None."""
        if not refs or refs[-1] not in self._records_by_id:
            return None
        last, said = self._records_by_id[refs[-1]], None
        for record in self.transcript[last["seq"]:]:
            if record["source"] == "ordinary_observation" or record.get("run_label") != last.get("run_label"):
                break
            if record["source"] == "agent_output":
                said = record["text"].removeprefix("AGENT:").strip()
        return said

    def check_answers(self, name, report):
        """Refuse a word that gives other numbers than the user got. ``report``: what it returned for which records, from A.build.
        Only numbers it returns by name are compared, with those the user was told by the same name; one occurrence in which they
        all agree is enough, since the agent can have been wrong in another."""
        differs = None
        for row in report:
            told, result = self.told_then(row.get("refs")), row.get("returned")
            if not told or not isinstance(result, dict):
                continue
            same, other = 0, []
            for key, value in result.items():
                said = not isinstance(value, bool) and isinstance(value, (int, float)) and re.search(
                    rf"(?<!\w){re.escape(key)}(?!\w)[^\w\n]{{1,12}}(\d+(?:\.\d+)?)(?![\w.]*\d)", told, re.I)
                if said and float(said[1]) == float(value):
                    same += 1
                elif said:
                    other.append(f"{key}: {value} instead of {said[1]}")
            if same and not other:
                return
            if other:
                differs = differs or (row["refs"][0], other)
        if differs:
            raise SomniError(f"{name} gives another answer than the user got ({', '.join(differs[1][:4])}, in the turn of {differs[0]}). See what its "
                             "calls returned there: a line that isn't a match, say. If the user was told wrong, cite an occurrence where they weren't")

    def _same_code(self, names):
        """{word: the source digests that do what the word does now}: a new description or parameter name isn't a new word,
        so what is known about the old one still holds."""
        A = _action_module()
        words = self.action_words()
        out = {name: {A.source_hash(words[name]["source"])} if name in words else set() for name in names}
        for dream in self.dreams:
            for event in dream.get("actions", ()):
                name, source = event.get("name"), event.get("source")
                if name in out and name in words and source and A.same_steps(source, words[name]["source"]):
                    out[name].add(A.source_hash(source))
        return out

    @staticmethod
    def _run_staleness(record, word, same):
        """Why a word run no longer describes the current word on the current Somni, or None."""
        stamp = record.get("word")
        if not isinstance(stamp, dict):
            return "unstamped run (recorded before runs carried versions)"
        if word is not None and stamp.get("source") not in same:
            return OLD_SOURCE
        if stamp.get("somni") != SOMNI_VERSION:
            return f"older Somni ({stamp.get('somni')})"
        return None

    def _runs_of_same_steps(self, name, word):
        """{ref: run} of the word and of every word, kept or retired, that does exactly the same under another name."""
        A = _action_module()
        runs = {run["ref"]: run for run in self.word_runs([name], per_word=64, scan=len(self.transcript))[name]}
        copies = {(event["name"], A.source_hash(event["source"])) for dream in self.dreams for event in dream.get("actions", ())
                  if event.get("source") and event["name"] != name and A.same_steps(event["source"], word["source"])}
        found = self.word_runs(sorted({copy for copy, _ in copies}), per_word=64, scan=len(self.transcript)) if copies else {}
        for copy, theirs in found.items():
            for run in theirs:
                record = self._records_by_id[run["ref"]]
                if (copy, (record.get("word") or {}).get("source")) in copies:
                    stale = self._run_staleness(record, None, ())
                    runs[run["ref"]] = {**{k: v for k, v in run.items() if k != "stale"}, **({"stale": stale} if stale else {})}
        return runs

    def _check_retire_evidence(self, body, words):
        """A dream may retire a word for failing only on failures of its current source on the current Somni, and one that
        proved itself only for failures since then, or because another word that proved itself covers it."""
        A, word = _action_module(), words[body["name"]]
        name, runs = body["name"], self._runs_of_same_steps(body["name"], word)
        failing = {ref: run for ref, run in runs.items() if not run["ok"] or run["confirmed"] is False
                   or run.get("judged", {}).get("verdict") == "fail"}
        current = {ref for ref, run in failing.items() if "stale" not in run}
        cited = set()
        for ref in body.get("runs", []):
            # Citing the outcome that says it failed is citing the runs that outcome judged.
            judged = {run for run, about in runs.items() if about.get("judged", {}).get("ref") == ref}
            if ref not in runs and not judged:
                raise SomniError(f"{ref} is not a recorded run of {name}. " + (
                    f"Its failing runs are {', '.join(sorted(current)[-8:])}: cite those, or leave runs out" if current else
                    "It has no failing run of its current source: leave runs out to retire it as redundant"))
            cited |= judged or {ref}
        if cited:
            if not current & cited:
                why = "; ".join(f"{ref}: {runs[ref].get('stale') or 'nothing says it failed'}" for ref in sorted(cited))
                raise SomniError(f"retire_action for {name} cites no failing run of its current source on the current "
                                  f"Somni ({why}). Those failures may be fixed already: revise the word, or keep it")
            body["runs"] = sorted(cited)[-8:]
        elif failing and not current:
            raise SomniError(f"{name}'s failed runs ({', '.join(sorted(failing))}) are all from older code "
                              f"({runs[min(failing)].get('stale')}). Those failures may be fixed already: revise the word, "
                              "keep it, or cite a failing run of the current version")
        if not cited and current:
            body["runs"] = sorted(current)[-8:]
        proof = self.word_proof()
        if not (worked := proof.get(A.steps_of(word["source"]))):
            return
        if body.get("runs"):
            if max(body["runs"]) < worked[-1]:
                raise SomniError(f"{name} has worked since those failures ({worked[-1]}). Keep it; revise it if you know what made it fail")
            return
        proven = [other for other, w in words.items() if other != name and proof.get(A.steps_of(w["source"]))]
        if not any(re.search(rf"\b{re.escape(other)}\b", body["reason"]) for other in proven):
            raise SomniError(f"{name} is known to work ({worked[-1]}), so it can go only when another word that is known to work does its job. "
                             + (f"Name that word in reason; these have worked: {', '.join(proven[:8])}" if proven else
                                "None of the others has worked yet, so keep it"))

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
        """What a dream needs to write or repair words: each word's tests, links, and recent runs, whether it is known to work,
        and otherwise its last version that is."""
        A = _action_module()
        words = self.action_words()
        recent, judged = self.word_runs(words, per_word=runs, scan=scan), self.word_verdicts(words)
        proof = self.word_proof() if words else {}
        worked = {}
        for dream in self.dreams:
            for event in dream.get("actions", ()):
                if event.get("source") and (refs := proof.get(A.steps_of(event["source"]))):
                    worked[event["name"]] = {"source": event["source"], "refs": refs[-3:]}
        out = {}
        for name, word in words.items():
            uses, used_by = A.dependencies(name, words)
            out[name] = {"tests": word["tests"], "selftests": word.get("selftests", []), "uses_words": uses,
                         "used_by": used_by, "runs": recent[name], **({"judged": judged[name]} if name in judged else {})}
            if refs := proof.get(A.steps_of(word["source"])):
                out[name]["proof"] = refs[-3:]
            elif name in worked:
                out[name]["worked_before"] = worked[name]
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
                raise SomniError(f"{path.name} must be a regular file of at most {MAX_ACTION_FILE_BYTES} bytes")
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
        names = [w["name"] for w in words]
        runs, judged = self.word_runs(names, per_word=10), self.word_verdicts(names)
        # Agents tend to use words only when told to, so the section opens with an instruction, and names the
        # words whose recent runs all succeeded (confirmed effects first). A call without an error isn't success: a word
        # that mostly says it had no effect, or that was only used in sessions judged failed, is never recommended.
        reliable = []
        for word in words:
            done = [run for run in runs[word["name"]] if run.get("stale") != OLD_SOURCE]
            confirmed, denied = (sum(run["confirmed"] is said for run in done) for said in (True, False))
            verdicts = judged.get(word["name"], {})
            if len(done) >= 2 and all(run["ok"] for run in done) and (confirmed > denied or not denied) \
                    and not (verdicts.get("fail") and not verdicts["pass"]):
                reliable.append((confirmed, len(done), word["name"],
                                 f"{confirmed}/{len(done)} confirmed" if confirmed else f"{len(done)}/{len(done)} without an error, effect not checked"))
        reliable.sort(reverse=True)
        best = "; most reliable: " + ", ".join(f"{name} ({score})" for _, _, name, score in reliable[:3]) if reliable else ""
        new = [w["name"] for w in words if w.get("tried") and not any(run.get("stale") != OLD_SOURCE for run in runs[w["name"]])]
        best += "; new, and confirmed when it was tried for real: " + ", ".join(new[:3]) if new else ""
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
                      + ("" if not failed else f" (latest {'ok' if done[0]['ok'] else 'failed'})")) if done else \
                "not used yet; confirmed its effect when it was tried for real" if word.get("tried") else "not run yet"
            if verdicts := judged.get(word["name"]):
                total = sum(verdicts.values())
                record += f"; {verdicts['pass']} of {total} judged session{'s' if total != 1 else ''} that used this version passed" + (
                    ", so check its effect yourself" if not verdicts["pass"] and verdicts["fail"] else "")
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
