"""Measure synthetic Win32 hotkey dispatch, not USB or screen-light latency.

Run from the repository root on Windows (or an interactive Wine desktop)::

    python -m benchmarks.input_latency --samples 200
    python -m benchmarks.input_latency --format csv --raw-csv samples.csv

A real SendInput F24 tap travels through RegisterHotKey and WindowsDesktop's
window procedure. Legacy mode owns the native window on Tk's thread and queues
its acknowledgement for a Tk after(20) drain. Worker mode owns WindowsDesktop
on a dedicated thread, runs its blocking native message loop, and acknowledges
inside its hotkey callback, without calling Tk. Thus handled latency includes
legacy's polling delay; the raw CSV also exposes native callback latency.
Neither metric includes physical keyboard/USB transport, application actions,
or presentation/compositor/display latency. Painting reconstructs the real
Overlay at a requested cadence; this is a target rate, not guaranteed FPS.
Keep the desktop unlocked and avoid keyboard interaction during a run.
"""

from __future__ import annotations

import argparse
import csv
import ctypes
from dataclasses import dataclass
import math
import os
from pathlib import Path
import queue
import statistics
import sys
import threading
import time
import tkinter as tk

from macroscope.overlay import Overlay
from macroscope.session import Presentation
from macroscope.settings import Config, Hotkey, Layer, PadKey
from macroscope.tk_mailbox import TkMailbox
from macroscope.windows import WindowsDesktop, prepare_desktop


@dataclass
class Sample:
    mode: str
    load: str
    index: int
    sent_ns: int
    callback_ns: int = 0
    handled_ns: int = 0

    @property
    def elapsed_ms(self) -> float:
        return (self.handled_ns - self.sent_ns) / 1_000_000


class Injector:
    """Use ABI-correct INPUT (including the union's largest member)."""

    def __init__(self, modified: bool) -> None:
        class Keyboard(ctypes.Structure):
            _fields_ = [("vk", ctypes.c_uint16), ("scan", ctypes.c_uint16),
                        ("flags", ctypes.c_uint32), ("time", ctypes.c_uint32),
                        ("extra", ctypes.c_size_t)]

        class Mouse(ctypes.Structure):
            _fields_ = [("dx", ctypes.c_int32), ("dy", ctypes.c_int32),
                        ("data", ctypes.c_uint32), ("flags", ctypes.c_uint32),
                        ("time", ctypes.c_uint32), ("extra", ctypes.c_size_t)]

        class Payload(ctypes.Union):
            _fields_ = [("keyboard", Keyboard), ("mouse", Mouse)]

        class Input(ctypes.Structure):
            _fields_ = [("type", ctypes.c_uint32), ("payload", Payload)]

        user = ctypes.WinDLL("user32", use_last_error=True)
        self.send = user.SendInput
        self.send.argtypes = [ctypes.c_uint32, ctypes.POINTER(Input), ctypes.c_int32]
        self.send.restype = ctypes.c_uint32
        self.key_state = user.GetAsyncKeyState
        self.key_state.argtypes = [ctypes.c_int32]
        self.key_state.restype = ctypes.c_int16
        self.keys = (0x11, 0x12, 0x87) if modified else (0x87,)
        events = [(key, 0) for key in self.keys]
        events += [(key, 2) for key in reversed(self.keys)]
        self.inputs = (Input * len(events))()
        for item, (key, flags) in zip(self.inputs, events):
            item.type = 1  # INPUT_KEYBOARD
            item.payload.keyboard = Keyboard(key, 0, flags, 0, 0)
        self.releases = (Input * len(self.keys))()
        for item, key in zip(self.releases, reversed(self.keys)):
            item.type = 1
            item.payload.keyboard = Keyboard(key, 0, 2, 0, 0)
        self.size = ctypes.sizeof(Input)

    def check_released(self) -> None:
        # Modifiers change RegisterHotKey matching even for an unmodified F24.
        if any(self.key_state(key) & 0x8000 for key in (0x10, 0x11, 0x12, 0x5B, 0x5C, 0x87)):
            raise RuntimeError("A modifier or F24 is held; release keys and rerun")

    def tap(self) -> None:
        if self.send(len(self.inputs), self.inputs, self.size) != len(self.inputs):
            code = ctypes.get_last_error()
            self.send(len(self.releases), self.releases, self.size)
            raise RuntimeError(f"SendInput failed/partially injected (Win32 error {code}; check UIPI)")


