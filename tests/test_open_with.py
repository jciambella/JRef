"""Open With (gui/open_with.py): XDG desktop entries, and the Windows shell calls against a fake COM shell.

The Windows part is plain ctypes. Here it runs against COM objects built from ctypes callbacks (same vtable slots
as shobjidl_core.h), so the pointer handling, the strings freed with CoTaskMemFree and the reference counting are
checked on any platform; no Qt needed.
"""

from __future__ import annotations

import ctypes
import sys
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from bibmanager.gui import open_with
from bibmanager.gui.open_with import KIND_APPLICATION, KIND_WINDOWS, KIND_XDG, AppHandler, OpenWithError


# =========================================================================== XDG
def _desktop(base: Path, name: str, body: str) -> Path:
    path = base / "applications" / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("[Desktop Entry]\nType=Application\n" + body, encoding="utf-8")
    return path


def test_xdg_handlers_follow_mimeapps_then_the_mime_cache(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    for variable in ("LC_ALL", "LC_MESSAGES"):  # set on macOS runners; they take precedence over LANG
        monkeypatch.delenv(variable, raising=False)
    monkeypatch.setenv("LANG", "it_IT.UTF-8")
    home, system, config = tmp_path / "home", tmp_path / "usr", tmp_path / "config"
    _desktop(system, "org.gnome.Evince.desktop", "Name=Document Viewer\nName[it]=Visualizzatore\nExec=evince %U\n"
             "Icon=org.gnome.Evince\n")  # fmt: skip
    _desktop(system, "kde/okular.desktop", "Name=Okular\nExec=okular %f\n")  # desktop id kde-okular.desktop
    _desktop(system, "gimp.desktop", "Name=GIMP\nExec=gimp %U\n")
    _desktop(system, "gone.desktop", "Name=Gone\nExec=gone %f\nTryExec=/nonexistent/gone\n")
    _desktop(home, "xournalpp.desktop", "Name=Xournal++\nExec=xournalpp %f\n")
    _desktop(system, "hidden.desktop", "Name=Hidden\nExec=hidden %f\nHidden=true\n")
    (system / "applications" / "mimeinfo.cache").write_text(
        "[MIME Cache]\napplication/pdf=gimp.desktop;org.gnome.Evince.desktop;kde-okular.desktop;gone.desktop;"
        "hidden.desktop;missing.desktop;\nimage/png=gimp.desktop;\n",
        encoding="utf-8",
    )
    config.mkdir()
    (config / "mimeapps.list").write_text(
        "[Default Applications]\napplication/pdf=kde-okular.desktop\n"
        "[Added Associations]\napplication/pdf=xournalpp.desktop;\n"
        "[Removed Associations]\napplication/pdf=gimp.desktop;\n",
        encoding="utf-8",
    )
    handlers = open_with.xdg_handlers("application/pdf", data_dirs=[home, system], config_dirs=[config])
    assert [h.name for h in handlers] == ["Okular", "Xournal++", "Visualizzatore"]
    assert all(h.kind == KIND_XDG for h in handlers)
    assert handlers[0].ident == str(system / "applications" / "kde" / "okular.desktop")
    assert handlers[2].icon == "org.gnome.Evince"
    assert open_with.xdg_handlers("image/png", data_dirs=[home, system], config_dirs=[config])[0].name == "GIMP"
    assert open_with.mime_type(Path("Anand_2023.PDF")) == "application/pdf"


def test_xdg_command_replaces_the_field_codes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(open_with.shutil, "which", lambda name: None)  # no gio: read the Exec line
    pdf = tmp_path / "Ogden 1972.pdf"
    pdf.write_bytes(b"%PDF-1.4")
    evince = _desktop(tmp_path, "evince.desktop", "Name=Evince\nExec=evince --class=%c %U %i\nIcon=evince\n")
    assert open_with.xdg_command(evince, pdf) == ["evince", "--class=%c", pdf.resolve().as_uri(), "--icon", "evince"]
    okular = _desktop(tmp_path, "okular.desktop", 'Name=Okular\nExec="/opt/okular app/okular" -p 100%% %f\n')
    assert open_with.xdg_command(okular, pdf) == ["/opt/okular app/okular", "-p", "100%", str(pdf)]
    bare = _desktop(tmp_path, "bare.desktop", "Name=Bare\nExec=bare --new-window\n")
    assert open_with.xdg_command(bare, pdf) == ["bare", "--new-window", str(pdf)]  # no field code: file appended
    monkeypatch.setattr(open_with.shutil, "which", lambda name: "/usr/bin/gio" if name == "gio" else None)
    assert open_with.xdg_command(okular, pdf) == ["/usr/bin/gio", "launch", str(okular), str(pdf)]


def test_launch_starts_the_program_detached_and_reports_failures(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pdf = tmp_path / "a.pdf"
    pdf.write_bytes(b"%PDF-1.4")
    started: list[tuple[list[str], dict[str, Any]]] = []
    monkeypatch.setattr(open_with.subprocess, "Popen", lambda argv, **kw: started.append((argv, kw)))
    open_with.launch(open_with.application_handler("/usr/bin/okular"), pdf)
    argv, kwargs = started[0]
    if sys.platform == "darwin":
        assert argv == ["open", "-a", "/usr/bin/okular", str(pdf)]
    else:
        assert argv == ["/usr/bin/okular", str(pdf)]
    assert kwargs["stdout"] is open_with.subprocess.DEVNULL
    assert open_with.application_handler("/Applications/PDF Expert.app") == AppHandler(
        "PDF Expert", "/Applications/PDF Expert.app", KIND_APPLICATION
    )

    def refuse(argv: list[str], **kw: Any) -> None:
        raise FileNotFoundError(2, "No such file or directory")

    monkeypatch.setattr(open_with.subprocess, "Popen", refuse)
    with pytest.raises(OpenWithError, match="Cannot start /usr/bin/okular"):
        open_with.launch(open_with.application_handler("/usr/bin/okular"), pdf)
    with pytest.raises(OpenWithError, match="not on this computer"):
        open_with.launch(open_with.application_handler("/usr/bin/okular"), tmp_path / "missing.pdf")


# =========================================================================== Windows, against a fake COM shell
HRESULT = ctypes.c_long
P_VOID = ctypes.POINTER(ctypes.c_void_p)
E_FAIL = ctypes.c_int32(0x80004005).value


class FakeShell:
    """Minimal COM objects: IEnumAssocHandlers, IAssocHandler, IShellItem, IDataObject (vtable layout only)."""

    def __init__(self, handlers: list[dict[str, str]]) -> None:
        self.handlers = handlers
        self.keep: list[Any] = []
        self.refs: dict[int, int] = {}
        self.invoked: list[tuple[str, int]] = []
        self.freed = 0
        self.allocated = 0
        self.apartment = 0
        self.dialog: list[tuple[str, int, int]] = []
        self.dialog_result = 0
        self.errors: list[str] = []  # an exception inside a ctypes callback would only be printed
        self.data_object = self._object([])
        self.shell32 = SimpleNamespace(
            SHAssocEnumHandlers=self._fn(HRESULT, (ctypes.c_wchar_p, ctypes.c_int, P_VOID), self._enum_handlers),
            SHCreateItemFromParsingName=self._fn(
                HRESULT, (ctypes.c_wchar_p, ctypes.c_void_p, ctypes.POINTER(open_with._GUID), P_VOID), self._item
            ),
            SHOpenWithDialog=self._fn(
                HRESULT, (ctypes.c_void_p, ctypes.POINTER(open_with._OPENASINFO)), self._open_with_dialog
            ),
        )
        self.ole32 = SimpleNamespace(
            CoInitializeEx=self._fn(HRESULT, (ctypes.c_void_p, ctypes.c_ulong), self._init),
            CoUninitialize=self._fn(None, (), self._uninit),
            CoTaskMemFree=self._fn(None, (ctypes.c_void_p,), self._free),
        )

    # ------------------------------------------------------------------ plumbing
    def _guard(self, impl: Any, failure: Any) -> Any:
        def call(*args: Any) -> Any:
            try:
                return impl(*args)
            except Exception as exc:  # recorded, checked when the test ends
                self.errors.append(f"{getattr(impl, '__name__', impl)}: {exc!r}")
                return failure

        return call

    def _fn(self, restype: Any, argtypes: tuple[Any, ...], impl: Any) -> Any:
        fn = ctypes.CFUNCTYPE(restype, *argtypes)(self._guard(impl, None if restype is None else E_FAIL))
        self.keep.append(fn)
        return fn

    def _object(self, methods: list[tuple[tuple[Any, ...], Any]]) -> int:
        """A COM object with IUnknown + ``methods``; returned with one reference."""
        address: list[int] = []

        def query_interface(this: int, riid: Any, out: Any) -> int:
            raise AssertionError("QueryInterface is not used")

        def add_ref(this: int) -> int:
            self.refs[this] += 1
            return self.refs[this]

        def release(this: int) -> int:
            self.refs[this] -= 1
            assert self.refs[this] >= 0, "released once too often"
            return self.refs[this]

        slots = [
            ctypes.CFUNCTYPE(HRESULT, ctypes.c_void_p, ctypes.c_void_p, P_VOID)(self._guard(query_interface, E_FAIL)),
            ctypes.CFUNCTYPE(ctypes.c_ulong, ctypes.c_void_p)(self._guard(add_ref, 0)),
            ctypes.CFUNCTYPE(ctypes.c_ulong, ctypes.c_void_p)(self._guard(release, 0)),
        ] + [
            ctypes.CFUNCTYPE(HRESULT, ctypes.c_void_p, *argtypes)(self._guard(impl, E_FAIL))
            for argtypes, impl in methods
        ]
        vtable = (ctypes.c_void_p * len(slots))(*[ctypes.cast(f, ctypes.c_void_p) for f in slots])
        obj = (ctypes.c_void_p * 1)(ctypes.addressof(vtable))
        self.keep += [slots, vtable, obj]
        address.append(ctypes.addressof(obj))
        self.refs[address[0]] = 1
        return address[0]

    def _string(self, text: str, out: Any) -> int:
        buffer = ctypes.create_unicode_buffer(text)  # stands for CoTaskMemAlloc
        self.keep.append(buffer)
        self.allocated += 1
        out[0] = ctypes.addressof(buffer)
        return 0

    def live(self) -> dict[int, int]:
        return {k: v for k, v in self.refs.items() if v}

    # ------------------------------------------------------------------ shell32 / ole32
    def _init(self, reserved: Any, flags: int) -> int:
        assert flags == open_with.COINIT_APARTMENTTHREADED
        self.apartment += 1
        return 1  # S_FALSE: already initialised (as on Qt's GUI thread)

    def _uninit(self) -> None:
        self.apartment -= 1

    def _free(self, pointer: Any) -> None:
        self.freed += 1

    def _handler(self, spec: dict[str, str]) -> int:
        def name(this: int, out: Any) -> int:
            return self._string(spec["name"], out)

        def ui_name(this: int, out: Any) -> int:
            return self._string(spec["ui"], out)

        def icon(this: int, out: Any, index: Any) -> int:
            index[0] = 0
            return self._string(spec.get("icon", spec["name"]), out)

        def not_used(this: int, *args: Any) -> int:
            raise AssertionError("unexpected IAssocHandler method")

        def invoke(this: int, data_object: int) -> int:
            self.invoked.append((spec["name"], data_object))
            return int(spec.get("invoke_hr", 0))

        return self._object([
            ((P_VOID,), name),
            ((P_VOID,), ui_name),
            ((P_VOID, ctypes.POINTER(ctypes.c_int)), icon),
            ((), not_used),  # IsRecommended
            ((ctypes.c_wchar_p,), not_used),  # MakeDefault: JRef never changes the default application
            ((ctypes.c_void_p,), invoke),
            ((ctypes.c_void_p, P_VOID), not_used),  # CreateInvoker
        ])  # fmt: skip

    def _enum_handlers(self, extension: str, flt: int, out: Any) -> int:
        assert extension == ".pdf" and flt == open_with.ASSOC_FILTER_RECOMMENDED
        pending = list(self.handlers)

        def next_(this: int, count: int, items: Any, fetched: Any) -> int:
            assert count == 1
            if not pending:
                fetched[0] = 0
                return 1  # S_FALSE
            items[0] = self._handler(pending.pop(0))
            fetched[0] = 1
            return 0

        out[0] = self._object([((ctypes.c_ulong, P_VOID, ctypes.POINTER(ctypes.c_ulong)), next_)])
        return 0

    def _item(self, path: str, bind_ctx: Any, riid: Any, out: Any) -> int:
        assert bytes(riid.contents) == bytes(open_with.IID_ISHELLITEM)

        def bind_to_handler(this: int, ctx: Any, bhid: Any, iid: Any, result: Any) -> int:
            assert bytes(bhid.contents) == bytes(open_with.BHID_DATAOBJECT)
            assert bytes(iid.contents) == bytes(open_with.IID_IDATAOBJECT)
            self.refs[self.data_object] += 1
            result[0] = self.data_object
            return 0

        def not_used(this: int, *args: Any) -> int:
            raise AssertionError("unexpected IShellItem method")

        self.item_path = path
        out[0] = self._object([
            ((ctypes.c_void_p, ctypes.POINTER(open_with._GUID), ctypes.POINTER(open_with._GUID), P_VOID),
             bind_to_handler),
            ((P_VOID,), not_used), ((ctypes.c_int, P_VOID), not_used), ((ctypes.c_ulong, P_VOID), not_used),
            ((ctypes.c_void_p, ctypes.c_ulong, ctypes.POINTER(ctypes.c_int)), not_used),
        ])  # fmt: skip
        return 0

    def _open_with_dialog(self, hwnd: Any, info: Any) -> int:
        self.dialog.append((info.contents.pcszFile, info.contents.oaifInFlags, hwnd or 0))
        return self.dialog_result


@pytest.fixture
def fake_shell(monkeypatch: pytest.MonkeyPatch) -> Iterator[FakeShell]:
    shell = FakeShell([
        {"name": r"C:\Program Files\SumatraPDF\SumatraPDF.exe", "ui": "SumatraPDF"},
        {"name": r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe", "ui": "Microsoft Edge"},
        {"name": "Microsoft.Windows.Photos_8wekyb3d8bbwe!App", "ui": "Photos",
         "icon": "@{Microsoft.Windows.Photos_2024.11.0_x64__8wekyb3d8bbwe?ms-resource://Logo}"},
        {"name": r"c:\program files\sumatrapdf\sumatrapdf.exe", "ui": "SumatraPDF (again)"},
    ])  # fmt: skip
    monkeypatch.setattr(open_with, "_win_dlls", lambda: (shell.shell32, shell.ole32))
    if not hasattr(ctypes, "WINFUNCTYPE"):  # stdcall and cdecl are the same convention on x64
        monkeypatch.setattr(ctypes, "WINFUNCTYPE", ctypes.CFUNCTYPE, raising=False)
    yield shell
    assert shell.errors == []


def test_windows_handlers_are_listed_like_explorer_and_every_com_object_is_released(fake_shell: FakeShell) -> None:
    handlers = open_with._win_handlers(".pdf")
    # the duplicate registration (other letter case) is listed once
    assert [(h.name, h.kind) for h in handlers] == [
        ("SumatraPDF", KIND_WINDOWS), ("Microsoft Edge", KIND_WINDOWS), ("Photos", KIND_WINDOWS)
    ]  # fmt: skip
    assert handlers[0].icon == r"C:\Program Files\SumatraPDF\SumatraPDF.exe"
    assert handlers[2].icon == ""  # Store app: no .exe to take the icon from
    assert fake_shell.live() == {fake_shell.data_object: 1}  # enumerator and handlers released
    assert fake_shell.freed == fake_shell.allocated > 0
    assert fake_shell.apartment == 0


def test_windows_invoke_opens_the_file_with_the_chosen_handler(fake_shell: FakeShell, tmp_path: Path) -> None:
    pdf = tmp_path / "Anand_2023.pdf"
    pdf.write_bytes(b"%PDF-1.4")
    edge = AppHandler("Microsoft Edge", r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe", KIND_WINDOWS)
    open_with.launch(edge, pdf)
    assert fake_shell.invoked == [(edge.ident, fake_shell.data_object)]
    assert fake_shell.item_path == str(pdf)
    assert fake_shell.live() == {fake_shell.data_object: 1}  # only our own reference of the fake data object
    assert fake_shell.freed == fake_shell.allocated and fake_shell.apartment == 0

    gone = AppHandler("Foxit", r"C:\Foxit\Foxit.exe", KIND_WINDOWS)
    with pytest.raises(OpenWithError, match="no longer registered"):
        open_with.launch(gone, pdf)
    fake_shell.handlers[0]["invoke_hr"] = str(E_FAIL)
    with pytest.raises(OpenWithError, match="SumatraPDF could not be started"):
        open_with.launch(AppHandler("SumatraPDF", fake_shell.handlers[0]["name"], KIND_WINDOWS), pdf)
    assert fake_shell.live() == {fake_shell.data_object: 1} and fake_shell.apartment == 0


def test_windows_chooser_hides_always_use_this_app(
    fake_shell: FakeShell, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pdf = tmp_path / "Ogden_1972.pdf"
    pdf.write_bytes(b"%PDF-1.4")
    monkeypatch.setattr(open_with, "sys", SimpleNamespace(platform="win32"))
    assert open_with.choose_and_open(pdf, 4242) is True
    assert fake_shell.dialog == [(str(pdf), open_with.OAIF_EXEC | open_with.OAIF_HIDE_REGISTRATION, 4242)]
    fake_shell.dialog_result = open_with.HRESULT_CANCELLED
    assert open_with.choose_and_open(pdf) is False
    fake_shell.dialog_result = E_FAIL  # no usable dialog: the classic rundll32 entry point
    spawned: list[list[str]] = []
    monkeypatch.setattr(open_with, "spawn", lambda argv: spawned.append(list(argv)))
    assert open_with.choose_and_open(pdf) is True
    assert spawned == [["rundll32.exe", "shell32.dll,OpenAs_RunDLL", str(pdf)]]
    assert fake_shell.apartment == 0


@pytest.mark.skipif(sys.platform != "win32", reason="the real Windows shell")
def test_the_real_windows_shell_lists_pdf_handlers(tmp_path: Path) -> None:
    """On Windows (CI): the vtable calls against the real shell; nothing is started."""
    handlers = open_with.handlers_for(tmp_path / "paper.pdf")
    print("PDF handlers:", [(h.name, h.ident) for h in handlers])
    assert all(h.kind == KIND_WINDOWS and h.name and h.ident for h in handlers)
    assert len({h.ident.casefold() for h in handlers}) == len(handlers)
