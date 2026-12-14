# PyInstaller spec: self-contained DocCondenser executable
# (design doc §8; tech spec §13). Build:
#   .venv/bin/pyinstaller pyinstaller/doccondenser.spec --clean --noconfirm
import sys
from pathlib import Path

from PyInstaller.utils.hooks import (
    collect_data_files,
    collect_submodules,
    copy_metadata,
)

block_cipher = None

hiddenimports = (
    collect_submodules("striprtf")
    + collect_submodules("docx")
    + collect_submodules("pypdf")
    + collect_submodules("markdown_it")
    + collect_submodules("youtube_transcript_api")
    + ["doccondenser.main"]
)

# Ship the CA bundle httpx/certifi needs for HTTPS verification, and the
# package's own metadata so importlib.metadata.version("doccondenser") works
# in the frozen app (the intermediate header records it as provenance).
datas = collect_data_files("certifi") + copy_metadata("doccondenser")

a = Analysis(
    ["../src/doccondenser/main.py"],
    pathex=["../src"],
    binaries=[],
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    runtime_hooks=[],
    excludes=["tkinter", "pytest", "PyQt5", "PyQt6"],
    cipher=block_cipher,
    noarchive=False,
)
pyz = PYZ(a.pure, a.zipped_data, cipher=block_cipher)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.zipfiles,
    a.datas,
    name="DocCondenser",
    console=False,
    upx=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)
