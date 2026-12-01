import os

# Must be set before any Qt import (pytest-qt / PySide6).
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
