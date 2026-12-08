# PyInstaller spec of the macOS app bundle and the Linux program folder; run by build_desktop.py, which sets
# JREF_VERSION and JREF_ICON. Windows has its own installer (packaging/windows: private Python + NSIS).
# ruff: noqa
import os
import sys
from pathlib import Path

from PyInstaller.utils.hooks import collect_data_files, collect_submodules

HERE = Path(SPECPATH).resolve()
REPO = HERE.parents[1]
VERSION = os.environ["JREF_VERSION"]
ICON = os.environ.get("JREF_ICON") or None
APP_ID = "io.github.jciambella.JRef"
MACOS = sys.platform == "darwin"

datas = [
    (str(REPO / "config.json"), "."),  # core/config.py: bundled defaults next to the bibmanager package
    (str(REPO / "LICENSE"), "."),
    (str(REPO / "bibmanager" / "gui" / "assets"), "bibmanager/gui/assets"),
    (str(REPO / "bibmanager" / "gui" / "fonts"), "bibmanager/gui/fonts"),
]
# the formula typesetter of the notes (gui/mathview.py): its math and text fonts and the symbol table
for package in ("ziamath", "ziafont", "latex2mathml"):
    datas += collect_data_files(package)
# Modules imported lazily inside functions are found too, but listing the package keeps optional paths safe;
# bibmanager.mobile is the Android interface (Kivy) and is not part of the desktop application.
hiddenimports = collect_submodules("bibmanager", filter=lambda name: not name.startswith("bibmanager.mobile"))
excludes = ["bibmanager.mobile", "kivy", "tkinter", "_tkinter", "pytest", "IPython"]

a = Analysis(
    [str(HERE / "launch_jref.py")],
    pathex=[str(REPO)],
    datas=datas,
    hiddenimports=hiddenimports,
    excludes=excludes,
    noarchive=False,
)
pyz = PYZ(a.pure)
exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="JRef" if MACOS else "jref",
    console=False,
    icon=ICON,
    upx=False,
    strip=False,
    codesign_identity=None,  # macOS: ad-hoc signature; notarisation needs an Apple Developer ID
)
coll = COLLECT(exe, a.binaries, a.datas, upx=False, strip=False, name="JRef")
if MACOS:
    app = BUNDLE(
        coll,
        name="JRef.app",
        icon=ICON,
        bundle_identifier=APP_ID,
        version=VERSION,
        info_plist={
            "CFBundleDisplayName": "JRef",
            "CFBundleName": "JRef",
            "CFBundleShortVersionString": VERSION,
            "CFBundleVersion": VERSION,
            "LSMinimumSystemVersion": "12.0",  # PySide6 6.9 wheels (macosx_12_0)
            "LSApplicationCategoryType": "public.app-category.education",
            "NSHighResolutionCapable": True,
            "NSRequiresAquaSystemAppearance": False,  # follow dark mode
            "NSHumanReadableCopyright": "JC - free software under the GNU AGPL v3 or later",
        },
    )
