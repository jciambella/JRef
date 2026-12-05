"""Entry script of the macOS and Linux bundles (PyInstaller): the same as ``python -m bibmanager``."""

from bibmanager.gui.app import main

if __name__ == "__main__":
    raise SystemExit(main())
