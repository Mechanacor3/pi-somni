"""SomniMemory: one store, put together from its parts."""

from .claims import Claims
from .dreams import Dreams
from .forgetting import Forgetting
from .images import Images
from .journal import Journal
from .recall import Recall
from .reports import Reports
from .storage import Storage
from .transcript import Transcript
from .wiki import Wiki
from .words import Words


class SomniMemory(Storage, Images, Transcript, Forgetting, Claims, Wiki, Journal, Words, Dreams, Recall, Reports):
    """One store: its logs, and what they add up to. Each part is a class in its own module."""
