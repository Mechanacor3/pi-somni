"""Which sessions are recording: the lease on the store and one lock file per session."""

import fcntl
import os
import re

from .constants import SESSIONS_DIR
from .files import _lock_file, _no_symlink


class _Lease:
    """The recording lease: the session holding it owns the store's phase, dreams, daydreams and action words. A
    session that couldn't take it at start can take it later, once its owner has gone (``acquire``)."""

    def __init__(self, memory):
        self.fd = _lock_file(memory.workspace / ".somni-session.lock")
        self.held = False

    def acquire(self):
        if not self.held:
            try:
                fcntl.flock(self.fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                self.held = True
            except BlockingIOError:
                pass
        return self.held

    def close(self):
        os.close(self.fd)


class _SessionSlot:
    """One lock file per recording session under .somni-sessions/, held for the session's life, so a session can
    tell whether others are still recording (and the last one out closes the phase). A file nobody holds is stale."""

    def __init__(self, memory, label):
        self.folder = memory.workspace / SESSIONS_DIR
        self.folder.mkdir(mode=0o700, exist_ok=True)
        _no_symlink(self.folder)
        safe = re.sub(r"[^A-Za-z0-9_-]", "", label or "")[:36]
        self.path = self.folder / f"{os.getpid()}-{safe or 'session'}.lock"
        self.fd = _lock_file(self.path)
        fcntl.flock(self.fd, fcntl.LOCK_EX)

    def others(self):
        count = 0
        for path in self.folder.glob("*.lock"):
            if path == self.path or path.is_symlink():
                continue
            try:
                fd = os.open(path, os.O_RDWR | getattr(os, "O_NOFOLLOW", 0))
            except OSError:
                continue
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                path.unlink(missing_ok=True)  # stale: its session has gone
            except BlockingIOError:
                count += 1
            finally:
                os.close(fd)
        return count

    def close(self):
        self.path.unlink(missing_ok=True)
        os.close(self.fd)
