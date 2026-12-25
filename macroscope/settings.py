"""Macroscope settings, layout parsing, and persistence."""

import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from .storage import write_json


_MODIFIERS = {"Alt": 0x01, "Ctrl": 0x02, "Shift": 0x04, "Win": 0x08}
_KEYS = {
    "Backspace": 0x08, "Tab": 0x09, "Enter": 0x0D, "Pause": 0x13,
    "Escape": 0x1B, "Space": 0x20, "PageUp": 0x21, "PageDown": 0x22,
    "End": 0x23, "Home": 0x24, "Left": 0x25, "Up": 0x26,
    "Right": 0x27, "Down": 0x28, "Insert": 0x2D, "Delete": 0x2E,
    **{char: ord(char) for char in "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ"},
    **{f"NumPad{i}": 0x60 + i for i in range(10)},
    **{f"F{i}": 0x6F + i for i in range(1, 25)},
    "Semicolon": 0xBA, "Plus": 0xBB, "Comma": 0xBC, "Minus": 0xBD,
    "Period": 0xBE, "Slash": 0xBF, "Backtick": 0xC0, "LeftBracket": 0xDB,
    "Backslash": 0xDC, "RightBracket": 0xDD, "Quote": 0xDE,
}
_MOD_CODES = {name.casefold(): code for name, code in _MODIFIERS.items()}
_KEY_CODES = {name.casefold(): code for name, code in _KEYS.items()}
_KEY_NAMES = {code: name for name, code in _KEYS.items()}
_CELL = re.compile(r'\s*(?:"((?:[^"]|"")*)"\s*|([^|\s"][^|]*)?)(\||$)')


@dataclass(frozen=True)
class Hotkey:
    mods: int
    vk: int

    def __str__(self) -> str:
        names = [name for name, code in _MODIFIERS.items() if self.mods & code]
        return "+".join([*names, _KEY_NAMES[self.vk]])


@dataclass(frozen=True)
class PadKey:
    key: str
    label: str


@dataclass(frozen=True)
class Layer:
    name: str
    signal: Hotkey | None
    layout: str
    rows: tuple[tuple[PadKey | None, ...], ...]
    virtual_id: str | None = None


LayerAction = int | Literal["show", "next_virtual"]


@dataclass(frozen=True)
class Config:
    show_hotkey: Hotkey | None
    show_mode: Literal["timed", "hold"]
    show_duration_ms: int
    layer_duration_ms: int
    layers: tuple[Layer, ...]
    next_virtual_hotkey: Hotkey | None = None

    def bindings(self) -> dict[Hotkey, LayerAction]:
        result: dict[Hotkey, LayerAction] = {
            layer.signal: index
            for index, layer in enumerate(self.layers)
            if layer.signal is not None
        }
        if self.show_hotkey is not None:
            result[self.show_hotkey] = "show"
        if self.next_virtual_hotkey is not None:
            result[self.next_virtual_hotkey] = "next_virtual"
        return result

    def first_physical(self) -> int:
        return next(index for index, layer in enumerate(self.layers) if layer.virtual_id is None)

    def virtual_options(self) -> tuple[tuple[str, str], ...]:
        return tuple((layer.virtual_id, layer.name) for layer in self.layers if layer.virtual_id is not None)


def parse_chord(value: object, field: str) -> Hotkey | None:
    if not isinstance(value, str):
        raise ValueError(f"{field} must be a shortcut or blank.")
    if not value.strip():
        return None
    *modifiers, key = (part.strip().casefold() for part in value.split("+"))
    vk = _KEY_CODES.get(key)
    mods = 0
    for modifier in modifiers:
        code = _MOD_CODES.get(modifier, 0)
        if not code or mods & code:
            raise ValueError(f"{field}: use each Alt, Ctrl, Shift or Win modifier at most once.")
        mods |= code
    if vk is None:
        raise ValueError(f"{field}: unknown key in {value!r}. Try F13 or Ctrl+Shift+M.")
    return Hotkey(mods, vk)


def parse_hotkey(value: object, field: str) -> Hotkey | None:
    chord = parse_chord(value, field)
    if chord is not None and chord.vk == _KEYS["F12"]:
        raise ValueError(f"{field}: Windows reserves F12. Try F13–F24.")
    return chord


def _duration(value: object, field: str) -> int:
    if isinstance(value, str):
        try:
            value = int(value.strip())
        except ValueError:
            pass
    if type(value) is not int or not 1 <= value <= 600_000:
        raise ValueError(f"{field} must be 1–600,000 milliseconds.")
    return value


def _layout_row(line: str, layer_name: str, number: int) -> tuple[PadKey | None, ...]:
    row = []
    offset = 0
    while True:
        match = _CELL.match(line, offset)
        if match is None:
            raise ValueError(f"{layer_name}, row {number}: check the quotes around the cell.")
        quoted, unquoted, separator = match.groups()
        field = quoted.replace('""', '"') if quoted is not None else unquoted or ""
        key, _, label = field.partition(":")
        key, label = key.strip(), label.strip()
        if label and not key:
            raise ValueError(f"{layer_name}, row {number}: give each annotated key an ID.")
        row.append(PadKey(key, label) if key else None)
        if not separator:
            return tuple(row)
        offset = match.end()


