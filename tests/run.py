#!/usr/bin/env python3
"""Run Somni's tests by what they cost.

  python3 tests/run.py              free: Python only, no network. Run it on every change; about a minute.
  python3 tests/run.py pi           free, but heavy: a real Pi against a scripted model (needs Docker or a local Pi)
  python3 tests/run.py all          both of the above
  python3 tests/run.py paid         what costs money, and how to start it. This runner never starts it for you

`-k TEXT` keeps the tests whose name holds TEXT, `-j N` sets how many run at once.

Free runs can't spend: model keys and sign-in folders are removed from their environment, whatever your shell has set.
Tests run in several processes at once, each with its own temporary folders.
"""
import argparse
import os
import pathlib
import re
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from concurrent.futures import ThreadPoolExecutor

ROOT = pathlib.Path(__file__).resolve().parents[1]
SUITES = {"free": ("tests/unit", "evals/state_bench/tests"), "pi": ("tests/pi",)}
BATCH = {"free": 6, "pi": 2}  # tests per process: small enough to spread, large enough to pay for starting Python
WORKERS = {"free": 5, "pi": 5}
SECONDS = 600  # one batch
# Anything that could reach a paid model or a signed-in account.
CREDENTIALS = re.compile(r"(_API_KEY|_AUTH_TOKEN|_ACCESS_TOKEN|_SECRET_KEY)$|^(PI_CODING_AGENT_DIR|AWS_PROFILE|GOOGLE_APPLICATION_CREDENTIALS)$")
PAID = """These cost money or plan usage, so start them yourself:

  STATE-Bench Agent Learning Track   real agent, user and judge models over whole task sets
                                     EVALUATION.md, "STATE-Bench Agent Learning Track"

Their graders and adapters are tested for free by `python3 tests/run.py`, against synthetic runs."""


def free_env(env):
    """The environment without credentials and the user's own Somni settings. In UTC, so days are the same days everywhere."""
    kept = {key: value for key, value in env.items() if not CREDENTIALS.search(key) and not key.startswith("SOMNI_")}
    return {**kept, "TZ": "UTC"}


def scratch(tier):
    """A folder for every test's temporary files, removed afterwards. The free tests spend most of their time waiting for
    fsync, so theirs is in memory where there is room. Pi's tests start programs from theirs, which /dev/shm may refuse."""
    memory = pathlib.Path("/dev/shm")
    roomy = tier == "free" and memory.is_dir() and os.access(memory, os.W_OK) and shutil.disk_usage(memory).free > 1 << 30
    return tempfile.TemporaryDirectory(prefix="somni-tests-", dir=memory if roomy else None)


def tests_in(folder):
    def flat(suite):
        for item in suite:
            yield from flat(item) if isinstance(item, unittest.TestSuite) else (item,)
    loader = unittest.TestLoader()
    found = [test.id() for test in flat(loader.discover(str(ROOT / folder), top_level_dir=str(ROOT)))]
    if loader.errors:
        raise SystemExit("\n".join(loader.errors))
    return found


def batches(names, size):
    """Tests of one module stay together, so its imports are paid for once."""
    modules = {}
    for name in names:
        modules.setdefault(name.rsplit(".", 2)[0], []).append(name)
    return [group[i:i + size] for group in modules.values() for i in range(0, len(group), size)]


def run(names, env):
    start = time.monotonic()
    try:
        done = subprocess.run([sys.executable, "-W", "ignore", "-m", "unittest", *names], cwd=ROOT, env=env,
                              capture_output=True, text=True, timeout=SECONDS)
        code, output = done.returncode, done.stderr
    except subprocess.TimeoutExpired as late:
        code, output = 1, f"timed out after {SECONDS} s: {' '.join(names)}\n{late.stderr or ''}"
    ran = re.search(r"^Ran (\d+) test", output, re.M)
    skipped = re.search(r"skipped=(\d+)", output)
    return {"code": code, "output": output, "seconds": time.monotonic() - start, "names": names,
            "ran": int(ran[1]) if ran else 0, "skipped": int(skipped[1]) if skipped else 0}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("tier", nargs="?", default="free", choices=["free", "pi", "all", "paid"])
    parser.add_argument("-k", default="", metavar="TEXT")
    parser.add_argument("-j", type=int, metavar="N")
    args = parser.parse_args(argv)
    if args.tier == "paid":
        print(PAID)
        return 0
    sys.path.insert(0, str(ROOT))
    env, failed = free_env(os.environ), False
    os.environ.clear()
    os.environ.update(env)  # finding the tests imports them
    for tier in ("free", "pi") if args.tier == "all" else (args.tier,):
        start = time.monotonic()
        names = [name for folder in SUITES[tier] for name in tests_in(folder) if args.k in name]
        if not names:
            print(f"{tier}: no test matches {args.k!r}")
            failed = True
            continue
        with scratch(tier) as folder, ThreadPoolExecutor(args.j or min(WORKERS[tier], os.cpu_count() or 1)) as pool:
            results = list(pool.map(lambda group: run(group, {**env, "TMPDIR": folder}), batches(names, BATCH[tier])))
        for result in results:
            if result["code"] or result["ran"] != len(result["names"]):
                failed = True
                print(result["output"], file=sys.stderr)
        ran, skipped = sum(r["ran"] for r in results), sum(r["skipped"] for r in results)
        bad = sum(bool(r["code"]) for r in results)
        print(f"{tier}: {ran} of {len(names)} tests ran, {skipped} skipped, "
              f"{f'{bad} batch(es) FAILED' if bad else 'all passed'}, {time.monotonic() - start:.0f} s")
        if tier == "pi" and skipped == len(names):
            print("pi: nothing was tested. Set PI_PLUGIN_E2E_BINARY=/path/to/pi, or: docker build -t pi-plugin-e2e:pi-1.5.2 tests/pi")
            failed = True
    return int(failed)


if __name__ == "__main__":
    raise SystemExit(main())
