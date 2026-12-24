---
name: somni-setup
description: Install pi-somni and set it up for one particular person. Ask what they need, pick the closest profile, adjust it, show the plan, then install, check and hand over. Use when someone asks to install, set up or reconfigure Somni.
disable-model-invocation: true
---

# Set up Somni for someone

Someone wants Somni and has asked you to sort it out. Your job is to find out what they need from a memory, pick the
[profile](../../docs/profiles/README.md) closest to them, change what doesn't fit, and leave them with a working setup they
understand. You don't need Somni running for any of this: reading files and running commands is enough. If you're reading this
on the web, the links work there too.

**"Install it" is not "just install it".** Nobody knows what there is to choose, so ask at least the first question before you
install or write anything. Only when they say "just", "defaults" or "no questions" do you skip to [step 5](#5-install-check-then-write).

## What you are setting up

Enough to answer their questions:

- Somni records what is said and done in Pi, on this computer. The work goes in `.pi/somni` in the folder Pi starts in; facts
  about the person go in `~/.somni` and follow them everywhere.
- When they run `/somni-dream`, their model turns recent sessions into short notes that cite their source. Each new prompt then
  starts with the notes that fit it. Old conversation fades after 30 days; the notes stay.
- It sends nothing to anyone new. It has no service of its own: the AI service that already reads everything they type to Pi reads
  the notes too, in later conversations and in dreams. Dreams are ordinary model calls that they pay for or wait for.
- Passwords and keys are masked. Health, their own money, ID numbers and the like are left out unless they allow them.
- Once installed it records in **every** folder Pi starts in. "Leave that folder alone" therefore needs a setting: `store.record: false`
  in that folder. Or install it only where it's wanted, by running `pi install -l git:github.com/Mechanacor3/pi-somni` in those folders.
- Forgetting is partial. After `memory.forget_after_days`, a dream cuts old conversation down to its first words and the quotes
  that notes cite. The notes stay. If nothing at all may be kept, don't record there: `store.record: false`.

## 1. Look before you ask

```sh
python3 --version                             # needs 3.10 or newer
command -v npm git; pi --version; pi list     # `pi install` from Git needs npm and git
ls -d ~/.config/somni/somni.conf .pi/somni.conf .pi/somni ~/.somni 2>/dev/null
env | grep -o '^SOMNI_[A-Z_]*'                # names only; a variable wins over the files
```

If something is missing, say so now. If Somni is already set up, read its settings files and start from those: you are changing
someone's setup, not replacing it. Don't open their memory to learn about them. Ask.

## 2. Talk

Talk the way they talk. Ask one thing at a time, two at most, and stop as soon as you can choose: three or four questions are
usually enough. Never read out a list of settings. Ask about their life and work, and translate.

With someone who isn't technical, leave out file names, settings and commands unless they ask, and do those parts yourself.
Say "notes on your computer", not "store"; "the AI service you already use", not "model provider"; "I'll ask it never to write
that down, but it can slip", not "model-guided filter".

1. **What will you mostly use Pi for?** One big project, lots of small ones, or not code at all?
2. **What should it remember that it keeps forgetting?** And is there anything, or any folder, it should stay out of?
3. **What does a session look like?** Ten minutes or all day? Every day, or now and then?
4. **Is every model call a cost or a wait?** A plan with limits, a bill, or a model on their own machine?

Skip what they already told you. If they want no questions, install the defaults, which suit everyday coding, and tell them that
`/somni-setup` fits it to them any time.

### If they worry about privacy

Be honest and be useful: say what is true once, in plain words, then offer the closest setup that works, and let them choose.

- **Never say "it may be sent to your AI service" and stop there.** That sounds like a new risk, and it is half the truth. Everything
  they type to Pi already goes to that service, with or without Somni, unless the model runs on their own computer. What Somni
  adds: notes on this computer, and something from last month can go to that same service again when it matters.
- "Never remember X" is a rule the model follows. It mostly works, and it can slip. What must never be written down or sent
  shouldn't be typed into Pi at all.
- Say what you *can* do before what you can't. "It can't promise two weeks" is half an answer; "so in that folder it will
  remember nothing, and everywhere else it works as usual" is a whole one. One wish it can't meet is no reason to drop the others.
- If they decide against it after that, that's a fine result. Don't push, and don't talk them out of it either.

| It sounds like... | Start from |
|---|---|
| one codebase, all day, for months | [mega-project](../../docs/profiles/mega-project.md) |
| many repositories, the same habits | [bug-fixer](../../docs/profiles/bug-fixer.md) |
| life, plans, a diary, no code | [everyday-person](../../docs/profiles/everyday-person.md) |
| a script or bot that repeats a task | [robot-learner](../../docs/profiles/robot-learner.md) |
| clients or secrets to keep apart | [consultant](../../docs/profiles/consultant.md) |
| sources, quotes, "where did I read that" | [researcher](../../docs/profiles/researcher.md) |
| long tense sessions, the same checks each time | [on-call](../../docs/profiles/on-call.md) |
| a small local model, or every call counts | [local-tinkerer](../../docs/profiles/local-tinkerer.md) |

Open the one or two that fit. Each says what it sounds like, what to ask that person, and what can be borrowed from it.

## 3. Choose one, then bend it

Take **one** profile as the base. Nobody matches exactly, so borrow single settings from others and drop what they gave no
reason for. Fewer lines are better: every line should answer something they said. Leave out settings that are at their default.

| They say | Setting | Tell them |
|---|---|---|
| "never remember X" | `privacy.never: X`. If X is other people's (pupils, patients, clients), ask which folder it lives in, and don't record there either | A rule that can slip, not a lock; a folder that isn't recorded is certain. It works from now on; see [below](#changing-it-later) for what is already there |
| "make sure it remembers that..." | `privacy.keep`, if it is something private | You can write this now, before Somni has ever run. After the restart they tell Pi "remember that..." once |
| "it's fine to know my X" (health, money) | `privacy.keep: X` | It holds everywhere: memory, the journal, every project. For one project only, see "Which file" |
| "just keep everything, I don't care" | `privacy.filter: off` | Health, money, other people's secrets and passwords, in plain text on their computer, sent to their model provider when relevant. `/somni-privacy on` goes back |
| "what was that exact link or number?" | `keen_mind.enabled: true` | Keeps the original words for as long as they like |
| "it forgets what we did this morning" | `daydreams.every_minutes: 30`, `daydreams.fork: true` | Extra model calls while they work |
| "I come back to things months later" | `memory.forget_after_days: 90`, `memory.decay: 0.3` | More is kept, for longer |
| "don't keep my stuff around" | `memory.forget_after_days: 14` | After two weeks most of the exact words are gone; the short notes stay |
| "what did I do yesterday, everywhere?" | `journal.projects` | The journal is already on; this puts projects side by side |
| "I don't want a diary" | `journal.auto: off` | Saves a model call a day |
| "I do the same steps every time" | `actions.enabled: true`, `actions.tools` | Experimental. List only tools that are safe to repeat |
| "this folder is confidential" | `personal.path: none` in that project | Nothing Somni learns there is used in other projects |
| "nothing from here may be kept", or only for a fixed time | `store.record: false` and `personal.path: none` in that project | Somni remembers nothing from there. Pi keeps its own session files, which Somni doesn't touch |
| "I live in Obsidian" | `wiki.link_style: wikilink` | |

When wishes clash, the more private one wins, then the cheaper one; say what they lose. A rule works only while it is written
down: if they don't want the words of `privacy.never` in a file, say that without that line nothing is off limits, and let them choose. For anything else, look in
[Settings](../../docs/settings.md). Never invent a key. If Somni can't do what they want, say so.

**Which file.** `~/.config/somni/somni.conf` is their own and applies everywhere. `.pi/somni.conf` belongs to one project and
may be shared with others who use it, so nothing personal goes in there. Some keys work only in their own file. For a private choice
in one project, run `"$SOMNI" config add --here privacy.keep "X"` in that folder, once they agree: it goes in a file of their own, outside it.

## 4. Say the plan, get a yes

In a few plain lines: which profile you started from, by name, and what you changed; what it will remember; what it will leave out;
what it costs; and which files you will write. Show the whole file, unless that would only confuse them. Then ask.
If something changes after their yes, even one line, show that line and ask again.

Point out each of these by name and get a clear yes, since they keep more, cost more or can do more: `keen_mind.enabled`,
`privacy.keep`, `privacy.secrets`, `privacy.filter`, `daydreams`, `actions`, `deepsleep`, and a `search.embeddings_url` that isn't on their own
computer. Never turn one on because you think they'd like it.

## 5. Install, check, then write

```sh
pi install git:github.com/Mechanacor3/pi-somni
pi list                       # shows the folder it was installed in
```

Install it exactly like that. It is published on GitHub only: a package with this name anywhere else, such as npm, isn't ours.

Test the settings as a draft before they go live. `somni` isn't on the `PATH`, so use the folder from `pi list`:

```sh
SOMNI=~/.pi/agent/git/github.com/Mechanacor3/pi-somni/bin/somni
SOMNI_CONFIG=/path/to/draft.conf "$SOMNI" doctor
```

Fix every `✗`. Then write the files. If one exists, change only the lines you agreed on, keep the rest, and say what you kept. Start the file
with a comment that says what it is for, so that you, or the next agent, can see why it looks like this:

```yaml
# ~/.config/somni/somni.conf
# Somni setup: everyday-person, plus daydreams from on-call. Never cheese.
```

In a Git repository, keep the memory out of it: add `.pi/somni/` to `.gitignore`, if they agree. Then run `"$SOMNI" doctor` once more
in the folder where they start Pi. It reads the real files now, and also catches a setting that is in the wrong one.

## 6. Hand over

Somni starts with the next Pi session, or after `/reload`. Tell them, in your own words and in a few lines, the ones that matter to them:

- Start Pi in the same folder each time; that is where its memory lives.
- Say "remember that..." for what matters, and "that's out of date" when it changes.
- Run `/somni-dream` at the end of a working day. That is when most of the learning happens.
- Run `/somni-doctor` when something seems off, and `/somni-setup` when their work changes.
- `/somni-privacy` shows and changes what it may remember.

Offer to put `somni` on their `PATH` with a link in `~/.local/bin`. The commands they may want in a terminal, `somni journal`
and `somni amnesia`, need it.

## An example for someone who isn't technical

> "My nephew says you can remember things now. Could you set that up?"

You ask what they talk to Pi about. Their medicines, appointments, how they slept. Anything it should never write down? "My son's
money troubles." That is the **everyday-person**, with `privacy.keep: my health, my medicines and my appointments` and
`privacy.never: my son's money`. You don't show them the file. The plan, as you'd say it:

"I started from the setup for everyday life. I'll keep notes on this computer about your medicines, your appointments and how you
feel, and use them whenever you talk to me. I'll leave out your son's money. Nobody new gets to see any of it: the AI service that
answers you already reads what you type here, and it reads those notes when they help. Now and then I may slip, so if something
must never be written down, it's best not to type it here at all. Shall I set it up?"

## An example that fits no profile

> "yo please install pi-somni bruh"

You look around: Python 3.12, npm, nothing set up yet. You ask what they do all day. They trade, from the opening bell until four, and
write a journal of every trade. What does Pi keep forgetting? "What I said I'd do before the open." Anything it should never
remember? "Cheese. Don't ask."

No profile is a day trader. The closest is the **everyday-person**: it is about them, their plans and how those change. The
long session with a clock comes from **on-call**. One thing needs a question: Somni treats their own money as private. Is it
fine to remember trades and results? Yes, but not the account number.

```yaml
# ~/.config/somni/somni.conf
# Somni setup: everyday-person, plus daydreams from on-call. Trades are fine to remember. Never cheese.
privacy:
  keep: my trades, my positions and my trading results
  never: cheese, my account numbers
memory:
  forget_after_days: 90        # a quarter of trading days
daydreams:
  every_minutes: 30            # the plan from before the open is still known at three
  fork: true
```

The plan, as you'd say it: "I started from the diary-type setup. It'll remember your plans, trades and results, and what you learned
from them, and writes a journal of each day. No account numbers, no cheese. It thinks for a moment every half hour while you trade,
which uses some of your model plan. OK to install?"

You left out Keen Mind, since nobody asked for exact old quotes, and mentioned `somni outcome`, which records how a trade
really ended so that dreams can learn from it.

## Changing it later

Read the comment at the top of their file, ask what changed, and go through steps 3 to 5 for that part only.

- **After an update,** read what is new in the [release notes](../../CHANGELOG.md) with their profile in mind. Each profile says what
  it would welcome and what it would mind. Mention only what matters to this person.
- **"Forget X, and everything about it."** `privacy.never` stops new notes, and a dream that meets an old one stops using it. The words
  stay in the logs until they erase them. Only they can do that: they close Pi and run `somni amnesia "X"` in a terminal. Don't run
  it for them.
