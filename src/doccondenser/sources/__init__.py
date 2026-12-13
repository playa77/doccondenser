"""Source adapters and output policies (design §2.1)."""

from doccondenser.sources.adapters import FileSource, PasteSource, UrlSource, YouTubeSource
from doccondenser.sources.policies import DailyPolicy, FilePolicy, StemPolicy

__all__ = [
    "FileSource",
    "PasteSource",
    "UrlSource",
    "YouTubeSource",
    "DailyPolicy",
    "FilePolicy",
    "StemPolicy",
]
