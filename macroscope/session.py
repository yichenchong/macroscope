"""Visibility and layer state, independent of Tk and Windows."""

from dataclasses import dataclass
from math import ceil

from .settings import Config, Hotkey


@dataclass(frozen=True)
class Presentation:
    active: int
    shown: int
    pinned: bool


class Session:
    def __init__(self, config: Config) -> None:
        self.config = config
        self.active = self._physical = config.first_physical()
        self._bindings = config.bindings()
        self.close()

    @property
    def virtual_id(self) -> str | None:
        return self.config.layers[self.active].virtual_id

    def configure(self, config: Config) -> None:
        active_virtual = self.virtual_id
        previous_physical = self.config.layers[self._physical]
        self.config = config
        self._bindings = config.bindings()
        matched = self._bindings.get(previous_physical.signal) if previous_physical.signal is not None else None
        if isinstance(matched, int) and config.layers[matched].virtual_id is None:
            self._physical = matched
        else:
            name = previous_physical.name.casefold()
            matched = next((
                index for index, layer in enumerate(config.layers)
                if layer.virtual_id is None and layer.name.casefold() == name
            ), None)
            self._physical = config.first_physical() if matched is None else matched
        self.active = self._physical
        if active_virtual is not None:
            first_virtual = None
            for index, layer in enumerate(config.layers):
                if layer.virtual_id == active_virtual:
                    self.active = index
                    break
                if first_virtual is None and layer.virtual_id is not None:
                    first_virtual = index
            else:
                if first_virtual is not None:
                    self.active = first_virtual
        self.close()

    def _activate(self, index: int, now: float) -> None:
        self.active = index
        if self.virtual_id is None:
            self._physical = index
        if not self.pinned:
            self._layer_until = now + self.config.layer_duration_ms / 1000

    def trigger(self, hotkey: Hotkey, now: float) -> None:
        action = self._bindings.get(hotkey)
        if isinstance(action, int):
            self._activate(action, now)
        elif action == "next_virtual" and self.virtual_id is not None:
            size = len(self.config.layers)
            for offset in range(1, size + 1):
                index = (self.active + offset) % size
                if self.config.layers[index].virtual_id is not None:
                    self._activate(index, now)
                    break
        elif action == "show" and not self.pinned:
            if self.config.show_mode == "hold":
                self.held = hotkey
            else:
                self._show_until = now + self.config.show_duration_ms / 1000

    def release(self) -> None:
        self.held = None

    def pin(self) -> None:
        self.close()
        self.pinned = True

    def browse(self, direction: int) -> None:
        if self.pinned:
            shown = self.active if self._preview is None else self._preview
            self._preview = (shown + direction) % len(self.config.layers)

    def follow_active(self) -> None:
        self._preview = None

    def close(self) -> None:
        self.pinned = False
        self.held: Hotkey | None = None
        self._preview: int | None = None
        self._show_until = self._layer_until = float("-inf")

    def presentation(self, now: float) -> Presentation | None:
        if self.pinned or self.held or now < max(self._show_until, self._layer_until):
            shown = self.active if self._preview is None else self._preview
            return Presentation(self.active, shown, self.pinned)
        return None

    def refresh_ms(self, now: float) -> int | None:
        if self.held:
            return 25
        remaining = max(self._show_until, self._layer_until) - now
        return max(1, ceil(remaining * 1000)) if remaining > 0 else None
