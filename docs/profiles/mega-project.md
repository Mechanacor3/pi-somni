# The mega-project

Mara has worked on one repository for fourteen months: a warehouse system with forty services, two databases nobody
fully understands, and a build that takes eleven minutes. Mara is made up; the settings are real.

## Is this you?

- **Sounds like:** "I live in one repo." "It's huge." "We decided that months ago, and nobody remembers why."
- **Ask:** Do sessions run long enough for Pi to compact its context? Is the model plan big enough for daydreams?
- **Borrow:** the larger index and `dreams.max_passes`, for anyone with very busy days.

## A normal week

Pi is open from nine to six, often in two or three terminals, with sub-agents reading code on the side. A busy day
leaves 400 or 500 records. The questions are about this project and how it got here. Why does the picking service retry
twice? Which migration broke staging in the spring? What did we decide about the label printer?

## How Mara uses Somni

- **Dreams every evening** with `/somni-dream`. A pass reviews 120 records, so Mara's night takes several passes, and
  old records are only forgotten once the [backlog](../dreams.md#a-backlog) is done.
- **Daydreams during the day.** Pi compacts its context a few times before lunch.
  [Daydreams](../long-sessions.md#daydreams-experimental) keep the morning's lessons for the afternoon.
- **Runs `/somni-wiki` on Fridays**, one subject at a time: `/somni-wiki the picking service`. New teammates read the vault.
- **Lets CI report back** with [`somni outcome`](../outcomes.md), so a dream sees when "done" wasn't.

## Settings

```yaml
# .pi/somni.conf
index:
  bytes: 8192                  # forty services compete for a place in the index
recording:
  tool_result_bytes: 8000      # build and test output is long
dreams:
  max_passes: 10               # one evening gets through a day of up to 1,200 records
daydreams:
  every_turns: 25
  fork: true                   # starts from the session's own context and prompt cache
memory:
  forget_after_days: 90        # "in the spring" is a normal thing to ask about
wiki:
  page_guide: >
    One page per service. Say what it does, what it depends on, what has broken before and how it was fixed,
    and which decisions still stand. Date every decision.
```

**Watch the size of the store.** A project memory holds 4,096 claims, and claims that were corrected, updated, merged or
retracted still count. It also holds 65,536 records, which 500 a day fills in under half a year. Run `/somni-doctor` now and
then: it warns before either [runs out](../long-sessions.md#long-logs), and says what to do.

## What Mara would say about a change

- **Welcomes** anything that ranks better when there are hundreds of claims, and dreams that keep up with a
  500-record day.
- **Objects** to a slower start, to work that grows with the size of the store on every prompt, and to anything that
  forgets sooner. Mara has the most to lose from a bug that damages a store.
- **Has to update** when a size limit, a dream budget or the wiki guide changes. A change to the store's format needs a
  way to carry over fourteen months of memory.
