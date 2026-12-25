"""Draft-based, native Tk settings editor."""

from __future__ import annotations

from collections.abc import Callable
import tkinter as tk
from tkinter import messagebox, ttk
from uuid import uuid4

from .settings import Config, config_from_dict, config_to_dict


def open_settings(
    root: tk.Misc, config: Config, on_save: Callable[[Config], None]
) -> tk.Toplevel:
    """Open an independent editor; the caller owns dialog reuse and persistence."""
    return _SettingsEditor(root, config, on_save).window


class _SettingsEditor:
    def __init__(
        self, root: tk.Misc, config: Config, on_save: Callable[[Config], None]
    ) -> None:
        self.on_save = on_save
        initial = config_to_dict(config)
        self.layers = [dict(layer) for layer in initial["layers"]]
        self.selected: int | None = None
        self.loading = False
        self.window = tk.Toplevel(root)
        self.window.title("Macroscope settings")
        owner = root.winfo_toplevel()
        if owner.winfo_viewable():
            self.window.transient(owner)
        self.window.protocol("WM_DELETE_WINDOW", self._cancel)
        self.window.columnconfigure(0, weight=1)
        self.window.rowconfigure(0, weight=1)
        self.window.minsize(680, 610)

        self.show_hotkey = tk.StringVar(self.window, str(initial["show_hotkey"]))
        self.show_mode = tk.StringVar(self.window, str(initial["show_mode"]))
        self.show_duration = tk.StringVar(
            self.window, str(initial["show_duration_ms"])
        )
        self.layer_duration = tk.StringVar(
            self.window, str(initial["layer_duration_ms"])
        )
        self.next_virtual_hotkey = tk.StringVar(
            self.window, str(initial.get("next_virtual_hotkey", ""))
        )
        self.layer_name = tk.StringVar(self.window)
        self.layer_kind = tk.StringVar(self.window)
        self.layer_signal = tk.StringVar(self.window)

        body = ttk.Frame(self.window, padding=16)
        body.grid(row=0, column=0, sticky="nsew")
        body.columnconfigure(0, weight=1)
        body.rowconfigure(1, weight=1)

        global_frame = ttk.LabelFrame(body, text="Overlay", padding=12)
        global_frame.grid(row=0, column=0, sticky="ew", pady=(0, 12))
        global_frame.columnconfigure(1, weight=1)
        ttk.Label(global_frame, text="Show shortcut:").grid(
            row=0, column=0, sticky="w", padx=(0, 12), pady=(0, 8)
        )
        self.hotkey_entry = ttk.Entry(global_frame, textvariable=self.show_hotkey)
        self.hotkey_entry.grid(row=0, column=1, sticky="ew", pady=(0, 8))
        ttk.Label(global_frame, text="Display mode:").grid(
            row=1, column=0, sticky="w", padx=(0, 12), pady=(0, 8)
        )
        mode_frame = ttk.Frame(global_frame)
        mode_frame.grid(row=1, column=1, sticky="w", pady=(0, 8))
        ttk.Radiobutton(
            mode_frame, text="Timed", variable=self.show_mode, value="timed"
        ).grid(row=0, column=0, padx=(0, 20))
        ttk.Radiobutton(
            mode_frame, text="While held", variable=self.show_mode, value="hold"
        ).grid(row=0, column=1)
        ttk.Label(global_frame, text="Durations (ms):").grid(
            row=2, column=0, sticky="w", padx=(0, 12), pady=(0, 8)
        )
        durations = ttk.Frame(global_frame)
        durations.grid(row=2, column=1, sticky="w", pady=(0, 8))
        ttk.Label(durations, text="Show:").grid(row=0, column=0, padx=(0, 6))
        ttk.Entry(durations, textvariable=self.show_duration, width=8).grid(
            row=0, column=1, padx=(0, 16)
        )
        ttk.Label(durations, text="Layer switch:").grid(
            row=0, column=2, padx=(0, 6)
        )
        ttk.Entry(durations, textvariable=self.layer_duration, width=8).grid(
            row=0, column=3
        )
        ttk.Label(global_frame, text="Next virtual layer shortcut:").grid(
            row=3, column=0, sticky="w", padx=(0, 12), pady=(0, 8)
        )
        ttk.Entry(global_frame, textvariable=self.next_virtual_hotkey).grid(
            row=3, column=1, sticky="ew", pady=(0, 8)
        )
        ttk.Label(
            global_frame,
            text=(
                "Shortcuts use chords such as Ctrl+Alt+K. Leave a shortcut empty "
                "to disable it.\nShow duration applies to Timed mode; While held "
                "keeps the overlay visible until release."
            ),
            justify="left",
            wraplength=600,
        ).grid(row=4, column=0, columnspan=2, sticky="w")

        layers_frame = ttk.LabelFrame(body, text="Layers", padding=12)
        layers_frame.grid(row=1, column=0, sticky="nsew")
        layers_frame.columnconfigure(1, weight=1)
        layers_frame.rowconfigure(1, weight=1)
        ttk.Label(
            layers_frame,
            text=(
                "The first physical layer is the startup layer. Virtual settings stay on this PC.\n"
                "Next cycles only in virtual mode; a physical-layer signal leaves virtual mode."
            ),
            justify="left",
            wraplength=600,
        ).grid(row=0, column=0, columnspan=2, sticky="w", pady=(0, 8))

        sidebar = ttk.Frame(layers_frame)
        sidebar.grid(row=1, column=0, sticky="nsew", padx=(0, 14))
        sidebar.columnconfigure(0, weight=1)
        sidebar.rowconfigure(0, weight=1)
        list_frame = ttk.Frame(sidebar)
        list_frame.grid(row=0, column=0, sticky="nsew")
        list_frame.columnconfigure(0, weight=1)
        list_frame.rowconfigure(0, weight=1)
        self.layer_list = tk.Listbox(
            list_frame,
            width=21,
            height=9,
            exportselection=False,
            selectmode=tk.BROWSE,
            activestyle="dotbox",
            borderwidth=1,
            relief="solid",
        )
        self.layer_list.grid(row=0, column=0, sticky="nsew")
        scrollbar = ttk.Scrollbar(
            list_frame, orient="vertical", command=self.layer_list.yview
        )
        scrollbar.grid(row=0, column=1, sticky="ns")
        self.layer_list.configure(yscrollcommand=scrollbar.set)
        self.layer_list.bind("<<ListboxSelect>>", self._select_layer)

        layer_buttons = ttk.Frame(sidebar)
        layer_buttons.grid(row=1, column=0, sticky="ew", pady=(8, 0))
        layer_buttons.columnconfigure((0, 1), weight=1)
        ttk.Button(layer_buttons, text="Add physical", command=self._add).grid(
            row=0, column=0, sticky="ew", padx=(0, 4), pady=(0, 6)
        )
        self.remove_button = ttk.Button(
            layer_buttons, text="Remove", command=self._remove
        )
        self.remove_button.grid(row=0, column=1, sticky="ew", pady=(0, 6))
        ttk.Button(
            layer_buttons, text="Add virtual (copy layout)",
            command=lambda: self._add("virtual"),
        ).grid(row=1, column=0, columnspan=2, sticky="ew", pady=(0, 6))
        self.up_button = ttk.Button(
            layer_buttons, text="Move up", command=lambda: self._move(-1)
        )
        self.up_button.grid(row=2, column=0, sticky="ew", padx=(0, 4))
        self.down_button = ttk.Button(
            layer_buttons, text="Move down", command=lambda: self._move(1)
        )
        self.down_button.grid(row=2, column=1, sticky="ew")

        details = ttk.Frame(layers_frame)
        details.grid(row=1, column=1, sticky="nsew")
        details.columnconfigure(1, weight=1)
        details.rowconfigure(3, weight=1)
        ttk.Label(details, text="Name:").grid(
            row=0, column=0, sticky="w", padx=(0, 10), pady=(0, 8)
        )
        identity = ttk.Frame(details)
        identity.grid(row=0, column=1, sticky="ew", pady=(0, 8))
        identity.columnconfigure(0, weight=1)
        self.name_entry = ttk.Entry(identity, textvariable=self.layer_name, width=16)
        self.name_entry.grid(row=0, column=0, sticky="ew")
        self.name_entry.bind("<FocusOut>", lambda event: self._store_selected())
        ttk.Label(identity, text="Kind:").grid(row=0, column=1, padx=(8, 4))
        self.kind_combo = ttk.Combobox(
            identity, textvariable=self.layer_kind, values=("Physical", "Virtual"),
            state="readonly", width=8,
        )
        self.kind_combo.grid(row=0, column=2)
        self.kind_combo.bind(
            "<<ComboboxSelected>>", lambda event: self._store_selected()
        )
        ttk.Label(details, text="Switch shortcut:").grid(
            row=1, column=0, sticky="w", padx=(0, 10), pady=(0, 8)
        )
        self.signal_entry = ttk.Entry(details, textvariable=self.layer_signal)
        self.signal_entry.grid(row=1, column=1, sticky="ew", pady=(0, 8))
        ttk.Label(details, text="Layout:").grid(
            row=2, column=0, columnspan=2, sticky="w", pady=(0, 5)
        )
        text_frame = ttk.Frame(details)
        text_frame.grid(row=3, column=0, columnspan=2, sticky="nsew")
        text_frame.columnconfigure(0, weight=1)
        text_frame.rowconfigure(0, weight=1)
        self.layout_text = tk.Text(
            text_frame, width=42, height=8, wrap="none", undo=True,
            padx=6, pady=6, borderwidth=1, relief="solid",
        )
        self.layout_text.grid(row=0, column=0, sticky="nsew")
        vertical = ttk.Scrollbar(
            text_frame, orient="vertical", command=self.layout_text.yview
        )
        vertical.grid(row=0, column=1, sticky="ns")
        horizontal = ttk.Scrollbar(
            text_frame, orient="horizontal", command=self.layout_text.xview
        )
        horizontal.grid(row=1, column=0, sticky="ew")
        self.layout_text.configure(
            yscrollcommand=vertical.set, xscrollcommand=horizontal.set
        )
        ttk.Label(
            details,
            text=(
                "One row per line; separate keys with |. Empty cells make gaps.\n"
                "Use KEY or KEY: Annotation. Quote a whole cell containing |; "
                "double any quotes inside it.\n"
                'Example: Q: Search | W | | "E: Open | close"'
            ),
            justify="left",
            wraplength=420,
        ).grid(row=4, column=0, columnspan=2, sticky="w", pady=(8, 0))

        footer = ttk.Frame(body)
        footer.grid(row=2, column=0, sticky="ew", pady=(14, 0))
        footer.columnconfigure(0, weight=1)
        ttk.Label(footer, text="Ctrl+S saves · Esc cancels").grid(
            row=0, column=0, sticky="w"
        )
        ttk.Button(footer, text="Cancel", command=self._cancel).grid(
            row=0, column=1, padx=(12, 8)
        )
        ttk.Button(footer, text="Save", command=self._save).grid(row=0, column=2)
        self.window.bind("<Control-s>", self._save)
        self.window.bind("<Control-S>", self._save)
        self.window.bind("<Escape>", self._cancel)
        self._refresh_layers(0 if self.layers else None)
        self.initial_draft = self._draft()
        self.hotkey_entry.focus_set()

    def _store_selected(self) -> None:
        if self.loading or self.selected is None:
            return
        layer = self.layers[self.selected]
        layer["name"] = self.layer_name.get()
        layer["kind"] = self.layer_kind.get().lower()
        if layer["kind"] == "virtual" and not layer.get("virtual_id"):
            layer["virtual_id"] = uuid4().hex
        layer["signal"] = self.layer_signal.get()
        layer["layout"] = self.layout_text.get("1.0", "end-1c")
        label = self._layer_label(self.selected)
        if self.layer_list.get(self.selected) != label:
            selected = self.layer_list.curselection()
            self.layer_list.delete(self.selected)
            self.layer_list.insert(self.selected, label)
            for index in selected:
                self.layer_list.selection_set(index)

    def _layer_label(self, index: int) -> str:
        name = self.layers[index]["name"].strip() or "(unnamed)"
        kind = " (Virtual)" if self.layers[index].get("kind") == "virtual" else ""
        return f"{index + 1}. {name}{kind}"

    def _refresh_layers(self, selected: int | None) -> None:
        self.loading = True
        try:
            self.layer_list.delete(0, tk.END)
            for index in range(len(self.layers)):
                self.layer_list.insert(tk.END, self._layer_label(index))
            self.selected = selected
            if selected is not None:
                self.layer_list.selection_set(selected)
                self.layer_list.activate(selected)
                self.layer_list.see(selected)
            self._load_selected()
        finally:
            self.loading = False

    def _load_selected(self) -> None:
        enabled = self.selected is not None
        self.name_entry.configure(state="normal" if enabled else "disabled")
        self.signal_entry.configure(state="normal" if enabled else "disabled")
        self.kind_combo.configure(state="readonly" if enabled else "disabled")
        self.layout_text.configure(state="normal")
        layer = self.layers[self.selected] if enabled else None
        self.layer_name.set(layer["name"] if layer else "")
        self.layer_kind.set(layer.get("kind", "physical").title() if layer else "")
        self.layer_signal.set(layer["signal"] if layer else "")
        self.layout_text.delete("1.0", tk.END)
        self.layout_text.insert("1.0", layer["layout"] if layer else "")
        self.layout_text.edit_reset()
        self.layout_text.configure(state="normal" if enabled else "disabled")
        self.remove_button.configure(state="normal" if enabled else "disabled")
        self.up_button.configure(
            state="normal" if enabled and self.selected > 0 else "disabled"
        )
        self.down_button.configure(
            state=(
                "normal"
                if enabled and self.selected < len(self.layers) - 1
                else "disabled"
            )
        )

    def _select_layer(self, event: tk.Event) -> None:
        if self.loading:
            return
        selection = self.layer_list.curselection()
        if not selection or selection[0] == self.selected:
            return
        self._store_selected()
        self.selected = selection[0]
        self._load_selected()

    def _add(self, kind: str = "physical") -> None:
        self._store_selected()
        names = {layer["name"] for layer in self.layers}
        number = len(self.layers) + 1
        prefix = "Virtual layer" if kind == "virtual" else "Layer"
        while f"{prefix} {number}" in names:
            number += 1
        layout = (
            self.layers[self.selected]["layout"]
            if kind == "virtual" and self.selected is not None
            else ""
        )
        layer = {
            "name": f"{prefix} {number}", "signal": "", "layout": layout,
            "kind": kind,
        }
        if kind == "virtual":
            layer["virtual_id"] = uuid4().hex
        self.layers.append(layer)
        self._refresh_layers(len(self.layers) - 1)
        self.name_entry.focus_set()
        self.name_entry.selection_range(0, tk.END)

    def _remove(self) -> None:
        if self.selected is None:
            return
        self._store_selected()
        if not messagebox.askyesno(
            "Remove layer",
            f'Remove layer "{self.layers[self.selected]["name"]}"?',
            parent=self.window,
            default=messagebox.NO,
        ):
            return
        index = self.selected
        del self.layers[index]
        self._refresh_layers(min(index, len(self.layers) - 1) if self.layers else None)

    def _move(self, direction: int) -> None:
        if self.selected is None:
            return
        destination = self.selected + direction
        if not 0 <= destination < len(self.layers):
            return
        self._store_selected()
        self.layers[self.selected], self.layers[destination] = (
            self.layers[destination], self.layers[self.selected]
        )
        self._refresh_layers(destination)

    def _draft(self) -> dict:
        self._store_selected()
        return {
            "show_hotkey": self.show_hotkey.get(),
            "show_mode": self.show_mode.get(),
            "show_duration_ms": self.show_duration.get(),
            "layer_duration_ms": self.layer_duration.get(),
            "next_virtual_hotkey": self.next_virtual_hotkey.get(),
            "layers": [
                {
                    key: value
                    for key, value in layer.items()
                    if key != "virtual_id" or layer.get("kind") == "virtual"
                }
                for layer in self.layers
            ],
        }

    def _save(self, event: tk.Event | None = None) -> str:
        try:
            new_config = config_from_dict(self._draft())
            self.on_save(new_config)
        except (ValueError, OSError) as exc:
            messagebox.showerror(
                "Unable to save settings", str(exc), parent=self.window
            )
            return "break"
        self.window.destroy()
        return "break"

    def _cancel(self, event: tk.Event | None = None) -> str:
        if self._draft() != self.initial_draft and not messagebox.askyesno(
            "Discard changes?",
            "Close settings and discard unsaved changes?",
            parent=self.window,
            default=messagebox.NO,
        ):
            return "break"
        self.window.destroy()
        return "break"
