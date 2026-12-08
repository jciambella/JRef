"""Build the macOS disk image or the Ubuntu / Debian package of JRef, on the system it is for.

    python packaging/desktop/build_desktop.py [--out DIR] [--smoke-test]
    python packaging/desktop/build_desktop.py --smoke PROGRAM     (test an installed JRef, e.g. /usr/bin/jref)

macOS -> ``JRef-<version>-macOS-<arm64|x86_64>.dmg``: ``JRef.app`` (ad-hoc signed) and a link to Applications.
Linux -> ``jref_<version>_amd64.deb``: the program in ``/opt/jref``, ``/usr/bin/jref``, menu entry and icons.

Both bundle their own Python and libraries (PyInstaller, ``jref.spec``); the Windows installer is built by
``packaging/windows/build_windows.py``. Requirements: Python >= 3.11 with ``requirements-desktop.txt``;
macOS: ``hdiutil`` (built in); Linux: ``dpkg-deb``.
"""

from __future__ import annotations

import argparse
import os
import platform
import shutil
import subprocess
import sys
import tempfile
import textwrap
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
APP_ID = "io.github.jciambella.JRef"  # menu entry / icon name (Linux), bundle identifier (macOS)
HOMEPAGE = "https://github.com/jciambella/JRef"
LINUX_ICON_SIZES = (16, 24, 32, 48, 64, 128, 256, 512)
# Libraries Qt's X11 platform plugin loads that a desktop Ubuntu does not always have (libxcb-cursor0 above all);
# the same names on Ubuntu 22.04 and 24.04.
DEB_DEPENDS = (
    "libxcb-cursor0, libxkbcommon-x11-0, libxcb-icccm4, libxcb-image0, libxcb-keysyms1, libxcb-render-util0, "
    "libxcb-shape0, libegl1, libgl1, libfontconfig1, libdbus-1-3"
)


def run(cmd: list[str], **kw: object) -> None:
    print("+", " ".join(cmd), flush=True)
    subprocess.run(cmd, check=True, **kw)  # type: ignore[call-overload]


def app_version() -> str:
    namespace: dict[str, str] = {}
    exec((REPO / "bibmanager" / "__init__.py").read_text(encoding="utf-8"), namespace)
    return namespace["__version__"]


def render_icons(target: Path, sizes: tuple[int, ...]) -> dict[int, Path]:
    """PNG renderings of the logo (``bibmanager.gui.icons.app_icon_image``), one per size."""
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    sys.path.insert(0, str(REPO))
    from PySide6.QtWidgets import QApplication

    from bibmanager.gui import icons

    app = QApplication.instance() or QApplication([])
    target.mkdir(parents=True, exist_ok=True)
    paths = {}
    for size in sizes:
        paths[size] = target / f"jref_{size}.png"
        if not icons.app_icon_image(size).save(str(paths[size])):
            raise RuntimeError(f"cannot write {paths[size]}")
    del app
    return paths


def pyinstaller(work: Path, version: str, icon: Path | None) -> Path:
    env = dict(os.environ, JREF_VERSION=version, JREF_ICON=str(icon) if icon else "")
    run(
        [sys.executable, "-m", "PyInstaller", "--noconfirm", "--clean", "--log-level", "WARN",
         "--distpath", str(work / "dist"), "--workpath", str(work / "build"), str(HERE / "jref.spec")],
        env=env,
    )  # fmt: skip
    check_bundle(work / "dist")
    return work / "dist"


# Files loaded at run time that PyInstaller only bundles because the spec lists them (a missing one does not
# stop JRef from starting, so the smoke test would not notice): the formula typesetter of the notes.
BUNDLE_FILES = ("STIXTwoMath-Regular.ttf", "DejaVuSans.ttf", "unimathsymbols.txt")


def check_bundle(dist: Path) -> None:
    names = {p.name for p in dist.rglob("*")}
    missing = [name for name in BUNDLE_FILES if name not in names]
    if not any(name.startswith("QtSvg") for name in names):
        missing.append("PySide6.QtSvg")
    if missing:
        raise SystemExit(f"the bundle lacks {', '.join(missing)}")


