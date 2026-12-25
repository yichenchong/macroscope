"""Computer-stored action sequences bound to learned HID reports."""

import json
from collections.abc import Iterable
from dataclasses import dataclass, replace
from pathlib import Path

from .hid_identity import HidDevice, normalize_device_key
from .settings import Hotkey, parse_chord
from .storage import write_json


@dataclass(frozen=True, slots=True)
class Shortcut:
    chord: Hotkey


@dataclass(frozen=True, slots=True)
class Text:
    value: str


@dataclass(frozen=True, slots=True)
class Wait:
    milliseconds: int


Step = Shortcut | Text | Wait


@dataclass(frozen=True, slots=True)
class Trigger:
    device: str
    report: bytes


@dataclass(frozen=True, slots=True)
class Macro:
    name: str
    steps: tuple[Step, ...]
    triggers: tuple[Trigger, ...]
    virtual_layer_id: str | None = None


def _step(raw: object, title: str) -> Step:
    if not isinstance(raw, dict):
        raise ValueError(f"{title}: select an action and enter its value.")
    value = raw.get("value")
    match raw.get("kind"):
        case "shortcut":
            chord = parse_chord(value, title)
            if chord is None:
                raise ValueError(f"{title}: enter a shortcut, such as Ctrl+Shift+M.")
            return Shortcut(chord)
        case "text":
            if not isinstance(value, str) or not value:
                raise ValueError(f"{title}: enter text to type.")
            try:
                value.encode("utf-16-le")
            except UnicodeEncodeError as error:
                raise ValueError(f"{title}: enter valid Unicode text.") from error
            return Text(value)
        case "wait":
            if isinstance(value, str):
                try:
                    value = int(value.strip())
                except ValueError:
                    pass
            if type(value) is not int or not 1 <= value <= 600_000:
                raise ValueError(f"{title}: wait must be 1–600,000 milliseconds.")
            return Wait(value)
        case _:
            raise ValueError(f"{title}: choose Shortcut, Type text, or Wait.")


def _trigger(raw: object, title: str) -> Trigger:
    if not isinstance(raw, dict):
        raise ValueError(f"{title}: invalid learned key. Remove it and learn the key again.")
    device, report = raw.get("device"), raw.get("report")
    if isinstance(device, str) and device.strip() and isinstance(report, str):
        try:
            data = bytes.fromhex(report)
        except ValueError:
            pass
        else:
            if data:
                return Trigger(normalize_device_key(device), data)
    raise ValueError(f"{title}: invalid learned key. Remove it and learn the key again.")


def macros_from_data(raw: object) -> tuple[Macro, ...]:
    if not isinstance(raw, list):
        raise ValueError("Macros must be a JSON array.")
    names = set()
    assignments: dict[tuple[Trigger, str | None], str] = {}
    macros = []
    for number, item in enumerate(raw, 1):
        if not isinstance(item, dict) or not isinstance(item.get("name"), str) or not item["name"].strip():
            raise ValueError(f"Macro {number} needs a name.")
        name = item["name"].strip()
        if name.casefold() in names:
            raise ValueError(f"Macro name {name!r} is already in use.")
        names.add(name.casefold())
        virtual_layer_id = item.get("virtual_layer")
        if virtual_layer_id is not None:
            if not isinstance(virtual_layer_id, str) or not virtual_layer_id.strip():
                raise ValueError(f"{name}: virtual layer must be a nonblank ID.")
            virtual_layer_id = virtual_layer_id.strip()
        raw_steps, raw_triggers = item.get("steps"), item.get("triggers", [])
        if not isinstance(raw_steps, list) or not raw_steps:
            raise ValueError(f"{name}: add at least one action.")
        if not isinstance(raw_triggers, list):
            raise ValueError(f"{name}: invalid list of learned keys.")
        steps = tuple(_step(step, f"{name}, action {idx}") for idx, step in enumerate(raw_steps, 1))
        triggers = []
        for binding in raw_triggers:
            trigger = _trigger(binding, name)
            assignment = (trigger, virtual_layer_id)
            if assignment in assignments:
                raise ValueError(f"{name}: this key is already assigned to {assignments[assignment]!r} in this scope.")
            assignments[assignment] = name
            triggers.append(trigger)
        macros.append(Macro(name, steps, tuple(triggers), virtual_layer_id))
    return tuple(macros)


