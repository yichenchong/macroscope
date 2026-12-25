import unittest
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory

from macroscope.hid_identity import HidDevice, resolve_devices, serial_device_key
from macroscope.macros import (
    load_macros, macros_from_data, rebind_macro_data, resolve_macro,
    save_macros, trigger_index, upgrade_device_bindings,
)


def macro(name, device, report="014d", scope=None):
    return {"name": name, "virtual_layer": scope, "steps": [{"kind": "text", "value": name}],
            "triggers": [{"device": device, "report": report}]}


class HidIdentityTests(unittest.TestCase):
    def test_serial_and_collection_not_port_identify_a_pad(self):
        serial = serial_device_key(0x1234, 0x5678, 0xFF60, 0x61, "Example-A")
        blocked = set()
        original = resolve_devices([("PORT_ONE", "Pad", serial)], blocked)["port_one"]
        moved = resolve_devices([("port_two", "Pad", serial)], blocked)["port_two"]
        self.assertNotEqual(original.path, moved.path)
        self.assertEqual(original.key, moved.key)
        self.assertNotEqual(moved.key, serial_device_key(0x1234, 0x5678, 0xFF60, 0x62, "Example-A"))
        self.assertNotEqual(moved.key, serial_device_key(0x1234, 0x5678, 0xFF60, 0x61, "Example-a"))
        self.assertIsNone(serial_device_key(0x1234, 0x5678, 0xFF60, 0x61, " "))

    def test_twins_lose_portable_identity_even_after_one_is_disconnected(self):
        serial = serial_device_key(1, 2, 0xFF60, 0x61, "same serial")
        blocked = set()
        records = [("a", "Pad", serial), ("b", "Pad", serial)]
        duplicate_rows = resolve_devices([records[0], records[0]], blocked)
        self.assertEqual(duplicate_rows["a"].key, serial)
        twins = resolve_devices(records, blocked)
        self.assertEqual([(item.key, item.ambiguous) for item in twins.values()], [("a", True), ("b", True)])
        remaining = resolve_devices(records[1:], blocked)["b"]
        self.assertEqual(remaining.key, "b")
        self.assertTrue(remaining.ambiguous)

    def test_existing_paths_upgrade_only_when_original_port_is_present(self):
        serial = serial_device_key(1, 2, 0xFF60, 0x61, "unique")
        old = macros_from_data([macro("Global", "port_a"), macro("Edit", "port_a", scope="edit")])
        self.assertIs(upgrade_device_bindings(old, (HidDevice("port_b", "Pad", serial),)), old)
        self.assertIs(upgrade_device_bindings(old, (HidDevice("port_a", "Pad"),)), old)
        upgraded = upgrade_device_bindings(old, (HidDevice("port_a", "Pad", serial),))
        with TemporaryDirectory() as directory:
            path = Path(directory) / "macros.json"
            save_macros(path, upgraded)
            routes = trigger_index(load_macros(path))
        moved = HidDevice("port_b", "Pad", serial)
        self.assertNotIn(("port_a", b"\x01M"), routes)
        self.assertEqual(resolve_macro(routes[moved.key, b"\x01M"], None, "edit").name, "Edit")
        self.assertEqual(resolve_macro(routes[moved.key, b"\x01M"], None, "unknown").name, "Global")


class RebindTests(unittest.TestCase):
    def test_move_all_scopes_and_coalesce_without_touching_unfinished_actions(self):
        physical = macro("Global", "old")
        physical["triggers"].append({"device": "new", "report": "014d"})
        virtual = macro("Editing", "old", scope="editing")
        virtual["steps"] = [{"kind": "wait", "value": ""}]
        other = macro("Another pad", "other", scope="editing")
        draft = [physical, virtual, other]
        self.assertEqual(rebind_macro_data(draft, "old", "new"), 2)
        self.assertEqual(physical["triggers"], [{"device": "new", "report": "014d"}])
        self.assertEqual(virtual["triggers"], [{"device": "new", "report": "014d"}])
        self.assertEqual(virtual["virtual_layer"], "editing")
        self.assertEqual(virtual["steps"], [{"kind": "wait", "value": ""}])
        self.assertEqual(other["triggers"], [{"device": "other", "report": "014d"}])

    def test_conflict_rejects_the_whole_move_and_does_not_dispatch_either_macro(self):
        draft = [macro("Can move", "old", "02"), macro("Legacy", "old"), macro("Already here", "new")]
        before = deepcopy(draft)
        with self.assertRaisesRegex(ValueError, "Already here"):
            rebind_macro_data(draft, "old", "new")
        self.assertEqual(draft, before)
        saved = macros_from_data(draft)
        self.assertIs(upgrade_device_bindings(saved, (HidDevice("old", "Pad", "new"),)), saved)
        routes = trigger_index(saved)
        self.assertIsNone(resolve_macro(routes["new", b"\x01M"], routes["old", b"\x01M"], None))
        self.assertEqual(resolve_macro(None, routes["old", b"\x02"], None).name, "Can move")
