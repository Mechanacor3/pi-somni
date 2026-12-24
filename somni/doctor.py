#!/usr/bin/env python3
"""somni doctor: check Somni's settings, runtime and memory store, offline.

It reads the config files and the environment, checks the Python backend and the store, and
compares the features you turned on with what the store holds, so a change such as enabling
action words comes with what else it needs.  It makes no model calls and changes nothing: a
store with an interrupted write is reported, not repaired (the next Pi session recovers it).

    python3 somni/doctor.py [--cwd DIR] [--all] [--json]

Exit status: 0 when there are no errors, 1 otherwise.
"""
from __future__ import annotations

import argparse
import json
import os
import pathlib
import shutil
import subprocess
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
from somni import config as C  # noqa: E402

SHELL_TOOLS = {"bash", "sh", "shell", "zsh", "powershell", "pwsh", "cmd", "exec", "run_command", "terminal"}
LEVELS = ("error", "warn", "info", "ok")


class Report:
    def __init__(self):
        self.items = []

    def add(self, level, area, message, fix=None):
        self.items.append({"level": level, "area": area, "message": message, **({"fix": fix} if fix else {})})

    def count(self, level):
        return sum(1 for item in self.items if item["level"] == level)


def _short(path, home=None):
    home = home or os.path.expanduser("~")
    text = str(path)
    return "~" + text[len(home):] if home and home != "/" and text.startswith(home + os.sep) else text


def check_config(report, resolved):
    found = [f for f in resolved["files"] if f["exists"]]
    for f in resolved["files"]:
        if f["exists"]:
            report.add("ok", "config", f"{_short(f['path'])} ({f['label']} file, {f['settings']} setting(s))")
    if not found and not any(f["label"] == "SOMNI_CONFIG" for f in resolved["files"]):
        user = next((f["path"] for f in resolved["files"] if f["label"] == "user"), None)
        report.add("info", "config", "no config file; every setting comes from the environment or its default",
                   f"`{_short(ROOT / 'bin' / 'somni')} config template` prints one listing every setting; save it as "
                   f"{_short(user)} or .pi/somni.conf" if user else None)
    for problem in resolved["errors"]:
        where = f"{_short(problem['file'])}:{problem['line']}" if problem.get("line") else _short(problem.get("file") or "env")
        report.add("error", "config", f"{where}: {problem['message']}", "this setting keeps its previous value until fixed")
    for problem in resolved["warnings"]:
        where = (f"{_short(problem['file'])}:{problem['line']}: " if problem.get("line")
                 else f"{_short(problem['file'])}: " if problem.get("file") else "")
        report.add("warn", "config", where + problem["message"])


def check_runtime(report, values, live):
    python = values["store.python"]
    exe = shutil.which(python) if not os.path.isabs(python) else (python if os.path.exists(python) else None)
    if not exe:
        report.add("error", "runtime", f"backend Python {python!r} was not found", "set store.python to a Python 3.10+ interpreter")
        return
    try:
        out = subprocess.run([exe, "-I", "-c", "import sys; print('%d.%d.%d' % sys.version_info[:3])"],
                             capture_output=True, text=True, timeout=20)
        version = out.stdout.strip()
        major, minor = (int(x) for x in version.split(".")[:2])
    except (OSError, ValueError, subprocess.SubprocessError):
        report.add("error", "runtime", f"could not run backend Python {exe}")
        return
    if (major, minor) < (3, 10):
        report.add("error", "runtime", f"backend Python {exe} is {version}; Somni needs 3.10 or newer",
                   "set store.python to a newer interpreter")
    else:
        report.add("ok", "runtime", f"backend Python {version} ({exe})")
    if values["recording.image_max_edge"]:
        pil = subprocess.run([exe, "-I", "-c", "import PIL; print(PIL.__version__)"], capture_output=True, text=True, timeout=20)
        if pil.returncode:
            report.add("error", "runtime", "recording.image_max_edge needs Pillow, which the backend Python lacks",
                       f"`{exe} -m pip install pillow`, or set recording.image_max_edge: 0")
        else:
            report.add("ok", "runtime", f"Pillow {pil.stdout.strip()} for thumbnails")
    if not live:
        pi = shutil.which("pi")
        report.add("ok" if pi else "info", "runtime", f"pi on PATH ({pi})" if pi else "pi is not on PATH; fine if you start it another way")


