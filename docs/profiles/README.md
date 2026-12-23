# Profiles

Eight made-up people who use Somni for different things. The people are invented, and their settings are starting points, not
tested presets.

- **Setting Somni up?** Let Pi do it: say *"Install pi-somni from github.com/Mechanacor3/pi-somni and set it up for me."* It asks a
  few questions, picks the closest person below and changes what doesn't fit. Agents follow the
  [setup guide](../../skills/somni-setup/SKILL.md).
- **Rather do it yourself?** Open the closest page and copy its settings. `/somni-doctor` checks them for typos, and
  [Settings](../settings.md) lists every key.
- **Changing Somni?** [Ask them about it](#asking-them-about-a-change) first.

| Profile | Their work | What matters most | Off by default, on here |
|---|---|---|---|
| [Mega-project](mega-project.md) | One repository, all day, for months | Finding the right detail among hundreds | Daydreams |
| [Bug fixer](bug-fixer.md) | Many repositories, one way of working | Habits that follow them everywhere | Combined journal |
| [Everyday person](everyday-person.md) | Life, not code | Remembering how things changed | Keen Mind |
| [Robot learner](robot-learner.md) | One task, over and over, from a script | Measurable improvement | Daydreams, action words, deep sleep, tracing |
| [Careful consultant](consultant.md) | Clients who must be kept apart | Nothing leaks, nothing lingers | Nothing |
| [Researcher](researcher.md) | Sources, quotes and a book | Exact words and where they came from | Keen Mind, search by meaning, tracing |
| [On-call engineer](on-call.md) | Long incidents, the same checks | Help in the fifth hour | Daydreams, action words |
| [Local tinkerer](local-tinkerer.md) | Hobbies on a small local model | Few model calls, short prompts | Nothing |

## Copying the settings

The first line of each example says where it goes. `~/.config/somni/somni.conf` is your own file and applies everywhere;
`.pi/somni.conf` belongs to one project. Some keys work only in your own file, because a project's file can arrive with
somebody else's repository.

Nobody matches a profile exactly. Start from one, borrow single settings from others, and drop what you have no reason for. The
setup guide has a [table of wishes and settings](../../skills/somni-setup/SKILL.md#3-choose-one-then-bend-it).

## Asking them about a change

For anyone changing Somni: before a change goes in, ask what it does to each of these people. Every page ends with what its
person welcomes, objects to, and would have to update.

1. **See who it touches.** `python3 tests/profiles.py v0.14.2` compares your working copy with a release. For each profile
   it lists settings that no longer work, defaults that moved under them, and changed docs they rely on. It is free
   and takes a second.
2. **Ask each one.** Read the end of each page against the change, or have your agent do it, and give each profile one
   line: *good for me*, *no difference*, *hurts*, or *I must update*, and why.
3. **Weigh it.** "Hurts" isn't a veto. It needs an answer: a setting, a better default, or a line in the release notes.
   If somebody must update, the release notes say how, and their page changes in the same commit.

The check only sees settings and docs. A slower start or a changed dream prompt doesn't show there, so step 2 is the one that
counts. These people are also guesses about real users: when a real one disagrees, believe the real one and fix the page.
