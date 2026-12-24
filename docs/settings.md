# Settings and `somni doctor`

For a starting point that fits your kind of work, see the [profiles](profiles/README.md).

Settings live in a YAML-style file. `~/.config/somni/somni.conf` (or `$XDG_CONFIG_HOME/somni/somni.conf`) holds your
personal defaults, and `.pi/somni.conf` in the directory where you start Pi holds settings for one project:

```yaml
# .pi/somni.conf
actions:
  enabled: true
  tools: [read, grep, mcp__tracker__get_issue]
daydreams:
  every_minutes: 30
wiki.link_style: wikilink      # a dotted key works too
```

For each setting, an environment variable that is set wins, then your own file for this project if you have one, then the
project file, then the user file, then the default. Your own file for one project is in `~/.config/somni/projects/`;
[`/somni-privacy`](privacy.md#everywhere-or-in-one-project) makes it when you choose "in this project only", and `/somni-doctor` shows its
name. `SOMNI_CONFIG=/path/file` reads that one file instead of all of them, and `SOMNI_CONFIG=none` reads none. The
format is a strict subset of YAML: nested `key: value` maps indented with spaces, `#` comments, `[a, b]` and `- item`
lists, `{a: 1}` maps, quoted strings, and `|` or `>` blocks for long text. A misspelled key, a value of the wrong
type, or a section used as a setting is reported with its file and line, and that setting keeps its previous value.
Pi warns about these at session start.

A project's file can arrive with a cloned repository, and Somni reads it before you have said whether you trust the
project. So the settings marked "Your own file only" below are ignored there, with a warning: they choose a program to
run, or where your memory is kept or sent. (A project may still turn personal memory off with `personal.path: none`.) Set them in your own file, in `SOMNI_CONFIG`'s file or in the environment.

`/somni-doctor` (or `/somni-doctor all`) checks everything offline, without a model call. The same check runs outside
Pi as `bin/somni doctor` from the package directory, and `--json` gives a machine-readable report. It shows:
- the config files it read, and each problem with its file and line;
- the backend Python (3.10+), and Pillow when thumbnails are on;
- the store: verified, its counts, a subject mismatch, a full transcript, failed dreams, and a store inside a Git
  repository that doesn't ignore it;
- what a feature change needs. Examples: action words that may call a shell tool, an allowlist naming a tool no
  session offered, words in the store that aren't loaded, a word file that won't parse, daydreams without recording,
  a vault that will switch link style at the next pass;
- every setting that differs from its default, with where it came from.

It changes nothing. A store with an interrupted write is reported, not repaired; the next Pi session recovers it.
`bin/somni config template` prints a commented file listing every setting at its default, and
`bin/somni config show` prints each setting's value and source.

| Config key | Environment variable | Default | Meaning |
|---|---|---|---|
| `store.path` | `SOMNI_WORKSPACE` | `.pi/somni` | Where the memory store lives. Relative paths are relative to the directory Pi starts in |
| `store.subject` | `SOMNI_SUBJECT` | `pi` | Identity bound into the store's manifest |
| `store.record` | `SOMNI_RECORD` | on | Record sessions automatically. `false` keeps memory retrieval but records nothing (a testbed driver may record instead) |
| `store.python` | `SOMNI_PYTHON` | `python3` | Interpreter for the backend. The config files themselves are read with `SOMNI_PYTHON` from the environment, or `python3`. Your own file only |
| `personal.path` | `SOMNI_PERSONAL` | `auto` | Your personal memory, shared by every project: lessons about you (preferences, how you work) that dreams file there instead of the project's store. `auto` is `~/.somni` in interactive Pi and off in scripted runs (print, JSON or RPC mode); `none` turns it off; a path uses that store everywhere. Your own file only |
| `personal.never_share` | `SOMNI_NEVER_SHARE` | none | Comma-separated names that `/somni-share` must never write, such as your name, your team's or a client's. Your username, the machine's name and your git name and email are refused anyway |
| `privacy.keep` | `SOMNI_PRIVACY_KEEP` | nothing sensitive | Sensitive things Somni may remember, in your own words, such as `allergies and what I eat`. Your file for one project adds to your list for all of them. See [Privacy](privacy.md). Your own file only |
| `privacy.never` | `SOMNI_PRIVACY_NEVER` | secrets only | Things Somni must not remember even if asked, in your own words. A project's file can add to this list |
| `privacy.secrets` | `SOMNI_PRIVACY_SECRETS` | `mask` | Passwords, keys and tokens in what Somni writes. `mask` removes them; `hint` leaves the start and end of an API key, enough to tell which one it was; `keep` writes them in full, for an agent that has to use or report them. See [Privacy](privacy.md#turning-it-down). Your own file only |
| `privacy.filter` | `SOMNI_PRIVACY_FILTER` | on | `off` keeps everything: sensitive details and secrets are remembered like anything else, in memory and the journal. What you put under `privacy.never`, or set for `privacy.secrets`, still holds. `/somni-privacy` switches it. See [Privacy](privacy.md#keep-everything). Your own file only |
| `index.bytes` | `SOMNI_INJECT_BYTES` | `4096` | Size of the memory index injected before each prompt (256–8192) |
| `recording.tool_result_bytes` | `SOMNI_TOOL_RESULT_BYTES` | `4096` | Tool result text kept per record, in UTF-8 bytes (512–8000) |
| `recording.digest_tools` | `SOMNI_DIGEST_TOOLS` | `stream_read` | Tools whose text output is recorded as a byte count and SHA-256 beside their arguments. An empty list disables this |
| `recording.shown` | `SOMNI_TRACE_SHOWN` | off | Record with each reply, and each dream pass, which memories the model had been shown, so `somni trace` can follow a memory into what the agent said and dreamed |
| `recording.image_bytes` | `SOMNI_IMAGE_BYTES` | `262144` | Stored bytes per image. `0` disables image capture (0–2097152) |
| `recording.image_max_edge` | `SOMNI_IMAGE_MAX_EDGE` | `0` | Optional thumbnail edge in pixels. Needs Pillow in the backend's Python (0–4096) |
| `dreams.records` | `SOMNI_DREAM_RECORDS` | `120` | Transcript records one `/somni-dream` pass reviews. With more waiting, a night works through them oldest first, one pass per part (1–120) |
| `dreams.max_passes` | `SOMNI_DREAM_MAX_PASSES` | `4` | Passes one `/somni-dream` runs through a backlog before leaving the rest for the next one (1–50) |
| `dreams.status_line` | `SOMNI_DREAM_STATUS` | on | Show in Pi's footer how many of your turns no dream has reviewed, and when the last dream ran |
| `dreams.check_claims` | `SOMNI_CHECK_CLAIMS` | on | Before a dream's claims are saved as verified, one extra model call checks that the records they cite support all of what they say. See [Dreams](dreams.md#the-claim-check) |
| `dreams.record_bytes` | `SOMNI_DREAM_RECORD_BYTES` | `1500` | Text excerpt per dream record, in UTF-8 bytes, including the truncation marker (64–8192) |
| `dreams.max_reads` | `SOMNI_DREAM_MAX_READS` | `16` | Somni evidence reads per dream or wiki turn (1–64) |
| `dreams.max_images` | `SOMNI_DREAM_MAX_IMAGES` | `16` | Distinct images a dream may view, including those attached to its prompt (0–64) |
| `dreams.max_submissions` | `SOMNI_DREAM_MAX_SUBMISSIONS` | `3` | `somni_dream` attempts per dream (1–10) |
| `dreams.cache_minutes` | `SOMNI_DREAM_CACHE_MINUTES` | `60` | How long an interrupted dream's evidence reads are offered to a retry on the same records. `0` disables (0–10080) |
| `dreams.lenient_image_evidence` | `SOMNI_LENIENT_IMAGE_EVIDENCE` | off | Keep a citation's `{ref}` when only its image is wrong, downgrading the claim to uncertain if needed |
| `memory.forget_after_days` | `SOMNI_FORGET_AFTER_DAYS` | `30` | After a night dream, transcript records older than this keep only a stub: the start of their text, the quotes claims cite, and their place in the hash chain. See [Memory over time](memory-over-time.md). `0` keeps every record in full, and so does a value that isn't a number of days (0–36500) |
| `memory.decay` | `SOMNI_MEMORY_DECAY` | `0.5` | How fast a claim fades when it isn't seen or used: the decay rate in ACT-R's base-level activation. `0` ranks claims by how often they were used, ignoring time (0–1) |
| `search.embeddings_url` | `SOMNI_EMBEDDINGS_URL` | `` | An OpenAI-compatible embeddings endpoint (`http://127.0.0.1:8091/v1/embeddings` for a local llama.cpp server). `somni_search` then ranks by meaning as well as words; `somni embed` builds the cache ahead. Empty: words only. Your own file only |
| `search.embeddings_model` | `SOMNI_EMBEDDINGS_MODEL` | `` | The model name sent to that endpoint |
| `search.embeddings_query_prefix` | `SOMNI_EMBEDDINGS_QUERY_PREFIX` | `` | Text put before each search query, for models trained with one (bge: `Represent this sentence for searching relevant passages: `) |
| `search.embeddings_cache` | `SOMNI_EMBEDDINGS_CACHE` | embeddings.sqlite beside the store | The SQLite file holding vectors, outside the store's hash chain; copies of a store can share one |
| `keen_mind.enabled` | `SOMNI_KEEN_MIND` | off | Keen Mind: keep the original words of records beside the store, so a forgotten record can be read again in full (`somni_exact`). Off by default; only your own file or environment can turn it on. See [Keen Mind](keen-mind.md). Your own file only |
| `keen_mind.keep_days` | `SOMNI_KEEN_MIND_KEEP_DAYS` | `0` | Days Keen Mind keeps an original. 0 keeps it until you erase it with `somni amnesia` (0–36500) |
| `merge.forgetting` | `SOMNI_MERGE_FORGETTING` | `wins` | What `somni merge` does with a shared record one side forgot. `wins` forgets it here too; `conflict` stops the merge and lists them; `keep` takes the whole text back from the side that still has it |
| `wiki.link_style` | `SOMNI_LINK_STYLE` | `markdown` | Vault links: `markdown` (relative `[Title](path.md)`) or `wikilink` (Obsidian `[[slug\|Title]]`) |
| `wiki.page_guide` | `SOMNI_PAGE_GUIDE` | practical playbook guidance | Replaces the default wiki-writing guidance |
| `actions.enabled` | `SOMNI_ACTIONS` | off | [Action words](action-words.md): dreamed Python functions that call session tools, registered as Pi tools |
| `actions.tools` | `SOMNI_ACTION_TOOLS` | all non-Somni tools | The tools action words may call |
| `actions.max_calls` | `SOMNI_ACTION_MAX_CALLS` | `16` | Tool calls per action word run (1–64) |
| `deepsleep.tools` | `SOMNI_DEEPSLEEP_TOOLS` | `` | Tools `/somni-deepsleep` may call for real, directly or from a draft word, to try a procedure before defining it. Every call is recorded. Empty: deep sleep builds from recorded calls only |
| `daydreams.every_turns` | `SOMNI_DAYDREAM_EVERY_TURNS` | `0` | Start a daydream (see [Daydreams](long-sessions.md#daydreams-experimental)) after this many model turns. `0` is off (0–10000) |
| `daydreams.every_minutes` | `SOMNI_DAYDREAM_EVERY_MINUTES` | `0` | Or start one on this interval. `0` is off (0–1440) |
| `daydreams.per_hour` | `SOMNI_DAYDREAM_PER_HOUR` | `4` | At most this many daydreams start per hour (1–60) |
| `daydreams.model` | `SOMNI_DAYDREAM_MODEL` | the session's model | Model for daydreams, as `provider/id` |
| `daydreams.thinking` | `SOMNI_DAYDREAM_THINKING` | Pi's default | Thinking level for daydreams |
| `daydreams.timeout_seconds` | `SOMNI_DAYDREAM_TIMEOUT_SECONDS` | `300` | Stop a daydream that runs longer (10–7200) |
| `daydreams.fork` | `SOMNI_DAYDREAM_FORK` | off | Run each daydream as a fork of the session, so it starts from the session's own context and prompt cache instead of a cold prompt. Needs a saved session and the session's model |
| `daydreams.prompt_bytes` | `SOMNI_DAYDREAM_PROMPT_BYTES` | `16384` | Size of the record listing in a daydream's prompt, newest first. Tool results appear as one-line stubs the daydream can read in full with `somni_search "t000123"` (2048–131072) |
| `daydreams.max_reads` | `SOMNI_DAYDREAM_MAX_READS` | `6` | Somni evidence reads per daydream (at most `dreams.max_reads`) (1–64) |
| `daydreams.focus` | `SOMNI_DAYDREAM_FOCUS` | lessons from the newest records: what you said, facts found, steps that worked or failed | Focus text passed to the daydream's `/somni-dream` |
| `daydreams.command` | `SOMNI_DAYDREAM_COMMAND` | the running Pi | Command used to start the daydream's Pi. Your own file only |
| `journal.projects` | `SOMNI_JOURNAL_PROJECTS` | `[]` | Named project directories for the [combined journal](journal.md), e.g. `[garden=~/work/garden, shop=~/work/shop]`. Your own file only |
| `journal.auto` | `SOMNI_JOURNAL` | `auto` | Write the [daily journal](journal.md) in the background for recent past days with missing or stale entries. `auto` does it in interactive Pi, `on` in every mode, `off` leaves it to `/somni-journal` |
| `journal.catch_up_days` | `SOMNI_JOURNAL_CATCH_UP_DAYS` | `3` | How many of the most recent past days with records the background catch-up looks at (1–31) |
| `journal.timeout_seconds` | `SOMNI_JOURNAL_TIMEOUT_SECONDS` | `600` | Stop a background journal pass that runs longer (30–7200) |
| | `SOMNI_CONFIG` | unset | Config file to read instead of the user and project files; `none` reads none |
| | `SOMNI_RUN_LABEL` | unset | Label on each recorded event, up to 96 UTF-8 bytes |
| | `SOMNI_TAGS` | unset | JSON array of up to eight printable tags, each up to 96 UTF-8 bytes |
| | `SOMNI_DAYDREAM` | unset | Set by Somni in a daydream worker |
| | `SOMNI_DAYDREAM_PERSONAL` | unset | Set by Somni when a daydream can defer evidence for personal review |
| | `SOMNI_DAYDREAM_FORK_OF` | unset | Set by Somni in a forked daydream worker: the parent session's ID |
| | `SOMNI_JOURNAL_WORKER` | unset | Set by Somni in a background journal worker |
| | `SOMNI_STORE` | unset | Path to an alternative `store.py` (development) |
| | `SOMNI_NOW` | unset | Fixed current time (ISO 8601), for tests and benchmarks that simulate days |
| | `SOMNI_SESSION_ROLE` | unset | `peer` or `contributor`: how this session records when another session owns the memory. Default: `peer` for interactive Pi (your own words count, it may save notes), `contributor` otherwise (sub-agents, scripts) |

`SOMNI_RUN_LABEL`, `SOMNI_TAGS`, `SOMNI_CONFIG`, `SOMNI_DAYDREAM`, `SOMNI_DAYDREAM_FORK_OF` and `SOMNI_STORE` are environment-only: they are set
per run or by Somni itself.
