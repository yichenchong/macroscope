"""Native tray, global hotkeys, and desktop setup (no Tk dependency)."""

from __future__ import annotations

from contextlib import contextmanager
import ctypes
import os
import threading
import traceback
from typing import Callable, Iterable, Iterator

from .hid_identity import HidDevice
from .raw_hid import WM_DEVICECHANGE, WM_INPUT, RawHid
from .settings import Hotkey


# Explicitly sized integers matter here: LPARAM/LRESULT are pointer-sized, but
# DWORD and LONG remain 32 bits on 64-bit Windows.
_UINT = ctypes.c_uint32
_DWORD = ctypes.c_uint32
_BOOL = ctypes.c_int32
_HANDLE = ctypes.c_void_p
_WPARAM = ctypes.c_size_t
_LPARAM = ctypes.c_ssize_t
_LRESULT = ctypes.c_ssize_t
_WINFUNCTYPE = getattr(ctypes, "WINFUNCTYPE", ctypes.CFUNCTYPE)
_WNDPROC = _WINFUNCTYPE(_LRESULT, _HANDLE, _UINT, _WPARAM, _LPARAM)


class _WindowClass(ctypes.Structure):
    _fields_ = [
        ("style", _UINT),
        ("lpfnWndProc", _WNDPROC),
        ("cbClsExtra", ctypes.c_int32),
        ("cbWndExtra", ctypes.c_int32),
        ("hInstance", _HANDLE),
        ("hIcon", _HANDLE),
        ("hCursor", _HANDLE),
        ("hbrBackground", _HANDLE),
        ("lpszMenuName", ctypes.c_wchar_p),
        ("lpszClassName", ctypes.c_wchar_p),
    ]


class _Point(ctypes.Structure):
    _fields_ = [("x", ctypes.c_int32), ("y", ctypes.c_int32)]


class _Message(ctypes.Structure):
    _fields_ = [
        ("hwnd", _HANDLE),
        ("message", _UINT),
        ("wParam", _WPARAM),
        ("lParam", _LPARAM),
        ("time", _DWORD),
        ("pt", _Point),
        ("lPrivate", _DWORD),
    ]


class _Guid(ctypes.Structure):
    _fields_ = [
        ("Data1", _DWORD),
        ("Data2", ctypes.c_uint16),
        ("Data3", ctypes.c_uint16),
        ("Data4", ctypes.c_ubyte * 8),
    ]


class _NotifyIconData(ctypes.Structure):
    _fields_ = [
        ("cbSize", _DWORD),
        ("hWnd", _HANDLE),
        ("uID", _UINT),
        ("uFlags", _UINT),
        ("uCallbackMessage", _UINT),
        ("hIcon", _HANDLE),
        ("szTip", ctypes.c_wchar * 128),
        ("dwState", _DWORD),
        ("dwStateMask", _DWORD),
        ("szInfo", ctypes.c_wchar * 256),
        # uTimeout and uVersion are the same DWORD-sized union member.
        ("uVersion", _UINT),
        ("szInfoTitle", ctypes.c_wchar * 64),
        ("dwInfoFlags", _DWORD),
        ("guidItem", _Guid),
        ("hBalloonIcon", _HANDLE),
    ]


_WM_HOTKEY = 0x0312
_WM_TRAY = 0x8001
_WM_ACTION = 0x8002
_WM_TIMER = 0x0113
_MOD_NOREPEAT = 0x4000


def _bind(library: object, name: str, result: object, *arguments: object):
    function = getattr(library, name)
    function.restype = result
    function.argtypes = list(arguments)
    return function


