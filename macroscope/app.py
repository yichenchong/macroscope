"""Application controller; Tk timers and native messages run on one thread."""

import os
import tkinter as tk
from collections import deque
from collections.abc import Callable
from functools import partial
from pathlib import Path
from time import monotonic
from tkinter import messagebox
from typing import ParamSpec

from .editor import open_settings
from .overlay import Overlay
from .session import Presentation, Session
from .settings import DEFAULT_CONFIG, Config, Hotkey, load_config, save_config
from .windows import WindowsDesktop, prepare_desktop


_P = ParamSpec("_P")


class Macroscope:
    def __init__(self, root: tk.Tk, path: Path) -> None:
        self.root = root
        self.path = path
        self.refresh_job: str | None = None
        self.frame: Presentation | None = None
        self.editor: tk.Toplevel | None = None
        self.pending: deque[Callable[[], None]] = deque()
        load_error = None
        try:
            config = load_config(path)
        except (ValueError, OSError) as exc:
            config = DEFAULT_CONFIG
            load_error = f"Could not load {path}:\n\n{exc}\n\nUsing the example layout until you save settings."
        self.session = Session(config)
        self.overlay = Overlay(root, self.browse, self.follow, self.hide)
        self.desktop = WindowsDesktop(
            self.defer(self.hotkey), self.defer(self.pin), self.defer(self.hide),
            self.defer(self.settings), self.defer(root.quit),
        )
        with self.desktop.updating_hotkeys(config.bindings(), allow_unavailable=True) as unavailable:
            if unavailable:
                shortcuts = ", ".join(map(str, unavailable))
                problem = f"Windows could not register: {shortcuts}. Change these shortcuts in tray settings."
                load_error = f"{load_error}\n\n{problem}" if load_error else problem
        if load_error:
            root.after_idle(lambda: messagebox.showwarning("Macroscope", load_error, parent=root))
        root.after(20, self._poll_desktop)

    def defer(self, action: Callable[_P, None]) -> Callable[_P, None]:
        def enqueue(*args: _P.args, **kwargs: _P.kwargs) -> None:
            # A native window procedure can run inside Tcl's Windows message
            # pump. Don't call into Tk again until we're back in a Tk callback.
            self.pending.append(partial(action, *args, **kwargs))
        return enqueue

    def _poll_desktop(self) -> None:
        self.root.after(20, self._poll_desktop)
        while self.pending:
            self.pending.popleft()()

    def hotkey(self, key: Hotkey) -> None:
        self.session.trigger(key, monotonic())
        self.refresh()

    def pin(self) -> None:
        self.session.pin()
        self.refresh()

    def hide(self) -> None:
        self.session.close()
        self.refresh()

    def browse(self, direction: int) -> None:
        self.session.browse(direction)
        self.refresh()

    def follow(self) -> None:
        self.session.follow_active()
        self.refresh()

    def _tick(self) -> None:
        self.refresh_job = None
        self.refresh()

    def refresh(self) -> None:
        if self.refresh_job is not None:
            self.root.after_cancel(self.refresh_job)
            self.refresh_job = None
        if self.session.held is not None and not self.desktop.key_down(self.session.held):
            self.session.release()
        now = monotonic()
        frame = self.session.presentation(now)
        if frame != self.frame:
            self.frame = frame
            if frame is None:
                self.overlay.hide()
            else:
                self.overlay.show(self.session.config, frame)
        delay = self.session.refresh_ms(now)
        if delay is not None:
            self.refresh_job = self.root.after(delay, self._tick)

    def settings(self) -> None:
        self.hide()
        if self.editor is not None and self.editor.winfo_exists():
            self.editor.deiconify()
            self.editor.lift()
            self.editor.focus_force()
        else:
            self.editor = open_settings(self.root, self.session.config, self.apply_settings)

    def apply_settings(self, config: Config) -> None:
        with self.desktop.updating_hotkeys(config.bindings()):
            save_config(self.path, config)
        self.session.configure(config)
        self.refresh()


def main() -> None:
    if os.name != "nt":
        raise SystemExit("Macroscope needs Windows to register shortcuts and show a tray icon.")
    prepare_desktop()
    root = tk.Tk()
    root.withdraw()
    root.title("Macroscope")
    app = None
    try:
        local = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local")
        app = Macroscope(root, local / "Macroscope" / "settings.json")
        root.mainloop()
    except OSError as exc:
        messagebox.showerror("Macroscope could not start", str(exc), parent=root)
    finally:
        try:
            if app is not None:
                app.desktop.close()
        finally:
            root.destroy()
