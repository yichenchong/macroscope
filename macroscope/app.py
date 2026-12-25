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
from .macro_editor import MacroEditor, open_macros
from .macros import Macro, load_macros, save_macros, trigger_index
from .overlay import Overlay
from .player import MacroPlayer
from .session import Presentation, Session
from .settings import DEFAULT_CONFIG, Config, Hotkey, load_config, save_config
from .startup import set_startup_enabled, single_instance, startup_enabled
from .windows import WindowsDesktop, prepare_desktop
from .windows_keys import WindowsKeys


_P = ParamSpec("_P")


class Macroscope:
    def __init__(self, root: tk.Tk, path: Path) -> None:
        self.root = root
        self.path = path
        self.refresh_job: str | None = None
        self.frame: Presentation | None = None
        self.editor: tk.Toplevel | None = None
        self.macro_editor: MacroEditor | None = None
        self.pending: deque[Callable[[], None]] = deque()
        self._learning: str | None = None
        self._hid_epoch = 0
        self._rescan_pending = False
        self._closed = False
        warnings = []
        try:
            config = load_config(path)
        except (ValueError, OSError) as exc:
            config = DEFAULT_CONFIG
            warnings.append(f"Could not load {path}:\n{exc}\nUsing the example layout until you save settings.")
        self.macros_path = path.with_name("macros.json")
        try:
            macro_data = load_macros(self.macros_path)
        except (ValueError, OSError) as exc:
            macro_data = ()
            warnings.append(f"Could not load {self.macros_path}:\n{exc}\nNo host macros are active.")
        self._set_macros(macro_data)
        self.session = Session(config)
        self.overlay = Overlay(root, self.browse, self.follow, self.hide)
        self.player = MacroPlayer(root, WindowsKeys(), lambda error: self._show_error("Macro did not finish", error))
        self.desktop = WindowsDesktop(
            self.defer(self.hotkey), self.defer(self.pin), self.defer(self.hide),
            self.defer(self.settings), self.defer(root.quit),
            on_macros=self.defer(self.edit_macros),
            on_toggle_startup=self.defer(self.toggle_startup),
            on_report=self._queue_report, on_devices_changed=self._queue_rescan,
            start_with_windows=startup_enabled(),
        )
        with self.desktop.updating_hotkeys(config.bindings(), allow_unavailable=True) as unavailable:
            if unavailable:
                shortcuts = ", ".join(map(str, unavailable))
                warnings.append(f"Windows could not register: {shortcuts}. Change these shortcuts in tray settings.")
        try:
            self._sync_hid()
        except OSError as error:
            warnings.append(f"Could not listen to the macro pad: {error}")
        if warnings:
            root.after_idle(lambda: messagebox.showwarning("Macroscope", "\n\n".join(warnings), parent=root))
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

    def _show_error(self, title: str, error: OSError) -> None:
        owner = self.macro_editor.window if self.macro_editor is not None else self.editor or self.root
        messagebox.showerror(title, str(error), parent=owner)

    def toggle_startup(self) -> None:
        enabled = not self.desktop.start_with_windows
        try:
            set_startup_enabled(enabled)
        except OSError as error:
            self._show_error("Could not change startup", error)
        else:
            self.desktop.start_with_windows = enabled

    def _set_macros(self, macros: tuple[Macro, ...]) -> None:
        self.macro_data = macros
        self._triggers = trigger_index(macros)
        self._devices = {device for device, _ in self._triggers}

    def _sync_hid(self) -> None:
        self._hid_epoch += 1
        if self.macro_editor is not None:
            paths = (self._learning,) if self._learning is not None else ()
        elif self.editor is not None:
            paths = ()
        else:
            paths = self._devices
        self.desktop.hid.watch(paths)

    def _queue_rescan(self) -> None:
        if not self._rescan_pending:
            self._rescan_pending = True
            self.pending.append(self._rescan_hid)

    def _rescan_hid(self) -> None:
        self._rescan_pending = False
        if self._closed:
            return
        if self.macro_editor is not None:
            self.macro_editor.refresh_devices()
        try:
            self._sync_hid()
        except OSError as error:
            self._show_error("Could not listen to the macro pad", error)

    def _guard_report(self, action: Callable[_P, None], *args: _P.args, **kwargs: _P.kwargs) -> None:
        epoch = self._hid_epoch

        def deliver() -> None:
            # Do not deliver a report queued before switching between Learn and execution.
            if epoch == self._hid_epoch:
                action(*args, **kwargs)

        self.pending.append(deliver)

    def _queue_report(self, device: str, report: bytes) -> None:
        if self.macro_editor is not None:
            if device == self._learning:
                self._guard_report(self.macro_editor.receive, device, report)
        elif self.editor is None:
            matches = self._triggers.get((device, report))
            if matches is not None:
                self._guard_report(self._play_report, matches)

    def _play_report(self, matches: dict[str | None, Macro]) -> None:
        # Use the layer after any earlier switch shortcut in the same event batch.
        scope = self.session.virtual_id
        macro = matches.get(scope)
        if macro is None and scope is not None:
            macro = matches.get(None)
        if macro is not None:
            self.player.play(macro)

    def _listen_for_key(self, device: str | None) -> None:
        if self._closed:
            return
        self._learning = device
        try:
            self._sync_hid()
        except OSError:
            self._learning = None
            raise

    def edit_macros(self) -> None:
        self.hide()
        if self.macro_editor is not None:
            window = self.macro_editor.window
            window.deiconify()
            window.lift()
            window.focus_force()
            return
        self.player.cancel()
        self.macro_editor = open_macros(
            self.root, self.macro_data, self.apply_macros, self.desktop.hid.devices, self._listen_for_key,
            virtual_layers=self.session.config.virtual_options(),
        )
        self.macro_editor.window.bind("<Destroy>", self._editor_closed, add="+")
        self._rescan_hid()

    def apply_macros(self, macros: tuple[Macro, ...]) -> None:
        available = {layer.virtual_id for layer in self.session.config.layers}
        for macro in macros:
            if macro.virtual_layer_id is not None and macro.virtual_layer_id not in available:
                raise ValueError(f"{macro.name}: the virtual layer is missing. Choose another macro scope.")
        save_macros(self.macros_path, macros)
        self._set_macros(macros)
        self._hid_epoch += 1

    def _editor_closed(self, event: tk.Event) -> None:
        if self.macro_editor is not None and event.widget == self.macro_editor.window:
            self.macro_editor = None
            self._learning = None
        elif event.widget == self.editor:
            self.editor = None
        else:
            return
        self._rescan_hid()

    def hotkey(self, key: Hotkey) -> None:
        previous = self.session.virtual_id
        self.session.trigger(key, monotonic())
        if self.session.virtual_id != previous:
            self.player.cancel()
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
        if self.editor is not None:
            self.editor.deiconify()
            self.editor.lift()
            self.editor.focus_force()
        else:
            self.player.cancel()
            self.editor = open_settings(self.root, self.session.config, self.apply_settings)
            self.editor.bind("<Destroy>", self._editor_closed, add="+")
            self._rescan_hid()

    def apply_settings(self, config: Config) -> None:
        old_virtual = dict(self.session.config.virtual_options())
        options = config.virtual_options()
        removed = old_virtual.keys() - {identifier for identifier, _ in options}
        for macro in self.macro_data:
            scope = macro.virtual_layer_id
            if scope is not None and scope in removed:
                name = old_virtual[scope]
                raise ValueError(f"{macro.name} uses virtual layer {name!r}. Change its macro scope before removing the layer.")
        with self.desktop.updating_hotkeys(config.bindings()):
            save_config(self.path, config)
        self._hid_epoch += 1
        self.session.configure(config)
        if self.macro_editor is not None:
            self.macro_editor.update_virtual_layers(options)
        self.refresh()

    def close(self) -> None:
        self._closed = True
        self.player.cancel()
        self.desktop.close()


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