class _Win32:
    def __init__(self) -> None:
        if os.name != "nt":
            raise OSError("Macroscope's desktop backend requires Windows 10 or later")
        self.user = ctypes.WinDLL("user32", use_last_error=True)
        self.shell = ctypes.WinDLL("shell32", use_last_error=True)
        self.kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        self.GetModuleHandle = _bind(self.kernel, "GetModuleHandleW", _HANDLE, ctypes.c_wchar_p)
        self.RegisterClass = _bind(self.user, "RegisterClassW", ctypes.c_uint16, ctypes.POINTER(_WindowClass))
        self.UnregisterClass = _bind(self.user, "UnregisterClassW", _BOOL, ctypes.c_wchar_p, _HANDLE)
        self.CreateWindowEx = _bind(
            self.user, "CreateWindowExW", _HANDLE,
            _DWORD, ctypes.c_wchar_p, ctypes.c_wchar_p, _DWORD,
            ctypes.c_int32, ctypes.c_int32, ctypes.c_int32, ctypes.c_int32,
            _HANDLE, _HANDLE, _HANDLE, ctypes.c_void_p,
        )
        self.DestroyWindow = _bind(self.user, "DestroyWindow", _BOOL, _HANDLE)
        self.DefWindowProc = _bind(self.user, "DefWindowProcW", _LRESULT, _HANDLE, _UINT, _WPARAM, _LPARAM)
        self.RegisterWindowMessage = _bind(self.user, "RegisterWindowMessageW", _UINT, ctypes.c_wchar_p)
        self.RegisterHotKey = _bind(self.user, "RegisterHotKey", _BOOL, _HANDLE, ctypes.c_int32, _UINT, _UINT)
        self.UnregisterHotKey = _bind(self.user, "UnregisterHotKey", _BOOL, _HANDLE, ctypes.c_int32)
        self.GetAsyncKeyState = _bind(self.user, "GetAsyncKeyState", ctypes.c_int16, ctypes.c_int32)
        self.LoadIcon = _bind(self.user, "LoadIconW", _HANDLE, _HANDLE, ctypes.c_void_p)
        self.NotifyIcon = _bind(self.shell, "Shell_NotifyIconW", _BOOL, _DWORD, ctypes.POINTER(_NotifyIconData))
        self.CreatePopupMenu = _bind(self.user, "CreatePopupMenu", _HANDLE)
        self.AppendMenu = _bind(self.user, "AppendMenuW", _BOOL, _HANDLE, _UINT, ctypes.c_size_t, ctypes.c_wchar_p)
        self.DestroyMenu = _bind(self.user, "DestroyMenu", _BOOL, _HANDLE)
        self.SetForegroundWindow = _bind(self.user, "SetForegroundWindow", _BOOL, _HANDLE)
        self.TrackPopupMenu = _bind(
            self.user, "TrackPopupMenu", _UINT, _HANDLE, _UINT,
            ctypes.c_int32, ctypes.c_int32, ctypes.c_int32, _HANDLE, ctypes.c_void_p,
        )
        self.PostMessage = _bind(self.user, "PostMessageW", _BOOL, _HANDLE, _UINT, _WPARAM, _LPARAM)
        self.GetMessage = _bind(self.user, "GetMessageW", _BOOL, ctypes.POINTER(_Message), _HANDLE, _UINT, _UINT)
        self.TranslateMessage = _bind(self.user, "TranslateMessage", _BOOL, ctypes.POINTER(_Message))
        self.DispatchMessage = _bind(self.user, "DispatchMessageW", _LRESULT, ctypes.POINTER(_Message))
        self.PostQuitMessage = _bind(self.user, "PostQuitMessage", None, ctypes.c_int32)
        self.EndMenu = _bind(self.user, "EndMenu", _BOOL)
        self.SetTimer = _bind(self.user, "SetTimer", _WPARAM, _HANDLE, _WPARAM, _UINT, ctypes.c_void_p)
        self.KillTimer = _bind(self.user, "KillTimer", _BOOL, _HANDLE, _WPARAM)


def _error(operation: str) -> OSError:
    code = ctypes.get_last_error()
    error = ctypes.WinError(code)
    return OSError(code, f"{operation}: {error.strerror}")


