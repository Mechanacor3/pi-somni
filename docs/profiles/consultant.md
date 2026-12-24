# The careful consultant

Rosa does contract work for four clients who must never hear about each other. One of them is a clinic. Rosa is made up;
the settings are real.

## Is this you?

- **Sounds like:** "They can't know about each other." "It's under contract." "What happens to my data?"
- **Ask:** Which clients or names must never appear in anything shared? How long may things be kept? Is one client stricter than the rest?
- **Borrow:** `personal.path: none` for a single confidential project, and `personal.never_share`.

## A normal week

Two days for one client, a day each for two others, and Friday for whoever shouts loudest. Each client has its own
folder and its own memory. The contracts say what may be kept, and one asks for everything to be
deleted at the end.

## How Rosa uses Somni

- **One memory per client.** Project memory stays in the client's folder. Only lessons about Rosa ("explain the plan
  before changing a schema") go to [personal memory](../everyday-use.md#your-personal-memory-across-projects).
- **No personal memory at the clinic.** A personal note carries the words it quotes, so there Rosa turns it off.
- **Checks with `/somni-doctor privacy`** once a month, and reads `~/.somni/somni-v1/vault/claims.md` to see that no
  client has slipped in.
- **Reads every file before sharing it.** [`/somni-share`](../sharing.md) refuses the names on Rosa's list, but it can't
  know every way to describe a client.

## Settings

```yaml
# ~/.config/somni/somni.conf
personal:
  never_share: "Halden Freight, Brightwater Clinic, Osei Foods, Tern Studio"
privacy:
  never: what a client pays me, anything a client calls confidential
```

```yaml
# .pi/somni.conf
personal:
  path: none                   # nothing learned at the clinic leaves this folder
privacy:
  never: patients' names, records or appointments    # added to Rosa's own list
memory:
  forget_after_days: 14        # old conversation goes sooner; the notes stay until the folder is deleted
```

The second file is for the clinic's folder only. A project's file can add to `privacy.never`, but it can't
loosen the privacy settings in Rosa's own.

**If a contract says that nothing may be kept, or only for a fixed time,** put `store.record: false` in that folder instead of
`memory.forget_after_days`. Forgetting [leaves a stub and the notes](../memory-over-time.md#forgetting-old-records), so it can't
promise "gone after two weeks". Without recording, Somni remembers nothing from there.

The privacy rules are instructions a model follows: a strong habit, not a guarantee. Real patient data shouldn't be in
the conversation at all. When a contract ends, delete the client's `.pi/somni` folder. For one thing said in passing, use
[`somni amnesia`](../privacy.md#erasing-something-for-good). Neither reaches Pi's own session files, your backups or the
model provider.

`keen_mind.enabled` stays off, so forgotten words are really gone.

## What Rosa would say about a change

- **Welcomes** stricter defaults, clear reports of what is kept and where, and erasing that reaches further.
- **Objects** to anything that moves words between projects, keeps them longer, or sends them to one more service, even
  when it makes recall better. A feature like that has to be off until Rosa turns it on.
- **Has to update** when something new can hold a client's words. Rosa has to know before it runs, so it belongs in the
  first line of the release notes.