def _inspect_store(report, area, workspace, subject):
    """Verify under the normal lock, without finishing an interrupted write or erasure."""
    from somni.store import AMNESIA_READY, SomniMemory
    memory = SomniMemory(workspace, subject)
    with memory._locked():
        if any(os.path.lexists(memory.store / marker) for marker in (".transaction.json", AMNESIA_READY)):
            report.add("warn", area, f"an interrupted write is pending at {_short(workspace)}",
                       "open the store in Pi to finish recovery, then run doctor again")
            return None
        return memory._load_locked()


def _check_claim_room(report, area, memory):
    """Warn while there is still room: at the limit, a dream that adds or corrects anything saves nothing."""
    from somni.memory.constants import LIMIT_KEYS
    held, limit = len(memory.claims), memory._limit("max_claims")
    if held <= 0.8 * limit:
        return
    most = LIMIT_KEYS["max_claims"]
    fix = (f"close Pi, take a somni snapshot, then set max_claims to {most} under limits in "
           f"{_short(memory.store / 'manifest.json')}" if limit < most else
           "keep a somni snapshot, then move the store away: the next session starts a new one")
    report.add("warn", area, f"this memory holds {held} of {limit} claims, counting replaced and retracted ones. "
               + ("Dreams can't save anything new" if held >= limit else "When it is full, dreams can't save anything new"), fix)


def check_personal(report, values, cwd, env, session):
    """A live session supplies its actual destination. Offline, describe both meanings of auto."""
    from somni.store import PERSONAL_SUBJECT, STORE_DIR, _no_symlink

    setting = values["personal.path"].strip()
    if "personalPath" in session:
        path = session["personalPath"]
        mode = "in this session"
        if path is None and setting == "auto" and env.get("SOMNI_DAYDREAM") != "1":
            mode += " (auto enables it only in interactive Pi)"
    elif env.get("SOMNI_DAYDREAM") == "1" or setting in ("", "none"):
        path, mode = None, "for daydreams" if env.get("SOMNI_DAYDREAM") == "1" else "by configuration"
    else:
        path = "~/.somni" if setting == "auto" else setting
        mode = "in interactive Pi (off in scripted runs)" if setting == "auto" else "for interactive and scripted Pi"
    if not path:
        report.add("info", "personal", f"personal memory is off {mode}. Dreams skip personal changes and keep valid project work.")
        return

    fix = "set personal.path to a separate writable directory in your own config, or use none to turn it off"
    if path == "~" or path.startswith("~/"):
        path = pathlib.Path(env.get("HOME") or os.path.expanduser("~")) / path[2:]
    workspace = pathlib.Path(os.path.abspath(pathlib.Path(cwd) / path))
    store = workspace / STORE_DIR
    destination = _short(workspace, env.get("HOME"))
    if workspace == pathlib.Path(values["store.path"]):
        report.add("error", "personal", f"personal.path and store.path both point to {destination}", fix)
        return
    if session.get("personal") is False:
        report.add("error", "personal", f"Pi could not open personal memory at {destination}", fix)
        return
    try:
        _no_symlink(store)
        if not os.path.lexists(store):
            parent = workspace
            while not parent.exists() and parent != parent.parent:
                parent = parent.parent
            if not parent.is_dir() or not os.access(parent, os.W_OK | os.X_OK):
                report.add("error", "personal", f"cannot create personal memory at {destination}", fix)
            else:
                report.add("info", "personal", f"personal memory is enabled {mode} at {destination}. "
                           "The first session that uses it creates the store.")
            return
        if not store.is_dir():
            report.add("error", "personal", f"{_short(store)} must be a directory", fix)
            return
        memory = _inspect_store(report, "personal", workspace, PERSONAL_SUBJECT)
        if memory is None:
            return
        if memory.state["phase"] != "closed":
            report.add("error", "personal", f"personal memory at {destination} is open for recording. Dreams cannot save facts there.", fix)
            return
        if not os.access(store, os.W_OK | os.X_OK) or any(
                not os.access(store / name, os.W_OK) for name in ("transcript.jsonl", "notes.jsonl", "dreams.jsonl")):
            report.add("error", "personal", f"personal memory at {destination} is read-only", fix)
            return
        report.add("ok", "personal", f"personal memory is on {mode} at {destination}. Store verified.")
        _check_claim_room(report, "personal", memory)
    except (ValueError, OSError, KeyError, TypeError, AttributeError, RuntimeError):
        report.add("error", "personal", f"cannot verify {destination} as a personal store. Check its identity, files and permissions.", fix)


