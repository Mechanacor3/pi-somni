# Dreams and the wiki

## Dreams

Run `/somni-dream [focus]` to consolidate recent transcript into claims. Somni closes the recording session, asks the
model for one pass, and reopens recording when the pass settles. While the dream has attempts left, a pass with an
invalid operation (for example, a quote that does not match) commits nothing and comes back with every reason, so the
dream can fix it and resubmit the whole pass. The last attempt commits what is valid and lists the rejected operations
in the pass record. This includes an unknown scope or a project change targeting a personal `p:` claim.
A quote of formatted tool output (a file read's line numbers, markdown emphasis, wrapped lines,
curly quotes) still matches when it appears once in its record, and is kept as the record spells it.

With personal memory off, dreams and daydreams use the usual project privacy rules. A fact
the dream marks as personal is kept in the project memory, the only one there is. Changes to
personal claims (`p:` IDs) can't be applied there; Somni skips them and reports how many.

A pass takes up to 128 operations. It adds, corrects, updates, retracts, merges or promotes claims, and is bound to the
transcript head it reviewed. A correction says a claim was wrong; an update says the world changed since it was true,
and keeps it as history (see [Memory over time](memory-over-time.md)). Claim history is never deleted: corrections,
updates and retractions keep their lineage. After a night dream, transcript records older than
`memory.forget_after_days` keep only a stub.

- **Gists.** Dreams can supply an optional one-line `gist` of up to 160 UTF-8 bytes when they add, correct, or merge a
  claim. `somni_note` also accepts a gist. The index uses the gist; `somni_recall` returns the full claim text. All
  readers of a store that contains gists need a Somni version that supports them.
- **Salience.** Dream guidance reserves salience 5 for up to two broadly useful claims per pass and uses 3 for an
  ordinary reusable lesson.
- **Evidence.** Each citation names a transcript record and, for a verified claim, the exact `quote` or the stored image
  (`image_sha256`) that shows it.
- **Facts in pieces.** A name one day and that person's new job the next, a month and later the exact day: dreams are
  asked to keep one claim with every piece, not fragments.
- **Hunches.** An `uncertain` claim can be a guess worth keeping. Dreams are asked to word it as a guess, say what it
  rests on, and add hints from independent sources as they turn up. The same source repeated adds nothing.
- **Images.** With a vision-capable model, Somni attaches up to four recent images within a 1 MiB total budget. The
  dream can open older images with `somni_image` and cite one using `{"ref":"t000042","image_sha256":"<digest>"}`,
  after receiving it as an attachment or through the tool. Use `uncertain` for interpretations the evidence does not
  settle.
- **Merges.** A `merge` operation synthesizes active claims into one new claim. Somni sorts their IDs, inherits their
  evidence, and hashes the parent fingerprints together with the combined text and status. Parent order and salience
  changes leave the digest stable. The claim log and rendered vault show the parent IDs and the provenance digest.

### The claim check

An exact quote proves that a record says something, not that it says everything the claim does. "The review moved to
Friday" is a real quote, but it doesn't support "the review is on Friday at 10". So before a pass saves claims as
verified, Somni makes one more model call, with your session's model. It sees each of those claims beside the records it
cites, and none of the dream's own reasoning. It also sees up to two current memories on the same subject, with what each of them rests
on, so that an old file copied twice doesn't outvote what you said.

Records count together: a month said one week and the day said the next support "23 July". So does a verified memory that
the claim replaces. For each claim the checker first names the part that is hardest to find and what gives it, and only then
decides. A partial verdict stays partial even if the checker paraphrases the doubtful part. If the checker
answers twice for one claim, Somni marks that claim `not_checked`. Other claims keep their own verdicts.

| Verdict | Meaning | What happens |
|---|---|---|
| `full` | The records support all of it | Saved as verified |
| `partial` | They support part of it | Saved as uncertain, with the reason |
| `conflicting` | A record or a current memory disagrees | Saved as uncertain, with the reason |
| `not_checked` | The checker was unavailable, failed twice or gave no single answer for this claim | Saved as uncertain |

The next `/somni-dream` sees what was doubted and why, and can settle it. Nothing is lost in between. `claims.md` in the vault shows the verdict and
the reason. Claims a dream itself calls uncertain aren't checked, and a pass without verified claims makes no extra
call. The checker is a model too, so it can be wrong in both directions: now and then it marks
a correctly joined fact as uncertain. `dreams.check_claims: off` turns it off.

### A backlog

A pass reviews up to `dreams.records` (120) transcript records. When more than that have piled up since the last
pass (a long day, a week without dreaming), `/somni-dream` works through them oldest first. Each pass reviews the
next part, with a few earlier records for context, and is bound to the end of that part, so the next pass starts
there. The first passes are told that newer records wait, so they learn what held at the time and leave changes to
later passes. One `/somni-dream` runs up to `dreams.max_passes` (4) passes. If records still wait after that, it says
how many, and the next `/somni-dream` continues. A daydream facing a backlog likewise reviews its oldest part, and a
catch-up daydream starts the next one when it is done. `status --json` reports `undreamed`, the records no pass has
reviewed.

### Budgets

