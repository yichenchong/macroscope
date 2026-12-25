"""Vendor-defined Windows Raw Input HID collections, without a window or Tk.

Create one backend for the application's native HWND. Forward WM_INPUT's lParam
 to ``read``. On WM_DEVICECHANGE (in particular DBT_DEVICEARRIVAL,
DBT_DEVICEREMOVECOMPLETE, or DBT_DEVNODES_CHANGED), defer a call to ``devices``.
Interface notifications are registered here; callers do not need to parse their
transient lParam. ``devices`` enumerates afresh and reapplies watched identities.

Raw Input registration is process-wide per usage-page/usage pair: this backend
must be the application's sole owner of its vendor-defined registrations.
All methods belong on the owning window's thread. No method invokes Tk.
"""

from __future__ import annotations

import ctypes
from dataclasses import dataclass
import os
import struct
from typing import Iterable

from .hid_identity import HidDevice, normalize_device_key, resolve_devices, serial_device_key


WM_INPUT = 0x00FF
WM_DEVICECHANGE = 0x0219

_UINT = ctypes.c_uint32
_DWORD = ctypes.c_uint32
_USHORT = ctypes.c_uint16
_HANDLE = ctypes.c_void_p
_UINT_ERROR = 0xFFFFFFFF
_RIM_TYPEHID = 2
_RIDI_DEVICENAME = 0x20000007
_RIDI_DEVICEINFO = 0x2000000B
_RID_INPUT = 0x10000003
_RIDEV_REMOVE = 0x00000001
_RIDEV_INPUTSINK = 0x00000100


class _RawInputDeviceList(ctypes.Structure):
    _fields_ = [("hDevice", _HANDLE), ("dwType", _DWORD)]


class _HidInfo(ctypes.Structure):
    _fields_ = [
        ("dwVendorId", _DWORD),
        ("dwProductId", _DWORD),
        ("dwVersionNumber", _DWORD),
        ("usUsagePage", _USHORT),
        ("usUsage", _USHORT),
    ]


class _DeviceInfoUnion(ctypes.Union):
    # RID_DEVICE_INFO_KEYBOARD, the largest union member, has six DWORDs.
    _fields_ = [("hid", _HidInfo), ("storage", _DWORD * 6)]


class _DeviceInfo(ctypes.Structure):
    _fields_ = [("cbSize", _DWORD), ("dwType", _DWORD), ("data", _DeviceInfoUnion)]


class _RawInputDevice(ctypes.Structure):
    _fields_ = [
        ("usUsagePage", _USHORT),
        ("usUsage", _USHORT),
        ("dwFlags", _DWORD),
        ("hwndTarget", _HANDLE),
    ]


class _RawInputHeader(ctypes.Structure):
    _fields_ = [
        ("dwType", _DWORD),
        ("dwSize", _DWORD),
        ("hDevice", _HANDLE),
        ("wParam", ctypes.c_size_t),
    ]


class _Guid(ctypes.Structure):
    _fields_ = [
        ("Data1", _DWORD),
        ("Data2", _USHORT),
        ("Data3", _USHORT),
        ("Data4", ctypes.c_ubyte * 8),
    ]


class _DeviceInterfaceFilter(ctypes.Structure):
    _fields_ = [
        ("dbcc_size", _DWORD),
        ("dbcc_devicetype", _DWORD),
        ("dbcc_reserved", _DWORD),
        ("dbcc_classguid", _Guid),
        ("dbcc_name", ctypes.c_wchar * 1),
    ]


def _decode_hid_payload(payload: bytes | bytearray | memoryview) -> tuple[bytes, ...]:
    """Decode RAWHID (two little-endian DWORDs followed by opaque reports).

    This pure helper accepts the payload *after* RAWINPUTHEADER, not the full
    RAWINPUT packet. Empty or truncated payloads return (). A truncated batch
    is rejected in its entirety. Report ID bytes and trailing frame bytes are
    preserved verbatim; bytes after the declared batch (ABI padding) are ignored.
    """
    view = memoryview(payload).cast("B")
    if len(view) < 8:
        return ()
    size, count = struct.unpack_from("<II", view)
    if not size or not count or count > (len(view) - 8) // size:
        return ()
    return tuple(bytes(view[offset:offset + size]) for offset in range(8, 8 + size * count, size))