# --------------------------------------------------------------------------- macOS
def build_dmg(work: Path, out: Path, version: str) -> Path:
    icons = render_icons(work / "icons", (1024,))
    dist = pyinstaller(work, version, icons[1024])  # PyInstaller turns the PNG into an .icns (Pillow)
    app = dist / "JRef.app"
    # Ad-hoc signature of the whole bundle (Apple silicon refuses unsigned code); notarisation would need a
    # Developer ID certificate, so Gatekeeper asks once (System Settings > Privacy & Security > Open Anyway).
    run(["codesign", "--force", "--deep", "--sign", "-", str(app)])
    run(["codesign", "--verify", "--deep", "--strict", "--verbose=2", str(app)])
    staging = work / "dmg"
    shutil.rmtree(staging, ignore_errors=True)
    staging.mkdir()
    run(["ditto", str(app), str(staging / "JRef.app")])  # keeps symlinks, resource forks and signatures
    (staging / "Applications").symlink_to("/Applications")
    arch = "arm64" if platform.machine() == "arm64" else "x86_64"
    target = out / f"JRef-{version}-macOS-{arch}.dmg"
    target.unlink(missing_ok=True)
    run(["hdiutil", "create", "-volname", f"JRef {version}", "-srcfolder", str(staging), "-fs", "HFS+",
         "-format", "UDZO", "-ov", str(target)])  # fmt: skip
    return target


# --------------------------------------------------------------------------- Linux (.deb)
def desktop_entry() -> str:
    return textwrap.dedent(
        f"""\
        [Desktop Entry]
        Type=Application
        Name=JRef
        GenericName=Reference Manager
        Comment=Journal Reference Manager: your PDFs and one BibTeX file per project, for LaTeX writing
        Exec=jref
        Icon={APP_ID}
        Terminal=false
        Categories=Office;
        Keywords=bibliography;BibTeX;LaTeX;PDF;references;citations;
        StartupNotify=true
        StartupWMClass=JRef
        """
    )


def build_deb(work: Path, out: Path, version: str) -> Path:
    icons = render_icons(work / "icons", LINUX_ICON_SIZES)
    dist = pyinstaller(work, version, None)
    root = work / "deb"
    shutil.rmtree(root, ignore_errors=True)
    shutil.copytree(dist / "JRef", root / "opt" / "jref", symlinks=True)
    (root / "usr" / "bin").mkdir(parents=True)
    (root / "usr" / "bin" / "jref").symlink_to("/opt/jref/jref")
    apps = root / "usr" / "share" / "applications"
    apps.mkdir(parents=True)
    (apps / f"{APP_ID}.desktop").write_text(desktop_entry(), encoding="utf-8")
    for size, png in icons.items():
        folder = root / "usr" / "share" / "icons" / "hicolor" / f"{size}x{size}" / "apps"
        folder.mkdir(parents=True)
        shutil.copy2(png, folder / f"{APP_ID}.png")
    doc = root / "usr" / "share" / "doc" / "jref"
    doc.mkdir(parents=True)
    (doc / "copyright").write_text(
        "Format: https://www.debian.org/doc/packaging-manuals/copyright-format/1.0/\n"
        f"Upstream-Name: JRef\nSource: {HOMEPAGE}\n\n"
        "Files: *\nCopyright: JC\nLicense: AGPL-3.0-or-later\n"
        " The full text is in /opt/jref/_internal/LICENSE. The bundled components keep their own licences\n"
        " (Qt and PySide6: LGPL-3.0; PyMuPDF: AGPL-3.0; Python: PSF-2.0; ziamath, ziafont, latex2mathml: MIT;\n"
        " fonts: OFL-1.1, DejaVu Sans: Bitstream Vera licence).\n",
        encoding="utf-8",
    )
    for path in root.rglob("*"):  # dpkg wants sane permissions whatever the umask of the build machine
        if path.is_symlink():
            continue
        if path.is_dir() or os.access(path, os.X_OK):
            path.chmod(0o755)
        else:
            path.chmod(0o644)
    size_kb = sum(p.stat().st_size for p in root.rglob("*") if p.is_file() and not p.is_symlink()) // 1024
    (root / "DEBIAN").mkdir()
    (root / "DEBIAN" / "control").write_text(
        textwrap.dedent(
            f"""\
            Package: jref
            Version: {version}
            Section: science
            Priority: optional
            Architecture: amd64
            Maintainer: JC <j.c@outlook.com>
            Installed-Size: {size_kb}
            Depends: {DEB_DEPENDS}
            Homepage: {HOMEPAGE}
            Description: Journal Reference Manager for LaTeX writing
             JRef is a local, file-first reference manager. Every PDF is stored once,
             named after its citation key, and every project keeps its own BibTeX file
             up to date, if you like directly inside the folder of your manuscript.
            """
        ),
        encoding="utf-8",
    )
    target = out / f"jref_{version}_amd64.deb"
    target.unlink(missing_ok=True)
    run(["dpkg-deb", "--root-owner-group", "-Zxz", "--build", str(root), str(target)])
    return target


