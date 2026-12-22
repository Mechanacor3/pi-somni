"""What Somni raises, and how an error is classified."""


import sys


class SomniError(ValueError):
    """A refusal Somni means to give: the message says what to change. ``category`` is set on errors that aren't one;
    ``code`` names a refusal the extension treats in its own way, so nothing has to match the message."""
    category = None
    code = None


class StoreDamage(SomniError):
    """A log no longer matches its own hashes. Nothing a caller passed in explains it."""
    category = "somni_bug"


class ArchiveError(SomniError):
    """Keen Mind's archive can't be read or written: damaged, locked, or no SQLite full-text search here."""
    category = "tool_error"


class ClaimLimit(SomniError):
    """The memory is full, so no other operation of the pass can be saved either."""


class NothingCommitted(SomniError):
    """A dream pass was refused before it changed anything."""


class AllRejected(NothingCommitted):
    """... because not one of its operations was usable."""
    code = "all_rejected"


def _database_error(exc):
    sqlite3 = sys.modules.get("sqlite3")  # only the parts that keep a database load it
    return sqlite3 is not None and isinstance(exc, sqlite3.Error)


def _answerable(exc):
    """Whether the backend answers this error and carries on. Anything else is a broken invariant: it stops."""
    return isinstance(exc, (ValueError, OSError, KeyError, TypeError, RecursionError, OverflowError)) or _database_error(exc)


def _fault(exc):
    """The failure category of an error a request raised, or None when Somni refused the request on purpose."""
    if isinstance(exc, SomniError):
        return exc.category
    if isinstance(exc, OSError) or _database_error(exc):
        return "tool_error"  # a file, disk or endpoint that isn't there
    return "somni_bug"


def _error_reply(exc):
    """What the backend answers a request that raised ``exc``."""
    category, code = _fault(exc), getattr(exc, "code", None) if isinstance(exc, SomniError) else None
    return {"error": str(exc) if isinstance(exc, SomniError) else f"{type(exc).__name__}: {exc}",
            **({"category": category} if category else {}), **({"code": code} if code else {})}
