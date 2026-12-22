#!/usr/bin/env python3
"""Which of the made-up users in docs/profiles does a change touch?

  python3 tests/profiles.py v0.14.2     compare this working copy with a release (any Git revision)

For each profile: settings that no longer work, defaults that moved under it, and changed docs it relies on. The setting
names a page sets or mentions, and the docs it links, are what it relies on. Free: no model, no network. It can't see a
slower start or a changed prompt, so read the end of each page too (docs/profiles/README.md, "Asking them about a change").
"""
import argparse
import pathlib
import re
import subprocess
import sys
import tempfile
import types

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from somni import config as current  # noqa: E402

PAGES = ROOT / "docs" / "profiles"
OWN, PROJECT = "~/.config/somni/somni.conf", ".pi/somni.conf"


def profiles():
    """{name: page text}, without the index."""
    return {path.stem: path.read_text() for path in sorted(PAGES.glob("*.md")) if path.name != "README.md"}


def configs(text):
    """[(the file it is for, its text)]: every YAML example, whose first line names the file."""
    return [(re.match(r"# (\S+)", block)[1], block) for block in re.findall(r"^```yaml\n(.*?)^```", text, re.M | re.S)]


def resolve(text, config=current):
    """Read a page's examples the way Somni would, each from the place it is for."""
    with tempfile.TemporaryDirectory() as tmp:
        home, project = pathlib.Path(tmp, "home"), pathlib.Path(tmp, "project")
        env = {"HOME": str(home)}
        for name, body in configs(text):
            if name not in (OWN, PROJECT):
                env["SOMNI_CONFIG"] = str(home / name)
            path = project / name if name == PROJECT else home / name.removeprefix("~/")
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(body)
        return config.resolve(project, env)


def settings_set(text):
    return {key for _, body in configs(text) for key in current.flatten(current.parse(body))}


def settings_named(text, config=current):
    """Settings the page's prose counts on, by config key or by environment variable."""
    prose = re.sub(r"^```yaml\n.*?^```", "", text, flags=re.M | re.S)
    return {s.key for s in config.SETTINGS if f"`{s.key}`" in prose or re.search(rf"\b{s.env}\b", prose)}


def docs_linked(text):
    return {(PAGES / target).resolve().relative_to(ROOT).as_posix()
            for target in re.findall(r"\]\(([^)#:]+\.md)(?:#[^)]*)?\)", text)}


def git(*args):
    return subprocess.run(["git", "-C", str(ROOT), *args], capture_output=True, text=True, check=True).stdout


def schema_at(revision):
    module = types.ModuleType("somni_config_then")
    sys.modules[module.__name__] = module  # dataclasses look their module up
    exec(compile(git("show", f"{revision}:somni/config.py"), f"{revision}:somni/config.py", "exec"), module.__dict__)
    return module


def touched(text, before, after, changed_docs):
    """[(kind, what)] for one page. kind is update, default, setting or docs."""
    found = [("update", problem["message"]) for problem in resolve(text, after)["errors"] + resolve(text, after)["warnings"]]
    mine = settings_set(text)
    for key in sorted(mine | settings_named(text, before) | settings_named(text, after)):
        old, new = before.BY_KEY.get(key), after.BY_KEY.get(key)
        if old and not new:
            if key not in mine:  # one it sets is already an error above
                found.append(("update", f"{key}, which its page mentions, is gone"))
        elif old and new and old.default != new.default:
            found.append(("default", f"{key}: {old.default!r} is now {new.default!r}"
                          + (" (its own value stays)" if key in mine else "")))
        elif old and new and (old.help, old.low, old.high, old.choices, old.own) != (new.help, new.low, new.high, new.choices, new.own):
            found.append(("setting", f"{key} means or allows something else"))
    return found + [("docs", doc) for doc in sorted(docs_linked(text) & changed_docs)]


LABELS = {"update": "MUST UPDATE", "default": "default moved", "setting": "setting changed", "docs": "docs changed"}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("since", help="a release or any Git revision to compare with")
    args = parser.parse_args(argv)
    try:
        before = schema_at(args.since)
        changed = set(git("diff", "--name-only", args.since, "--", "docs", "EVALUATION.md").split())
    except subprocess.CalledProcessError as failed:
        parser.error(failed.stderr.strip())
    added = sorted(set(current.BY_KEY) - set(before.BY_KEY))
    if added:
        print(f"New settings, which no profile can rely on yet: {', '.join(added)}\n")
    must = False
    for name, text in profiles().items():
        found = touched(text, before, current, changed)
        must |= any(kind == "update" for kind, _ in found)
        print(f"{name}: " + ("no setting or doc it relies on changed" if not found else ""))
        for kind, what in found:
            print(f"  {LABELS[kind]:<15} {what}")
    print("\nNow ask each of them: the end of each page in docs/profiles says what they welcome and object to.")
    return int(must)


if __name__ == "__main__":
    raise SystemExit(main())