def prepare_desktop() -> None:
    """Set system DPI awareness before creating Tk or other desktop windows."""
    if os.name != "nt":
        raise OSError("Macroscope's desktop backend requires Windows 10 or later")
    user = ctypes.WinDLL("user32", use_last_error=True)
    set_aware = _bind(user, "SetProcessDPIAware", _BOOL)
    if not set_aware():
        # A manifest, host, or previous call may already have selected a mode.
        code = ctypes.get_last_error()
        if code not in (0, 5):  # ERROR_ACCESS_DENIED: awareness already set
            raise _error("SetProcessDPIAware")


class WindowsDesktop:
    """Own native resources and callbacks on the constructing thread.

    Run a dedicated native pump with run(), or let an existing Windows event
    loop (including Tk's) dispatch this hidden window. No callback may call Tk
    from a dedicated pump thread; queue UI work instead.
    """

    def __init__(
        self,
        on_hotkey: Callable[[Hotkey], None],
        on_open: Callable[[], None],
        on_hide: Callable[[], None],
        on_settings: Callable[[], None],
        on_quit: Callable[[], None],
        *,
        on_macros: Callable[[], None],
        on_toggle_startup: Callable[[], None],
        on_report: Callable[[HidDevice, bytes], None],
        on_devices_changed: Callable[[], None],
        on_menu_open: Callable[[], None],
        start_with_windows: bool,
    ) -> None:
        self._api = _Win32()
        self._thread = threading.get_ident()
        self._on_hotkey = on_hotkey
        self._on_report = on_report
        self._on_devices_changed = on_devices_changed
        self._on_menu_open = on_menu_open
        self._menu_open = False
        self._running = False
        self._stop_requested = False
        self._post_lock = threading.Lock()
        self._actions: dict[int, Callable[[], None]] = {}
        self._next_action = 1
        self._timers: dict[int, Callable[[], None]] = {}
        self._next_timer = 1
        self._menu_callbacks = {
            1: on_open, 2: on_hide, 3: on_settings, 4: on_quit,
            5: on_macros, 6: on_toggle_startup,
        }
        self.start_with_windows = start_with_windows
        self._hid: RawHid | None = None
        self._bindings: dict[Hotkey, int] = {}
        self._by_id: dict[int, Hotkey] = {}
        self._closed = False
        self._hwnd = None
        self._registered_class = False
        self._tray_added = False
        self._class_name = f"Macroscope.Desktop.{os.getpid()}.{id(self):x}"
        # Keep the trampoline alive until after DestroyWindow/UnregisterClass.
        self._window_proc = _WNDPROC(self._dispatch)
        self._instance = self._api.GetModuleHandle(None)
        if not self._instance:
            raise _error("GetModuleHandleW")
        try:
            self._taskbar_created = self._api.RegisterWindowMessage("TaskbarCreated")
            if not self._taskbar_created:
                raise _error("RegisterWindowMessageW")
            icon = self._api.LoadIcon(None, ctypes.c_void_p(32512))  # IDI_APPLICATION, shared
            if not icon:
                raise _error("LoadIconW")
            window_class = _WindowClass()
            window_class.lpfnWndProc = self._window_proc
            window_class.hInstance = self._instance
            window_class.hIcon = icon
            window_class.lpszClassName = self._class_name
            if not self._api.RegisterClass(ctypes.byref(window_class)):
                raise _error("RegisterClassW")
            self._registered_class = True
            # A hidden top-level window, not HWND_MESSAGE: Explorer's taskbar
            # restart broadcast must reach this window.
            self._hwnd = self._api.CreateWindowEx(
                0, self._class_name, "Macroscope", 0,
                0, 0, 0, 0, None, None, self._instance, None,
            )
            if not self._hwnd:
                raise _error("CreateWindowExW")
            self._hid = RawHid(self._hwnd)
            self._icon = _NotifyIconData()
            self._icon.cbSize = ctypes.sizeof(_NotifyIconData)
            self._icon.hWnd = self._hwnd
            self._icon.uID = 1
            self._icon.uFlags = 0x01 | 0x02 | 0x04 | 0x80  # MESSAGE, ICON, TIP, SHOWTIP
            self._icon.uCallbackMessage = _WM_TRAY
            self._icon.hIcon = icon
            self._icon.szTip = "Macroscope"
            self._add_tray_icon()
        except BaseException:
            try:
                self.close()
            except OSError:
                traceback.print_exc()
            raise

    @property
    def hid(self) -> RawHid:
        self._check_thread()
        if self._hid is None:
            raise RuntimeError("Raw HID input is closed")
        return self._hid

    def _check_thread(self) -> None:
        if threading.get_ident() != self._thread:
            raise RuntimeError("WindowsDesktop must be used on its constructing thread")

    def run(self) -> None:
        """Dispatch native messages on the owner until stop() or WM_QUIT."""
        self._check_thread()
        if self._closed:
            raise RuntimeError("WindowsDesktop is closed")
        if self._running:
            raise RuntimeError("WindowsDesktop message pump is already running")
        if self._stop_requested:
            return
        self._running = True
        message = _Message()
        try:
            while True:
                result = self._api.GetMessage(ctypes.byref(message), None, 0, 0)
                if result == -1:
                    raise _error("GetMessageW")
                if result == 0:
                    break
                self._api.TranslateMessage(ctypes.byref(message))
                self._api.DispatchMessage(ctypes.byref(message))
        finally:
            self._running = False

    def stop(self) -> None:
        """Stop the owner pump; cross-thread callers must use post(stop)."""
        self._check_thread()
        if self._stop_requested:
            return
        self._stop_requested = True
        if self._menu_open:
            self._api.EndMenu()
        # Do not place WM_QUIT in an external (e.g. Tk) event loop.
        if self._running:
            self._api.PostQuitMessage(0)

    def post(self, action: Callable[[], None]) -> None:
        """Queue owner work from any thread, or raise without accepting it.

        Each accepted action has its own wakeup, so a failed PostMessage cannot
        strand earlier work. close() cancels work not yet dispatched.
        """
        with self._post_lock:
            if self._closed or self._stop_requested:
                raise RuntimeError("WindowsDesktop is closing or stopped")
            identifier = self._next_action
            self._next_action += 1
            self._actions[identifier] = action
            if not self._api.PostMessage(self._hwnd, _WM_ACTION, identifier, 0):
                del self._actions[identifier]
                raise _error("PostMessageW")

    def schedule(self, delay_ms: int, action: Callable[[], None]) -> int:
        """Schedule one owner callback; Windows clamps delays below 10 ms."""
        self._check_thread()
        if self._closed or self._stop_requested:
            raise RuntimeError("WindowsDesktop is closing or stopped")
        if not 0 <= delay_ms <= 0x7FFFFFFF:
            raise ValueError("Timer delay must be between 0 and 2147483647 ms")
        # Never reuse IDs: a queued WM_TIMER after cancellation is harmless.
        identifier = self._next_timer
        self._next_timer += 1
        timer = self._api.SetTimer(self._hwnd, identifier, delay_ms, None)
        if not timer:
            raise _error("SetTimer")
        self._timers[timer] = action
        return timer

    def cancel_timer(self, identifier: int) -> None:
        """Cancel an owner timer; unknown/already-fired IDs are harmless."""
        self._check_thread()
        if identifier in self._timers:
            if not self._api.KillTimer(self._hwnd, identifier):
                raise _error("KillTimer")
            del self._timers[identifier]

    def _add_tray_icon(self) -> None:
        if not self._api.NotifyIcon(0, ctypes.byref(self._icon)):  # NIM_ADD
            raise _error("Shell_NotifyIconW(NIM_ADD)")
        self._tray_added = True
        self._icon.uVersion = 4
        if not self._api.NotifyIcon(4, ctypes.byref(self._icon)):  # NIM_SETVERSION
            raise _error("Shell_NotifyIconW(NIM_SETVERSION)")

    def _dispatch(self, hwnd: int, message: int, wparam: int, lparam: int) -> int:
        try:
            if not self._closed and not self._stop_requested:
                if message == _WM_ACTION:
                    with self._post_lock:
                        action = self._actions.pop(wparam, None)
                    if action is not None and not self._stop_requested:
                        action()
                    return 0
                if message == _WM_TIMER:
                    action = self._timers.pop(wparam, None)
                    if action is not None:
                        if not self._api.KillTimer(hwnd, wparam):
                            raise _error("KillTimer")
                        if not self._stop_requested:
                            action()
                    return 0
                if message == _WM_HOTKEY:
                    key = self._by_id.get(wparam)
                    if key is not None and (lparam >> 16, lparam & 0xF) == (key.vk, key.mods):
                        self._on_hotkey(key)
                    return 0
                if message == WM_INPUT and self._hid is not None and not self._menu_open:
                    for device, report in self._hid.read(lparam):
                        self._on_report(device, report)
                    # DefWindowProc owns cleanup of foreground raw input.
                if message == WM_DEVICECHANGE and wparam in (0x0007, 0x8000, 0x8004):
                    self._on_devices_changed()
                if message == _WM_TRAY:
                    event = lparam & 0xFFFF  # NOTIFYICON_VERSION_4 packs the icon ID above it
                    if event in (0x0400, 0x0401):  # NIN_SELECT, NIN_KEYSELECT
                        self._menu_callbacks[1]()
                    elif event == 0x007B and not self._menu_open:  # WM_CONTEXTMENU
                        x = ctypes.c_int16(wparam & 0xFFFF).value
                        y = ctypes.c_int16((wparam >> 16) & 0xFFFF).value
                        self._show_menu(x, y)
                    return 0
                if message == self._taskbar_created and self._hwnd:
                    self._add_tray_icon()
                    return 0
        except BaseException:
            # ctypes callbacks cannot propagate exceptions across the native
            # ABI. Report them, and always return a defined pointer-sized value.
            traceback.print_exc()
        # Also required after a report callback fails or menu-time input is
        # discarded: DefWindowProc releases foreground raw input resources.
        return self._api.DefWindowProc(hwnd, message, wparam, lparam)

    def _show_menu(self, x: int, y: int) -> None:
        menu = self._api.CreatePopupMenu()
        if not menu:
            raise _error("CreatePopupMenu")
        command = 0
        try:
            for identifier, label in (
                (1, "Show layout"), (2, "Hide overlay"), (0, None),
                (5, "Macros..."), (3, "Settings..."), (6, "Start with Windows"),
                (0, None), (4, "Exit"),
            ):
                flags = 0x0800 if not identifier else 0x0008 if identifier == 6 and self.start_with_windows else 0
                if not self._api.AppendMenu(menu, flags, identifier, label):
                    raise _error("AppendMenuW")
            self._menu_open = True
            self._on_menu_open()
            if not self._closed and not self._stop_requested:
                self._api.SetForegroundWindow(self._hwnd)
                ctypes.set_last_error(0)
                command = self._api.TrackPopupMenu(
                    menu, 0x0100 | 0x0080 | 0x0002, x, y, 0, self._hwnd, None,
                )  # TPM_RETURNCMD | TPM_NONOTIFY | TPM_RIGHTBUTTON
                if not command and ctypes.get_last_error():
                    raise _error("TrackPopupMenu")
        finally:
            self._menu_open = False
            self._api.DestroyMenu(menu)
            # Required by Shell's notification-area menu dismissal convention.
            if self._hwnd:
                self._api.PostMessage(self._hwnd, 0, 0, 0)  # WM_NULL
        callback = self._menu_callbacks.get(command)
        if callback is not None and not self._closed and not self._stop_requested:
            callback()

    def key_down(self, key: Hotkey) -> bool:
        """Check only the primary key, not the current modifier state."""
        self._check_thread()
        return bool(self._api.GetAsyncKeyState(key.vk) & 0x8000)

    def _unregister(self, key: Hotkey) -> None:
        identifier = self._bindings[key]
        if not self._api.UnregisterHotKey(self._hwnd, identifier):
            raise _error(f"UnregisterHotKey({key})")
        del self._bindings[key]
        del self._by_id[identifier]

    @contextmanager
    def updating_hotkeys(
        self, keys: Iterable[Hotkey], *, allow_unavailable: bool = False,
    ) -> Iterator[list[Hotkey]]:
        """Stage additions; commit removals only after the caller persists.

        Existing bindings remain active throughout the body. An exception in
        registration or the body rolls back additions without touching them.
        """
        self._check_thread()
        if self._closed:
            raise RuntimeError("WindowsDesktop is closed")
        requested = dict.fromkeys(keys)
        added: list[Hotkey] = []
        unavailable: list[Hotkey] = []
        try:
            next_identifier = 1
            for key in requested:
                if key in self._bindings:
                    continue
                while next_identifier in self._by_id and next_identifier <= 0xBFFF:
                    next_identifier += 1
                if next_identifier > 0xBFFF:
                    raise ValueError(f"Cannot register {key}: too many global hotkeys")
                if not self._api.RegisterHotKey(
                    self._hwnd, next_identifier, key.mods | _MOD_NOREPEAT, key.vk,
                ):
                    error = _error(f"RegisterHotKey({key})")
                    if not allow_unavailable:
                        raise ValueError(f"Hotkey {key} is unavailable: {error}") from error
                    unavailable.append(key)
                    continue
                self._bindings[key] = next_identifier
                self._by_id[next_identifier] = key
                added.append(key)
                next_identifier += 1
            yield unavailable
        except BaseException:
            # Try every rollback even if one native cleanup operation fails;
            # preserve the original registration/persistence exception.
            for key in reversed(added):
                try:
                    self._unregister(key)
                except OSError:
                    traceback.print_exc()
            raise
        else:
            for key in tuple(self._bindings):
                if key not in requested:
                    self._unregister(key)

    def close(self) -> None:
        """Release resources synchronously; no running message loop is needed."""
        self._check_thread()
        if self._closed:
            return
        self.stop()
        with self._post_lock:
            self._closed = True
            self._actions.clear()
        first_error: OSError | None = None
        for identifier in tuple(self._timers):
            try:
                self.cancel_timer(identifier)
            except OSError as error:
                if first_error is None:
                    first_error = error
        if self._hid is not None:
            try:
                self._hid.close()
            except OSError as error:
                if first_error is None:
                    first_error = error
            self._hid = None
        for key in tuple(self._bindings):
            try:
                self._unregister(key)
            except OSError as error:
                if first_error is None:
                    first_error = error
        if self._tray_added:
            if self._api.NotifyIcon(2, ctypes.byref(self._icon)):
                self._tray_added = False
            elif first_error is None:
                first_error = _error("Shell_NotifyIconW(NIM_DELETE)")
        if self._hwnd:
            if self._api.DestroyWindow(self._hwnd):
                self._hwnd = None
                # Destroying the owner also releases any registrations whose
                # explicit unregistration failed.
                self._bindings.clear()
                self._by_id.clear()
                self._tray_added = False
                self._timers.clear()
            elif first_error is None:
                first_error = _error("DestroyWindow")
        if self._registered_class and not self._hwnd:
            if self._api.UnregisterClass(self._class_name, self._instance):
                self._registered_class = False
            elif first_error is None:
                first_error = _error("UnregisterClassW")
        if first_error is not None:
            self._closed = False  # Allow the owner to retry failed cleanup.
            raise first_error
