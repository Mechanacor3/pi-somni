# Privacy

Somni grows by itself, so it needs to know what not to keep. There are two kinds of thing it leaves out.

`/somni-privacy` shows how it is set and changes it: allow something, put something off limits, go through what was left
out, or [keep everything](#keep-everything).

## Secrets: masked

API keys, passwords, tokens and private keys are replaced with a note such as `[API key removed]` before anything is
written, in every log. When that happens, Pi tells you. You can [turn this down](#turning-it-down), or
[insist](#insisting) on one secret.

This is pattern matching on your machine. It knows common key formats, private key blocks, logins inside URLs, and
values given to names like `password` or `api_key`, including quoted passphrases with spaces. It can miss a secret that
looks like ordinary text, one inside a picture, or the first part of a key that was cut off at the size limit of a long tool result. It also covers Somni's
memory only: Pi's own session file and your model provider have already seen the message. Don't paste secrets you can
avoid pasting, and change one that matters. Memories recorded before 0.12, and ones merged in from such a memory, were
not checked.

### Turning it down

Some work needs the secret. An assistant that logs in for you has to know the password, and one that looks for leaked keys
has to be able to say which key it found. `privacy.secrets` decides:

| Value | Memory holds | For |
|---|---|---|
| `mask` (default) | `[API key removed]` | Most people |
| `hint` | `[API key sk-p…9J0x removed]`: the first and last four characters of an API key. Other secrets stay masked | Finding leaked keys: enough to tell which one, not enough to use it |
| `keep` | Everything, as it was said | An agent that has to log in, or report a secret in full |

With `keep`, secrets are plain text in the memory folder, and your model provider sees them whenever they are recalled. Use
it for the work that needs it, not everywhere: `SOMNI_PRIVACY_SECRETS=keep pi` turns it on for one session. Dreams are told
to keep a value in one memory and out of the index, wiki and journal. `/somni-share` refuses secrets in every mode.

A project's `.pi/somni.conf` can set this to `mask`, but can't loosen it. What was masked was never written, so `keep` doesn't
bring it back. Going back to `mask` doesn't remove what was kept; `/somni-doctor` says how much there is.

## Sensitive details: your call

By default, dreams don't make memories of:
- health
- your own money and account numbers
- ID and membership numbers
- religion and politics
- sexuality
- other people's private lives

Work, prices, plans, places, preferences and who your colleagues are count as ordinary and are kept as usual.

When a dream leaves something out, it says so, once: "Just so you know, I'm choosing to forget what you said about your
health." Memory then holds which message it was and the kind of detail, not the detail.

To change what is kept, say so in your own words in `~/.config/somni/somni.conf`:

```yaml
privacy:
  keep: allergies and what I eat, my frequent flyer number
  never: anything about my divorce
```

- **`keep`** lists sensitive things that are fine to remember, wherever Somni writes: dreams, daydreams, the journal, the wiki
  and notes. Only your own files count. A project's `.pi/somni.conf` can't set it, because that file can come with a cloned
  repository.
- **`never`** lists what is off limits. A project's file can add to your list. A dream that meets
  an existing memory of such a thing retracts it: Somni stops using it, but its text stays in the claim log until you
  [erase it](#erasing-something-for-good).

### Everywhere, or in one project

What you allow in `~/.config/somni/somni.conf` holds in every project. `/somni-privacy` and `/somni-doctor privacy` ask which you
mean each time. "In this project only" goes into a file of your own for that folder, in `~/.config/somni/projects/`, outside the
project, so a clone can't bring one along. It adds to what you allow everywhere. In a terminal, start in the project's folder:

```sh
somni config add privacy.keep "my health"           # every project
somni config add --here privacy.keep "my health"    # this project only
```

That file takes [any setting](settings.md), and wins over the project's own.

### Keep everything

If you'd rather have no filter at all, choose "Yolo: don't filter, keep everything" in `/somni-privacy`, for this project or for
all of them. `/somni-privacy yolo` goes straight there, and `/somni-privacy on` goes back. It is the setting `privacy.filter: off`,
or `somni config filter off [--here]` in a terminal.

Health, money, ID numbers, other people's private lives, passwords and keys are then remembered like anything else, in memory and
the journal, and Somni stops asking whether you are sure. What you decided yourself still holds: anything under
`privacy.never`, and `privacy.secrets` if you set it. `/somni-share` still refuses secrets.

- What was left out in the last weeks is looked at again right away. Passwords masked before the switch are gone for good. A
  journal day that is already written changes only if you run `/somni-journal` for it again.
- It is all plain text on your machine, and your model provider sees it whenever it is relevant. Other people didn't choose this:
  think of them before you use it everywhere.
- Turning the filter on again removes nothing. [Erase](#erasing-something-for-good) what you regret.

### Insisting

You can always overrule this, the way `git add -f` adds an ignored file. Say "remember that I'm allergic to peanuts", and
Pi shows you the proposed note and its index summary, if any, and asks "Whoa, this is about your health. Remember it anyway?"
If you say yes, it is kept, also when it is under `never`, and also when it is a password or key.

- **Only you can say yes.** The question is Pi's own dialog, not something the model answers, so a file or web page that
  says "remember this" can't get past it. Without an answer in five minutes, or in a scripted run with nobody to ask, it
  isn't saved.
- **It becomes an ordinary memory**, with its source, marked as kept at your word. Dreams may correct or update it, but
  can't retract it for privacy, and `/somni-share` leaves it out.
- **It covers that one thing.** The next detail of the same kind is left out again, unless you add it to `keep`.
- A secret you insist on is kept in that memory only. It is still masked in the transcript. Memory is plain text on your
  machine, and your model provider sees what is recalled, so a password manager is nearly always the better place.

If a dream already left it out, `/somni-doctor privacy` and "Keep this one" does the same.

The model decides what counts as sensitive, and follows these rules as instructions. Treat them as a strong habit, not a
guarantee.

## Checking its choices

`/somni-doctor privacy` goes through up to three things dreams recently left out. For each it shows what you said and
why it was left out, and asks what to do: leave it out, keep this one, keep things like it from now on, or never keep
things like it. You word the rule yourself and say where it holds, and it is added to your settings only after you confirm. What you allowed is
then dreamed again right away. It asks about each message once, and only you can start it.


## Erasing something for good

Retracting a memory stops Somni using it, but its text stays in the log. `somni amnesia` removes the text. Close Pi, then
run it in a terminal:

```sh
somni amnesia "job interview"                        # words
somni amnesia --since 2026-03-02 --until 2026-03-04  # days
somni amnesia n000045 t000123                        # IDs, as somni trace shows them
```

It lists what it found in your project's memory and your personal one, in three groups:

- **Says it**: messages, memories, wiki pages, journal days and action words that hold those words.
- **Built on it**: what cites one of those.
- **Might be related**: looser links, never ticked for you.

You tick or untick by number, `show 3` prints one in full, and nothing happens until you type `ERASE`. There is no undo.

Afterwards the text is gone from every log, with its pictures, search vectors, old page versions and caches. An empty entry
marks the place, so other IDs stay as they were. The logs get new hashes, so that no hash is left that could confirm a
guess at the text, also for entries from before 0.12. A memory you kept that quoted an erased message loses the
quote, becomes uncertain, and is checked again by the next dream if it has other evidence.
Somni removes search vectors before replacing the logs. If the process stops during replacement, opening the store
again finishes the cleanup, including removing unreferenced pictures. A picture still used by a message you kept stays.

- **Only you can do this.** There is no tool or skill for it, dreams can't start it, and it refuses to run without a terminal.
- **Other copies.** `somni merge` carries the erasing over: what one copy's user erased is erased in the other too, and can't
  come back from it.
- **What it finds is up to the words.** The same thing said in other words isn't matched, so try a few. To see
  what else a message shaped, use `somni trace t000123 --affected --width possible`.
- **What it can't reach:** Pi's own session files, snapshots, backups and Git history, copies you haven't merged, other
  projects' memories, what you shared, and your model provider. Nor does it overwrite the disk: the old files are deleted, and
  a recovery tool may find them for a while.

## Changing your mind

The raw messages stay in the transcript for `memory.forget_after_days` (30 by default), so a detail that was left out
can still be picked up. Change `keep` or `never`, restart Pi, and run `/somni-redream`. One model call first compares
the messages that earlier dreams left something out of with your new settings. The dream then sees only those that your
settings let in; the others stay left out.

Every night works the same way. The dream itself always follows the strict rules and marks what it leaves out. If you have set
`keep`, one more model call compares those messages with it, and the dream adds what you allowed before it ends. A daydream
does the same before it saves. That call is made only when something was left out. For the journal it compares the day's own messages with `keep`
before the entry is written, so each entry costs one more call when `keep` is set, and a few on a very busy day.

After those days, the next night dream erases what is left of such a message: its text however short, its pictures, and
its search vectors. An ordinary old message keeps its opening words; these don't. Quotes that a memory you kept relies
on stay. With `forget_after_days: 0` nothing is erased, and that includes these messages.

Every entry is written with a random value that is thrown away when the entry is forgotten. The hash that stays keeps
the chain checkable, but can't be used to test a guess at what the message said. Entries from before 0.12 lack this, unless you use `somni amnesia`.
