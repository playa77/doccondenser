"""Source adapters and output policies (design §2.1)."""

from doccondenser.sources.adapters import FileSource, PasteSource
from doccondenser.sources.policies import DailyPolicy, FilePolicy, StemPolicy

__all__ = [
    "FileSource",
    "PasteSource",
    "DailyPolicy",
    "FilePolicy",
    "StemPolicy",
]
