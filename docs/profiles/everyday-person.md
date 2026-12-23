# The everyday person

Walt runs a small framing shop, has two kids and a boiler that needs watching, and hasn't written code since school. A
nephew installed Pi. Walt is made up; the settings are real.

## Is this you?

- **Sounds like:** "I'm not a programmer." "Help me stay on top of things." "Like a diary."
- **Ask:** Which private things may it know, such as health or money? What is off limits? Will they always start Pi in the same folder?
- **Borrow:** the plain-words `wiki.page_guide`, and the slower fading for anything that is about a person.

## A normal week

Walt opens Pi most evenings, always the same way. The talk is about the week's meals, a letter to the landlord, how
the running is going, and whether the car was due for a service. Few tools are used. What matters is what Walt said, and
how it changed since last month.

## How Walt uses Somni

- **One folder for everything.** Memory belongs to the folder Pi starts in, so Walt always starts it in `~/life`. An
  alias does it: `alias pal='cd ~/life && pi'`.
- **The [journal](../journal.md) is the heart of it.** Each day Walt talks to Pi gets an entry, written in the background the
  next time Pi opens. `/somni-timeline yesterday` reads it, and `/somni-reflect` adds a few private words of Walt's own
  that no model sees.
- **Runs `/somni-dream` on Sunday evening.** One command, with no focus. The footer says when it has been a while.
- **Says when things change.** "I stopped running, the knee is bad" becomes an update, and the old plan stays as
  [history](../memory-over-time.md#changed-or-wrong).
- **Decides what is private.** Somni leaves out health and money unless told otherwise, and says so when it does.
  Walt allowed three things and used `/somni-doctor privacy` for the rest. Only `/somni-dream` honours what he allowed: the
  journal still leaves it out, so what the knee is doing goes in a reflection.

## Settings

```yaml
# ~/.config/somni/somni.conf
privacy:
  keep: allergies and what we eat, my knee and my running, what the car and the boiler cost
  never: anything about my brother's divorce
memory:
  forget_after_days: 90        # a season of conversation, not a month
  decay: 0.3                   # what Walt said about himself fades more slowly
keen_mind:
  enabled: true                # "which filter did I order last winter?"
wiki:
  page_guide: >
    One page per part of life: meals, the car, the house, running. Say where it stands now, what has helped,
    what was agreed for next time, and any date to remember. Plain words.
```

[Keen Mind](../keen-mind.md) keeps the exact words of old messages, such as a part number. It doesn't keep what a dream left
out as private, and dreams sometimes misjudge an ordinary amount or reference number. Put what must not be lost on paper too.

## What Walt would say about a change

- **Welcomes** fewer commands to remember, messages in plain language, and defaults that are right without a settings file.
- **Objects** to new questions on screen, to jargon in notices, and to anything that keeps more private detail than
  before without asking.
- **Has to update** almost never, and that's the point. If a change needs Walt to edit a file, it needs a better default.
