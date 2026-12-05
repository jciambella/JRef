"""Open With: the applications registered for a file type, and the system's own application chooser.

* **Windows** -- the handlers Explorer shows in its own "Open with" submenu (``SHAssocEnumHandlers`` with the
  *recommended* filter: the default application, the programs registered for the type and the ones chosen there
  before), started with ``IAssocHandler::Invoke`` exactly as Explorer does (desktop programs and Store apps alike).
  "Choose Another App..." is ``SHOpenWithDialog`` with the "Always use this app" box hidden, so the default
  application of the file type is never changed from JRef. Plain ``ctypes``: no comtypes / pywin32 dependency.
* **Linux and other XDG desktops** -- the desktop entries registered for the MIME type (``mimeapps.list`` and
  ``mimeinfo.cache``), started with ``gio launch`` when available, else from their ``Exec`` line.
* **macOS and anywhere else** -- no registry to read: the GUI offers applications the user picked once
  (``open -a`` on macOS).

The module does not import Qt; the GUI decides what to show and catches :class:`OpenWithError`.
"""

from __future__ import annotations

import configparser
import ctypes
import logging
import mimetypes
import os
import shlex
import shutil
import subprocess
import sys
import uuid
from collections.abc import Iterator, Sequence
from contextlib import closing, contextmanager
from dataclasses import dataclass
from pathlib import Path

log = logging.getLogger(__name__)

KIND_WINDOWS = "windows"  # ident = IAssocHandler::GetName (path of the program, or an app id for Store apps)
KIND_XDG = "xdg"  # ident = path of the .desktop file
KIND_APPLICATION = "application"  # ident = program (Linux/Windows) or .app bundle (macOS) chosen by the user

MAX_HANDLERS = 24


class OpenWithError(Exception):
    """The application could not be started (message suitable for the user)."""


@dataclass(frozen=True)
class AppHandler:
    name: str  # shown in the menu
    ident: str
    kind: str
    icon: str = ""  # Windows: file holding the icon (an .exe); XDG: icon name or path


def supports_registered_handlers() -> bool:
    """True where :func:`handlers_for` can list the applications registered for a file type."""
    return sys.platform == "win32" or _is_xdg_platform()


def has_system_chooser() -> bool:
    """True where the system has its own "Open with" dialog (:func:`choose_and_open`)."""
    return sys.platform == "win32"


def handlers_for(path: Path) -> list[AppHandler]:
    """Applications registered for the type of ``path``, in the system's order; empty if unknown."""
    if sys.platform == "win32":
        return _win_handlers(path.suffix or ".pdf")
    if _is_xdg_platform():
        return xdg_handlers(mime_type(path))
    return []


def launch(handler: AppHandler, path: Path) -> None:
    """Open ``path`` with ``handler``; raises :class:`OpenWithError`."""
    if not Path(path).is_file():
        raise OpenWithError(f"The file is not on this computer:\n{path}")
    if handler.kind == KIND_WINDOWS:
        _win_invoke(handler, Path(path))
    elif handler.kind == KIND_XDG:
        spawn(xdg_command(Path(handler.ident), Path(path)))
    elif handler.kind == KIND_APPLICATION:
        try:
            spawn(application_command(handler.ident, Path(path)))
        except OpenWithError as exc:  # macOS starts it through "open -a": name the application itself
            raise OpenWithError(f"Cannot start {handler.ident}:\n{exc.__cause__ or exc}") from exc
    else:  # pragma: no cover - programming error
        raise OpenWithError(f"Unknown kind of application: {handler.kind}")


def application_handler(program: str) -> AppHandler:
    """A program or (macOS) application bundle chosen by the user."""
    p = Path(program)
    name = p.stem if p.suffix.lower() in (".app", ".exe") else p.name
    return AppHandler(name=name, ident=program, kind=KIND_APPLICATION)  # as chosen (no separator rewriting)


def application_command(program: str, path: Path) -> list[str]:
    if sys.platform == "darwin":
        return ["open", "-a", program, str(path)]
    return [program, str(path)]


def spawn(argv: Sequence[str]) -> None:
    """Start a program detached from JRef (it keeps running when JRef quits)."""
    quiet = subprocess.DEVNULL
    kwargs: dict[str, object] = {"stdin": quiet, "stdout": quiet, "stderr": quiet}
    if sys.platform == "win32":
        kwargs["creationflags"] = getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(
            subprocess, "CREATE_NEW_PROCESS_GROUP", 0
        )
    else:
        kwargs["start_new_session"] = True
    try:
        subprocess.Popen(list(argv), **kwargs)  # noqa: S603 - the user chose the program
    except OSError as exc:
        raise OpenWithError(f"Cannot start {argv[0]}:\n{exc}") from exc