# --------------------------------------------------------------------------- smoke test
def smoke_test(program: Path, seconds: float = 12.0) -> None:
    """Start the packaged JRef on an empty library (no display needed), then start it again: the second start
    must hand over to the first and exit. Fails if the first one dies or the second one keeps running."""
    with tempfile.TemporaryDirectory(prefix="jref-smoke-") as tmp:
        home = Path(tmp)
        env = dict(
            os.environ,
            QT_QPA_PLATFORM="offscreen",
            HOME=str(home),
            XDG_CONFIG_HOME=str(home / "config"),
            XDG_DATA_HOME=str(home / "data"),
            JREF_DATA_DIR=str(home / "data" / "JRef"),
        )
        library = home / "library"
        first = subprocess.Popen([str(program), "--library", str(library)], env=env)
        try:
            deadline = time.monotonic() + seconds
            while time.monotonic() < deadline:
                if first.poll() is not None:
                    raise SystemExit(f"JRef exited with code {first.returncode} instead of running")
                if (library / "bibtex").is_dir() and time.monotonic() > deadline - seconds / 2:
                    break
                time.sleep(0.5)
            if not (library / "bibtex").is_dir():
                raise SystemExit("JRef is running but did not create the library")
            second = subprocess.run([str(program), "--library", str(library)], env=env, timeout=30)
            if second.returncode != 0:
                raise SystemExit(f"the second start exited with code {second.returncode}")
            if first.poll() is not None:
                raise SystemExit("the first JRef stopped when it was started again")
        finally:
            first.terminate()
            try:
                first.wait(15)
            except subprocess.TimeoutExpired:
                first.kill()
    print(f"Smoke test passed: {program}")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--out", type=Path, default=REPO / "dist", help="where the package is written")
    parser.add_argument("--work", type=Path, default=REPO / "build" / "desktop", help="scratch directory")
    parser.add_argument("--smoke-test", action="store_true", help="start the built program before packaging it")
    parser.add_argument("--smoke", type=Path, metavar="PROGRAM", help="only test an installed JRef")
    args = parser.parse_args()
    if args.smoke:
        smoke_test(args.smoke)
        return 0
    version = app_version()
    work, out = args.work.resolve(), args.out.resolve()
    work.mkdir(parents=True, exist_ok=True)
    out.mkdir(parents=True, exist_ok=True)
    if sys.platform == "darwin":
        target = build_dmg(work, out, version)
        if args.smoke_test:
            smoke_test(work / "dist" / "JRef.app" / "Contents" / "MacOS" / "JRef")
    elif sys.platform.startswith("linux"):
        target = build_deb(work, out, version)
        if args.smoke_test:
            smoke_test(work / "dist" / "JRef" / "jref")
    else:
        raise SystemExit("Windows: use packaging/windows/build_windows.py")
    print(f"\nPackage: {target} ({target.stat().st_size / 1e6:.1f} MB)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
