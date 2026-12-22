# Schedules and harnesses

Looking for settings that fit your kind of work? They are in the [profiles](profiles/README.md) now. The coding helper became the
[mega-project](profiles/mega-project.md) and the [bug fixer](profiles/bug-fixer.md), the life coach became the
[everyday person](profiles/everyday-person.md), and the game player became the [robot learner](profiles/robot-learner.md).

## Benchmarks and harnesses

A harness that scores Somni should start from nothing and change one thing at a time. Set `SOMNI_CONFIG=none` so no
config file applies, and set what the run needs in the environment. Leave `SOMNI_JOURNAL` unset (`auto` writes nothing
in scripted runs) unless the journal is what you're measuring. See [headless runs](headless.md).

## Dreaming and journaling on a schedule

Interactive sessions catch up on the journal themselves. For dreams, or for a machine with no interactive sessions, run
both from cron after midnight. Dream first: the journal pass then sees the claims the dream drew from that day and can
cite them.

```
30 0 * * *  cd /path/to/project && pi -p "/somni-dream" && pi -p "/somni-journal yesterday"
```

A `-p` run is a scripted run, so `personal.path: auto` is off in it, and lessons about you stay in the project. To file them
in your personal memory, add `SOMNI_PERSONAL=~/.somni` in front of the dream's `pi`.

Run cron with the same `TZ` as your sessions, so "yesterday" ends at the same midnight. With a nightly job, set
`journal.auto: off` if you want the cron to be the only writer. Journaling a day twice is harmless: the second run
rewrites the entry as a new version.