def _bind(library: object, name: str, result: object, *arguments: object):
    function = getattr(library, name)
    function.restype = result
    function.argtypes = list(arguments)
    return function


def _error(operation: str) -> OSError:
    code = ctypes.get_last_error()
    error = ctypes.WinError(code)
    return OSError(code, f"{operation}: {error.strerror}")


@dataclass(frozen=True)
class _Collection:
    handle: int
    path: str
    page: int
    usage: int
    vendor: int
    product: int


class RawHid:
    def __init__(self, hwnd: int) -> None:
        if os.name != "nt":
            raise OSError("Raw HID input requires Windows")
        if not hwnd:
            raise ValueError("Raw HID input requires a live native HWND")
        self._hwnd = hwnd
        self._handles: dict[int, HidDevice] = {}
        self._wanted: set[str] = set()
        self._ambiguous_ids: set[str] = set()
        self._devices: dict[str, HidDevice] = {}
        self._snapshot: tuple[_Collection, ...] = ()
        self._registrations: set[tuple[int, int]] = set()
        self._closed = False
        self._user = ctypes.WinDLL("user32", use_last_error=True)
        self._kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        self._hid = ctypes.WinDLL("hid", use_last_error=True)
        self._list = _bind(self._user, "GetRawInputDeviceList", _UINT,
                           ctypes.POINTER(_RawInputDeviceList), ctypes.POINTER(_UINT), _UINT)
        self._info = _bind(self._user, "GetRawInputDeviceInfoW", _UINT,
                           _HANDLE, _UINT, ctypes.c_void_p, ctypes.POINTER(_UINT))
        self._register = _bind(self._user, "RegisterRawInputDevices", ctypes.c_int32,
                               ctypes.POINTER(_RawInputDevice), _UINT, _UINT)
        self._data = _bind(self._user, "GetRawInputData", _UINT,
                           _HANDLE, _UINT, ctypes.c_void_p, ctypes.POINTER(_UINT), _UINT)
        self._notify = _bind(self._user, "RegisterDeviceNotificationW", _HANDLE,
                             _HANDLE, ctypes.c_void_p, _DWORD)
        self._unnotify = _bind(self._user, "UnregisterDeviceNotification", ctypes.c_int32, _HANDLE)
        self._open = _bind(self._kernel, "CreateFileW", _HANDLE,
                           ctypes.c_wchar_p, _DWORD, _DWORD, ctypes.c_void_p,
                           _DWORD, _DWORD, _HANDLE)
        self._close_handle = _bind(self._kernel, "CloseHandle", ctypes.c_int32, _HANDLE)
        self._product_string = _bind(self._hid, "HidD_GetProductString", ctypes.c_ubyte,
                                     _HANDLE, ctypes.c_void_p, _DWORD)
        self._serial_string = _bind(self._hid, "HidD_GetSerialNumberString", ctypes.c_ubyte,
                                    _HANDLE, ctypes.c_void_p, _DWORD)
        notification = _DeviceInterfaceFilter()
        notification.dbcc_size = ctypes.sizeof(notification)
        notification.dbcc_devicetype = 5  # DBT_DEVTYP_DEVICEINTERFACE
        # GUID_DEVINTERFACE_HID: {4D1E55B2-F16F-11CF-88CB-001111000030}
        notification.dbcc_classguid = _Guid(
            0x4D1E55B2, 0xF16F, 0x11CF,
            (ctypes.c_ubyte * 8)(0x88, 0xCB, 0x00, 0x11, 0x11, 0x00, 0x00, 0x30),
        )
        self._notification = self._notify(hwnd, ctypes.byref(notification), 0)
        if not self._notification:
            raise _error("RegisterDeviceNotificationW")

    def _collections(self) -> tuple[_Collection, ...]:
        """Enumerate live vendor collections, tolerating hot-unplug races."""
        if self._closed:
            raise RuntimeError("Raw HID input is closed")
        entries = None
        received = 0
        for _ in range(3):
            count = _UINT()
            if self._list(None, ctypes.byref(count), ctypes.sizeof(_RawInputDeviceList)) == _UINT_ERROR:
                raise _error("GetRawInputDeviceList")
            if not count.value:
                return ()
            entries = (_RawInputDeviceList * count.value)()
            received = self._list(entries, ctypes.byref(count), ctypes.sizeof(_RawInputDeviceList))
            if received != _UINT_ERROR:
                if received > len(entries):
                    raise OSError("GetRawInputDeviceList returned an invalid device count")
                break
            if ctypes.get_last_error() != 122:  # ERROR_INSUFFICIENT_BUFFER: device attached.
                raise _error("GetRawInputDeviceList")
        else:
            raise _error("GetRawInputDeviceList")
        result = []
        for index in range(received):
            entry = entries[index]
            if entry.dwType != _RIM_TYPEHID or not entry.hDevice:
                continue
            info = _DeviceInfo()
            info.cbSize = ctypes.sizeof(info)
            size = _UINT(ctypes.sizeof(info))
            copied = self._info(entry.hDevice, _RIDI_DEVICEINFO, ctypes.byref(info), ctypes.byref(size))
            if copied == _UINT_ERROR or copied < ctypes.sizeof(info) or info.dwType != _RIM_TYPEHID:
                continue
            hid = info.data.hid
            if not 0xFF00 <= hid.usUsagePage <= 0xFFFF:
                continue
            length = _UINT()
            if self._info(entry.hDevice, _RIDI_DEVICENAME, None, ctypes.byref(length)) == _UINT_ERROR:
                continue
            if not length.value:
                continue
            name = ctypes.create_unicode_buffer(length.value + 1)
            capacity = _UINT(len(name))  # DEVICENAME sizes are characters, not bytes.
            copied = self._info(entry.hDevice, _RIDI_DEVICENAME, name, ctypes.byref(capacity))
            if copied == _UINT_ERROR or copied >= len(name) or not name.value:
                continue
            result.append(_Collection(int(entry.hDevice), normalize_device_key(name.value),
                                      int(hid.usUsagePage), int(hid.usUsage),
                                      int(hid.dwVendorId), int(hid.dwProductId)))
        return tuple(result)

    def _identity(self, collection: _Collection) -> tuple[str, str | None]:
        label = f"HID VID:{collection.vendor:04X} PID:{collection.product:04X}"
        # Zero access, FILE_SHARE_READ | WRITE | DELETE, OPEN_EXISTING.
        # Both descriptors use this temporary handle; no port-derived serials.
        handle = self._open(collection.path, 0, 7, None, 3, 0, None)
        if not handle or handle == ctypes.c_void_p(-1).value:
            return label, None
        try:
            product = ctypes.create_unicode_buffer(256)
            if self._product_string(handle, product, ctypes.sizeof(product)):
                label = product.value.strip() or label
            serial = ctypes.create_unicode_buffer(256)
            stable_id = None
            if self._serial_string(handle, serial, ctypes.sizeof(serial)):
                stable_id = serial_device_key(
                    collection.vendor, collection.product, collection.page,
                    collection.usage, serial.value,
                )
            return label, stable_id
        finally:
            self._close_handle(handle)

    def devices(self) -> tuple[HidDevice, ...]:
        """Rescan live collections and reapply the desired identity watches."""
        try:
            snapshot = self._collections()
            candidates = {}
            for collection in snapshot:
                if collection.path not in candidates:
                    label, stable_id = self._identity(collection)
                    candidates[collection.path] = (collection.path, label, stable_id)
            devices = resolve_devices(candidates.values(), self._ambiguous_ids)
        except OSError:
            # Never keep dispatching stale native handles after a failed scan.
            self._handles.clear()
            self._snapshot = ()
            self._devices = {}
            raise
        self._snapshot = snapshot
        self._devices = devices
        self._update_watch()
        return tuple(sorted(devices.values(), key=lambda device: (device.label.casefold(), device.path)))

    def _registration(self, pair: tuple[int, int], remove: bool) -> None:
        registration = _RawInputDevice(pair[0], pair[1],
                                       _RIDEV_REMOVE if remove else _RIDEV_INPUTSINK,
                                       None if remove else self._hwnd)
        if not self._register(ctypes.byref(registration), 1, ctypes.sizeof(registration)):
            raise _error("RegisterRawInputDevices")

    def watch(self, identities: Iterable[str]) -> None:
        """Watch paths or stable keys using the latest ``devices`` snapshot.

        Missing identities remain desired for reconnects. Ambiguous serial
        identities never match; only an explicitly watched legacy path can
        select those collections.
        """
        if self._closed:
            raise RuntimeError("Raw HID input is closed")
        self._wanted = {normalize_device_key(identity) for identity in identities}
        self._update_watch()

    def _update_watch(self) -> None:
        # Windows registers usage pairs, so filter individual raw handles too.
        selected = []
        for collection in self._snapshot:
            device = self._devices[collection.path]
            if (device.path in self._wanted
                    or (not device.ambiguous and device.key in self._wanted)):
                selected.append(collection)
        pairs = {(collection.page, collection.usage) for collection in selected}
        # Drop stale handles before changing native registrations, including on failure.
        self._handles = {}
        try:
            for pair in sorted(self._registrations - pairs):
                self._registration(pair, True)
                self._registrations.remove(pair)
            for pair in sorted(pairs - self._registrations):
                self._registration(pair, False)
                self._registrations.add(pair)
        finally:
            self._handles = {collection.handle: self._devices[collection.path] for collection in selected
                             if (collection.page, collection.usage) in self._registrations}

    def read(self, lparam: int) -> Iterable[tuple[HidDevice, bytes]]:
        """Copy every report in one WM_INPUT, retaining any report ID byte."""
        if self._closed or not self._handles:
            return ()
        header_size = ctypes.sizeof(_RawInputHeader)
        size = _UINT()
        if self._data(lparam, _RID_INPUT, None, ctypes.byref(size), header_size) == _UINT_ERROR:
            return ()
        if size.value < header_size + 8:
            return ()
        buffer = ctypes.create_string_buffer(size.value)
        copied = self._data(lparam, _RID_INPUT, buffer, ctypes.byref(size), header_size)
        if copied == _UINT_ERROR or copied > len(buffer) or size.value > len(buffer):
            return ()
        if copied < header_size + 8:
            return ()
        header = _RawInputHeader.from_buffer(buffer)
        if header.dwType != _RIM_TYPEHID or not header_size + 8 <= header.dwSize <= copied:
            return ()
        device = self._handles.get(header.hDevice)
        if device is None:
            return ()
        payload = memoryview(buffer).cast("B")[header_size:header.dwSize]
        return tuple((device, frame) for frame in _decode_hid_payload(payload))

    def close(self) -> None:
        """Unregister input and interface notifications before destroying HWND."""
        if self._closed:
            return
        self._handles.clear()
        failure = None
        for pair in sorted(self._registrations):
            try:
                self._registration(pair, True)
            except OSError as error:
                if failure is None:
                    failure = error
            else:
                self._registrations.remove(pair)
        if self._notification:
            if self._unnotify(self._notification):
                self._notification = None
            elif failure is None:
                failure = _error("UnregisterDeviceNotification")
        self._closed = not self._registrations and not self._notification
        if failure is not None:
            raise failure
