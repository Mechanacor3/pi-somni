"""The daily journal: notes about one day, from that day's whole transcript (see docs/journal.md)."""

import datetime as _dt
import os
import re

from .clock import _check_day, _local_day, _now, _stamp, _today
from .constants import (
    CLAIM_CITE, JOURNAL_DATE, JOURNAL_DAY_BYTES, JOURNAL_RECORD_MIN, MAX_JOURNAL_BYTES, MAX_JOURNAL_CLAIMS,
    PERSONAL_SUBJECT, RECORD_CITE, SCHEMA, VAULT_DIR, ZERO_HASH,
)
from .errors import SomniError
from .files import _encode_log_record
from .hashing import _is_erased, _salt, sha
from .transcript import _clip_record
from .wiki import _journal_note


class Journal:
    @staticmethod
    def _replay_journal(events, records):
        entries = {}
        for event in events:
            entry = event.get("entry") if event.get("op") == "entry" else None
            if not isinstance(entry, dict) or not JOURNAL_DATE.fullmatch(str(entry.get("date"))):
                raise SomniError("invalid journal event")
            if any(ref not in records for ref in entry.get("records", [])):
                raise SomniError("journal entry cites an unknown record")
            entries[entry["date"]] = entry
        return entries


    def records_of_day(self, day):
        return [r for r in self.transcript if _local_day(r.get("at")) == day and not _is_erased(r)]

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
            raise SomniError("journal day limit must be 1-366")
        with self._locked():
            self._load_locked()
            today, last = _today(), {}
            for record in self.transcript:
                day = _local_day(record.get("at"))  # undated before 0.7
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
            raise SomniError("a journal entry needs a body: notes about the day")
        if re.search(r"\bp:[nt]\d{6}\b", body):
            raise SomniError("a project journal cannot cite personal memory")
        body = self._mask(body.strip())
        if len(body.encode("utf-8")) > MAX_JOURNAL_BYTES:
            raise SomniError(f"a journal entry is at most {MAX_JOURNAL_BYTES} bytes")
        with self._locked():
            self._load_locked()
            if day > _today():
                raise SomniError(f"{day} hasn't happened yet (today is {_today()})")
            if self.journal.get(day, {}).get("reflection"):
                raise SomniError("a sourced entry cannot replace a personal reflection")
            records = {r["id"]: r for r in self.records_of_day(day)}
            if not records:
                raise SomniError(f"nothing was recorded on {day} (days are local time)")
            cited = list(dict.fromkeys(RECORD_CITE.findall(body)))
            if not cited:
                raise SomniError("cite the records each note comes from, as [t000123]; an entry must cite at least "
                                  "one record from its day")
            for ref in cited:
                if ref not in records:
                    other = self._records_by_id.get(ref)
                    raise SomniError(f"{ref} is from {_local_day(other['at'])}, not {day}" if other
                                      else f"{ref} is not a record in this memory")
            claims = list(dict.fromkeys(CLAIM_CITE.findall(body)))
            for ref in claims:
                if ref not in self.claims:
                    raise SomniError(f"{ref} is not a claim in this memory")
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
            raise SomniError("a reflection needs personal memory, a day through today and some text")
        with self._locked():
            self._load_locked()
            previous = self.journal.get(day)
            if previous and not previous.get("reflection"):
                raise SomniError("this personal day already has a sourced entry")
            body = ((previous["body"] + "\n\n") if previous else "") + self._mask(text.strip())
            if len(body.encode("utf-8")) > MAX_JOURNAL_BYTES:
                raise SomniError(f"a day's reflections can be at most {MAX_JOURNAL_BYTES} bytes")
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
