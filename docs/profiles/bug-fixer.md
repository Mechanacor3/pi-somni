# The day-to-day bug fixer

Theo looks after a dozen small services for one company and rarely spends a whole day in any of them. Theo is made up;
the settings are real.

## Is this you?

- **Sounds like:** "I jump around a lot." "Same process, different repo." "Stop making me repeat myself."
- **Ask:** Which repositories should show up in one journal? Should something about one of them stay there?
- **Borrow:** `journal.projects`, for anyone with more than one project, and the global Git ignore.

## A normal week

A ticket comes in. Theo opens the repository, reproduces the bug, writes a failing test, fixes it, runs the linter and
opens a pull request with a two-line description. Then the next ticket, in another repository. The code changes four
times a day, and the way of working never does. Some repositories see Theo twice a quarter.

## How Theo uses Somni

- **[Personal memory](../everyday-use.md#your-personal-memory-across-projects) does most of the work.** "Write the failing
  test first" and "two-line descriptions" were said once and now head every session's index, in every repository.
- **Project memory stays small.** Each repository keeps its few oddities: this one needs Redis running, that one
  releases from `stable`.
- **Runs `/somni-dream` before switching.** Lessons about Theo reach personal memory in that dream. The footer shows
  what is still waiting.
- **Ends the day with `/somni-timeline`**, which shows [every project's journal](../journal.md#one-personal-journal-across-projects)
  in one place. Useful for the stand-up the next morning.

## Settings

Everything goes in one file of Theo's own. No repository needs a settings file.

```yaml
# ~/.config/somni/somni.conf
memory:
  decay: 0.3                   # notes on a repository last seen in October shouldn't be faint by January
journal:
  projects:                    # what /somni-timeline shows together
    - billing=~/work/billing
    - invoices=~/work/invoices
    - mailer=~/work/mailer
```

Tell Git once to ignore the memory folder in every repository. Git reads this file unless you have set
`core.excludesFile` to another:

```sh
mkdir -p ~/.config/git && echo ".pi/somni/" >> ~/.config/git/ignore
```

If you dream from a script instead, name the personal store. `personal.path` is `auto`, which is off in scripted runs, and
lessons about you would then stay in that one repository:

```sh
cd ~/work/billing && SOMNI_PERSONAL=~/.somni pi -p "/somni-dream"
```

[Action words](../action-words.md) are off here. They belong to one project's memory, so a word learned in `billing` isn't
there in `mailer`.

## What Theo would say about a change

- **Welcomes** anything that carries a way of working from one repository to the next, and anything that works with no
  setup in a fresh clone.
- **Objects** to settings needed in every repository, to start-up delays (Theo starts Pi ten times a day), and to one
  project's habits turning up in another.
- **Has to update** when the split between personal and project memory moves, or when `journal.projects` changes its format.