def _layer(value: object, index: int) -> Layer:
    if not isinstance(value, dict):
        raise ValueError(f"Layer {index + 1} must contain a name and a layout.")
    name = value.get("name")
    if not isinstance(name, str) or not name.strip():
        raise ValueError(f"Layer {index + 1} needs a name.")
    name = name.strip()
    kind = value.get("kind", "physical")
    if kind not in ("physical", "virtual"):
        raise ValueError(f"{name}: choose a Physical or Virtual layer.")
    virtual_id = None
    if kind == "virtual":
        identifier = value.get("virtual_id")
        if not isinstance(identifier, str) or not identifier.strip():
            raise ValueError(f"{name} needs a virtual layer ID.")
        virtual_id = identifier.strip()
    signal = parse_hotkey(value.get("signal", ""), f"{name} switch shortcut")
    layout = value.get("layout")
    if not isinstance(layout, str):
        raise ValueError(f"{name}: enter the key layout as text.")
    layout = layout.strip("\r\n")
    rows = tuple(_layout_row(line, name, number)
                 for number, line in enumerate(layout.splitlines(), start=1))
    if not any(key is not None for row in rows for key in row):
        raise ValueError(f"{name} needs at least one key.")
    if len(rows) > 12 or max(map(len, rows)) > 12:
        raise ValueError(f"{name}: use at most 12 rows and 12 columns.")
    return Layer(name, signal, layout, rows, virtual_id)


def config_from_dict(raw: object) -> Config:
    if not isinstance(raw, dict):
        raise ValueError("Settings must be a JSON object.")
    hotkey = parse_hotkey(raw.get("show_hotkey", ""), "Show shortcut")
    cycle = parse_hotkey(raw.get("next_virtual_hotkey", ""), "Next virtual layer shortcut")
    if cycle is not None and cycle == hotkey:
        raise ValueError(f"Next virtual layer: {cycle} is already used by the show shortcut.")
    mode = raw.get("show_mode")
    if mode not in ("timed", "hold"):
        raise ValueError("Show mode must be timed or hold.")
    duration = _duration(raw.get("show_duration_ms"), "Show duration")
    layer_duration = _duration(raw.get("layer_duration_ms"), "Layer-switch duration")
    raw_layers = raw.get("layers")
    if not isinstance(raw_layers, list) or not raw_layers:
        raise ValueError("Add at least one layer.")
    names = set()
    virtual_ids = set()
    bindings = {hotkey: "the show shortcut"} if hotkey is not None else {}
    if cycle is not None:
        bindings[cycle] = "the next virtual layer shortcut"
    layers = []
    for index, value in enumerate(raw_layers):
        layer = _layer(value, index)
        if layer.name.casefold() in names:
            raise ValueError(f"Layer name {layer.name!r} is already in use.")
        names.add(layer.name.casefold())
        if layer.virtual_id is not None:
            if layer.virtual_id in virtual_ids:
                raise ValueError(f"{layer.name}: virtual layer ID is already in use.")
            virtual_ids.add(layer.virtual_id)
        if layer.signal is not None:
            if layer.signal in bindings:
                raise ValueError(f"{layer.name}: {layer.signal} is already used by {bindings[layer.signal]}.")
            bindings[layer.signal] = layer.name
        layers.append(layer)
    if len(virtual_ids) == len(layers):
        raise ValueError("Add at least one Physical layer to start in and return to.")
    return Config(hotkey, mode, duration, layer_duration, tuple(layers), cycle)


def config_to_dict(config: Config) -> dict:
    return {
        "show_hotkey": str(config.show_hotkey or ""),
        "show_mode": config.show_mode,
        "show_duration_ms": config.show_duration_ms,
        "layer_duration_ms": config.layer_duration_ms,
        "next_virtual_hotkey": str(config.next_virtual_hotkey or ""),
        "layers": [
            {
                "name": layer.name, "signal": str(layer.signal or ""), "layout": layer.layout,
                "kind": "virtual" if layer.virtual_id is not None else "physical",
                "virtual_id": layer.virtual_id,
            }
            for layer in config.layers
        ],
    }


DEFAULT_CONFIG = config_from_dict({
    "show_hotkey": "F13",
    "show_mode": "timed",
    "show_duration_ms": 2000,
    "layer_duration_ms": 1600,
    "layers": [
        {"name": "Layer 1", "signal": "F14", "layout":
            "M0: Copy | M1: Paste | M2: Undo\nM3: Find | M4: Save | M5: Play / pause"},
        {"name": "Layer 2", "signal": "F15", "layout":
            "M0: Mute mic | M1: Volume down | M2: Volume up\nM3: Previous | M4: Next | M5: Screenshot"},
    ],
})


def load_config(path: Path) -> Config:
    try:
        with path.open(encoding="utf-8-sig") as file:
            return config_from_dict(json.load(file))
    except FileNotFoundError:
        return DEFAULT_CONFIG


def save_config(path: Path, config: Config) -> None:
    write_json(path, config_to_dict(config))
