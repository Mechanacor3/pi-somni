# Release notes

## 0.12.0 (not released yet)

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
- What was left out is erased once it is older than `memory.forget_after_days`. What remains of a forgotten message can no
  longer be used to check a guess at it.

**Memory**
- Dreams look for older memories that a change in your life makes doubtful, and the agent is told to check a memory's
  assumptions before relying on it.
- [`somni trace`](docs/trace.md) shows what a memory rests on and what was built on it.

**Dreams**
- A failed dream says what went wrong: the model provider, a tool, or Somni itself.
- Evidence can name its kind, and a mismatch says how to fix it.
