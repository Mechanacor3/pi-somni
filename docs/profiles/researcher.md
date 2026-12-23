# The researcher

Idris is writing a book about lighthouse keepers and has read letters, logbooks and three hundred articles for it. Idris
is made up; the settings are real.

## Is this you?

- **Sounds like:** "Where did I read that?" "I need the exact words." "Two sources disagree."
- **Ask:** Is there an embeddings server on their computer, or would they rather do without? Do they keep notes in Obsidian?
- **Borrow:** Keen Mind, for anyone who asks for exact old details, and `recording.shown`, for anyone who must show where an answer came from.

## A normal week

Mornings are for reading: Pi opens a source, and the two of them talk about it. Afternoons are for writing. The
questions come weeks later and need exact answers. What were the keeper's words in the 1887 letter? Where did I read
that the lamp was moved? Which two sources disagree about the date?

## How Idris uses Somni

- **Asks for exact words.** [Keen Mind](../keen-mind.md) keeps the originals of records that Somni has forgotten, so a quote
  from March can still be read in full.
- **Searches by meaning.** The letters say "the light" and Idris types "lamp". A small
  [embeddings model](../everyday-use.md#search-by-meaning-optional) on the same computer finds both.
- **Traces claims back.** `somni trace n000214` shows [what a note rests on](../trace.md) before it goes into a chapter.
- **Keeps the wiki in Obsidian**, one page per keeper and per station, built with `/somni-wiki`.
- **Leaves disagreements open.** When two sources differ, a dream is asked to
  [keep both values](../memory-over-time.md#changed-or-wrong) and who said which.

## Settings

```yaml
# ~/.config/somni/somni.conf
keen_mind:
  enabled: true
search:
  embeddings_url: http://127.0.0.1:8091/v1/embeddings
  embeddings_query_prefix: "Represent this sentence for searching relevant passages: "    # for bge models
```

```yaml
# .pi/somni.conf
recording:
  tool_result_bytes: 8000      # more of each source is kept
  shown: true                  # trace can also follow a note into what was written from it
wiki:
  link_style: wikilink
  page_guide: >
    One page per person, place or question. Give every date and quotation with its source. Where sources
    disagree, list each version and who gives it. Never settle a disagreement without a source that does.
```

`memory.forget_after_days` stays at its default, since Keen Mind holds the originals. Somni records at most 8,000 bytes of
each tool result, and Keen Mind can't keep what was never recorded. Read a long source in parts, and keep the sources
themselves in files.

## What Idris would say about a change

- **Welcomes** better search, evidence that is easier to follow, and exact words that stay exact.
- **Objects** to summaries that replace sources, to dreams that tidy a disagreement away, and to a "verified" that means
  less than it did.
- **Has to update** when the vault's links or folders change, since the book's notes point into it, or when stored
  vectors have to be built again.
