# Tracing a memory (experimental)

Every memory rests on something: what you said, a file the agent read, an older memory. `somni trace` follows those links
both ways. It reads the store and changes nothing.

```sh
somni trace n000040                 # what does this memory rest on?
somni trace t000005 --affected      # I misquoted something there: which memories did it shape?
```

Find a message's ID with `somni_search`, or in the vault's `claims.md`, where each claim lists its evidence.

Each result shows the path that led to it, so you can judge it:

```text
t000005: 2 built on it

cited (1)
- n000011 [past, verified, rests all] The user travels on a Marenese passport.
    t000005 > n000011 (cites)

likely (1)
- n000035 [active, uncertain, rests none] The user's renewed Marenese passport has a new number.
    t000005 > n000011 > n000035 (updated)
```

## How far to look

`--width` sets how strong a link must be:

| Width | Follows |
|---|---|
| `cited` | What the store cites: a claim's evidence, the claims it merged, the claims a page cites, the records a journal entry or an action word's tests cite |
| `likely` (default) | Also the claim it replaced; the prompt and tool results of the turn a reply answers; and an older memory or record holding a name or number that nothing the claim cites holds |
| `possible` | Also everything in view: the records the dream reviewed, the session's earlier replies, and the memories the dreamer was shown |

The default trace, claim checks and `somni amnesia` skip building the full set of possible links between
dreams and older memories. Use `--width possible` when you need those links on a large store.

Use `likely` to find what to check. `possible` is for "could this have had any influence at all?", and usually names many
memories that only stood nearby.

`rests` says how much of what a claim cites is reached. `all`: nothing else supports it. `part`: it cites something else
too, which may or may not be enough by itself. `none`: it was reached only through links nobody cited.

## Recording what the model was shown

With `recording.shown` (`SOMNI_TRACE_SHOWN=1`), Somni also stores the IDs of the memories the agent was shown before each
reply, and those a dreamer had in view for each pass. A trace can then follow a wrong memory into what the agent said, and
into the memory made from that. Without it, `possible` has to assume a dream saw every older memory. It is off by default and
works from the moment you turn it on.

## Limits

- A trace finds links, not errors: a memory on the list may still be right.
- `likely` can miss a memory that reworded an older one, kept no name or number from it and doesn't cite it. `possible`
  covers that case.
- A record Somni has [forgotten](memory-over-time.md) keeps its place in the graph, but only its stub can be read.
- A [merge](containers.md) keeps claims and their evidence but drops the other store's recorded views.
