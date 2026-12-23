# The robot learner

Unit 7 is an agent in a simulated depot. It sorts parcels, over and over, and is meant to get better at it. A script
starts it, scores it and tells it when to dream. No person is in the conversation. Unit 7 is made up; the settings are
real.

## Is this you?

- **Sounds like:** "It runs on its own." "I want to see whether it gets better." "Nobody is watching."
- **Ask:** Who decides whether a run went well, and can a script record that? Which tools may it practise with? Must runs be comparable?
- **Borrow:** outcomes, for anyone whose results are checked by something else, and `SOMNI_CONFIG`, for anything that must be repeatable.

## A normal week

Forty shifts, each one Pi run with the same prompt and a fresh depot. The shifts are long and full of screenshots. After
each one, the depot itself counts the parcels in the right cage. The question is always the same: is shift 40 better
than shift 1, and did memory make the difference?

## How Unit 7 uses Somni

- **[Outcomes](../outcomes.md) are the teacher.** The score comes from the depot, not from the agent. A "done" that scored 3
  out of 20 teaches the most.
- **Dreams every few shifts**, started by the script.
- **Daydreams within a shift**, because a shift outlasts Pi's context.
- **[Action words](../action-words.md) and deep sleep** turn a move it keeps repeating into one call, limited to the depot's own
  tools.
- **Never learns during a test.** The script freezes memory in a snapshot and tests on copies of it.

## Settings

One file, named by `SOMNI_CONFIG`, so nothing on the machine can change a run.

```yaml
# robot.conf
store:
  path: /data/unit7/memory
  subject: unit7
recording:
  image_max_edge: 768          # smaller screenshots (needs Pillow in the backend's Python)
  shown: true                  # `somni trace` can then follow a memory into what the agent did
dreams:
  max_images: 24
memory:
  decay: 0                     # rank by use: a depot that is paused for a week has not aged
  forget_after_days: 30        # pinned: a new default must not change a run halfway
daydreams:
  every_turns: 15
  fork: true                   # needs a saved session, so no --no-session
  max_reads: 8
actions:
  enabled: true
  tools: [look, grab, place]
deepsleep:
  tools: [look, grab, place]   # /somni-deepsleep may try these for real
```

The script, in outline:

```sh
export SOMNI_CONFIG=/data/unit7/robot.conf
SOMNI_RUN_LABEL=shift-12 pi -p "Sort the parcels."
somni outcome --run-label shift-12 --by depot --verdict fail --text "3 of 20 in the right cage"
pi -p "/somni-dream"                                  # every few shifts

# a test: a copy of memory that nothing is written to
somni snapshot --out /data/unit7/after-12.tar.gz
somni restore /data/unit7/after-12.tar.gz --store /tmp/test-1
SOMNI_WORKSPACE=/tmp/test-1 SOMNI_RECORD=0 pi -p "Sort the parcels."
```

Personal memory and the journal stay off: in scripted runs, `personal.path` and `journal.auto` are off unless you turn them
on. The agent doesn't read the journal, so it would only be for you. See [headless runs](../headless.md) and
[freezing memory](../containers.md#freezing-memory-for-an-evaluation).

## What Unit 7's keeper would say about a change

- **Welcomes** better lessons from failed runs, words that are used more often, and anything that can be measured.
- **Objects** to a changed default or prompt without a release note, since shift 41 can then no longer be compared with
  shift 40. Also to anything that waits for a person to answer.
- **Has to update** when a setting is renamed, when the command line or `status --json` changes, or when a default moves
  that isn't pinned above. Every one of these can mean starting the comparison again.
