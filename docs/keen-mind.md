# Keen Mind: exact recall (off by default)

Somni forgets on purpose. After `memory.forget_after_days` (30 by default), an old record shrinks to a stub: its start, any quotes
that memories cite, and a hash of the original. Dreams keep what mattered and let the rest go. Most of the time that's what
you want.

Sometimes you need the exact words back: the URL you pasted last month, a version number, the precise wording of an error.
Keen Mind keeps the original words of your records in an archive beside the store, so the agent can read a forgotten record
again in full. What Somni remembers and forgets stays the same.

## Turning it on

In your own `~/.config/somni/somni.conf`, or in the environment:

```text
keen_mind:
  enabled: true
  keep_days: 0      # 0 keeps originals until you erase them; 180 drops them after half a year
```

```sh
export SOMNI_KEEN_MIND=1
```

A project's `.pi/somni.conf` can't turn it on. Keeping more of what you said is your call, not a repository's.

When it's on, the agent gets one more tool, `somni_exact`, and one line in its memory index saying that forgotten records
can be read again.

## What it keeps

- **Records a night dream has reviewed.** The archive catches up at the start of each session and after each night dream.
  Records from today join after tonight's dream, long before Somni would forget them.
- **Records as Somni stored them.** Passwords and keys are masked per `privacy.secrets`, as they are in the store.
- **Not what dreams left out for privacy.** A message that a dream skipped as sensitive (see [privacy](privacy.md)) isn't
  archived. If you later let it in with a re-dream, it joins. If a later dream skips something already archived, it's dropped.
- **Images:** not yet. Somni keeps the images memories cite.

The archive is `keen-mind/archive.sqlite` next to each store's `somni-v1/` folder: one for the project, one for your
personal memory if it's on. Only you can read it (mode 600). Keep it out of Git as you would the store; `/somni-doctor` warns
if it isn't ignored.

## If the archive can't be used

The disk may be full, another process may hold the archive locked, or the file may be damaged. Your session goes on
recording. Nights go on dreaming but forget nothing until the archive works again, so no original is lost in between; the
dream's closing message and `/somni-doctor` say what is wrong. If the file is damaged, `somni keen erase` deletes it and the
next sync starts a new one. The originals of records Somni had already forgotten were only in the old one, so try a backup first.

## Asking for exact words

The agent uses `somni_exact` on its own when a detail matters. Two ways:

- **By ID.** A forgotten record in search results looks like `t000123 [forgotten …] USER: setup notes …`.
  `somni_exact` with `ref: t000123` returns the whole record, and `around: 2` adds the records either side.
  Use `p:t000123` for a record in personal memory.
- **By words.** `query: quickstart install` searches the original words of every archived record, ranked, and says which hits
  Somni has forgotten. Put a phrase in double quotes to match it exactly. `since`, `until` (YYYY-MM-DD) and `source` narrow it.

From a shell:

```sh
somni keen search "install-step-7"
somni keen get t000123 --around 1
somni keen stats                      # how many originals, how many Somni has forgotten
somni keen sync                       # catch up now instead of at the next session
```

Add `--personal` for personal memory, or `--store DIR` for another store.

## Erasing

- **`somni amnesia`** erases a record from the archive in the same command, before it reports success. The database keeps no
  write-ahead log, overwrites deleted rows, and is compacted afterwards, so the erased words don't linger in the file.
- **`keep_days`** drops originals older than that at the next sync.
- **Turning it off** stops new records from being archived, but leaves the archive in place, in case you turn it back on.
  `/somni-doctor` says when one is left over. `somni keen erase` deletes it (add `--personal` for personal memory's).
- A store copied or merged without its archive is fine: the next sync drops rows for records the store no longer holds and
  adds what's missing.

## Known limitations

- **Details mislabelled as private are lost.** Keen Mind never keeps what a dream left out for privacy, and dreams
  sometimes treat ordinary details that way (in testing: a server hostname, a vendor case number, an amount). Once old,
  those messages are erased and can't be read again. If you see "left out for privacy" on something that wasn't, allow it
  with [`privacy.keep`](privacy.md) or `/somni-redream` before it's erased.
- **Forgetting can come late.** After a very busy day (more than 120 messages) Somni catches up on the backlog first and
  forgets nothing that night. Until a record is forgotten, `somni_exact` simply returns it from the store.

## When to use it

Turn it on if you often ask "what was that exact …" about weeks-old work, or if you keep reference details in conversation
rather than in files. Leave it off if you'd rather old details fade: it keeps more of what you said, for longer.
