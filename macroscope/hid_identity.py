"""Port-independent keys for unambiguous serialized HID collections."""

from collections.abc import Iterable
from dataclasses import dataclass


def normalize_device_key(value: str) -> str:
    return value.rstrip("\0").strip().replace("/", "\\").casefold()


@dataclass(frozen=True, slots=True)
class HidDevice:
    path: str
    label: str
    stable_id: str | None = None
    ambiguous: bool = False

    @property
    def key(self) -> str:
        return self.stable_id or self.path


def serial_device_key(vendor: int, product: int, page: int, usage: int, serial: str) -> str | None:
    if not serial.strip():
        return None
    # Preserve the exact serial (including case), while keeping the stored key ASCII.
    serial_bytes = serial.encode("utf-16-le", errors="surrogatepass").hex()
    return f"hid-serial:{vendor:04x}:{product:04x}:{page:04x}:{usage:04x}:{serial_bytes}"


def resolve_devices(
    candidates: Iterable[tuple[str, str, str | None]], ambiguous_ids: set[str],
) -> dict[str, HidDevice]:
    found = {normalize_device_key(path): (label, stable_id) for path, label, stable_id in candidates}
    seen = set()
    for _, stable_id in found.values():
        if stable_id is not None:
            if stable_id in seen:
                # Never auto-resume a known duplicate just because one device was unplugged.
                ambiguous_ids.add(stable_id)
            seen.add(stable_id)
    devices = {}
    for path, (label, stable_id) in found.items():
        ambiguous = stable_id in ambiguous_ids
        devices[path] = HidDevice(path, label, None if ambiguous else stable_id, ambiguous)
    return devices
