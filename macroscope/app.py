"""Tk front end. Input and macro execution live on the native worker."""

import os
import tkinter as tk
from functools import partial
from pathlib import Path
from threading import Lock
from tkinter import messagebox

from .editor import open_settings
from .hid_identity import HidDevice
from .input_runtime import InputEvents, InputRuntime, InputThread
from .macro_editor import MacroEditor, open_macros
from .macros import Macro
from .overlay import Overlay
from .session import Presentation
from .settings import Config
from .startup import single_instance
from .tk_mailbox import TkMailbox
from .windows import prepare_desktop


class Macroscope:
    def __init__(self, root: tk.Tk, path: Path) -> None:
        self.root = root
        self.editor: tk.Toplevel | None = None
        self.macro_editor: MacroEditor | None = None
        self._learn_epoch = 0
        self._closing = False
        self._frame_lock = Lock()
        self._next_frame: tuple[Config, Presentation | None] | None = None
        self.overlay = Overlay(
            root, lambda direction: self.input.post(InputRuntime.browse, direction),
            lambda: self.input.post(InputRuntime.follow), lambda: self.input.post(InputRuntime.hide),
        )
        self._mailbox = TkMailbox(root)
        try:
            self.input = InputThread(path, InputEvents(
                self._post_frame,
                lambda command: self._mailbox.post(partial(self._command, command)),
                lambda title, text: self._mailbox.post(partial(self._notice, title, text)),
                lambda devices: self._mailbox.post(partial(self._devices_changed, devices)),
                lambda epoch, key, report: self._mailbox.post(partial(self._learned, epoch, key, report)),
            ))
        except BaseException:
            self._mailbox.close()
            raise

    def _post_frame(self, config: Config, frame: Presentation | None) -> None:
        with self._frame_lock:
            pending = self._next_frame is not None
            self._next_frame = (config, frame)
        if not pending:
            self._mailbox.post(self._draw_next)

    def _draw_next(self) -> None:
        with self._frame_lock:
            config, frame = self._next_frame
            self._next_frame = None
        if frame is None:
            self.overlay.hide()
        else:
            self.overlay.show(config, frame)

    def _command(self, command: str) -> None:
        if command == "settings":
            self.settings()
        elif command == "macros":
            self.edit_macros()
        elif command == "quit":
            self.root.quit()

    def _notice(self, title: str, text: str) -> None:
        owner = self.macro_editor.window if self.macro_editor is not None else self.editor or self.root
        messagebox.showwarning(title, text, parent=owner)

    def _devices_changed(self, devices: tuple[HidDevice, ...]) -> None:
        if self.macro_editor is not None:
            self.macro_editor.refresh_devices(devices)

    def _learned(self, epoch: int, key: str, report: bytes) -> None:
        if self.macro_editor is not None and epoch == self._learn_epoch:
            self.macro_editor.receive(key, report)

    def _listen_for_key(self, key: str | None) -> None:
        if not self._closing:
            self._learn_epoch += 1
            self.input.call(InputRuntime.listen, key, self._learn_epoch)

    @staticmethod
    def _focus(window: tk.Toplevel) -> None:
        window.deiconify()
        window.lift()
        window.focus_force()

    def _begin_editing(self) -> None:
        self.input.post(InputRuntime.hide)
        self.input.call(InputRuntime.set_editing, True)

    def settings(self) -> None:
        if self.editor is not None:
            self._focus(self.editor)
            return
        self._begin_editing()
        config = self.input.call(lambda runtime: runtime.config)
        self.editor = open_settings(self.root, config, self.apply_settings)
        self.editor.bind("<Destroy>", self._editor_closed, add="+")

    def edit_macros(self) -> None:
        if self.macro_editor is not None:
            self._focus(self.macro_editor.window)
            return
        self._begin_editing()
        macros, options = self.input.call(lambda runtime: (runtime.macro_data, runtime.config.virtual_options()))
        self.macro_editor = open_macros(
            self.root, macros, self.apply_macros,
            lambda: self.input.call(InputRuntime.get_devices), self._listen_for_key,
            virtual_layers=options,
        )
        self.macro_editor.window.bind("<Destroy>", self._editor_closed, add="+")

    def _editor_closed(self, event: tk.Event) -> None:
        if self.macro_editor is not None and event.widget == self.macro_editor.window:
            self.macro_editor = None
            self._learn_epoch += 1
        elif event.widget == self.editor:
            self.editor = None
        else:
            return
        if not self._closing and self.editor is None and self.macro_editor is None:
            self.input.post(InputRuntime.set_editing, False)

    def apply_macros(self, macros: tuple[Macro, ...]) -> None:
        self.input.call(InputRuntime.apply_macros, macros)

    def apply_settings(self, config: Config) -> None:
        self.input.call(InputRuntime.apply_settings, config)
        if self.macro_editor is not None:
            self.macro_editor.update_virtual_layers(config.virtual_options())

    def close(self) -> None:
        self._closing = True
        try:
            self.input.close()
        finally:
            self._mailbox.close()


def main() -> None:
    if os.name != "nt":
        raise SystemExit("Macroscope needs Windows to register shortcuts and show a tray icon.")
    prepare_desktop()
    root = tk.Tk()
    root.withdraw()
    root.title("Macroscope")
    try:
        with single_instance() as first:
            if not first:
                return
            local = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local")
            app = Macroscope(root, local / "Macroscope" / "settings.json")
            try:
                root.mainloop()
            finally:
                app.close()
    except OSError as exc:
        messagebox.showerror("Macroscope", str(exc), parent=root)
    finally:
        root.destroy()
