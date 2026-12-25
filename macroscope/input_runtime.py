"""Worker-owned input, macro execution, and overlay state. This module never calls Tk."""

from collections.abc import Callable
from concurrent.futures import FIRST_COMPLETED, Future, wait
from dataclasses import dataclass
from pathlib import Path
from threading import Thread
from time import monotonic
from typing import Concatenate, ParamSpec, TypeVar

from .hid_identity import HidDevice
from .macros import Macro, load_macros, resolve_macro, save_macros, trigger_index, upgrade_device_bindings
from .player import MacroPlayer
from .session import Presentation, Session
from .settings import DEFAULT_CONFIG, Config, Hotkey, load_config, save_config
from .startup import set_startup_enabled, startup_enabled
from .windows import WindowsDesktop
from .windows_keys import WindowsKeys


@dataclass(frozen=True)
class InputEvents:
    frame: Callable[[Config, Presentation | None], None]
    command: Callable[[str], None]
    notice: Callable[[str, str], None]
    devices: Callable[[tuple[HidDevice, ...]], None]
    learned: Callable[[int, str, bytes], None]


class InputRuntime:
    def __init__(self, path: Path, events: InputEvents) -> None:
        self.path = path
        self.macros_path = path.with_name("macros.json")
        self.events = events
        self._frame: Presentation | None = None
        self._refresh_job: int | None = None
        self._rescan_pending = False
        self._editing = False
        self._learning: tuple[str, int] | None = None
        warnings = []
        try:
            config = load_config(path)
        except (ValueError, OSError) as exc:
            config = DEFAULT_CONFIG
            warnings.append(f"Could not load {path}:\n{exc}\nUsing the example layout until you save settings.")
        try:
            macros = load_macros(self.macros_path)
        except (ValueError, OSError) as exc:
            macros = ()
            warnings.append(f"Could not load {self.macros_path}:\n{exc}\nNo host macros are active.")
        self._set_macros(macros)
        self.session = Session(config)
        keys = WindowsKeys()
        self.desktop = WindowsDesktop(
            self.hotkey, self.pin, self.hide, lambda: events.command("settings"),
            lambda: events.command("quit"), on_macros=lambda: events.command("macros"),
            on_toggle_startup=self.toggle_startup, on_report=self._report,
            on_devices_changed=self._queue_rescan, on_menu_open=self._cancel_macros,
            start_with_windows=startup_enabled(),
        )
        self.player = MacroPlayer(self.desktop, keys, lambda error: events.notice("Macro did not finish", str(error)))
        try:
            with self.desktop.updating_hotkeys(config.bindings(), allow_unavailable=True) as unavailable:
                if unavailable:
                    shortcuts = ", ".join(map(str, unavailable))
                    warnings.append(f"Windows could not register: {shortcuts}. Change these shortcuts in tray settings.")
            self._rescan()
        except BaseException:
            self.close()
            raise
        if warnings:
            events.notice("Macroscope", "\n\n".join(warnings))

    @property
    def config(self) -> Config:
        return self.session.config

    def _set_macros(self, macros: tuple[Macro, ...]) -> None:
        self.macro_data = macros
        self._triggers = trigger_index(macros)
        self._devices = {device for device, _ in self._triggers}

    def _sync_watch(self) -> None:
        if self._editing:
            wanted = (self._learning[0],) if self._learning is not None else ()
        else:
            wanted = self._devices
        self.desktop.hid.watch(wanted)

    def get_devices(self) -> tuple[HidDevice, ...]:
        return self.desktop.hid.devices()

    def _queue_rescan(self) -> None:
        desktop = getattr(self, "desktop", None)
        if desktop is not None and not self._rescan_pending:
            self._rescan_pending = True
            desktop.post(self._rescan)

    def _rescan(self) -> None:
        try:
            if self._editing or self._devices:
                devices = self.get_devices()
                if self._editing:
                    self.events.devices(devices)
                else:
                    updated = upgrade_device_bindings(self.macro_data, devices)
                    if updated is not self.macro_data:
                        try:
                            save_macros(self.macros_path, updated)
                        except OSError as error:
                            self.events.notice("Could not upgrade saved pad bindings", str(error))
                        else:
                            self._set_macros(updated)
            self._sync_watch()
        except OSError as error:
            self.events.notice("Could not listen to the macro pad", str(error))
        finally:
            self._rescan_pending = False

    def set_editing(self, editing: bool) -> None:
        self._editing = editing
        if editing:
            self.player.cancel()
            self._sync_watch()
        else:
            self._learning = None
            self._rescan()

    def listen(self, key: str | None, epoch: int) -> None:
        self._learning = (key, epoch) if key is not None else None
        try:
            self._sync_watch()
        except OSError:
            self._learning = None
            raise

    def _report(self, device: HidDevice, report: bytes) -> None:
        if self._rescan_pending:
            return
        if self._editing:
            if self._learning is not None and device.key == self._learning[0]:
                self.events.learned(self._learning[1], device.key, report)
            return
        primary = self._triggers.get((device.key, report))
        legacy = self._triggers.get((device.path, report)) if device.stable_id is not None else None
        if primary is not None or legacy is not None:
            macro = resolve_macro(primary, legacy, self.session.virtual_id)
            if macro is not None:
                self.player.play(macro)

    def apply_macros(self, macros: tuple[Macro, ...]) -> None:
        available = {layer.virtual_id for layer in self.config.layers}
        for macro in macros:
            if macro.virtual_layer_id is not None and macro.virtual_layer_id not in available:
                raise ValueError(f"{macro.name}: the virtual layer is missing. Choose another macro scope.")
        save_macros(self.macros_path, macros)
        self._set_macros(macros)

    def apply_settings(self, config: Config) -> None:
        old_virtual = dict(self.config.virtual_options())
        removed = old_virtual.keys() - {identifier for identifier, _ in config.virtual_options()}
        for macro in self.macro_data:
            scope = macro.virtual_layer_id
            if scope is not None and scope in removed:
                raise ValueError(f"{macro.name} uses virtual layer {old_virtual[scope]!r}. "
                                 "Change its macro scope before removing the layer.")
        with self.desktop.updating_hotkeys(config.bindings()):
            save_config(self.path, config)
        self.session.configure(config)
        self._refresh()

    def toggle_startup(self) -> None:
        enabled = not self.desktop.start_with_windows
        try:
            set_startup_enabled(enabled)
        except OSError as error:
            self.events.notice("Could not change startup", str(error))
        else:
            self.desktop.start_with_windows = enabled

    def _cancel_macros(self) -> None:
        self.player.cancel()

    def hotkey(self, key: Hotkey) -> None:
        previous = self.session.virtual_id
        self.session.trigger(key, monotonic())
        if self.session.virtual_id != previous:
            self.player.cancel()
        self._refresh()

    def pin(self) -> None:
        self.session.pin()
        self._refresh()

    def hide(self) -> None:
        self.session.close()
        self._refresh()

    def browse(self, direction: int) -> None:
        self.session.browse(direction)
        self._refresh()

    def follow(self) -> None:
        self.session.follow_active()
        self._refresh()

    def _tick(self) -> None:
        self._refresh_job = None
        self._refresh()

    def _refresh(self) -> None:
        if self._refresh_job is not None:
            self.desktop.cancel_timer(self._refresh_job)
            self._refresh_job = None
        if self.session.held is not None and not self.desktop.key_down(self.session.held):
            self.session.release()
        now = monotonic()
        frame = self.session.presentation(now)
        if frame != self._frame:
            self._frame = frame
            self.events.frame(self.config, frame)
        delay = self.session.refresh_ms(now)
        if delay is not None:
            self._refresh_job = self.desktop.schedule(delay, self._tick)

    def close(self) -> None:
        try:
            self.player.cancel()
        finally:
            self.desktop.close()