def check_store(report, values, cwd, session=None):
    """Returns (memory or None, store dir)."""
    workspace = pathlib.Path(values["store.path"])
    store = workspace / "somni-v1"
    default = pathlib.Path(cwd) / ".pi" / "somni"
    if workspace.resolve() != default.resolve() and (default / "somni-v1").is_dir():
        report.add("warn", "store", f"store.path points at {_short(workspace)}, but {_short(default)} also holds a store; "
                   "sessions here no longer use it", "move it there, or set store.path back")
    if not store.is_dir():
        report.add("info", "store", f"no store yet at {_short(workspace)}; the first Pi session creates it")
        return None, store
    _git_check(report, workspace)
    try:
        manifest = json.loads((store / "manifest.json").read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        report.add("error", "store", f"cannot read the store manifest: {exc}")
        return None, store
    subject = values["store.subject"]
    if manifest.get("subject_id") != subject:
        report.add("error", "store", f"the store belongs to subject {manifest.get('subject_id')!r}, but store.subject is {subject!r}",
                   f"set store.subject: {manifest.get('subject_id')}, or point store.path at another store")
        return None, store
    try:
        memory = _inspect_store(report, "store", workspace, subject)
        if memory is None:
            return None, store
        status = memory.status()
    except (OSError, ValueError) as exc:
        report.add("error", "store", f"the store failed verification: {exc}", "keep a copy before changing anything in it")
        return None, store
    claims = sum(status["active_claims_by_status"].values())
    report.add("ok", "store", f"{_short(workspace)}: verified; {status['transcript_count']} records, {claims} active claims, "
               f"{len(memory.pages)} pages, {status['dream_count']} dreams, {len(status['action_words'])} action words")
    limit = status["limits"].get("max_transcript_records")
    if limit and status["transcript_count"] > 0.9 * limit:
        report.add("warn", "store", f"the transcript holds {status['transcript_count']} of {limit} records",
                   "raise max_transcript_records in manifest.json limits, or archive the store")
    _check_claim_room(report, "store", memory)
    records, held = memory.secrets_held()
    if values["privacy.filter"] is False:
        held_back = [f"what you put off limits ({values['privacy.never']})"] if values["privacy.never"] else []
        if values["privacy.secrets"] != "keep":
            held_back.append(f"secrets (privacy.secrets is {values['privacy.secrets']})")
        report.add("info", "store", "privacy.filter is off: Somni remembers everything, health and money included"
                   + (f", except {' and '.join(held_back)}" if held_back else "") + ". `/somni-privacy` turns it on again")
    if values["privacy.secrets"] == "keep":
        report.add("info", "store", f"privacy.secrets is keep: passwords and keys are written to memory in full ({records} message(s) "
                   f"and {held} memory(s) hold one); anyone who can read {_short(workspace)} can read them")
    elif records or held:
        report.add("warn", "store", f"{records} message(s) and {held} memory(s) hold what looks like a password or key, from before "
                   "Somni masked them or while that was turned down", "change the ones that matter")
    if recent := memory.privacy_review():
        report.add("info", "store", f"dreams left out {len(recent)} thing(s) you said recently, for privacy "
                   f"({'; '.join(sorted({item['about'] for item in recent}))}); `/somni-doctor privacy` goes through them with you")
    failures = status.get("dream_failures") or {}
    if failures.get("total"):
        causes = ", ".join(f"{k} {v}" for k, v in sorted(failures["by_cause"].items()))
        report.add("info", "store", f"{failures['total']} dream attempt(s) committed nothing ({causes}); "
                   "see somni-v1/dream-failures.jsonl")
        bugs = failures.get("by_category", {}).get("somni_bug")
        if bugs:
            report.add("warn", "store", f"{bugs} of them look like faults in Somni itself",
                       "please report them, with the somni_bug lines of somni-v1/dream-failures.jsonl (read them first)")
    if status["phase"] == "open" and not (session or {}).get("writable"):
        report.add("info", "store", "a session is open on this store (recording now, or a session ended without closing)")
    return memory, store


def _git_check(report, workspace):
    git = shutil.which("git")
    if not git:
        return
    inside = subprocess.run([git, "-C", str(workspace), "rev-parse", "--is-inside-work-tree"],
                            capture_output=True, text=True, timeout=20)
    if inside.returncode or inside.stdout.strip() != "true":
        return
    ignored = subprocess.run([git, "-C", str(workspace), "check-ignore", "-q", "somni-v1"], capture_output=True, timeout=20)
    if ignored.returncode == 1:
        report.add("warn", "store", f"{_short(workspace)} is inside a Git repository and not ignored; it holds what the "
                   "agent saw, which can include file contents and command output",
                   f"add {_short(workspace)}/ to .gitignore")


def check_features(report, values, memory, store, session):
    from somni import actions as A
    from somni.memory.words import OLD_SOURCE
    words = memory.action_words() if memory else {}
    try:
        catalog = set(memory.action_tool_catalog()) if memory else set()
    except Exception:  # an older or damaged cache must not stop the report
        catalog = set(memory._read_action_tools()) if memory else set()
    live_tools = set(session.get("tools") or [])
    seen = catalog | live_tools
    allow = values["actions.tools"]
    if not values["store.record"]:
        report.add("info", "features", "store.record is false: sessions use memory but record nothing")
    if values["actions.enabled"]:
        if allow is None:
            shells = sorted(SHELL_TOOLS & seen)
            if shells:
                report.add("warn", "features", f"action words may call any tool, including {', '.join(shells)}",
                           "set actions.tools to the tools words may call, such as [read, grep]")
            else:
                report.add("ok", "features", "action words on; words may call any non-Somni tool")
        elif not allow:
            report.add("warn", "features", "actions.tools is an empty list, so words can call no tool",
                       "list the tools words may call, or remove actions.tools to allow all")
        else:
            unknown = sorted(set(allow) - seen) if seen else []
            if unknown:
                report.add("warn", "features", f"actions.tools names tools no recorded session offered: {', '.join(unknown)}",
                           "check the spelling; MCP tools are named mcp__SERVER__TOOL")
            else:
                report.add("ok", "features", f"action words on, limited to {len(allow)} tool(s)")
        if memory and not catalog:
            report.add("info", "features", "no tool calls recorded yet; dreams write words from recorded sessions")
        if session and "read" not in live_tools and live_tools:
            report.add("info", "features", "the read tool is off, so Pi doesn't list Somni's skills; the index carries the "
                       "short word guide instead")
    elif words:
        report.add("info", "features", f"the store has {len(words)} action word(s), not loaded because actions.enabled is false",
                   "set actions.enabled: true to use them")
    if values["actions.enabled"] and words:
        for name, by in sorted(memory.word_verdicts(words).items()):
            if by["fail"] >= 2 and not by["pass"]:
                report.add("warn", "features", f"action word {name} was used in {by['fail']} sessions that were judged failed and in none that "
                           "passed. It may run without doing what it says",
                           f"read actions/{name}.py, try it yourself, and correct or delete the file; or ask the next /somni-dream to repair it")
        for name, runs in sorted(memory.word_runs(words, per_word=10).items()):
            runs = [run for run in runs if run.get("stale") != OLD_SOURCE]
            denied = sum(run["confirmed"] is False for run in runs)
            if denied >= 3 and denied * 2 > len(runs):
                report.add("warn", "features", f"action word {name} said {denied} of its last {len(runs)} times that it had no effect",
                           f"read actions/{name}.py, or ask the next /somni-dream to repair it")
    folder = store / "actions"
    if folder.is_dir():
        for path in sorted(folder.glob("*.py")):
            try:
                info = A.parse(path.read_text(encoding="utf-8"))
                if info["name"] != path.stem:
                    report.add("error", "features", f"actions/{path.name} defines {info['name']}; the file and function "
                               "names must match", f"rename the file to {info['name']}.py")
            except (A.ActionError, OSError, UnicodeDecodeError) as exc:
                report.add("error", "features", f"actions/{path.name}: {exc}",
                           "fix the file; until then Pi warns and keeps the previous version")
    turns, minutes = values["daydreams.every_turns"], values["daydreams.every_minutes"]
    if turns or minutes:
        if not values["store.record"]:
            report.add("warn", "features", "daydreams are on, but store.record is false; only a recording session starts them",
                       "set store.record: true, or turn daydreams off")
        command = values["daydreams.command"]
        if command and not shutil.which(command) and not os.path.exists(command):
            report.add("error", "features", f"daydreams.command {command!r} was not found")
        when = f"every {turns} turns" if turns else f"every {minutes} minutes"
        model = values["daydreams.model"] or "the session's model"
        report.add("ok", "features", f"daydreams {when}, at most {values['daydreams.per_hour']} per hour, with {model}")
    index = store / "vault" / "index.md"
    if index.is_file():
        text = index.read_text(encoding="utf-8", errors="replace")
        rendered = "wikilink" if "[[" in text else "markdown" if "](" in text else None
        if rendered and rendered != values["wiki.link_style"]:
            report.add("info", "features", f"the vault was rendered with {rendered} links; it switches to "
                       f"{values['wiki.link_style']} at the next dream or wiki pass")


def check_keen(report, values, memory, workspace):
    """Keen Mind: say what the archive holds when it's on, and that one is left over when it's off."""
    from somni import keen as K
    path = K.archive_path(workspace)
    on = values["keen_mind.enabled"]
    if not path.exists():
        if on:
            report.add("info", "keen", "Keen Mind is on; the archive starts at the next sync (session start or night dream)")
        return
    if path.stat().st_mode & 0o077:
        report.add("warn", "keen", f"{_short(path)} can be read by other users; it holds the original words of records",
                   f"chmod 600 {_short(path)}")
    _git_ignored(report, workspace, K.DIR)
    if not on:
        report.add("info", "keen", f"Keen Mind is off, but {_short(path)} still holds original words of records",
                   "`somni keen erase` deletes it, or turn keen_mind.enabled back on")
        return
    if memory is None:
        return
    try:
        stats = K.stats(memory)
    except Exception as exc:  # a damaged archive must not stop the report
        report.add("error", "keen", str(exc), "until the archive works again, nights keep every record whole")
        return
    days = values["keen_mind.keep_days"]
    kept = f"for {days} days" if days else "until you erase them with `somni amnesia`"
    report.add("ok", "keen", f"Keen Mind on: {stats['held']} original(s) kept {kept}, {stats['forgotten_held']} of them forgotten "
               f"by Somni; {stats['bytes'] // 1024} KiB" + (f"; {stats['waiting']} wait for the next sync" if stats["waiting"] else ""))


def _git_ignored(report, workspace, name):
    git = shutil.which("git")
    if not git:
        return
    inside = subprocess.run([git, "-C", str(workspace), "rev-parse", "--is-inside-work-tree"],
                            capture_output=True, text=True, timeout=20)
    if inside.returncode or inside.stdout.strip() != "true":
        return
    if subprocess.run([git, "-C", str(workspace), "check-ignore", "-q", name], capture_output=True, timeout=20).returncode == 1:
        report.add("warn", "keen", f"{_short(workspace)}/{name} is inside a Git repository and not ignored",
                   f"add {_short(workspace)}/{name}/ to .gitignore")


def run(cwd, env=None, session=None):
    env = dict(os.environ if env is None else env)
    report = Report()
    resolved = C.resolve(cwd, env)
    values = {key: item["value"] for key, item in resolved["settings"].items()}
    if values["privacy.filter"] is False and resolved["settings"]["privacy.secrets"]["source"] == "default":
        values["privacy.secrets"] = "keep"  # as privacy.secrets_mode reads it
    check_config(report, resolved)
    check_runtime(report, values, live=bool(session))
    memory, store = check_store(report, values, cwd, session)
    check_personal(report, values, cwd, env, session or {})
    check_features(report, values, memory, store, session or {})
    check_keen(report, values, memory, store.parent)
    return {"version": _version(), "cwd": str(cwd), "settings": resolved["settings"], "files": resolved["files"],
            "items": report.items, "errors": report.count("error"), "warnings": report.count("warn")}


def _version():
    try:
        return json.loads((ROOT / "package.json").read_text(encoding="utf-8"))["version"]
    except (OSError, ValueError, KeyError):
        return "unknown"


def render(result, *, show_all=False):
    marks = {"error": "✗", "warn": "!", "info": "·", "ok": "✓"}
    out = [f"Somni doctor (pi-somni {result['version']})", ""]
    for area in ("config", "runtime", "store", "personal", "features"):
        items = [i for i in result["items"] if i["area"] == area]
        if not items:
            continue
        out.append(area.capitalize())
        for item in items:
            out.append(f"  {marks[item['level']]} {item['message']}")
            if item.get("fix"):
                out.append(f"      fix: {item['fix']}")
        out.append("")
    rows = [(key, item) for key, item in result["settings"].items() if show_all or item["source"] != "default"]
    out.append("Settings" + ("" if show_all else " (changed from the default; --all shows every one)"))
    if not rows:
        out.append("  (all at their defaults)")
    width = max((len(k) for k, _ in rows), default=0)
    for key, item in rows:
        value = item["value"]
        if key == "store.path":
            shown = _short(value)
        elif isinstance(value, str) and value and "\n" not in value:
            shown = value
        else:
            shown = json.dumps(value, ensure_ascii=False)
        if len(shown) > 60:
            shown = "..." + shown[-57:] if key == "store.path" else shown[:57] + "..."
        source = item["source"]
        source = _short(source) if not source.startswith(("env ", "default")) else source
        out.append(f"  {key.ljust(width)}  {shown}  ({source})")
    out.append("")
    summary = f"{result['errors']} error(s), {result['warnings']} warning(s)"
    out.append(summary if result["errors"] or result["warnings"] else "No problems found.")
    return "\n".join(out) + "\n"


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--cwd", default=os.getcwd(), help="the directory Pi starts in (default: here)")
    ap.add_argument("--all", action="store_true", help="list every setting, not only changed ones")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--session-json", help=argparse.SUPPRESS)  # live facts from a running Pi session
    args = ap.parse_args(argv)
    session = json.loads(args.session_json) if args.session_json else None
    result = run(pathlib.Path(args.cwd).resolve(), session=session)
    sys.stdout.write(json.dumps(result, ensure_ascii=False) + "\n" if args.json else render(result, show_all=args.all))
    return 1 if result["errors"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
