# The daily journal

Each project keeps one journal entry per day, written from that day's transcript. Claims and wiki pages hold what
lasts (rules, preferences, how things work). The journal records what you worked on and why,
what was decided, what failed, and what was left open, in the day’s own words and numbers.

Each entry is a markdown note in the vault at `somni-v1/vault/journal/yyyy/mm/dd.md`, and `index.md` lists the newest
days.

## One personal journal across projects

Keep one store per project. Give each journal a short name in your **own** `~/.config/somni/somni.conf`.
Use absolute paths or `~/` paths to project directories, or to store directories for custom setups.

```yaml
personal:
  path: ~/.somni
journal:
  projects:
    - garden=~/work/garden
    - shop=~/work/shop
```

Write each project's entry with `/somni-journal` or let background catch-up do it. Open `/somni-timeline yesterday`
in Pi for a private view. Edits in this view are discarded. Use `/somni-reflect` or `/somni-reflect yesterday` to
append your own words in the editor. Neither command needs a model call. The terminal can also show a date range.

```sh
somni journal yesterday
somni journal --days 7 --find launch
somni journal --project shop --days 14 --json
somni journal --note -       # type a personal reflection on stdin, then send EOF
somni journal --project personal
```

The date range ends on the selected day and covers 1 to 366 local calendar days. `--find` matches text inside
entries, ignoring case. Each section shows the latest saved version. A warning flags missing or stale entries.
For an unreadable project the command returns the available entries with a warning and exits with status 1.
The last day defaults to today. You can also give a date such as `2026-11-27`. Each day has a section per project.
The IDs in a section belong to that project. A rewrite or erasure shows up when you next open the view. Somni
reads the named journals in place and never merges their stores. With no list, it shows the current project's
journal alongside personal reflections. It doesn't search your disk for projects or add a project from its own config.

`--note` appends your words to a dated entry in the personal vault. These private reflections stay out of the
transcript, the fact index, project wikis and model prompts. The daily limit is 8192 UTF-8 bytes.
Reflections are plain text in the personal store and its Markdown vault. They follow `privacy.secrets` (mask by
default). Use stdin to avoid leaving the note in shell history. Anyone with access to these files or a personal
snapshot can read them. The terminal uses `~/.somni` for `auto`. Setting `personal.path: none` disables reflections.
Use `somni amnesia --personal journal:2026-11-27` to erase a day's reflections. To remember a fact across
projects, [save a personal note](everyday-use.md#your-personal-memory-across-projects) instead.

## Writing a project entry

```
/somni-journal              today so far
/somni-journal yesterday
/somni-journal 2026-11-27
```

A journal pass is one model call. It reads the day's whole transcript: every record from midnight to midnight in the
machine's time zone (`TZ`), up to about 384 KB (roughly 100k tokens). A longer day is clipped evenly, record by record,
and the model can read any record whole with `somni_search "t000123"`. It also sees the claims dreamed from that day,
and the day's existing entry, if any. It saves the entry with the `somni_journal` tool.

Running it again for the same day rewrites the entry whole, as a new version. Recording goes on during the pass: unlike
a dream, a journal pass doesn't close the session.

## What makes an entry acceptable

Each project entry needs evidence. Personal reflections are written by you and need no citations.

- Notes end with the records they come from, as `[t000123]`. An entry must cite at least one record.
- Every cited record must be from that day. Citing a record from another day, or one that isn't in this memory, is
  refused with the reason, and the model fixes the entry and submits again (up to `dreams.max_submissions`).
- A note may cite a claim as `[n000045]`; the claim must exist. In the vault it links to `claims.md`.
- Lines with no citation are allowed and counted. The tool reports them as `uncited_lines`.

Entries live in `somni-v1/journal.jsonl`, hash-chained like the rest of the store, so an edited entry is caught when
the store loads. The vault notes are a view; edits there are not read back.

## Catching up in the background

If Pi closes before a day's journal is written, the next session writes it. When a session that owns recording
starts, Somni looks at the most recent past days that have records (`journal.catch_up_days`, 3 by default). It writes
the oldest missing or stale entry in the background, then the next, one at a time. A day becomes stale if you
keep working after writing its entry. A session that runs past midnight checks
again after its next turn. Each catch-up is a cold Pi worker, like a [daydream](long-sessions.md#daydreams-experimental):
it uses `daydreams.model` and `daydreams.thinking` when set, and the session's model otherwise. A notice says when an
entry was written, or why it wasn't.

`journal.auto` (`SOMNI_JOURNAL`) controls this:

| Value | Background catch-up |
|---|---|
| `auto` (default) | In interactive Pi only |
| `on` | In every mode, including scripts and harnesses |
| `off` | Never; only `/somni-journal` writes entries |

Today is never caught up, since it isn't over. Run `/somni-journal` for that.

## How it fits with the rest

- **Forgetting.** After 30 days, raw records keep only a stub ([memory over time](memory-over-time.md)). Journal
  entries are never forgotten, so the day's notes outlast its raw transcript. The citations stay valid, since a
  forgotten record keeps its ID, its date and the hash of what it said.
- **Recall.** Use `somni journal --find` to search entries. The agent’s recall tool and injected index exclude them.
- **Snapshots** carry `journal.jsonl` with the rest of the store. `somni merge` doesn't merge journal entries.
- **Older versions.** Somni 0.9 and earlier ignore `journal.jsonl` and open the store as before.
