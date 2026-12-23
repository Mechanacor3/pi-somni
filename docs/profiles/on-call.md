# The on-call engineer

Sana keeps a payments platform running, one week in four. Sana is made up; the settings are real.

## Is this you?

- **Sounds like:** "It's been going for six hours." "I run the same checks every time." "The others need to know this too."
- **Ask:** Which tools only read, and which can change something? Do the logs hold customer data?
- **Borrow:** daydreams by the clock, for any long session, and `actions.tools` limited to tools that read.

## A normal week

Three quiet days, then a six-hour incident at two in the morning. Pi reads dashboards, logs and deploy lists, and the
session gets long. The same ten checks run every time. By Friday there is a write-up, and next month a colleague meets
the same problem and wasn't there.

## How Sana uses Somni

- **One folder, `~/oncall`,** for every incident, so the memory spans all of them.
- **[Daydreams](../long-sessions.md#daydreams-experimental) by the clock.** In a six-hour session, what was ruled out in the
  first hour must still be known in the fifth.
- **[Action words](../action-words.md) for the ten checks.** They may only call tools that read. Nothing that restarts or
  rolls back is on the list.
- **Records what really happened.** After the write-up:
  `somni outcome --by postmortem --verdict fail --text "The restart hid it. The cause was the expired certificate."`
- **Hands it on.** `/somni-share diagnosing slow payments` turns the month into a [skill for the team](../sharing.md).

## Settings

```yaml
# .pi/somni.conf
recording:
  tool_result_bytes: 8000
  digest_tools: [tail_logs]    # a raw log stream is recorded as its size and hash, not its text
daydreams:
  every_minutes: 20
  fork: true                   # each one starts from the incident so far
actions:
  enabled: true
  tools: [mcp__metrics__query, mcp__deploys__list, mcp__pager__timeline]
```

```yaml
# ~/.config/somni/somni.conf
personal:
  never_share: "Sana, Kestrel Pay"
```

Use the names your own tools have; `/somni-doctor` warns about one that no session offered. `privacy.secrets` stays at `mask`:
logs are full of tokens, and masking is pattern matching that can miss one.

## What Sana would say about a change

- **Welcomes** anything that helps in the fifth hour of a session, words that report what they checked, and shares that
  a colleague can trust.
- **Objects** to anything that blocks or slows a turn during an incident, to new background work without a limit, and to
  words that could reach a tool that isn't on the list.
- **Has to update** when the way words are written or allowed changes. Sana can test that on a quiet day, not at two in the
  morning.
