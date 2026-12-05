"""One JRef per user session: starting it again brings the running window to the front instead.

Every start of ``JRef.exe`` (or ``jref``) is a new Python process, and nothing in Windows prevents two of them.
Two processes on the same library would both rewrite its ``.bib`` files, both watch and move files out of its
inbox and both journal the same database for the other devices, so a second start only wakes the first one.

* A ``QLockFile`` in the per-device data folder (:func:`~bibmanager.core.config.user_data_dir`, never a synced
  folder) decides which process came first; Qt treats the lock of a process that no longer runs as stale.
* The first process listens on a ``QLocalServer`` (a named pipe on Windows, a socket file elsewhere; only the
  same user may connect). A later start connects, sends its command line, waits for the answer and exits.
  Windows lets a process take the foreground only if the user just started it, so the later start first passes
  that right on (``AllowSetForegroundWindow``) to the running JRef.
* ``jref --new-instance`` skips all this (development, or a different library given with ``--library``).
"""

from __future__ import annotations

import ctypes
import getpass
import hashlib
import json
import logging
import sys
import time
from functools import partial
from pathlib import Path

from PySide6.QtCore import QLockFile, QObject, Qt, Signal
from PySide6.QtWidgets import QApplication, QMainWindow, QWidget

from .. import APP_NAME
from ..core.config import user_data_dir

try:  # trimmed from the Windows bundle before 0.9.0: then only the lock works (no window activation)
    from PySide6.QtNetwork import QLocalServer, QLocalSocket
except ImportError:  # pragma: no cover - depends on the installation
    QLocalServer = QLocalSocket = None  # type: ignore[assignment,misc]

log = logging.getLogger(__name__)

ANSWER = b"ok\n"
CONNECT_TIMEOUT_MS = 4000  # the first JRef may still be starting (lock taken, server not listening yet)


def _user() -> str:
    try:
        return getpass.getuser()
    except Exception:  # no user name in the environment
        return "user"


def instance_key(data_dir: Path | None = None) -> str:
    """Name of the local server: one per user and per-device data folder."""
    folder = str((data_dir or user_data_dir()).resolve()).casefold()
    digest = hashlib.sha256(f"{_user()}\0{folder}".encode()).hexdigest()[:16]
    return f"{APP_NAME}-{digest}"


def allow_foreground() -> None:
    """Windows: let the running JRef put its window in front (only the process the user started may)."""
    if sys.platform != "win32":
        return
    try:
        user32 = ctypes.WinDLL("user32")  # type: ignore[attr-defined]
        user32.AllowSetForegroundWindow.argtypes = (ctypes.c_uint32,)
        user32.AllowSetForegroundWindow(0xFFFFFFFF)  # ASFW_ANY: the running JRef's PID is not known here
    except (AttributeError, OSError):
        pass


def bring_to_front() -> None:
    """Show the main window (restored if minimised, still maximised if it was) and any dialog open on it."""
    windows = [w for w in QApplication.topLevelWidgets() if isinstance(w, QMainWindow) and not w.isHidden()]
    modal = QApplication.activeModalWidget()
    targets: list[QWidget] = windows[-1:] + ([modal] if modal is not None else [])
    if not targets:  # first start: the welcome dialog is not modal to any window
        targets = [w for w in QApplication.topLevelWidgets() if w.isVisible()][-1:]
    for widget in targets:
        if widget.windowState() & Qt.WindowState.WindowMinimized:
            widget.setWindowState(widget.windowState() & ~Qt.WindowState.WindowMinimized)
        widget.show()
        widget.raise_()
        widget.activateWindow()


class SingleInstance(QObject):
    """``start()`` in every JRef: True for the first one, which then receives ``activated`` from the others."""

    activated = Signal(list)  # command line (without the program) of the later start

    def __init__(self, key: str | None = None, lock_path: Path | None = None, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.key = key or instance_key()
        self.lock_path = lock_path or user_data_dir() / "jref.lock"
        self._lock: QLockFile | None = None
        self._server: QLocalServer | None = None
        self._buffers: dict[int, bytes] = {}

    # ------------------------------------------------------------------ first instance
    def start(self) -> bool:
        """Take the lock and listen. False when another JRef of this user holds it."""
        try:
            self.lock_path.parent.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            log.warning("No single-instance lock (%s): %s", self.lock_path, exc)
            return True
        lock = QLockFile(str(self.lock_path))
        lock.setStaleLockTime(0)  # held for the whole session; a crashed holder is detected by its PID
        if not lock.tryLock(0):
            if lock.error() == QLockFile.LockError.LockFailedError:
                return False
            log.warning("Cannot create %s (%s): no single-instance lock", self.lock_path, lock.error())
            return True
        self._lock = lock
        self._listen()
        return True

    def _listen(self) -> None:
        if QLocalServer is None:
            return
        QLocalServer.removeServer(self.key)  # a socket file left by a crash (Unix); we own the lock
        server = QLocalServer(self)
        server.setSocketOptions(QLocalServer.SocketOption.UserAccessOption)
        if not server.listen(self.key):
            log.warning("Cannot listen on %s: %s", self.key, server.errorString())
            return
        server.newConnection.connect(self._on_connection)
        self._server = server

    def _on_connection(self) -> None:
        assert self._server is not None
        while (socket := self._server.nextPendingConnection()) is not None:
            self._buffers[id(socket)] = b""
            socket.readyRead.connect(partial(self._read, socket))
            socket.disconnected.connect(partial(self._forget, socket))
            if socket.bytesAvailable():
                self._read(socket)

    def _forget(self, socket: QLocalSocket) -> None:
        self._buffers.pop(id(socket), None)
        try:
            socket.deleteLater()
        except RuntimeError:  # already deleted together with the server (close())
            pass

    def _read(self, socket: QLocalSocket) -> None:
        data = self._buffers.get(id(socket), b"") + bytes(socket.readAll().data())
        if b"\n" not in data:
            self._buffers[id(socket)] = data
            return
        self._buffers.pop(id(socket), None)
        line = data.split(b"\n", 1)[0]
        try:
            message = json.loads(line.decode("utf-8"))
            argv = [str(a) for a in message.get("argv", [])]
        except (ValueError, AttributeError):
            log.warning("Ignored a malformed message on %s", self.key)
            socket.disconnectFromServer()
            return
        socket.write(ANSWER)
        socket.flush()
        self.activated.emit(argv)

    # ------------------------------------------------------------------ later starts
    def notify(self, argv: list[str], timeout_ms: int = CONNECT_TIMEOUT_MS) -> bool:
        """Ask the running JRef to come to the front; True once it has answered."""
        if QLocalSocket is None:
            return False
        deadline = time.monotonic() + timeout_ms / 1000
        socket = QLocalSocket()
        while True:
            socket.connectToServer(self.key)
            if socket.waitForConnected(500):
                break
            socket.abort()
            if time.monotonic() >= deadline:
                return False
            time.sleep(0.2)
        allow_foreground()
        socket.write(json.dumps({"argv": argv}).encode("utf-8") + b"\n")
        socket.flush()
        answer = b""
        while ANSWER not in answer and time.monotonic() < deadline:
            if socket.waitForReadyRead(200):
                answer += bytes(socket.readAll().data())
        socket.disconnectFromServer()
        return ANSWER in answer

    def close(self) -> None:
        if self._server is not None:
            self._server.close()
            self._server = None
        if self._lock is not None:
            self._lock.unlock()
            self._lock = None
