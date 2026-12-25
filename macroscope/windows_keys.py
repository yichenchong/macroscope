"""Send host-side shortcut and text actions through Windows SendInput."""

import ctypes as C

from .settings import Hotkey


class _KeyboardInput(C.Structure):
    _fields_ = [
        ("vk", C.c_uint16), ("scan", C.c_uint16), ("flags", C.c_uint32),
        ("time", C.c_uint32), ("extra", C.c_size_t),
    ]


class _MouseInput(C.Structure):
    # The mouse member determines the alignment and size of the INPUT union.
    _fields_ = [
        ("x", C.c_int32), ("y", C.c_int32), ("data", C.c_uint32),
        ("flags", C.c_uint32), ("time", C.c_uint32), ("extra", C.c_size_t),
    ]


class _InputData(C.Union):
    _fields_ = [("key", _KeyboardInput), ("mouse", _MouseInput)]


class _Input(C.Structure):
    _fields_ = [("kind", C.c_uint32), ("data", _InputData)]


_EXTENDED = 0x0001
_KEYUP = 0x0002
_UNICODE = 0x0004
_MOD_KEYS = ((0x02, 0xA2), (0x01, 0xA4), (0x04, 0xA0), (0x08, 0x5B))
_EXT_KEYS = {0x21, 0x22, 0x23, 0x24, 0x25, 0x26, 0x27, 0x28, 0x2D, 0x2E, 0x5B}


def _put(event: _Input, vk: int, flags: int = 0, scan: int = 0) -> None:
    event.kind = 1  # INPUT_KEYBOARD
    key = event.data.key
    key.vk, key.scan, key.flags = vk, scan, flags


class WindowsKeys:
    def __init__(self) -> None:
        user = C.WinDLL("user32", use_last_error=True)
        self._send_input = user.SendInput
        self._send_input.argtypes = [C.c_uint32, C.POINTER(_Input), C.c_int32]
        self._send_input.restype = C.c_uint32

    def _send(self, events: C.Array) -> None:
        C.set_last_error(0)
        sent = self._send_input(len(events), events, C.sizeof(_Input))
        if sent == len(events):
            return
        code = C.get_last_error()
        if sent:
            # If only a prefix entered the queue, release its unmatched downs.
            down = {}
            for i in range(sent):
                key = events[i].data.key
                signature = (key.vk, key.scan, key.flags & ~_KEYUP)
                if key.flags & _KEYUP:
                    down.pop(signature, None)
                else:
                    down[signature] = None
            if down:
                releases = (_Input * len(down))()
                for event, (vk, scan, flags) in zip(releases, reversed(down)):
                    _put(event, vk, flags | _KEYUP, scan)
                self._send_input(len(releases), releases, C.sizeof(_Input))
        detail = C.WinError(code).strerror if code else "the foreground app may be running as administrator"
        raise OSError(f"Windows could not send the macro's keyboard input: {detail}.")

    def shortcut(self, chord: Hotkey) -> None:
        keys = [vk for mask, vk in _MOD_KEYS if chord.mods & mask]
        keys.append(chord.vk)
        events = (_Input * (2 * len(keys)))()
        for index, vk in enumerate(keys):
            flags = _EXTENDED if vk in _EXT_KEYS else 0
            _put(events[index], vk, flags)
            _put(events[len(events) - index - 1], vk, flags | _KEYUP)
        self._send(events)

    def text(self, value: str) -> None:
        # Windows is little endian; one Unicode keyboard event carries one UTF-16 code unit.
        units = memoryview(value.replace("\r\n", "\n").encode("utf-16-le")).cast("H")
        events = (_Input * (2 * len(units)))()
        for index, unit in enumerate(units):
            if unit in (9, 10, 13):
                vk, flags, scan = (0x09 if unit == 9 else 0x0D), 0, 0
            else:
                vk, flags, scan = 0, _UNICODE, unit
            _put(events[index * 2], vk, flags, scan)
            _put(events[index * 2 + 1], vk, flags | _KEYUP, scan)
        self._send(events)
