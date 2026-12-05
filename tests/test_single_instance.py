"""One JRef per user (gui/single_instance.py): a second start brings the first one to the front and exits."""

from __future__ import annotations

import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
pytest.importorskip("PySide6.QtWidgets", exc_type=ImportError)
pytest.importorskip("PySide6.QtNetwork", exc_type=ImportError)

from PySide6.QtCore import QLockFile, Qt  # noqa: E402
from PySide6.QtWidgets import QApplication, QMainWindow  # noqa: E402

from bibmanager.core.config import DATA_ENV_VAR  # noqa: E402
from bibmanager.gui.single_instance import SingleInstance, bring_to_front, instance_key  # noqa: E402

REPO_ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(scope="module")
def qapp() -> QApplication:
    app = QApplication.instance() or QApplication([])
    assert isinstance(app, QApplication)
    return app


@pytest.fixture
def data_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    folder = tmp_path / "data"
    monkeypatch.setenv(DATA_ENV_VAR, str(folder))
    return folder


def _python(code_or_args: list[str], tmp_path: Path) -> subprocess.Popen[bytes]:
    env = dict(os.environ, QT_QPA_PLATFORM="offscreen", XDG_CONFIG_HOME=str(tmp_path / "config"))
    env["PYTHONPATH"] = os.pathsep.join([str(REPO_ROOT), env.get("PYTHONPATH", "")])
    return subprocess.Popen(
        [sys.executable, *code_or_args], cwd=tmp_path, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT
    )


def _wait(qapp: QApplication, proc: subprocess.Popen[bytes], seconds: float = 60) -> str:
    deadline = time.monotonic() + seconds
    while proc.poll() is None and time.monotonic() < deadline:
        qapp.processEvents()  # the running JRef answers from its event loop
        time.sleep(0.02)
    if proc.poll() is None:
        proc.kill()
    out = proc.communicate()[0].decode(errors="replace")
    return out


def test_a_second_start_brings_the_running_jref_to_the_front_and_exits(
    qapp: QApplication, data_dir: Path, tmp_path: Path
) -> None:
    first = SingleInstance()
    assert first.start()
    assert first.key == instance_key() and first.lock_path == data_dir / "jref.lock"
    received: list[list[str]] = []
    first.activated.connect(received.append)
    try:
        library = tmp_path / "library"
        proc = _python(["-m", "bibmanager", "--library", str(library)], tmp_path)  # the real entry point
        out = _wait(qapp, proc)
        assert proc.returncode == 0, out
        assert received == [["--library", str(library)]]
        assert not library.exists()  # the second process opened nothing

        assert not SingleInstance().start()  # in this process too: the lock is held
    finally:
        first.close()
    again = SingleInstance()
    assert again.start()  # released at exit: the next start is the first one again
    again.close()


def test_the_lock_of_a_crashed_jref_does_not_block_the_next_start(data_dir: Path, tmp_path: Path) -> None:
    lock = data_dir / "jref.lock"
    data_dir.mkdir(parents=True)
    crash = (
        "import os, sys\nfrom PySide6.QtCore import QLockFile\n"
        f"lock = QLockFile({str(lock)!r})\nlock.setStaleLockTime(0)\nassert lock.tryLock(0)\nos._exit(0)\n"
    )
    proc = _python(["-c", crash], tmp_path)
    assert proc.wait(60) == 0 and lock.exists()  # left behind, as after a crash
    instance = SingleInstance()
    assert instance.start()
    instance.close()


def test_a_jref_that_does_not_answer_is_reported(qapp: QApplication, data_dir: Path) -> None:
    data_dir.mkdir(parents=True)
    hung = QLockFile(str(data_dir / "jref.lock"))  # lock held, nobody listening
    assert hung.tryLock(0)
    try:
        later = SingleInstance()
        assert not later.start()
        started = time.monotonic()
        assert not later.notify([], timeout_ms=600)
        assert time.monotonic() - started < 5
    finally:
        hung.unlock()


def test_bring_to_front_restores_a_minimised_window(qapp: QApplication) -> None:
    window = QMainWindow()
    window.show()
    window.setWindowState(Qt.WindowState.WindowMinimized | Qt.WindowState.WindowMaximized)
    bring_to_front()
    assert not window.windowState() & Qt.WindowState.WindowMinimized
    assert window.windowState() & Qt.WindowState.WindowMaximized  # maximised stays maximised
    window.close()
    window.deleteLater()