_P = ParamSpec("_P")
_T = TypeVar("_T")


class InputThread:
    def __init__(self, path: Path, events: InputEvents) -> None:
        self._started: Future[InputRuntime] = Future()
        self._ended: Future[None] = Future()
        self._thread = Thread(target=self._run, args=(path, events), name="Macroscope input")
        self._thread.start()
        self._runtime = self._started.result()

    def _run(self, path: Path, events: InputEvents) -> None:
        try:
            runtime = InputRuntime(path, events)
        except BaseException as error:
            self._started.set_exception(error)
            return
        self._started.set_result(runtime)
        try:
            try:
                runtime.desktop.run()
            finally:
                runtime.close()
        except BaseException as error:
            self._ended.set_exception(error)
            events.notice("Macroscope input stopped", str(error))
            events.command("quit")
        else:
            self._ended.set_result(None)

    def post(self, action: Callable[Concatenate[InputRuntime, _P], None], *args: _P.args, **kwargs: _P.kwargs) -> None:
        self._runtime.desktop.post(lambda: action(self._runtime, *args, **kwargs))

    def call(self, action: Callable[Concatenate[InputRuntime, _P], _T], *args: _P.args, **kwargs: _P.kwargs) -> _T:
        result: Future[_T] = Future()

        def invoke() -> None:
            try:
                result.set_result(action(self._runtime, *args, **kwargs))
            except BaseException as error:
                result.set_exception(error)

        self._runtime.desktop.post(invoke)
        wait((result, self._ended), return_when=FIRST_COMPLETED)
        if not result.done():
            self._ended.result()
            raise OSError("Macroscope input has stopped.")
        return result.result()

    def close(self) -> None:
        if not self._ended.done():
            try:
                self._runtime.desktop.post(self._runtime.desktop.stop)
            except RuntimeError:
                pass  # The worker has already stopped accepting commands.
        self._thread.join()
        self._ended.result()