def mime_type(path: Path) -> str:
    guessed, _ = mimetypes.guess_type(path.name)
    return guessed or "application/octet-stream"


# =========================================================================== XDG (Linux, BSD)
def _is_xdg_platform() -> bool:
    return sys.platform not in ("win32", "darwin", "cygwin")


def _xdg_dirs(home_var: str, home_default: Path, dirs_var: str, dirs_default: str) -> list[Path]:
    home = Path(os.environ.get(home_var) or home_default)
    others = [Path(d) for d in (os.environ.get(dirs_var) or dirs_default).split(os.pathsep) if d]
    return [home, *others]


def xdg_data_dirs() -> list[Path]:
    return _xdg_dirs("XDG_DATA_HOME", Path.home() / ".local" / "share", "XDG_DATA_DIRS", "/usr/local/share:/usr/share")


def xdg_config_dirs() -> list[Path]:
    return _xdg_dirs("XDG_CONFIG_HOME", Path.home() / ".config", "XDG_CONFIG_DIRS", "/etc/xdg")


def _read_ini(path: Path) -> configparser.RawConfigParser | None:
    parser = configparser.RawConfigParser(strict=False, interpolation=None, delimiters=("=",), comment_prefixes=("#",))
    parser.optionxform = str  # type: ignore[assignment,method-assign]  # keys are case-sensitive (Name[it])
    try:
        parser.read(path, encoding="utf-8")
    except (OSError, configparser.Error, UnicodeDecodeError):
        return None
    return parser


def _ids(value: str) -> list[str]:
    return [item.strip() for item in value.split(";") if item.strip()]


def _find_desktop_file(desktop_id: str, data_dirs: Sequence[Path]) -> Path | None:
    """``kde-okular.desktop`` may live in ``applications/kde/okular.desktop`` (desktop-entry spec)."""
    parts = desktop_id.split("-")
    candidates = [desktop_id] + ["/".join(parts[:i]) + "/" + "-".join(parts[i:]) for i in range(1, len(parts))]
    for base in data_dirs:
        for rel in candidates:
            path = base / "applications" / rel
            if path.is_file():
                return path
    return None


def _desktop_entry(path: Path) -> dict[str, str] | None:
    parser = _read_ini(path)
    if parser is None or not parser.has_section("Desktop Entry"):
        return None
    entry = dict(parser.items("Desktop Entry"))
    if entry.get("Type", "Application") != "Application" or entry.get("Hidden", "").lower() == "true":
        return None
    if not entry.get("Exec") or not entry.get("Name"):
        return None
    try_exec = entry.get("TryExec", "").strip()
    if try_exec and not (Path(try_exec).is_file() if os.path.isabs(try_exec) else shutil.which(try_exec)):
        return None  # the program is not installed any more
    return entry


def _localized(entry: dict[str, str], key: str) -> str:
    lang = (os.environ.get("LC_ALL") or os.environ.get("LC_MESSAGES") or os.environ.get("LANG") or "").split(".")[0]
    for variant in (lang, lang.split("_")[0]):
        if variant and f"{key}[{variant}]" in entry:
            return entry[f"{key}[{variant}]"]
    return entry.get(key, "")


