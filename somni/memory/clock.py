"""Time: days, SOMNI_NOW, how strong a memory still is, and the forgetting settings."""

import datetime as _dt
import math
import os

from .constants import JOURNAL_DATE
from .errors import SomniError

# --- Time, strength and forgetting (see docs/memory-over-time.md) ---

DEFAULT_FORGET_DAYS = 30  # SOMNI_FORGET_AFTER_DAYS: reviewed records older than this keep only a stub
FORGET_KEEP_RECORDS = 120  # the newest records are never forgotten: the next dream's window (SOMNI_DREAM_RECORDS)
FORGET_GIST_CHARS = 160
FORGET_PER_PASS = 2000  # records one night may forget; the pass lists each stub's hash, so this bounds its size
DEFAULT_DECAY = 0.5  # SOMNI_MEMORY_DECAY: ACT-R's base-level decay d (Anderson & Schooler, 1991)
FADING_BELOW = -0.5  # activation thresholds for the fuzzy strength labels
FAINT_BELOW = -1.5


def _parse_time(text):
    """An ISO 8601 time as an aware UTC datetime, or None."""
    if not isinstance(text, str) or not text.strip():
        return None
    try:
        moment = _dt.datetime.fromisoformat(text.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    return moment.replace(tzinfo=_dt.timezone.utc) if moment.tzinfo is None else moment.astimezone(_dt.timezone.utc)


def _now():
    """The current time. SOMNI_NOW fixes it, for tests and for benchmarks that simulate days."""
    value = os.environ.get("SOMNI_NOW", "")
    if value.strip():
        moment = _parse_time(value)
        if moment is None:
            raise SomniError("SOMNI_NOW must be an ISO 8601 time such as 2026-11-24T09:00:00Z")
        return moment
    return _dt.datetime.now(_dt.timezone.utc)


def _stamp(moment):
    return moment.astimezone(_dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _local_day(stamp):
    """The local calendar day (the machine's time zone, TZ) of a UTC timestamp, as YYYY-MM-DD."""
    moment = _parse_time(stamp)
    return moment.astimezone().date().isoformat() if moment else ""


def _today():
    return _now().astimezone().date().isoformat()


def _check_day(day):
    if not isinstance(day, str) or not JOURNAL_DATE.fullmatch(day):
        raise SomniError("a journal day is a date such as 2026-11-27")
    try:
        _dt.date.fromisoformat(day)
    except ValueError:
        raise SomniError(f"{day} is not a calendar date") from None
    return day


def _env_number(name, default, low, high):
    try:
        value = float(os.environ.get(name, "") or default)
    except ValueError:
        return default
    return min(max(value, low), high) if math.isfinite(value) else default


def _forget_setting():
    """(days, problem) from SOMNI_FORGET_AFTER_DAYS. Forgetting can't be undone, so a value that isn't a number of
    days keeps every record (0) instead of falling back to the default, and says why."""
    text = os.environ.get("SOMNI_FORGET_AFTER_DAYS")
    if text is None or not text.strip():
        return DEFAULT_FORGET_DAYS, None
    try:
        days = float(text)
    except ValueError:
        days = math.nan
    if not math.isfinite(days) or days < 0:
        return 0, f"SOMNI_FORGET_AFTER_DAYS={text!r} is not a number of days; Somni keeps every record"
    return min(days, 36500), None


def _activation(ages_days, decay, salience=3):
    """ACT-R base-level activation: ln(sum of t^-d) over the ages of a memory's uses, plus a salience term.

    Each use (an observation, a dream writing the claim, a later mention of it) adds to the sum and fades as a
    power of its age. A claim used often and lately is strong; one seen once, long ago, is faint."""
    total = sum(max(age, 1 / 24) ** -decay for age in ages_days)
    return math.log(total) + 0.25 * (salience - 3) if total > 0 else FAINT_BELOW - 1


def _strength_level(activation):
    return "fresh" if activation >= FADING_BELOW else "fading" if activation >= FAINT_BELOW else "faint"
