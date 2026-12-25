"""Serialize short keyboard macros without blocking the tray event loop."""

from collections import deque
from collections.abc import Callable, Iterator

from .macros import Macro, Shortcut, Step, Text, Wait
from .windows import WindowsDesktop
from .windows_keys import WindowsKeys


class MacroPlayer:
    def __init__(self, desktop: WindowsDesktop, keys: WindowsKeys, on_error: Callable[[OSError], None]) -> None:
        self._desktop = desktop
        self._keys = keys
        self._on_error = on_error
        self._queue: deque[Macro] = deque()
        self._steps: Iterator[Step] | None = None
        self._job: int | None = None

    def play(self, macro: Macro) -> None:
        if self._steps is None:
            self._steps = iter(macro.steps)
            self._advance()
        elif len(self._queue) < 16:
            # Limit backlog if firmware accidentally floods identical reports.
            self._queue.append(macro)

    def cancel(self) -> None:
        if self._job is not None:
            self._desktop.cancel_timer(self._job)
            self._job = None
        self._queue.clear()
        self._steps = None

    def _advance(self) -> None:
        self._job = None
        try:
            while self._steps is not None:
                for step in self._steps:
                    if isinstance(step, Wait):
                        self._job = self._desktop.schedule(step.milliseconds, self._advance)
                        return
                    if isinstance(step, Shortcut):
                        self._keys.shortcut(step.chord)
                    elif isinstance(step, Text):
                        self._keys.text(step.value)
                self._steps = iter(self._queue.popleft().steps) if self._queue else None
        except OSError as error:
            self.cancel()
            self._on_error(error)