Offline dream and wiki turns allow 16 Somni evidence reads, 16 viewed images and three submission attempts by default
(`SOMNI_DREAM_MAX_READS`, `SOMNI_DREAM_MAX_IMAGES`, `SOMNI_DREAM_MAX_SUBMISSIONS`), with one committed pass. Every
Somni tool result in a dream ends with what is left, for example
`[dream budget left: images 9/16, reads 11/16, submissions 3/3]`. When a budget runs out, the message says what to do
next.

Arguments are forgiving. A `somni_search` or `somni_recall` `limit` outside its range is clamped, and the result says
so. An `image_sha256` may be a unique prefix of at least six hex characters, and a digest that doesn't belong to the
cited record gets back the digests that record does have.

A submission whose operations are all rejected commits nothing, lists each operation's reason, and says how many
attempts are left. So does one with some valid operations, until the last attempt, which commits those and lists the
rest, and saves a verified claim as `uncertain` when only the form of its evidence is wrong (no quote, or a picture that wasn't viewed). With `SOMNI_LENIENT_IMAGE_EVIDENCE=1`, a citation whose image is wrong or wasn't viewed keeps its `{ref}`. A verified claim
left without a quote or image becomes uncertain, and the pass records each change in `image_downgrades`.

### Failed and interrupted dreams

A dream or wiki turn that commits nothing is logged in `somni-v1/dream-failures.jsonl` with its cause
(`provider_error`, `no_submission`, `all_rejected`, `invalid_submission`, `budget_exhausted`, `timeout` for a daydream
stopped by its time limit, or `other`), its kind (`dream`, `wiki`, `daydream`, `deepsleep` or `journal`), the run label
and the reads, submissions and images it used. `status --json` reports `dream_failures` as counts by cause, kind and
category, plus the latest entry.

When something broke, the entry also has a category, which says whose problem it is, and, when known, the stage it broke in
(`model`, `read`, `submit`, or `worker` for a daydream's own Pi):

| Category | What broke | What to do |
|---|---|---|
| `api_error` | The model provider: sign-in, a rate or usage limit, an outage | Wait, or check your account |
| `tool_error` | Something Somni needs: a file, the disk, Python, an answer that never came | Check the detail |
| `somni_bug` | Somni itself: an unexpected error, or a log that no longer matches its hashes | Please report it |
| `unknown` | Not clear | Check the detail |

A dream that was refused, gave up or used up its budget has no category: nothing broke, and its cause says what happened.

The log sits beside the hash-chained logs and is bounded at 1 MiB: past that, the oldest half is dropped and
the counts keep the total.

A dream's evidence reads (Somni tool results other than `somni_dream`) are kept in `somni-v1/dream-cache.json` until a
pass commits. The cache is keyed by the kind of turn, the transcript head and the pass count. If an attempt is cut off,
say by a provider error, a retry on the same records within `SOMNI_DREAM_CACHE_MINUTES` (default 60, measured from the
latest read; `0` disables) gets those results in its prompt under "Evidence from an interrupted attempt". The images it
viewed are attached again, so the retry needn't spend turns or read budget repeating them. A daydream's cache is keyed
to its snapshot.

## The wiki

Run `/somni-wiki [goal]` to gather claims that are not yet on a page into linked wiki pages. Every wiki pass is
steered by its goal. Pages cite claims inline (`[n000012]`) and link other pages with `[[slug]]`. Links can point
forward to pages created in the same pass and can form cycles, but every link must resolve when the pass ends,
including after any page drops. Set `SOMNI_PAGE_GUIDE` to replace the default wiki-writing guidance for your domain.

After every dream Somni renders the wiki as a **vault of markdown notes** in `somni-v1/vault/`. Each page is one note
with YAML frontmatter, *See also* and *Backlinks* sections, and an *Evidence* list. `index.md` is the map of content,
showing folders as a tree, and `claims.md` shows every claim with its transcript quotes and image links. A page slug may
be a folder path such as `fares/refunds` (at most three levels), rendered as `fares/refunds.md`. Dreams are asked to
group pages into a folder once a topic has several. Links render as relative markdown links
(`[Refunds](fares/refunds.md)`, `[n000004](../claims.md#n000004)`), so the folder works as a GitLab or GitHub wiki and
in Obsidian. `SOMNI_LINK_STYLE=wikilink` renders Obsidian `[[wikilinks]]` instead. Dreams write `[[slug]]` links either
way. The vault is a view; edits there are not read back. Stale pages remain visible in the vault for repair while
recall and the injected index skip them.

Days get their own notes too: see [the daily journal](journal.md).

## The injected index

Before each Pi turn, Somni injects a small memory index ranked against the current user prompt. Standing claims
(the user's lasting preferences; see [everyday use](everyday-use.md#preferences-that-always-apply)) come first, whatever
the prompt, in up to a third of the space; one that doesn't fit is ranked with the rest. It prioritizes exact
run labels and tags, then uses lexical similarity (BM25), salience, and the recency of the cited evidence. Pages get up
to half the available space, with an excerpt from the best matching page. A long page can contribute its procedure
section. Claim lines include evidence IDs and use a short gist when one is available. The index skips entries that
exceed the remaining space and is capped at 8 KiB. Use `store.py ... inject --query 'your prompt'` to preview it; Pi
uses up to the first 64 KiB of the prompt for ranking.

## Internals

Somni's Python backend (`somni/dream.py`, `somni/store.py`) implements claim consolidation, wiki building, promotion,
and gap filling. For trajectory imports, build recipes, and benchmark details, see [Evaluation](../EVALUATION.md).