class Benchmark:
    def __init__(self, args: argparse.Namespace) -> None:
        self.args = args
        self.key = Hotkey(3 if args.hotkey == "ctrl-alt-f24" else 0, 0x87)
        self.injector = Injector(bool(self.key.mods))
        self.root = tk.Tk()
        self.root.title("Macroscope input dispatch benchmark")
        tk.Label(self.root, text="Benchmark running. Do not type. Close to cancel.").pack(padx=16, pady=16)
        self.root.protocol("WM_DELETE_WINDOW", self.cancel)
        self.root.report_callback_exception = self.tk_error
        self.overlay = Overlay(self.root, lambda _: None, lambda: None, self.cancel)
        # Scale the real renderer, rather than substituting a cheap canvas.
        self.overlay._scale *= args.scale
        layers = tuple(
            Layer(f"Benchmark layout {variant + 1}", None, "", tuple(
                tuple(PadKey(f"{row + 1}:{col + 1}", f"Action {variant + 1}-{row * args.grid + col + 1}")
                      for col in range(args.grid)) for row in range(args.grid)))
            for variant in range(2)
        )
        self.config = Config(None, "timed", 1000, 1000, layers)
        self.mailbox = TkMailbox(self.root)
        self.legacy_acks: queue.SimpleQueue = queue.SimpleQueue()
        self.cancelled = threading.Event()
        self.ack = threading.Event()
        self.lock = threading.Lock()
        self.pending: Sample | None = None
        self.paint_job: str | None = None
        self.drain_job: str | None = None
        self.variant = 0
        self.paint_count = 0
        self.rows: list[Sample] = []
        self.paint_counts: dict[tuple[str, str], int] = {}
        self.error: BaseException | None = None

    def cancel(self) -> None:
        self.cancelled.set()
        self.ack.set()

    def tk_error(self, exception_type, error, traceback) -> None:
        self.error = error
        self.cancel()

    def ui(self, function):
        result: queue.Queue = queue.Queue(maxsize=1)

        def run() -> None:
            try:
                result.put((True, function()))
            except BaseException as error:
                result.put((False, error))

        self.mailbox.post(run)
        ok, value = result.get()
        if not ok:
            raise value
        return value

    def drain(self) -> None:
        while True:
            try:
                sample = self.legacy_acks.get_nowait()
            except queue.Empty:
                break
            self.acknowledge(sample)
        self.drain_job = self.root.after(20, self.drain)

    def paint(self) -> None:
        started = time.perf_counter_ns()
        self.variant ^= 1
        self.overlay.show(self.config, Presentation(self.variant, self.variant, False))
        self.paint_count += 1
        elapsed_ms = (time.perf_counter_ns() - started) / 1_000_000
        self.paint_job = self.root.after(max(1, round(1000 / self.args.paint_hz - elapsed_ms)), self.paint)

    def set_painting(self, enabled: bool) -> int:
        if enabled:
            self.paint_job = self.root.after(1, self.paint)
        elif self.paint_job is not None:
            self.root.after_cancel(self.paint_job)
            self.paint_job = None
            self.overlay.hide()
        return self.paint_count

    def callback(self, mode: str) -> None:
        with self.lock:
            sample = self.pending
            if sample is None or sample.callback_ns:
                return
            sample.callback_ns = time.perf_counter_ns()
        if mode == "legacy":
            self.legacy_acks.put(sample)
        else:
            self.acknowledge(sample)

    def acknowledge(self, sample: Sample) -> None:
        with self.lock:
            if self.pending is sample and not sample.handled_ns:
                sample.handled_ns = time.perf_counter_ns()
                self.ack.set()

    def desktop(self, mode: str) -> WindowsDesktop:
        noop = lambda: None
        desktop = WindowsDesktop(
            on_hotkey=lambda _: self.callback(mode), on_open=noop, on_hide=noop,
            on_settings=noop, on_quit=noop, on_macros=noop,
            on_toggle_startup=noop, on_report=lambda device, report: None,
            on_devices_changed=noop, on_menu_open=noop, start_with_windows=False,
        )
        try:
            with desktop.updating_hotkeys([self.key]):
                pass
        except BaseException:
            desktop.close()
            raise
        return desktop

    def samples(self, mode: str, load: str) -> None:
        for index in range(-self.args.warmup, self.args.samples):
            # Same varied schedule in every cell, one outstanding tap at a time.
            if self.cancelled.wait((7 + ((index + self.args.warmup) * 11) % 23) / 1000):
                raise RuntimeError("Benchmark cancelled")
            self.injector.check_released()
            self.ack.clear()
            sample = Sample(mode, load, index, 0)
            with self.lock:
                self.pending = sample
                sample.sent_ns = time.perf_counter_ns()
            try:
                self.injector.tap()
                if not self.ack.wait(self.args.timeout):
                    # Abort instead of letting a late callback match a later tap.
                    raise RuntimeError(f"Missing {self.key} hotkey in {mode}/{load}, sample {index}; "
                                       "check desktop focus, registration, and input permissions")
                if self.cancelled.is_set():
                    raise RuntimeError("Benchmark cancelled")
                if index >= 0:
                    self.rows.append(sample)
            finally:
                with self.lock:
                    self.pending = None

    def mode(self, mode: str) -> None:
        worker = None
        desktop = None
        worker_errors: list[BaseException] = []
        if mode == "legacy":
            desktop = self.ui(lambda: self.desktop(mode))
            self.ui(self.drain)
        else:
            ready: queue.Queue = queue.Queue(maxsize=1)

            def run_native() -> None:
                native = None
                announced = False
                try:
                    native = self.desktop(mode)
                    ready.put((True, native))
                    announced = True
                    native.run()
                except BaseException as error:
                    worker_errors.append(error)
                    if not announced:
                        ready.put((False, error))
                finally:
                    if native is not None:
                        try:
                            native.close()
                        except BaseException as error:
                            worker_errors.append(error)

            worker = threading.Thread(target=run_native, name="benchmark-native")
            worker.start()
            ok, value = ready.get()
            if not ok:
                worker.join()
                raise value
            desktop = value
        try:
            for load in ("idle", "painting"):
                before = self.ui(lambda: self.set_painting(load == "painting"))
                self.samples(mode, load)
                self.paint_counts[mode, load] = self.ui(lambda: self.paint_count) - before
        finally:
            self.ui(lambda: self.set_painting(False))
            if worker is None:
                self.ui(lambda: self.root.after_cancel(self.drain_job))
                self.ui(desktop.close)
            else:
                if worker.is_alive():
                    desktop.post(desktop.stop)
                worker.join()
                if worker_errors:
                    raise worker_errors[0]

    def coordinate(self) -> None:
        try:
            for mode in ("legacy", "worker"):
                self.mode(mode)
        except BaseException as error:
            if self.error is None:
                self.error = error
        finally:
            self.mailbox.post(self.root.quit)

    def run(self) -> None:
        coordinator = threading.Thread(target=self.coordinate, name="benchmark-sampler")
        coordinator.start()
        try:
            self.root.mainloop()
        finally:
            self.cancel()
            # Normally finished already. Keep servicing owner-thread teardown if
            # an external quit interrupted mainloop before coordination ended.
            while coordinator.is_alive():
                self.root.update()
                coordinator.join(0.005)
            self.mailbox.close()
            self.root.destroy()
        if self.error is not None:
            raise self.error


