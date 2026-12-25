"""Draft-based macro editing and physical-key learning."""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable
import tkinter as tk
from tkinter import messagebox, ttk

from .hid_identity import HidDevice
from .macros import Macro, macros_from_data, macros_to_data, rebind_macro_data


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
        self._rebind_window: tk.Toplevel | None = None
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
        ttk.Button(
            learn_buttons, text="Rebind device…", command=self._rebind_device
        ).pack(side="left", padx=(8, 0))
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

    def _device_key(self) -> str | None:
        index = self._device_combo.current()
        return self._devices[index].key if 0 <= index < len(self._devices) else None

    @staticmethod
    def _device_labels(devices: tuple[HidDevice, ...]) -> list[str]:
        counts = Counter(device.label for device in devices)
        labels = []
        for device in devices:
            identity = (
                "port-dependent, ambiguous" if device.ambiguous
                else "serial identity" if device.stable_id
                else "port-dependent"
            )
            label = f"{device.label} ({identity})"
            if counts[device.label] > 1:
                label += f" — {device.path}"
            labels.append(label)
        return labels

    def _connected_labels(self) -> dict[str, str]:
        labels = {}
        for device, label in zip(self._devices, self._device_labels(self._devices)):
            labels[device.path] = label
            labels[device.key] = label
        return labels

    def refresh_devices(self, devices: tuple[HidDevice, ...] | None = None) -> None:
        """Refresh on the Tk thread, optionally using a worker's completed scan."""
        if self._closed:
            return
        old_key = self._device_key()
        error_text = None
        if devices is None:
            try:
                devices = self._get_devices()
            except OSError as error:
                devices = ()
                error_text = f"Cannot list devices: {error}"
        if self._learning and not any(device.key == self._learning for device in devices):
            self._stop_learning()
            self._status.set("The selected pad is unavailable. Select a connected pad before learning.")
        self._devices = devices
        self._device_combo.configure(values=self._device_labels(devices))
        selected = next((i for i, device in enumerate(devices) if device.key == old_key), None)
        if selected is not None:
            self._device_combo.current(selected)
        elif devices and old_key is None:
            self._device_combo.current(0)
        else:
            self._device_combo.set("Select a connected pad" if devices else "No connected pads")
        if error_text is not None:
            self._status.set(error_text)
        self._update_learning_controls()
        self._refresh_bindings()

    def _rebind_device(self) -> None:
        if self._rebind_window is not None and self._rebind_window.winfo_exists():
            self._rebind_window.lift()
            return
        self._store_step()
        self._stop_learning()
        self.refresh_devices()
        sources: dict[str, list[tuple[int, int]]] = {}
        for index, macro in enumerate(self._draft):
            counts = Counter(trigger["device"] for trigger in macro["triggers"])
            for source, count in counts.items():
                sources.setdefault(source, []).append((index, count))
        if not sources:
            self._status.set("There are no device bindings to rebind.")
            return

        dialog = tk.Toplevel(self.window)
        self._rebind_window = dialog
        dialog.title("Rebind device")
        dialog.transient(self.window)
        dialog.columnconfigure(0, weight=1)
        body = ttk.Frame(dialog, padding=12)
        body.grid(sticky="nsew")
        body.columnconfigure(0, weight=1)
        ttk.Label(
            body,
            text="Move every binding from one device to another, across all macros and scopes.\n"
                 "Changes are staged until you click Save in the macro editor.",
            wraplength=620, justify="left",
        ).grid(row=0, column=0, sticky="w")
        labels = self._connected_labels()
        source_ids = tuple(sources)
        source_labels = []
        source_details = []
        layer_names = dict(self._virtual_layers)
        for source, entries in sources.items():
            total = sum(count for _, count in entries)
            label = labels.get(source, "Disconnected pad")
            source_labels.append(
                f"{label} — {total} binding(s), {len(entries)} macro(s) — {source}"
            )
            names = []
            for index, count in entries:
                macro = self._draft[index]
                scope = macro.get("virtual_layer")
                scope_label = (
                    "Global fallback" if scope is None
                    else f"Virtual: {layer_names.get(scope, scope)}"
                )
                names.append(
                    f'#{index + 1} {macro["name"] or "(unnamed macro)"} '
                    f'[{scope_label}]: {count}'
                )
            source_details.append(f"Saved device: {source}\n" + "\n".join(names))
        ttk.Label(body, text="Existing binding source:").grid(
            row=1, column=0, sticky="w", pady=(12, 4)
        )
        source_combo = ttk.Combobox(body, state="readonly", values=source_labels, width=75)
        source_combo.grid(row=2, column=0, sticky="ew")
        detail = tk.StringVar(dialog)
        ttk.Label(body, textvariable=detail, wraplength=620, justify="left").grid(
            row=3, column=0, sticky="w", pady=(4, 8)
        )

        def show_source(_event: tk.Event | None = None) -> None:
            index = source_combo.current()
            detail.set(source_details[index] if index >= 0 else "")

        source_combo.bind("<<ComboboxSelected>>", show_source)
        current_sources = (
            {trigger["device"] for trigger in self._draft[self._selected]["triggers"]}
            if self._selected is not None else set()
        )
        source_combo.current(next(
            (i for i, source in enumerate(source_ids) if source in current_sources), 0
        ))
        show_source()
        ttk.Label(body, text="Connected target:").grid(row=4, column=0, sticky="w")
        target_combo = ttk.Combobox(body, state="readonly", width=75)
        target_combo.grid(row=5, column=0, sticky="ew", pady=(4, 8))
        target_keys: list[str] = []

        def update_targets(selected: str | None) -> None:
            target_keys[:] = [device.key for device in self._devices]
            target_combo.configure(values=self._device_labels(self._devices))
            if selected in target_keys:
                target_combo.current(target_keys.index(selected))
            else:
                target_combo.set("Select a connected target" if target_keys else "No connected pads")

        update_targets(None)
        result = tk.StringVar(dialog)
        ttk.Label(body, textvariable=result, wraplength=620, justify="left").grid(
            row=6, column=0, sticky="w"
        )

        def close() -> None:
            self._rebind_window = None
            dialog.destroy()

        def apply() -> None:
            source_index = source_combo.current()
            target_index = target_combo.current()
            if source_index < 0 or target_index < 0:
                result.set("Choose an existing binding source and a connected target.")
                return
            source = source_ids[source_index]
            target = target_keys[target_index]
            # Rescan at the point of mutation, never trust the dialog's old inventory.
            self.refresh_devices()
            update_targets(target)
            if target not in target_keys:
                result.set("The target is no longer available. Choose a connected target and try again.")
                return
            if source == target:
                result.set("Source and target are the same device. Choose a different target.")
                return
            self._store_step()
            try:
                moved = rebind_macro_data(self._draft, source, target)
            except ValueError as error:
                result.set(f"Cannot rebind: {error}")
                return
            self._refresh_bindings()
            self._status.set(
                f"Rebound {moved} binding(s). Changes are staged; click Save to keep them."
            )
            close()

        buttons = ttk.Frame(body)
        buttons.grid(row=7, column=0, sticky="e", pady=(12, 0))
        ttk.Button(buttons, text="Cancel", command=close).pack(side="right")
        ttk.Button(buttons, text="Apply Rebind", command=apply).pack(side="right", padx=(0, 8))
        dialog.protocol("WM_DELETE_WINDOW", close)
        dialog.grab_set()
        source_combo.focus_set()

    def _device_changed(self, _event: tk.Event) -> None:
        self._stop_learning()
        self._update_learning_controls()

    def _update_learning_controls(self) -> None:
        enabled = self._selected is not None and self._device_key() is not None
        self._learn_button.configure(state="normal" if enabled and not self._learning else "disabled")
        self._stop_button.configure(state="normal" if self._learning else "disabled")
        self._remove_binding_button.configure(state="normal" if self._selected is not None else "disabled")

    def _learn(self) -> None:
        key = self._device_key()
        if self._selected is None or key is None:
            return
        self._stop_learning()
        try:
            self._on_listen(key)
        except OSError as error:
            self._error(f"Cannot listen to this pad: {error}")
            return
        self._learning = key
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
        if (
            self._closed or self._learning != device or self._selected is None
            or self._device_key() != device
        ):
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
        labels = self._connected_labels()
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
