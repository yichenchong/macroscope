"""Draft-based macro editing and physical-key learning."""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable
import tkinter as tk
from tkinter import messagebox, ttk

from .macros import Macro, macros_from_data, macros_to_data
from .raw_hid import HidDevice


def open_macros(
    root: tk.Misc,
    macros: tuple[Macro, ...],
    on_save: Callable[[tuple[Macro, ...]], None],
    get_devices: Callable[[], tuple[HidDevice, ...]],
    on_listen: Callable[[str | None], None],
    *,
    virtual_layers: tuple[tuple[str, str], ...] = (),
) -> MacroEditor:
    """Open an independent editor; the caller owns persistence and execution."""
    return MacroEditor(
        root, macros, on_save, get_devices, on_listen, virtual_layers=virtual_layers
    )


class MacroEditor:
    def __init__(
        self,
        root: tk.Misc,
        macros: tuple[Macro, ...],
        on_save: Callable[[tuple[Macro, ...]], None],
        get_devices: Callable[[], tuple[HidDevice, ...]],
        on_listen: Callable[[str | None], None],
        *,
        virtual_layers: tuple[tuple[str, str], ...] = (),
    ) -> None:
        self._on_save = on_save
        self._get_devices = get_devices
        self._on_listen = on_listen
        self._draft = macros_to_data(macros)
        self._initial = macros_to_data(macros)
        self._selected: int | None = None
        self._step: int | None = None
        self._loading = False
        self._closed = False
        self._learning: str | None = None
        self._devices: tuple[HidDevice, ...] = ()
        self._virtual_layers = virtual_layers
        self._scope_ids: tuple[str | None, ...] = ()

        self.window = tk.Toplevel(root)
        self.window.title("Macroscope macros")
        owner = root.winfo_toplevel()
        if owner.winfo_viewable():
            self.window.transient(owner)
        self.window.protocol("WM_DELETE_WINDOW", self._cancel)
        self.window.bind("<Destroy>", self._destroyed, add="+")
        self.window.minsize(760, 620)
        self.window.columnconfigure(0, weight=1)
        self.window.rowconfigure(0, weight=1)
        self._name = tk.StringVar(self.window)
        self._kind = tk.StringVar(self.window, "Shortcut")
        self._status = tk.StringVar(self.window)
        self._hint = tk.StringVar(self.window)

        body = ttk.Frame(self.window, padding=12)
        body.grid(row=0, column=0, sticky="nsew")
        body.columnconfigure(1, weight=1)
        body.rowconfigure(0, weight=1)
        sidebar = ttk.LabelFrame(body, text="Macros", padding=8)
        sidebar.grid(row=0, column=0, sticky="nsew", padx=(0, 12))
        sidebar.columnconfigure(0, weight=1)
        sidebar.rowconfigure(0, weight=1)
        self._macro_list = self._listbox(sidebar, 0, height=15, width=21)
        self._macro_list.bind("<<ListboxSelect>>", self._select_macro)
        buttons = ttk.Frame(sidebar)
        buttons.grid(row=1, column=0, sticky="ew", pady=(8, 0))
        ttk.Button(buttons, text="New", command=self._add_macro).pack(side="left")
        self._delete_macro_button = ttk.Button(
            buttons, text="Delete", command=self._delete_macro
        )
        self._delete_macro_button.pack(side="left", padx=(4, 0))

        details = ttk.Frame(body)
        details.grid(row=0, column=1, sticky="nsew")
        details.columnconfigure(0, weight=1)
        details.rowconfigure(1, weight=1)
        name_row = ttk.Frame(details)
        name_row.grid(row=0, column=0, sticky="ew", pady=(0, 8))
        name_row.columnconfigure(1, weight=1)
        ttk.Label(name_row, text="Name:").grid(row=0, column=0, padx=(0, 8))
        self._name_entry = ttk.Entry(name_row, textvariable=self._name)
        self._name_entry.grid(row=0, column=1, sticky="ew")
        self._name.trace_add("write", self._rename)
        ttk.Label(name_row, text="Scope:").grid(row=1, column=0, padx=(0, 8), pady=(6, 0))
        self._scope_combo = ttk.Combobox(name_row, state="readonly")
        self._scope_combo.grid(row=1, column=1, sticky="ew", pady=(6, 0))
        self._scope_combo.bind("<<ComboboxSelected>>", self._change_scope)

        sequence = ttk.LabelFrame(details, text="Action sequence", padding=8)
        sequence.grid(row=1, column=0, sticky="nsew")
        sequence.columnconfigure(0, weight=1)
        sequence.rowconfigure(0, weight=1)
        self._steps = self._listbox(sequence, 0, height=5)
        self._steps.bind("<<ListboxSelect>>", self._select_step)
        step_buttons = ttk.Frame(sequence)
        step_buttons.grid(row=1, column=0, sticky="ew", pady=(6, 8))
        self._action_buttons = []
        for label, command in (
            ("Add action", self._add_step),
            ("Remove", self._remove_step),
            ("Move up", lambda: self._move_step(-1)),
            ("Move down", lambda: self._move_step(1)),
        ):
            button = ttk.Button(step_buttons, text=label, command=command)
            button.pack(side="left", padx=(0, 4))
            self._action_buttons.append(button)
        self._kind_combo = ttk.Combobox(
            sequence, textvariable=self._kind,
            values=("Shortcut", "Type text", "Wait"), state="readonly", width=15,
        )
        self._kind_combo.grid(row=2, column=0, sticky="w")
        self._kind_combo.bind("<<ComboboxSelected>>", self._change_kind)
        ttk.Label(sequence, textvariable=self._hint, wraplength=480).grid(
            row=3, column=0, sticky="w", pady=(4, 4)
        )
        value_frame = ttk.Frame(sequence)
        value_frame.grid(row=4, column=0, sticky="ew")
        value_frame.columnconfigure(0, weight=1)
        self._value = tk.Text(value_frame, height=4, width=48, wrap="word", undo=True)
        self._value.grid(row=0, column=0, sticky="ew")
        value_scroll = ttk.Scrollbar(value_frame, command=self._value.yview)
        value_scroll.grid(row=0, column=1, sticky="ns")
        self._value.configure(yscrollcommand=value_scroll.set)
        self._value.bind("<<Modified>>", self._value_changed)

        bindings = ttk.LabelFrame(details, text="Physical keys", padding=8)
        bindings.grid(row=2, column=0, sticky="ew", pady=(10, 0))
        bindings.columnconfigure(0, weight=1)
        ttk.Label(
            bindings,
            text="Select your pad, click Learn, then press the key.\n"
                 "Each binding matches the exact report from that device.",
            justify="left", wraplength=480,
        ).grid(row=0, column=0, sticky="w")
        device_row = ttk.Frame(bindings)
        device_row.grid(row=1, column=0, sticky="ew", pady=6)
        device_row.columnconfigure(0, weight=1)
        self._device_combo = ttk.Combobox(device_row, state="readonly")
        self._device_combo.grid(row=0, column=0, sticky="ew")
        self._device_combo.bind("<<ComboboxSelected>>", self._device_changed)
        ttk.Button(device_row, text="Refresh", command=self.refresh_devices).grid(
            row=0, column=1, padx=(6, 0)
        )
        self._bindings = self._listbox(bindings, 2, height=3)
        learn_buttons = ttk.Frame(bindings)
        learn_buttons.grid(row=3, column=0, sticky="ew", pady=(6, 0))
        self._learn_button = ttk.Button(learn_buttons, text="Learn", command=self._learn)
        self._learn_button.pack(side="left")
        self._stop_button = ttk.Button(
            learn_buttons, text="Stop learning", command=self._stop_learning
        )
        self._stop_button.pack(side="left", padx=4)
        self._remove_binding_button = ttk.Button(
            learn_buttons, text="Remove binding", command=self._remove_binding
        )
        self._remove_binding_button.pack(side="left")
        ttk.Label(details, textvariable=self._status, wraplength=500).grid(
            row=3, column=0, sticky="w", pady=(8, 0)
        )
        footer = ttk.Frame(body)
        footer.grid(row=1, column=0, columnspan=2, sticky="e", pady=(12, 0))
        ttk.Button(footer, text="Cancel", command=self._cancel).pack(side="right")
        ttk.Button(footer, text="Save", command=self._save).pack(side="right", padx=8)
        self._refresh_macros()
        self._show_macro(0 if self._draft else None)
        self.refresh_devices()

    @staticmethod
    def _listbox(parent: tk.Misc, row: int, **options: object) -> tk.Listbox:
        frame = ttk.Frame(parent)
        frame.grid(row=row, column=0, sticky="nsew")
        frame.columnconfigure(0, weight=1)
        frame.rowconfigure(0, weight=1)
        box = tk.Listbox(frame, exportselection=False, selectmode=tk.BROWSE, **options)
        box.grid(row=0, column=0, sticky="nsew")
        scroll = ttk.Scrollbar(frame, command=box.yview)
        scroll.grid(row=0, column=1, sticky="ns")
        box.configure(yscrollcommand=scroll.set)
        return box

    @staticmethod
    def _select(box: tk.Listbox, index: int | None) -> None:
        box.selection_clear(0, tk.END)
        if index is not None:
            box.selection_set(index)
            box.activate(index)
            box.see(index)

    def _refresh_macros(self) -> None:
        self._macro_list.delete(0, tk.END)
        for macro in self._draft:
            self._macro_list.insert(tk.END, macro["name"] or "(unnamed macro)")
        self._select(self._macro_list, self._selected)

    def _rename(self, *_: str) -> None:
        if not self._loading and self._selected is not None:
            self._draft[self._selected]["name"] = self._name.get()
            self._refresh_macros()

    def update_virtual_layers(self, virtual_layers: tuple[tuple[str, str], ...]) -> None:
        """Refresh scope names without changing any saved or draft assignments."""
        if self._closed:
            return
        self._virtual_layers = virtual_layers
        self._refresh_scope()

    def _refresh_scope(self) -> None:
        selected_scope = (
            self._draft[self._selected].get("virtual_layer")
            if self._selected is not None else None
        )
        ids: list[str | None] = [None]
        labels = ["Global fallback"]
        for layer_id, name in self._virtual_layers:
            ids.append(layer_id)
            labels.append(f"Virtual: {name}")
        if selected_scope not in ids:
            ids.append(selected_scope)
            labels.append("Missing virtual layer — choose a scope to reassign")
        self._scope_ids = tuple(ids)
        self._scope_combo.configure(
            values=labels,
            state="readonly" if self._selected is not None else "disabled",
        )
        self._scope_combo.current(ids.index(selected_scope))

    def _change_scope(self, _event: tk.Event) -> None:
        if self._selected is None:
            return
        index = self._scope_combo.current()
        if not 0 <= index < len(self._scope_ids):
            return
        self._stop_learning()
        scope = self._scope_ids[index]
        draft = self._draft[self._selected]
        if scope is None:
            draft.pop("virtual_layer", None)
        else:
            draft["virtual_layer"] = scope
        self._refresh_scope()

    def _select_macro(self, _event: tk.Event) -> None:
        selection = self._macro_list.curselection()
        if selection and selection[0] != self._selected:
            self._show_macro(selection[0])

    def _show_macro(self, index: int | None) -> None:
        self._store_step()
        self._stop_learning()
        self._selected = index
        self._step = None
        self._loading = True
        self._name.set(self._draft[index]["name"] if index is not None else "")
        self._loading = False
        self._name_entry.configure(state="normal" if index is not None else "disabled")
        self._refresh_scope()
        self._delete_macro_button.configure(state="normal" if index is not None else "disabled")
        self._action_buttons[0].configure(state="normal" if index is not None else "disabled")
        self._select(self._macro_list, index)
        self._refresh_steps()
        steps = self._draft[index]["steps"] if index is not None else []
        self._show_step(0 if steps else None)
        self._refresh_bindings()
        self._update_learning_controls()

    def _add_macro(self) -> None:
        self._store_step()
        names = {macro["name"] for macro in self._draft}
        number = 1
        while f"Macro {number}" in names:
            number += 1
        self._draft.append({"name": f"Macro {number}", "steps": [], "triggers": []})
        self._refresh_macros()
        self._show_macro(len(self._draft) - 1)
        self._name_entry.focus_set()
        self._name_entry.selection_range(0, tk.END)

    def _delete_macro(self) -> None:
        if self._selected is None:
            return
        if not messagebox.askyesno(
            "Delete macro", "Delete this macro and all its bindings?", parent=self.window
        ):
            return
        index = self._selected
        self._stop_learning()
        self._step = None
        self._selected = None
        del self._draft[index]
        self._refresh_macros()
        self._show_macro(min(index, len(self._draft) - 1) if self._draft else None)

    def _store_step(self) -> None:
        if self._loading or self._selected is None or self._step is None:
            return
        kind = {"Shortcut": "shortcut", "Type text": "text", "Wait": "wait"}[self._kind.get()]
        value = self._value.get("1.0", "end-1c")
        previous = self._draft[self._selected]["steps"][self._step]
        if previous["kind"] == kind and str(previous["value"]) == value:
            return
        # Keep invalid values intact until Save, including decimal wait input.
        self._draft[self._selected]["steps"][self._step] = {"kind": kind, "value": value}

    def _refresh_steps(self) -> None:
        self._steps.delete(0, tk.END)
        if self._selected is not None:
            for number, step in enumerate(self._draft[self._selected]["steps"], 1):
                kind = step["kind"]
                value = str(step["value"])
                if kind == "text":
                    preview = value.replace("\n", " ↵ ").replace("\t", " ⇥ ")
                    description = "Type text: " + preview[:60]
                elif kind == "wait":
                    description = f"Wait: {value[:40]} ms"
                else:
                    description = "Shortcut: " + value[:60]
                self._steps.insert(tk.END, f"{number}. {description}")
        self._select(self._steps, self._step)

    def _select_step(self, _event: tk.Event) -> None:
        selection = self._steps.curselection()
        if selection and selection[0] != self._step:
            self._store_step()
            self._show_step(selection[0])

    def _show_step(self, index: int | None) -> None:
        self._step = index
        self._loading = True
        self._value.configure(state="normal")
        self._value.delete("1.0", tk.END)
        if index is not None and self._selected is not None:
            step = self._draft[self._selected]["steps"][index]
            self._kind.set({"shortcut": "Shortcut", "text": "Type text", "wait": "Wait"}[step["kind"]])
            self._value.insert("1.0", str(step["value"]))
        self._value.edit_reset()
        self._value.edit_modified(False)
        self._value.configure(state="normal" if index is not None else "disabled")
        self._kind_combo.configure(state="readonly" if index is not None else "disabled")
        for button in self._action_buttons[1:]:
            button.configure(state="normal" if index is not None else "disabled")
        self._loading = False
        self._select(self._steps, index)
        self._update_hint()

    def _update_hint(self) -> None:
        self._hint.set({
            "Shortcut": "Enter a chord such as Ctrl+Alt+K or Ctrl+C.",
            "Type text": "Text is typed exactly, including spaces and line breaks.",
            "Wait": "Enter a whole number of milliseconds, for example 500.",
        }[self._kind.get()])

    def _change_kind(self, _event: tk.Event) -> None:
        self._store_step()
        self._refresh_steps()
        self._update_hint()

    def _value_changed(self, _event: tk.Event) -> None:
        if self._value.edit_modified():
            self._store_step()
            self._refresh_steps()
            self._value.edit_modified(False)

    def _add_step(self) -> None:
        if self._selected is None:
            return
        self._store_step()
        steps = self._draft[self._selected]["steps"]
        steps.append({"kind": "shortcut", "value": ""})
        self._refresh_steps()
        self._show_step(len(steps) - 1)
        self._value.focus_set()

    def _remove_step(self) -> None:
        if self._selected is None or self._step is None:
            return
        steps = self._draft[self._selected]["steps"]
        index = self._step
        del steps[index]
        self._step = None
        self._refresh_steps()
        self._show_step(min(index, len(steps) - 1) if steps else None)

    def _move_step(self, offset: int) -> None:
        if self._selected is None or self._step is None:
            return
        self._store_step()
        steps = self._draft[self._selected]["steps"]
        target = self._step + offset
        if 0 <= target < len(steps):
            steps[self._step], steps[target] = steps[target], steps[self._step]
            self._step = target
            self._refresh_steps()
            self._show_step(target)

    def _device_path(self) -> str | None:
        index = self._device_combo.current()
        return self._devices[index].path if 0 <= index < len(self._devices) else None

    def refresh_devices(self) -> None:
        if self._closed:
            return
        old_path = self._device_path()
        try:
            devices = self._get_devices()
        except OSError as error:
            devices = ()
            self._status.set(f"Cannot list devices: {error}")
        if self._learning and not any(device.path == self._learning for device in devices):
            self._stop_learning()
            self._status.set("The selected pad was disconnected. Reconnect it and select it again.")
        self._devices = devices
        counts = Counter(device.label for device in devices)
        labels = [
            f"{device.label} (device {index + 1})" if counts[device.label] > 1 else device.label
            for index, device in enumerate(devices)
        ]
        self._device_combo.configure(values=labels)
        selected = next((i for i, device in enumerate(devices) if device.path == old_path), None)
        if selected is not None:
            self._device_combo.current(selected)
        elif devices:
            self._device_combo.current(0)
        else:
            self._device_combo.set("No connected pads")
        self._update_learning_controls()
        self._refresh_bindings()

    def _device_changed(self, _event: tk.Event) -> None:
        self._stop_learning()
        self._update_learning_controls()

    def _update_learning_controls(self) -> None:
        enabled = self._selected is not None and self._device_path() is not None
        self._learn_button.configure(state="normal" if enabled and not self._learning else "disabled")
        self._stop_button.configure(state="normal" if self._learning else "disabled")
        self._remove_binding_button.configure(state="normal" if self._selected is not None else "disabled")

    def _learn(self) -> None:
        path = self._device_path()
        if self._selected is None or path is None:
            return
        self._stop_learning()
        try:
            self._on_listen(path)
        except OSError as error:
            self._error(f"Cannot listen to this pad: {error}")
            return
        self._learning = path
        self._status.set("Listening… press one key on the selected pad, or click Stop learning.")
        self._update_learning_controls()

    def _stop_learning(self) -> None:
        if self._learning is None:
            return
        self._learning = None
        try:
            self._on_listen(None)
        except OSError as error:
            if not self._closed:
                self._error(f"Cannot stop listening: {error}")
        if not self._closed:
            self._status.set("Learning stopped.")
            self._update_learning_controls()

    def receive(self, device: str, report: bytes) -> None:
        """Consume a learned report on the Tk thread, never a native callback."""
        if self._closed or self._learning != device or self._selected is None:
            return
        trigger = {"device": device, "report": report.hex()}
        selected = self._selected
        scope = self._draft[selected].get("virtual_layer")
        self._stop_learning()
        for index, macro in enumerate(self._draft):
            if macro.get("virtual_layer") != scope:
                continue
            if trigger in macro["triggers"]:
                if index != selected:
                    self._error(f'This key already belongs to “{macro["name"]}”. Remove that binding first.')
                else:
                    self._status.set("This key is already assigned to this macro.")
                return
        self._draft[selected]["triggers"].append(trigger)
        self._refresh_bindings()
        self._bindings.selection_set(tk.END)
        self._status.set("Key assigned. Click Learn again to add another key.")

    def _refresh_bindings(self) -> None:
        selection = self._bindings.curselection()
        self._bindings.delete(0, tk.END)
        if self._selected is None:
            return
        labels = dict(zip((device.path for device in self._devices), self._device_combo.cget("values")))
        for number, trigger in enumerate(self._draft[self._selected]["triggers"], 1):
            label = labels.get(trigger["device"], "Disconnected pad")
            self._bindings.insert(tk.END, f"Key {number} — {label}")
        if selection and selection[0] < self._bindings.size():
            self._select(self._bindings, selection[0])

    def _remove_binding(self) -> None:
        selection = self._bindings.curselection()
        if self._selected is not None and selection:
            self._stop_learning()
            del self._draft[self._selected]["triggers"][selection[0]]
            self._refresh_bindings()

    def _error(self, text: str) -> None:
        messagebox.showerror("Macroscope macros", text, parent=self.window)

    def _save(self) -> None:
        self._store_step()
        self._stop_learning()
        try:
            macros = macros_from_data(self._draft)
            self._on_save(macros)
        except (ValueError, OSError) as error:
            self._error(str(error))
            return
        self._close()

    def _cancel(self) -> None:
        self._store_step()
        self._stop_learning()
        if self._draft != self._initial and not messagebox.askyesno(
            "Discard changes", "Discard unsaved macro changes?", parent=self.window
        ):
            return
        self._close()

    def _close(self) -> None:
        self._cleanup()
        self.window.destroy()

    def _destroyed(self, event: tk.Event) -> None:
        if event.widget is self.window:
            self._cleanup()

    def _cleanup(self) -> None:
        if self._closed:
            return
        self._closed = True
        self._stop_learning()