def xdg_handlers(
    mime: str, data_dirs: Sequence[Path] | None = None, config_dirs: Sequence[Path] | None = None
) -> list[AppHandler]:
    """Desktop entries for ``mime``: default first, then added associations, then the MIME cache."""
    data_dirs = list(data_dirs) if data_dirs is not None else xdg_data_dirs()
    config_dirs = list(config_dirs) if config_dirs is not None else xdg_config_dirs()
    ordered: list[str] = []
    removed: set[str] = set()
    lists = [d / "mimeapps.list" for d in config_dirs] + [d / "applications" / "mimeapps.list" for d in data_dirs]
    defaults: list[str] = []
    added: list[str] = []
    for path in lists:  # the first file has priority
        if not path.is_file() or (parser := _read_ini(path)) is None:
            continue
        if parser.has_option("Default Applications", mime):
            defaults += [i for i in _ids(parser.get("Default Applications", mime)) if i not in removed]
        if parser.has_option("Added Associations", mime):
            added += [i for i in _ids(parser.get("Added Associations", mime)) if i not in removed]
        if parser.has_option("Removed Associations", mime):
            removed.update(_ids(parser.get("Removed Associations", mime)))
    cached: list[str] = []
    for base in data_dirs:
        cache = base / "applications" / "mimeinfo.cache"
        if cache.is_file() and (parser := _read_ini(cache)) is not None and parser.has_option("MIME Cache", mime):
            cached += _ids(parser.get("MIME Cache", mime))
    for desktop_id in defaults + added + [c for c in cached if c not in removed]:
        if desktop_id not in ordered:
            ordered.append(desktop_id)
    handlers: list[AppHandler] = []
    for desktop_id in ordered:
        path = _find_desktop_file(desktop_id, data_dirs)
        entry = _desktop_entry(path) if path is not None else None
        if entry is None or path is None:
            continue
        handlers.append(AppHandler(_localized(entry, "Name"), str(path), KIND_XDG, entry.get("Icon", "")))
        if len(handlers) >= MAX_HANDLERS:
            break
    return handlers


def xdg_command(desktop_file: Path, path: Path) -> list[str]:
    """Command line that opens ``path`` with a desktop entry (``gio launch`` honours every field of the entry)."""
    gio = shutil.which("gio")
    if gio:
        return [gio, "launch", str(desktop_file), str(path)]
    entry = _desktop_entry(desktop_file)
    if entry is None:
        raise OpenWithError(f"Not a usable application entry: {desktop_file}")
    try:
        words = shlex.split(entry["Exec"])
    except ValueError as exc:
        raise OpenWithError(f"Cannot read the command of {desktop_file.name}: {exc}") from exc
    argv: list[str] = []
    placed = False
    for word in words:
        if word in ("%f", "%F"):
            argv.append(str(path))
            placed = True
        elif word in ("%u", "%U"):
            argv.append(path.resolve().as_uri())
            placed = True
        elif word == "%i":
            if entry.get("Icon"):
                argv += ["--icon", entry["Icon"]]
        elif word == "%c":
            argv.append(_localized(entry, "Name"))
        elif word == "%k":
            argv.append(str(desktop_file))
        elif len(word) == 2 and word[0] == "%" and word != "%%":
            continue  # deprecated field codes (%d, %n, ...)
        else:
            argv.append(word.replace("%%", "%"))
    if not placed:
        argv.append(str(path))
    return argv


# =========================================================================== Windows (shell COM, ctypes)
S_OK = 0
ASSOC_FILTER_RECOMMENDED = 0x1
COINIT_APARTMENTTHREADED = 0x2
OAIF_EXEC = 0x4
OAIF_HIDE_REGISTRATION = 0x20
HRESULT_CANCELLED = ctypes.c_int32(0x800704C7).value  # HRESULT_FROM_WIN32(ERROR_CANCELLED)


class _GUID(ctypes.Structure):
    _fields_ = [
        ("Data1", ctypes.c_uint32),
        ("Data2", ctypes.c_uint16),
        ("Data3", ctypes.c_uint16),
        ("Data4", ctypes.c_ubyte * 8),
    ]


def _guid(text: str) -> _GUID:
    return _GUID.from_buffer_copy(uuid.UUID(text).bytes_le)


class _OPENASINFO(ctypes.Structure):
    _fields_ = [("pcszFile", ctypes.c_wchar_p), ("pcszClass", ctypes.c_wchar_p), ("oaifInFlags", ctypes.c_int)]


IID_ISHELLITEM = _guid("43826d1e-e718-42ee-bc55-a1e261c37bfe")
IID_IDATAOBJECT = _guid("0000010e-0000-0000-c000-000000000046")
BHID_DATAOBJECT = _guid("b8c0bd9f-ed24-455c-83e6-d5390c4fe8c4")

# vtable slots (shobjidl_core.h; 0-2 are IUnknown's QueryInterface, AddRef, Release)
_RELEASE = 2
_ENUM_NEXT = 3  # IEnumAssocHandlers::Next(celt, rgelt, pceltFetched)
_HANDLER_GET_NAME = 3  # IAssocHandler::GetName(LPWSTR*)
_HANDLER_GET_UI_NAME = 4  # IAssocHandler::GetUIName(LPWSTR*)
_HANDLER_GET_ICON = 5  # IAssocHandler::GetIconLocation(LPWSTR*, int*)
_HANDLER_INVOKE = 8  # IAssocHandler::Invoke(IDataObject*)
_ITEM_BIND_TO_HANDLER = 3  # IShellItem::BindToHandler(IBindCtx*, REFGUID, REFIID, void**)


