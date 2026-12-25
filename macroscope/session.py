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
        self.active = 0
        self._bindings = config.bindings()
        self.close()

    def configure(self, config: Config) -> None:
        previous = self.config.layers[self.active]
        self.config = config
        self._bindings = config.bindings()
        matched = self._bindings.get(previous.signal) if previous.signal is not None else None
        self.active = matched if matched is not None else next((
            index for index, layer in enumerate(config.layers)
            if layer.name.casefold() == previous.name.casefold()
        ), 0)
        self.close()

    def trigger(self, hotkey: Hotkey, now: float) -> None:
        if hotkey not in self._bindings:
            return
        layer = self._bindings[hotkey]
        if layer is not None:
            self.active = layer
            if not self.pinned:
                self._layer_until = now + self.config.layer_duration_ms / 1000
        elif not self.pinned:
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
