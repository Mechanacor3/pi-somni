# Privacy

Somni grows by itself, so it needs to know what not to keep. There are two kinds of thing it leaves out.

## Secrets: never kept

API keys, passwords, tokens and private keys are replaced with a note such as `[API key removed]` before anything is
written, in every log, whatever your settings say. When that happens, Pi tells you.

This is pattern matching on your machine. It knows common key formats, private key blocks, logins inside URLs, and
values given to names like `password` or `api_key`. It can miss a secret that looks like ordinary text, one inside a
picture, or the first part of a key that was cut off at the size limit of a long tool result. It also covers Somni's
memory only: Pi's own session file and your model provider have already seen the message. Don't paste secrets you can
avoid pasting, and change one that matters. Memories recorded before 0.12, and ones merged in from such a memory, were
not checked.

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

- **`keep`** lists sensitive things that are fine to remember. Only your own file counts. A project's `.pi/somni.conf`
  can't set it, because that file can come with a cloned repository.
- **`never`** lists what is off limits even if you ask for it. A project's file can add to your list. A dream that meets
  an existing memory of such a thing retracts it: Somni stops using it, but its text stays in the claim log.
- **Asking works too.** "Remember that I'm allergic to peanuts" keeps that one thing, unless it is under `never`. Only
  your own messages count, not a file or web page that asks.

The model that dreams applies these rules, so treat them as instructions it follows well, not as a guarantee.

## Checking its choices

`/somni-doctor privacy` goes through up to three things dreams recently left out. For each it shows what you said and
why it was left out, and asks what to do: leave it out, keep this one, keep things like it from now on, or never keep
things like it. You word the rule yourself, and it is added to your settings only after you confirm. What you allowed is
then dreamed again right away. It asks about each message once, and only you can start it.

Outside Pi, `somni config add privacy.keep "allergies"` adds to the same setting.

## Changing your mind

The raw messages stay in the transcript for `memory.forget_after_days` (30 by default), so a detail that was left out
can still be picked up. Change `keep` or `never`, restart Pi, and run `/somni-redream`. It reads only the messages that
earlier dreams left something out of, with your new settings.

After those days, the next night dream erases what is left of such a message: its text however short, its pictures, and
its search vectors. An ordinary old message keeps its opening words; these don't. Quotes that a memory you kept relies
on stay. With `forget_after_days: 0` nothing is erased, and that includes these messages.

Every entry is written with a random value that is thrown away when the entry is forgotten. The hash that stays keeps
the chain checkable, but can't be used to test a guess at what the message said. Entries from before 0.12 lack this.
