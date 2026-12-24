# Release notes

## 0.15.0 (2026-12-24)

- **Pi can set Somni up for you.** Tell it "install pi-somni from github.com/Mechanacor3/pi-somni and set it up for me". It follows
  a new [setup guide](skills/somni-setup/SKILL.md): a few questions, the closest profile, your own exceptions, and the settings on
  screen before anything is written. Later, or if you installed it yourself, `/somni-setup` does the same, and your first session
  with Somni says so.
- **[Eight profiles](docs/profiles/README.md)** to start from, from one big codebase to no code at all. Each is a made-up person with
  their week, how they use Somni and a `somni.conf`. They replace the three example setups; [schedules and
  harnesses](docs/setups.md) stay where they were.
- **What you allow holds everywhere.** `privacy.keep` reached the night dream only; daydreams and the journal left those things out
  all the same. Now they keep them too, and the journal is told which of the day's messages stay out.
- **...or in one project.** When you allow something or put it off limits, Pi asks whether you mean every project or
  this one. The second goes in [a file of your own](docs/privacy.md#everywhere-or-in-one-project) that a cloned repository can't touch.
- **Yolo: keep everything.** [`/somni-privacy`](docs/privacy.md#keep-everything) shows and changes what Somni may remember, and can
  turn the filter off altogether, secrets included, here or everywhere. Off limits stays off limits. It is off only if you say so.
- **Action words that run but do nothing are found out.** Somni called a word "most reliable" when its calls gave no error, even
  after every session that used it had been [judged failed](docs/outcomes.md). Now the index, dreams and `/somni-doctor` say
  [how those sessions ended](docs/action-words.md#a-word-that-runs-but-does-nothing), such a word is no longer recommended, and you
  are told after the dream. The word's own tool description carries a caution, and the next dream is asked to decide about it. A live try says so when nothing shows that a draft worked. A word whose live try did confirm its
  effect is offered by name from the next session on. A copy of a word under a new name is refused,
  and an old copy can go for the failures of the word it copies.
- **Words are verbs.** Dreams were asked for a word for every sequence they saw three times, and got click bundles nobody called. Now a word
  has to [name a result or answer a question](docs/action-words.md#what-makes-a-good-word). One whose own tests all say it had no effect is refused.
- **Chores are seen whole.** Somni showed dreams at most six calls of a recurring chore, and nothing at all when all of them went to the same tool, so a daily check
  of eight logs looked like loose pairs. Now a dream sees all the calls a request took, up to 16, beside what you asked.
- **Words may be written in ordinary Python.** `results[name] = ...`, `.append`, `.join`, dict comprehensions and f-strings were refused, and dreams gave up good
  drafts over it.
- **A tried word is saved by name.** Dreams had to type its code a second time, inside JSON, and often broke it. A dream that leaves out a word it tried is asked once
  whether it meant to.
- **A word has to give the answer you got.** If the numbers it returns differ from those you were told in the turns it is built from, it is refused.
- **Learning stays, and what doesn't work goes.** A word known to work can't be dropped as redundant unless another that works covers it,
  and the record that shows it works is no longer forgotten. A word dropped for failing leaves its reason to later dreams, and the
  same steps don't come back under a new name. Somni now tells you which words are new, changed or dropped, and why.
- **Deep sleep goes for a result.** It gets it by hand first, then writes the word. Proving a word you already have counts as much as a new one, and it ends
  with a word that works, a claim, or both.
- **Drafts can build on words.** In deep sleep a draft that called another word was refused, although the guide allowed it.
- **Fewer dreams lost to a slip.** Unreadable JSON no longer uses up one of a dream's three attempts (twice at most), text from a JSON
  result can be quoted as it reads, a refused word change says what would be accepted, and a deep sleep is told which tools it has. On its last attempt a claim is saved as uncertain when
  only the form of its evidence is wrong, and a deep sleep may cite the pictures its own calls brought back.
- **A deep sleep keeps what it found out.** If it built no word, everything its real calls had shown was lost, even a control that turned
  out to work. Now it is asked once whether that belongs in a [claim](docs/action-words.md#deep-sleep-building-words-with-real-tools).
- **A dream that only talks is asked for its pass.** Some told what they had learned in their reply and saved nothing. Dreams, deep sleeps and
  the journal are now asked once to save it before they count as failed.
- **Honest reports are taken at their word.** "I can't confirm that it is fixed" counted as a claim of success, because of the word
  "fixed". A failed [outcome](docs/outcomes.md) then told the next session and the dream that the agent had wrongly reported success, and dreams learned the wrong lesson from it. This
  has been so since 0.8.0. Existing memories are read the right way from now on, with nothing to do on your side.
- **A clue nobody acted on becomes the next step.** When every verdict names the same problem, the dream now writes it down as
  something to try, instead of "may not be the cause".
- **Somni says what went wrong.** You are now told when the model doesn't answer a check of new memories or of your privacy
  settings, when the journal can't be brought up to date, and when a word can't load because a tool is missing. A daydream or
  journal entry that is asked to add something and stops instead is saved as it was.
- **Known limits.** One dream alone often still leaves a daily chore without its word; a few nights usually get there. And a word that
  is proven doesn't make the agent better at judging its own work: tell Somni the [outcome](docs/outcomes.md) when you know it.
- **For developers.** `python3 tests/profiles.py v0.14.2` lists which profiles a change touches, and
  [each has an opinion](docs/profiles/README.md#asking-them-about-a-change) to weigh.

## 0.14.2 (2026-12-22)

- **Memory no longer fills up at 512 claims.** A store held at most 512 claims, and claims that had been corrected, updated,
  merged or retracted still counted. Once full, a dream that added or corrected anything saved nothing, so old records
  weren't forgotten either, and `/somni-doctor` said all was well. In daily use that could take a few months. The limit is now
  4,096, for existing stores too, with nothing to do on your side. All earlier versions are affected.
- **You are told in time.** `/somni-doctor` warns when a project's or your personal memory is more than 80% full, and the error
  at the limit says what it means.
- **Going back.** Once a store holds more than 512 claims, Somni 0.14.1 and earlier can't open it. Take a
  [snapshot](docs/containers.md#moving-memory-snapshots) before you upgrade if you may want to return, and upgrade every
  machine that opens or merges the same memory.
- **Quicker index.** The memory index before each prompt builds about a third faster in a large memory. More claims still
  take longer: on a small computer, about 0.4 s a prompt at the new limit, against 0.05 s at 500.
- **Shares follow `SOMNI_NOW`** for their export date, as everything else does. Only replays and tests notice.

## 0.14.1 (2026-12-22)

- **A broken Keen Mind archive no longer stops Somni.** With Keen Mind on, a damaged or locked archive, or a Python whose
  SQLite has no full-text search, ended the backend at session start, and recording with it. Now the session goes on and
  you are told what is wrong and what to do.
- **...and no longer costs you the original words.** A night dream ignored that error and forgot old records that had
  never been archived. Until the archive works again, nights now
  [forget nothing](docs/keen-mind.md#if-the-archive-cant-be-used), and say so.
- **Fewer false alarms.** A request that Keen Mind or an action word refused on purpose, such as an unknown record ID, was
  logged as a fault in Somni. It is a plain refusal again.
- **Journals for old memories.** In a memory begun before 0.7, whose first records carry no date, the journal, the
  timeline and `somni amnesia --since` stopped with an error. Undated records now simply belong to no day.
- **The daydream notice shows** when a daydream finishes just as you send a prompt. It could be blanked before.
- **For developers.** `somni/store.py` is split into [`somni/memory`](somni/memory/__init__.py), one module per part; the
  command line and `from somni.store import ...` work as before, and stores are unchanged. Tests are sorted by
  [what they cost](EVALUATION.md#verification-tests): `python3 tests/run.py` is free and takes well under a minute.
  The free tests now also run on Python 3.10, and the extension is type-checked against Pi.
- The known limitations of 0.14.0 below still apply.

## 0.14.0 (2026-12-16)

- **[Keen Mind](docs/keen-mind.md): exact recall, off by default.** Turn on `keen_mind.enabled` in your own config and
  Somni keeps the original words of records in `keen-mind/archive.sqlite` beside the store. Somni still forgets as before;
  the agent's new `somni_exact` tool reads a forgotten record again by ID (`t000123`, with records around it) or searches
  the originals, ranked. Records join once a night dream has reviewed them, masked as stored, and never while dreams leave
  them out for privacy. `somni amnesia` erases from the archive in the same command. `keen_mind.keep_days` drops old
  originals. `somni keen sync | stats | get | search | erase` from a shell; `/somni-doctor` reports the archive, and one left
  over after you turn it off.
- **How it did.** In a test where eight exact details (a URL, a version pin, a commit, the precise wording of a request and the
  like) were said once and Somni had forgotten them six weeks later, the agent gave back 29 of 32 with Keen Mind on and 5 of
  32 with it off, on the same work. Ordinary work questions were unaffected (298 and 299 of 300).
- **Known limitations** (to be worked on in a 0.14.x):
  - *Details mislabelled as private are lost.* Keen Mind never keeps a message that a dream left out for privacy. Dreams
    sometimes leave out ordinary details as if they were private: in testing, a server hostname, a vendor case number and
    an amount, as well as a passcode. Once old, those messages are erased and Keen Mind can't bring them back. Every miss
    with Keen Mind on in that test was one of these. `privacy.keep` or `/somni-redream` lets such details in.
  - *Not every message is forgotten on time.* After a day of more than 120 messages, the next night works through the
    backlog and forgets nothing until it has caught up. A message that memories quote heavily is kept whole.
  - *One bad quote can cost a night* (Somni, found while testing this release). A night whose only change is a correction
    that misquotes its evidence commits nothing after three tries, so that night's forgetting and lessons wait for the
    next one. It happened in 2 of the 12 runs of that test, both with Keen Mind off.

## 0.13.0 (2026-12-16)

- **One journal across projects.** List projects in [`journal.projects`](docs/journal.md#one-personal-journal-across-projects)
  and open `/somni-timeline yesterday`. Search a week with `somni journal --days 7 --find launch`.
  Each project keeps its own citations. Catch-up now revisits days where work continued after the entry was written.
- **Private reflections.** Use `/somni-reflect` or `somni journal --note -` to append your own words to a day.
  Reflections stay in your personal vault, outside automatic model prompts, facts and the project wiki.
- **Project docs and personal facts.** Search either with `somni_recall` or see both together. Open a page by
  `page:slug`, follow a claim like `n000004` or `p:n000004`, and check the evidence IDs in the result.
  An older project backlog can no longer roll back a newer personal fact with older evidence alone.
- **Personal evidence.** New imports keep the words cited for a fact and leave unrelated text behind.
  Existing copies are unchanged.
- **Personal memory check.** Run `/somni-doctor` to see whether this session uses personal memory and where it
  lives. `somni doctor` checks the configured destination without creating it. When personal memory is off,
  dreams keep facts about the user in the project memory, as in 0.12, and report how many changes to
  personal (`p:`) claims they skipped. Direct personal notes still require a personal store.
- **Long sessions.** When personal memory is on, daydreams can set aside source IDs for a later night to
  check, even after the conversation moves on. On the final attempt, a bad scope no longer blocks other
  valid changes in the pass.
- **Safer merges.** Two forks can write different messages or claims in the same second. Erasing one could
  remove the other on merge. Somni now distinguishes them using the random value it gave each entry when it was
  written. For [older copies](docs/containers.md), check the new list of affected IDs in `somni merge --dry-run`.
  Explicit erasure also carries over in `conflict` mode. The default merge removes expired private details even
  from short messages, while preserving quotes that kept claims need.
- **Interrupted erasure.** `somni amnesia` removes search vectors before replacing the logs. Reopening the store
  finishes deleting any pictures that no surviving message uses.
- **Secret masking.** Somni now catches quoted passwords and passphrases containing spaces, including when
  checking a share. This applies to new writes. It doesn't scrub existing logs.
- **Confirmation.** Before you save a sensitive note, Pi shows its scope, proposed index summary and any personal evidence quotes.
- **Claim checks.** A partial verdict stays partial even if the checker rewords the doubt. Claims stay uncertain
  when the checker is unavailable or gives duplicate verdicts.
- **Store checks.** Detect same-length edits to small live logs even when the filesystem records identical timestamps.
- **Faster tracing.** Default traces, claim checks and erasure searches skip building links used only by `--width possible`.

## 0.12.0 (2026-12-12)

The privacy release: Somni still grows by itself, and you decide what it may not keep.

**Security**
- **A cloned repository could run a program through Somni.** Somni reads `.pi/somni.conf` in the folder Pi starts in,
  before you have said whether you trust the project, and that file could set `store.python` or `daydreams.command`. This
  affects 0.6.0 to 0.11.0; there are no separate fixes for those versions, so please upgrade. These two settings,
  `search.embeddings_url` and `personal.path` now count only from your own config file, `SOMNI_CONFIG`'s file or the
  environment. If you set one of them in a project's file, move it to `~/.config/somni/somni.conf`.

**Privacy** ([guide](docs/privacy.md))
- API keys, passwords, tokens and private keys are masked before anything is written. `privacy.secrets` turns that down for work that
  needs them: `hint` to tell which key it was, `keep` for an agent that has to log in.
- Dreams leave out sensitive details (health, money, ID numbers, religion, politics, sexuality, other people's private
  lives), and say so. `privacy.keep` and `privacy.never` change that, in your own words.
- You can insist on one thing, like `git add -f`: Pi asks first, and your yes wins.
- `/somni-redream` looks again at what was left out after you change the settings. `/somni-doctor privacy` goes through
  recent choices with you.
- A dream always leaves sensitive details out first. If you set `privacy.keep`, a model call of its own compares them with it, and
  only what you allowed is added.
- **`somni amnesia` [erases something for good](docs/privacy.md#erasing-something-for-good)**: the messages that say it, and
  what was built on them, from every log. Only you can run it, and you tick what goes.
- What was left out is erased once it is older than `memory.forget_after_days`. What remains of a forgotten message can no
  longer be used to check a guess at it.

**Memory**
- Dreams look for older memories that a change in your life makes doubtful, and the agent is told to check a memory's
  assumptions before relying on it.
- [`somni trace`](docs/trace.md) shows what a memory rests on and what was built on it.

**Dreams**
- **[The claim check](docs/dreams.md#the-claim-check).** Before a dream saves claims as verified, a second look checks that
  the evidence supports all of what they say. One that says too much is saved as uncertain, with the reason, for the next dream to settle. It costs one extra
  model call for a pass with verified claims; `dreams.check_claims: off` turns it off.
- A dream is no longer lost because the model left off the last closing brackets of its JSON.
- A merge that can't be verified says what to do instead. Until now its two error messages sent the dream in circles.
- A failed dream says what went wrong: the model provider, a tool, or Somni itself.

**Upgrading**
- Nothing to convert. Somni 0.11.0 can still open and use a memory that 0.12.0 has written to, but doesn't know the privacy
  settings.
- Masking starts now: earlier messages and memories are left as they are. `/somni-doctor` says how many look like they
  hold a secret.

## 0.11.0 (2026-12-07)

Dreams keep more of what you tell them.

- Two sources that disagree become one memory that says so, instead of two that contradict each other.
- Facts that arrive in pieces, over several messages or sessions, are put together.
- Dreams keep hunches as unverified memories. Independent hints add up; the same source repeated counts once.
- Daydreams write down each lasting thing you say in passing.
- A dream whose submission has a rejected part can fix it and try again, instead of losing that part. Quotes from formatted
  tool output are matched to the original.
- One pass can make up to 128 changes, so a busy day gets settled in one night.

## 0.10.0 (2026-11-28)

- **[The daily journal](docs/journal.md).** `/somni-journal` writes notes about one day from everything recorded that day, each
  citing its source.
- **[Example setups](docs/setups.md)** for a coding helper, a life coach and a game-playing agent.

**Upgrading**
- Interactive Pi now writes missing journal entries for recent days in the background, which uses your model.
  `journal.auto: off` turns that off.

## 0.9.0 (2026-11-28)

- **Better search.** `somni_search` ranks by words instead of looking for the exact text. Double quotes keep an exact phrase.
- **Search by meaning**, optional, with any OpenAI-compatible embeddings server, such as a small local model.
- **`somni merge`** brings what another copy of a memory learned into this one. The next dream settles what both changed.
- **`somni snapshot` and `somni restore`** move a whole memory as one file. There is a [guide for containers](docs/containers.md).
- Dreams work through a backlog oldest first instead of skipping older messages. Pi's footer shows how long it has been
  since the last dream.
- Citing a record twice, or leaving the status out of an update, no longer costs a dream its work.

## 0.8.0 (2026-11-26)

- **[Outcomes](docs/outcomes.md).** `somni outcome` records what happened after the agent said it was done, from CI, a
  reviewer or you. Dreams trust that over the agent's own account.
- **Standing preferences.** Say once how you want work done, and it leads the index in every session.
- **Personal memory.** Lessons about you go to `~/.somni` and follow you into every project.
- **[Sharing](docs/sharing.md).** `/somni-share` turns what memory learned about a topic into a skill for other people, with the
  evidence behind it. It refuses a draft with personal details and publishes nothing.
- **Several Pi sessions on one memory.** Each records as you, and the last one out closes it.
- Turns left undreamed when you quit are dreamed when the next session starts, if daydreams are on.

**Upgrading**
- Interactive Pi now creates `~/.somni`. `personal.path: none` turns personal memory off.

## 0.7.0 (2026-11-24)

- **[Memory over time](docs/memory-over-time.md).** Everything is dated. When the world changes, the old memory stays as
  history instead of being marked wrong. Memories that aren't used slowly fade.
- **Forgetting.** After a night dream, old messages keep only a short stub and the quotes memories rely on.
- **Deep sleep.** `/somni-deepsleep` builds one action word by trying it with real tools you allow.
- **Lighter daydreams.** They review only what is new, and can start from the session's own cached context
  (`daydreams.fork`).
- Sub-agents add what they saw to their parent's memory.
- Removed: Chel rule learning, added in 0.3.0. It didn't help in our tests.

**Upgrading**
- Forgetting is on by default, after 30 days, and can't be undone. `memory.forget_after_days: 0` keeps everything.

## 0.6.1 (2026-11-23)

- A daydream's result is announced as soon as it is saved, without waiting for its process to exit.

## 0.6.0 (2026-11-23)

Includes the work of the 0.5.0 release candidates; there was no 0.5.0.

- **[Daydreams](docs/long-sessions.md#daydreams-experimental)** (experimental): dreams that run beside a long session while it keeps
  recording.
- **[`somni.conf` and `/somni-doctor`](docs/settings.md).** Settings files for you and for each project, and an offline check.
- **[Everyday-use guide](docs/everyday-use.md)** and the `somni-memory` skill.
- **Action words** can carry their own tests, use each other, and show how their recent runs went.
- **Sturdier dreams.** They see their remaining budget, get reasons they can act on, keep their reading when a provider error
  cuts them off, and log failed attempts.
- Wiki pages can be in folders. Long logs are split into sealed, checked parts.

**Upgrading**
- Wiki links are now ordinary markdown links. `wiki.link_style: wikilink` keeps Obsidian's `[[links]]`.

## 0.4.0 (2026-11-21)

- **[Action words](docs/action-words.md)** (experimental, off by default): a dream can turn a recurring series of tool calls into
  one Python function that you can read and edit. Each is tested against recorded calls before it is saved, and runs through
  Pi's own checks.

## 0.3.0 (2026-11-20)

- The memory index is ranked by what you ask.
- Screenshots can be evidence, and Somni works better in scripted runs.
- An interrupted write is recovered, and two sessions can't record over each other.
- Optional Chel rule learning (removed in 0.7.0).

## 0.2.0 (2026-11-18)

- **[The wiki](docs/dreams.md).** Dreams gather memories into linked pages, also readable as an Obsidian vault.
- Dreams can merge memories, raise important ones, and fill gaps.
- First STATE-Bench results.

## 0.1.0 (2026-11-18)

- First packaged version: a Pi extension that records sessions, dreams them into memories that cite their evidence, and
  shows the relevant ones in later sessions.