def _step_data(step: Step) -> dict:
    if isinstance(step, Shortcut):
        return {"kind": "shortcut", "value": str(step.chord)}
    if isinstance(step, Text):
        return {"kind": "text", "value": step.value}
    return {"kind": "wait", "value": step.milliseconds}


def macros_to_data(macros: tuple[Macro, ...]) -> list[dict]:
    return [
        {
            "name": macro.name,
            **({"virtual_layer": macro.virtual_layer_id} if macro.virtual_layer_id is not None else {}),
            "steps": [_step_data(step) for step in macro.steps],
            "triggers": [{"device": trigger.device, "report": trigger.report.hex()} for trigger in macro.triggers],
        }
        for macro in macros
    ]


def trigger_index(macros: tuple[Macro, ...]) -> dict[tuple[str, bytes], dict[str | None, Macro]]:
    index: dict[tuple[str, bytes], dict[str | None, Macro]] = {}
    for macro in macros:
        for trigger in macro.triggers:
            key = (trigger.device, trigger.report)
            scopes = index.get(key)
            if scopes is None:
                index[key] = {macro.virtual_layer_id: macro}
            else:
                scopes[macro.virtual_layer_id] = macro
    return index


def resolve_macro(
    primary: dict[str | None, Macro] | None, legacy: dict[str | None, Macro] | None, scope: str | None,
) -> Macro | None:
    for candidate in (scope, None) if scope is not None else (None,):
        first = primary.get(candidate) if primary is not None else None
        second = legacy.get(candidate) if legacy is not None else None
        if first is not None and second is not None and first is not second:
            return None  # A conflicting path and serial binding must not choose one silently.
        if first is not None or second is not None:
            return first or second
    return None


_Group = tuple[str, str | None, tuple[Trigger, ...]]


def _rebind_plan(
    groups: tuple[_Group, ...], source: str, target: str,
) -> tuple[dict[int, tuple[Trigger, ...]], int]:
    if source == target:
        return {}, 0
    owners = {
        (scope, trigger.report): index
        for index, (_, scope, triggers) in enumerate(groups)
        for trigger in triggers
        if trigger.device == target
    }
    changed = {}
    count = 0
    for index, (name, scope, triggers) in enumerate(groups):
        if not any(trigger.device == source for trigger in triggers):
            continue
        moved = []
        for trigger in triggers:
            if trigger.device != source:
                moved.append(trigger)
                continue
            count += 1
            key = (scope, trigger.report)
            owner = owners.get(key)
            if owner is None:
                owners[key] = index
                moved.append(Trigger(target, trigger.report))
            elif owner != index:
                raise ValueError(f"{name}: the destination key is already assigned to {groups[owner][0]!r} in the same scope.")
            # Identical keys in the same macro coalesce.
        changed[index] = tuple(moved)
    return changed, count


def rebind_macro_data(draft: list[dict], source: str, target: str) -> int:
    """Stage an all-or-nothing move without validating or touching draft actions."""
    groups = tuple(
        (macro["name"], macro.get("virtual_layer"),
         tuple(_trigger(trigger, macro["name"]) for trigger in macro["triggers"]))
        for macro in draft
    )
    plan, count = _rebind_plan(groups, source, target)
    for index, triggers in plan.items():
        draft[index]["triggers"] = [
            {"device": trigger.device, "report": trigger.report.hex()} for trigger in triggers
        ]
    return count


def upgrade_device_bindings(macros: tuple[Macro, ...], devices: Iterable[HidDevice]) -> tuple[Macro, ...]:
    """Promote legacy paths only when their original collection is attached."""
    paths = {trigger.device for macro in macros for trigger in macro.triggers}
    for device in devices:
        if device.stable_id is None or device.path not in paths:
            continue
        groups = tuple((macro.name, macro.virtual_layer_id, macro.triggers) for macro in macros)
        try:
            plan, _ = _rebind_plan(groups, device.path, device.stable_id)
        except ValueError:
            continue  # Keep the existing bindings intact; explicit Rebind can resolve conflicts.
        if plan:
            macros = tuple(
                replace(macro, triggers=plan[index]) if index in plan else macro
                for index, macro in enumerate(macros)
            )
    return macros


def load_macros(path: Path) -> tuple[Macro, ...]:
    try:
        with path.open(encoding="utf-8-sig") as file:
            return macros_from_data(json.load(file))
    except FileNotFoundError:
        return ()


def save_macros(path: Path, macros: tuple[Macro, ...]) -> None:
    write_json(path, macros_to_data(macros))
