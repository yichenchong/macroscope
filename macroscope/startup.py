"""Per-user Windows startup registration and desktop instance lifetime."""

from contextlib import contextmanager
import ctypes
from ctypes import wintypes
from pathlib import Path
import subprocess
import sys
from collections.abc import Iterator


_RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
_RUN_VALUE = "Macroscope"
_MUTEX_NAME = r"Local\Macroscope.Desktop.Instance"


def _startup_command() -> str:
    if getattr(sys, "frozen", False):
        arguments = [str(Path(sys.executable).resolve())]
    else:
        executable = Path(sys.executable).resolve()
        pythonw = executable.with_name("pythonw.exe")
        launcher = Path(__file__).resolve().parent.parent / "run_macroscope.pyw"
        arguments = [str(pythonw), str(launcher)]
    command = f'"{arguments[0]}"'
    if len(arguments) > 1:
        command += " " + subprocess.list2cmdline(arguments[1:])
    return command


def startup_enabled() -> bool:
    """Return whether this application is registered to start for this user."""
    if sys.platform != "win32":
        return False
    import winreg

    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _RUN_KEY) as key:
            value, kind = winreg.QueryValueEx(key, _RUN_VALUE)
    except FileNotFoundError:
        return False
    return kind == winreg.REG_SZ and value == _startup_command()


def set_startup_enabled(enabled: bool) -> None:
    """Change only this user's Macroscope startup entry."""
    if sys.platform != "win32":
        if enabled:
            raise OSError("Start at sign-in is available only on Windows.")
        return
    import winreg

    if enabled:
        with winreg.CreateKeyEx(
            winreg.HKEY_CURRENT_USER, _RUN_KEY, access=winreg.KEY_SET_VALUE
        ) as key:
            winreg.SetValueEx(key, _RUN_VALUE, 0, winreg.REG_SZ, _startup_command())
    else:
        try:
            with winreg.OpenKey(
                winreg.HKEY_CURRENT_USER, _RUN_KEY, access=winreg.KEY_SET_VALUE
            ) as key:
                winreg.DeleteValue(key, _RUN_VALUE)
        except FileNotFoundError:
            pass


@contextmanager
def single_instance() -> Iterator[bool]:
    """Keep the named desktop mutex alive until the first instance exits."""
    if sys.platform != "win32":
        yield True
        return

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateMutexW.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.LPCWSTR]
    kernel32.CreateMutexW.restype = wintypes.HANDLE
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.CloseHandle.restype = wintypes.BOOL
    ctypes.set_last_error(0)
    handle = kernel32.CreateMutexW(None, False, _MUTEX_NAME)
    error = ctypes.get_last_error()
    if not handle:
        raise ctypes.WinError(error)
    try:
        yield error != 183  # ERROR_ALREADY_EXISTS
    finally:
        kernel32.CloseHandle(handle)