def percentile(values: list[float], fraction: float) -> float:
    """Linear interpolation on sorted observations (including both endpoints)."""
    position = (len(values) - 1) * fraction
    lower = math.floor(position)
    upper = math.ceil(position)
    return values[lower] + (values[upper] - values[lower]) * (position - lower)


def report(benchmark: Benchmark) -> None:
    args = benchmark.args
    if args.raw_csv:
        with args.raw_csv.open("w", newline="", encoding="utf-8") as file:
            writer = csv.writer(file)
            writer.writerow(("mode", "load", "sample", "sent_ns", "callback_ns", "handled_ns",
                             "dispatch_ms", "handled_ms"))
            for row in benchmark.rows:
                writer.writerow((row.mode, row.load, row.index, row.sent_ns, row.callback_ns,
                                 row.handled_ns, f"{(row.callback_ns - row.sent_ns) / 1e6:.6f}",
                                 f"{row.elapsed_ms:.6f}"))
    header = ("mode", "load", "samples", "median_ms", "p95_ms", "p99_ms", "overlay_rebuilds")
    rows = []
    for mode in ("legacy", "worker"):
        for load in ("idle", "painting"):
            values = sorted(row.elapsed_ms for row in benchmark.rows if row.mode == mode and row.load == load)
            rows.append((mode, load, len(values), f"{statistics.median(values):.3f}",
                         f"{percentile(values, .95):.3f}", f"{percentile(values, .99):.3f}",
                         benchmark.paint_counts[mode, load]))
    if args.format == "csv":
        writer = csv.writer(sys.stdout)
        writer.writerow(header)
        writer.writerows(rows)
    else:
        print(f"Synthetic {benchmark.key} to handled acknowledgement; {args.warmup} warmups/cell, "
              f"{args.grid}x{args.grid} Overlay, scale {args.scale:g}, target {args.paint_hz:g} Hz.")
        print("Legacy includes Tk after(20) polling; worker acknowledges in native callback. "
              "Not physical USB or screen latency. Percentiles use linear interpolation.")
        print("| " + " | ".join(header) + " |")
        print("| " + " | ".join("---" for _ in header) + " |")
        for row in rows:
            print("| " + " | ".join(map(str, row)) + " |")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--samples", type=int, default=200, help="measured taps per mode/load cell (default: 200; prefer >=100)")
    parser.add_argument("--warmup", type=int, default=12, help="discarded taps before each cell (default: 12)")
    parser.add_argument("--grid", type=int, choices=(6, 8), default=6, help="Overlay rows and columns (default: 6)")
    parser.add_argument("--scale", type=float, default=0.65, help="real Overlay rendering scale multiplier (default: 0.65)")
    parser.add_argument("--paint-hz", type=float, default=40, help="target rebuild cadence; actual rate depends on Tk (default: 40)")
    parser.add_argument("--hotkey", choices=("f24", "ctrl-alt-f24"), default="f24", help="synthetic registered chord (default: f24)")
    parser.add_argument("--timeout", type=float, default=3, help="seconds to await a tap before aborting (default: 3)")
    parser.add_argument("--format", choices=("markdown", "csv"), default="markdown", help="summary output format")
    parser.add_argument("--raw-csv", type=Path, help="also write individual measured timestamps and both latencies")
    args = parser.parse_args()
    if args.samples < 1 or args.warmup < 0:
        parser.error("--samples must be positive and --warmup nonnegative")
    if not math.isfinite(args.scale) or not 0.25 <= args.scale <= 1:
        parser.error("--scale must be between 0.25 and 1")
    if not math.isfinite(args.paint_hz) or not 1 <= args.paint_hz <= 120:
        parser.error("--paint-hz must be between 1 and 120")
    if not math.isfinite(args.timeout) or args.timeout <= 0:
        parser.error("--timeout must be positive and finite")
    if os.name != "nt":
        parser.error("this benchmark requires an interactive Windows (or Wine) desktop")
    try:
        prepare_desktop()
        benchmark = Benchmark(args)
        benchmark.run()
        report(benchmark)
    except (OSError, RuntimeError, ValueError, tk.TclError) as error:
        print(f"Benchmark failed: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
