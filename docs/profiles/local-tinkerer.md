# The local tinkerer

Nils runs everything on an old desktop under the stairs, with a small model and no subscription. Nils is made up; the
settings are real.

## Is this you?

- **Sounds like:** "I run it myself." "It's slow." "I don't want to burn through my plan."
- **Ask:** How large is the context window? Can the machine work overnight? Does the model see images?
- **Borrow:** the short prompts, for any small context window, and `journal.auto: off`, for anyone who counts model calls.

## A normal week

Evenings and weekends: a weather station, a home-made keyboard, scripts for the house. The model has a small context
window and answers at reading speed. No bill arrives, but every extra model call is a wait, and it takes the same graphics
card that Nils is using.

## How Nils uses Somni

- **Counts model calls.** A night is one call or more per pass, plus one to check its claims. Each background journal entry
  is another. Nils keeps what earns its wait and turns off the rest.
- **Dreams while the machine is idle.** `/somni-dream` when he goes to bed, in short passes that fit the context window.
- **Reads the vault instead of asking.** The wiki and `claims.md` are plain files and cost nothing to open.

## Settings

```yaml
# ~/.config/somni/somni.conf
index:
  bytes: 2048                  # the index is part of every prompt
recording:
  tool_result_bytes: 2048
  image_bytes: 0               # the model can't see pictures
dreams:
  records: 40                  # short passes that fit a small context window
  record_bytes: 800
  max_images: 0
  max_reads: 6
  check_claims: false          # saves a call per pass; see below
journal:
  auto: off                    # `/somni-journal` still writes a day when he wants one
```

Turning off the [claim check](../dreams.md#the-claim-check) has a price. A quote is still compared with its record, but nobody
checks that it supports the whole claim, and small models get that wrong more often. If you can spare one call a night,
turn this one back on first.

`daydreams.every_turns` and `daydreams.every_minutes` stay at 0. A daydream would compete with the session for the same card.
`dreams.max_passes` stays at 4, so a night reviews up to 160 records.

## What Nils would say about a change

- **Welcomes** anything done in Python instead of by a model, shorter prompts, and work that can wait until night.
- **Objects** to a new model call that is on by default, to longer instructions (they come out of a small context window),
  and to features that only a large model can follow.
- **Has to update** when prompts grow, since his budgets are set close to the limit, or when a new call needs switching off.
