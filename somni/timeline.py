"""A user-only view of named project journals and personal reflections. No persistent aggregate."""
import argparse
import datetime as dt
import json
import os
import pathlib
import re
import sys

from somni import config as C
from somni import store as S


def projects(settings):
    """Resolve only paths the user named. Never evaluate settings in a listed project."""
    names, seen = {}, set()
    for item in settings["journal.projects"]:
        name, sep, value = item.partition("=")
        path = pathlib.Path(value).expanduser()
        if not sep or not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", name) or not path.is_absolute():
            raise S.SomniError("journal.projects needs name=~/project or name=/absolute/path entries")
        if name.casefold() in seen or name.casefold() == "personal":
            raise S.SomniError(f"duplicate or reserved journal name {name!r}")
        seen.add(name.casefold())
        workspace = path if (path / S.STORE_DIR).is_dir() else path / ".pi" / "somni"
        if workspace in names.values():
            raise S.SomniError(f"{name} is already listed under another name")
        names[name] = workspace
    if not names:
        current = pathlib.Path(settings["store.path"])
        if (current / S.STORE_DIR).is_dir():
            names["project"] = current
    return names


def read(stores, first, last, query):
    days, problems = {}, []
    for name, workspace in stores.items():
        try:
            S._no_symlink(workspace)
            subject = S._read_json(workspace / S.STORE_DIR / "manifest.json")["subject_id"]
            if (subject == S.PERSONAL_SUBJECT) != (name == "personal"):
                raise S.SomniError("unexpected store subject")
            memory = S.SomniMemory(workspace, subject).load()
            latest = {}
            for r in memory.transcript:
                day = S._local_day(r.get("at"))
                if first <= day <= last and name != "personal" and not S._is_erased(r):
                    latest[day] = r["seq"]
            for day in sorted(set(memory.journal) | set(latest)):
                if not first <= day <= last:
                    continue
                entry = memory.journal.get(day)
                body = entry["body"] if entry else ""
                if query.casefold() not in body.casefold():
                    continue
                status = "missing" if not entry else "stale" if latest.get(day, 0) > entry["through"] else "current"
                days.setdefault(day, []).append({"project": name, "status": status, "body": body,
                                                "version": entry["version"] if entry else None})
        except (OSError, S.SomniError, KeyError, TypeError) as e:
            problems.append(f"{name}: cannot read journal ({e})")
    return {"days": dict(sorted(days.items(), reverse=True)), "warnings": problems}


def render(result):
    lines = []
    for day, sections in result["days"].items():
        lines.append(f"# {day}")
        for row in sections:
            lines.append(f"## {row['project']}")
            if row["status"] != "current":
                lines.append(f"Entry {row['status']}. Run /somni-journal {day} in this project.")
            if row["body"]:
                lines.append(row["body"])
    return "\n\n".join(lines) or "No matching journal entries."


def main(argv):
    parser = argparse.ArgumentParser(prog="somni journal", description=__doc__)
    parser.add_argument("day", nargs="?", default="today", help="today, yesterday or YYYY-MM-DD")
    parser.add_argument("--days", type=int, default=1, help="1-366 days ending on DAY")
    parser.add_argument("--project", help="a journal.projects name, or personal")
    parser.add_argument("--find", default="", help="case-insensitive text in an entry")
    parser.add_argument("--note", help="append a personal reflection, or - to read stdin")
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--cwd", default=os.getcwd())
    args = parser.parse_args(argv)
    if not 1 <= args.days <= 366:
        parser.error("--days must be 1-366")
    try:
        conf = C.resolve(pathlib.Path(args.cwd).resolve())
        settings = {k: v["value"] for k, v in conf["settings"].items()}
        today = dt.date.fromisoformat(S._today())
        last = (today - dt.timedelta(days=args.day == "yesterday") if args.day in ("today", "yesterday")
                else dt.date.fromisoformat(S._check_day(args.day)))
        first = last - dt.timedelta(days=args.days - 1)
        path = settings["personal.path"]
        home = pathlib.Path("~/.somni" if path == "auto" else path).expanduser() if path not in ("none", "") else None
        if args.note is not None:
            if not home or not home.is_absolute():
                raise S.SomniError("set personal.path to an absolute path or auto to save personal reflections")
            if args.project or args.find or args.days != 1:
                parser.error("--note writes only to your personal journal for one day")
            if conf["errors"]:
                raise S.SomniError("fix the settings reported by somni doctor before writing a personal reflection")
            text = sys.stdin.read(S.MAX_JOURNAL_BYTES + 1) if args.note == "-" else args.note
            if not text.strip() or len(text.encode()) > S.MAX_JOURNAL_BYTES or last > today:
                raise S.SomniError("supply a nonempty reflection up to 8192 bytes for today or an earlier day")
            os.environ.update(conf["env"])
            out = S._open_personal(home).reflect(last.isoformat(), text)
            print(json.dumps(out) if args.json else f"Saved personal reflection for {last}.")
            return 0
        stores = projects(settings)
        if home and home.is_absolute() and (home / S.STORE_DIR).is_dir():
            stores["personal"] = home
        if args.project:
            if args.project not in stores:
                raise S.SomniError(f"no journal named {args.project!r}")
            stores = {args.project: stores[args.project]}
        result = read(stores, first.isoformat(), last.isoformat(), args.find)
        if args.json:
            print(json.dumps(result, ensure_ascii=False))
        else:
            print(render(result))
            for warning in result["warnings"]:
                print(warning, file=sys.stderr)
        return 1 if result["warnings"] else 0
    except (S.SomniError, OSError, C.ConfigError, OverflowError, RuntimeError) as error:
        print(f"somni: {error}", file=sys.stderr)
        return 2