def _com_method(obj: int, index: int, *argtypes: object) -> ctypes._CFuncPtr:
    """Method ``index`` of the COM object at address ``obj`` (call it with ``obj`` as first argument)."""
    vtable = ctypes.cast(obj, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
    prototype = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, *argtypes)  # type: ignore[attr-defined]
    return prototype(vtable[index])


def _release(obj: int | None) -> None:
    if obj:
        vtable = ctypes.cast(obj, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
        ctypes.WINFUNCTYPE(ctypes.c_ulong, ctypes.c_void_p)(vtable[_RELEASE])(obj)  # type: ignore[attr-defined]


def _win_dlls() -> tuple[ctypes.CDLL, ctypes.CDLL]:
    shell32 = ctypes.WinDLL("shell32")  # type: ignore[attr-defined]
    ole32 = ctypes.WinDLL("ole32")  # type: ignore[attr-defined]
    p_void = ctypes.POINTER(ctypes.c_void_p)
    shell32.SHAssocEnumHandlers.argtypes = (ctypes.c_wchar_p, ctypes.c_int, p_void)
    shell32.SHAssocEnumHandlers.restype = ctypes.c_long
    shell32.SHCreateItemFromParsingName.argtypes = (
        ctypes.c_wchar_p, ctypes.c_void_p, ctypes.POINTER(_GUID), p_void
    )  # fmt: skip
    shell32.SHCreateItemFromParsingName.restype = ctypes.c_long
    shell32.SHOpenWithDialog.argtypes = (ctypes.c_void_p, ctypes.POINTER(_OPENASINFO))
    shell32.SHOpenWithDialog.restype = ctypes.c_long
    ole32.CoInitializeEx.argtypes = (ctypes.c_void_p, ctypes.c_ulong)
    ole32.CoInitializeEx.restype = ctypes.c_long
    ole32.CoUninitialize.argtypes = ()
    ole32.CoUninitialize.restype = None
    ole32.CoTaskMemFree.argtypes = (ctypes.c_void_p,)
    ole32.CoTaskMemFree.restype = None
    return shell32, ole32


@contextmanager
def _com_apartment(ole32: ctypes.CDLL) -> Iterator[None]:
    """COM on the calling thread (the GUI thread already has it through Qt: then this is a balanced no-op)."""
    hr = ole32.CoInitializeEx(None, COINIT_APARTMENTTHREADED)
    try:
        yield
    finally:
        if hr in (0, 1):  # S_OK / S_FALSE must be balanced; RPC_E_CHANGED_MODE must not
            ole32.CoUninitialize()


def _hex(hr: int) -> str:
    return f"0x{hr & 0xFFFFFFFF:08X}"


def _co_string(ole32: ctypes.CDLL, handler: int, index: int) -> str:
    out = ctypes.c_void_p()
    hr = _com_method(handler, index, ctypes.POINTER(ctypes.c_void_p))(handler, ctypes.byref(out))
    if hr < 0 or not out.value:
        return ""
    try:
        return ctypes.wstring_at(out.value)
    finally:
        ole32.CoTaskMemFree(out)


def _icon_location(ole32: ctypes.CDLL, handler: int) -> str:
    out, index = ctypes.c_void_p(), ctypes.c_int(0)
    method = _com_method(handler, _HANDLER_GET_ICON, ctypes.POINTER(ctypes.c_void_p), ctypes.POINTER(ctypes.c_int))
    if method(handler, ctypes.byref(out), ctypes.byref(index)) < 0 or not out.value:
        return ""
    try:
        return os.path.expandvars(ctypes.wstring_at(out.value))
    finally:
        ole32.CoTaskMemFree(out)


def _win_enum(shell32: ctypes.CDLL, extension: str) -> Iterator[int]:
    """Yields the IAssocHandler pointers; each one is released after the consumer's turn."""
    enum = ctypes.c_void_p()
    hr = shell32.SHAssocEnumHandlers(extension, ASSOC_FILTER_RECOMMENDED, ctypes.byref(enum))
    if hr < 0 or not enum.value:
        log.info("SHAssocEnumHandlers(%s) failed: %s", extension, _hex(hr))
        return
    try:
        next_ = _com_method(
            enum.value, _ENUM_NEXT, ctypes.c_ulong, ctypes.POINTER(ctypes.c_void_p), ctypes.POINTER(ctypes.c_ulong)
        )
        for _ in range(64):
            item, fetched = ctypes.c_void_p(), ctypes.c_ulong(0)
            if next_(enum.value, 1, ctypes.byref(item), ctypes.byref(fetched)) != S_OK or fetched.value != 1:
                break
            if not item.value:
                break
            try:
                yield item.value
            finally:
                _release(item.value)
    finally:
        _release(enum.value)


def _win_handlers(extension: str) -> list[AppHandler]:
    shell32, ole32 = _win_dlls()
    handlers: list[AppHandler] = []
    seen: set[str] = set()
    with _com_apartment(ole32), closing(_win_enum(shell32, extension)) as enum:
        for handler in enum:
            ident = _co_string(ole32, handler, _HANDLER_GET_NAME)
            name = _co_string(ole32, handler, _HANDLER_GET_UI_NAME) or Path(ident).stem
            if not ident or ident.casefold() in seen:
                continue
            seen.add(ident.casefold())
            icon = _icon_location(ole32, handler)
            if not icon.lower().endswith(".exe"):
                icon = ident if ident.lower().endswith(".exe") else ""
            handlers.append(AppHandler(name, ident, KIND_WINDOWS, icon))
            if len(handlers) >= MAX_HANDLERS:
                break
    return handlers


def _win_invoke(handler: AppHandler, path: Path) -> None:
    shell32, ole32 = _win_dlls()
    with _com_apartment(ole32):
        item, data = ctypes.c_void_p(), ctypes.c_void_p()
        hr = shell32.SHCreateItemFromParsingName(str(path), None, ctypes.byref(IID_ISHELLITEM), ctypes.byref(item))
        if hr < 0 or not item.value:
            raise OpenWithError(f"Windows cannot address the file ({_hex(hr)}):\n{path}")
        try:
            bind = _com_method(
                item.value, _ITEM_BIND_TO_HANDLER,
                ctypes.c_void_p, ctypes.POINTER(_GUID), ctypes.POINTER(_GUID), ctypes.POINTER(ctypes.c_void_p),
            )  # fmt: skip
            hr = bind(
                item.value, None, ctypes.byref(BHID_DATAOBJECT), ctypes.byref(IID_IDATAOBJECT), ctypes.byref(data)
            )
        finally:
            _release(item.value)
        if hr < 0 or not data.value:
            raise OpenWithError(f"Windows cannot prepare the file for {handler.name} ({_hex(hr)})")
        try:
            with closing(_win_enum(shell32, path.suffix or ".pdf")) as enum:  # released before CoUninitialize
                for candidate in enum:
                    if _co_string(ole32, candidate, _HANDLER_GET_NAME).casefold() != handler.ident.casefold():
                        continue
                    hr = _com_method(candidate, _HANDLER_INVOKE, ctypes.c_void_p)(candidate, data.value)
                    if hr < 0:
                        raise OpenWithError(f"{handler.name} could not be started ({_hex(hr)})")
                    return
        finally:
            _release(data.value)
    raise OpenWithError(f"{handler.name} is no longer registered for {path.suffix or 'this'} files")


def choose_and_open(path: Path, parent_window: int = 0) -> bool:
    """Windows' "How do you want to open this file?" dialog; opens the file with the chosen app.

    The default application of the file type is left alone. Returns False when the user cancels.
    """
    if sys.platform != "win32":
        raise OpenWithError("This system has no application chooser")
    path = Path(path)
    if not path.is_file():
        raise OpenWithError(f"The file is not on this computer:\n{path}")
    shell32, ole32 = _win_dlls()
    info = _OPENASINFO(str(path), None, OAIF_EXEC | OAIF_HIDE_REGISTRATION)
    with _com_apartment(ole32):
        hr = shell32.SHOpenWithDialog(ctypes.c_void_p(parent_window or None), ctypes.byref(info))
    if hr == HRESULT_CANCELLED:
        return False
    if hr < 0:  # very old shells: the classic entry point of the same dialog
        log.info("SHOpenWithDialog failed (%s); falling back to OpenAs_RunDLL", _hex(hr))
        spawn(["rundll32.exe", "shell32.dll,OpenAs_RunDLL", str(path)])
    return True
