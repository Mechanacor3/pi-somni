"""What Somni raises, and how an error is classified."""


class SomniError(ValueError):
    """A refusal Somni means to give: the message says what to change."""


class StoreDamage(SomniError):
    """A log no longer matches its own hashes. Nothing a caller passed in explains it."""


def _fault(exc):
    """The failure category of an error a request raised, or None when Somni refused the request on purpose."""
    if isinstance(exc, StoreDamage):
        return "somni_bug"
    if isinstance(exc, SomniError):
        return None
    if isinstance(exc, OSError):
        return "tool_error"  # a file, disk or endpoint that isn't there
    return "somni_bug"
