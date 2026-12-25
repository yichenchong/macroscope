import struct
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from macroscope.macros import Shortcut, Text, Wait, load_macros, macros_from_data, save_macros, trigger_index
from macroscope.raw_hid import _decode_hid_payload
from macroscope.settings import Hotkey, parse_hotkey


class MacroTests(unittest.TestCase):
    def test_round_trip_distinguishes_devices_report_ids_and_action_order(self):
        macros = macros_from_data([
            {"name": "Comment", "steps": [
                {"kind": "shortcut", "value": "ctrl+k"},
                {"kind": "wait", "value": "120"},
                {"kind": "text", "value": " Café\nsecond line "},
            ], "triggers": [{"device": "PAD-A", "report": "01 4d 00"},
                            {"device": "PAD-A", "report": "02 4d 00"}]},
            {"name": "Debug", "steps": [{"kind": "shortcut", "value": "F12"}],
             "triggers": [{"device": "PAD-B", "report": "014d00"}]},
        ])
        with TemporaryDirectory() as directory:
            path = Path(directory) / "Macroscope" / "macros.json"
            self.assertEqual(load_macros(path), ())
            save_macros(path, macros)
            restored = load_macros(path)
        triggers = trigger_index(restored)
        self.assertEqual(triggers["pad-a", b"\x01M\0"][None].steps,
                         (Shortcut(Hotkey(2, ord("K"))), Wait(120), Text(" Café\nsecond line ")))
        self.assertIs(triggers["pad-a", b"\x01M\0"][None], triggers["pad-a", b"\x02M\0"][None])
        self.assertEqual(triggers["pad-b", b"\x01M\0"][None].steps, (Shortcut(Hotkey(0, 0x7B)),))
        self.assertNotIn(("pad-a", b"\x03M\0"), triggers)
        self.assertNotIn(("pad-c", b"\x01M\0"), triggers)
        with self.assertRaisesRegex(ValueError, "reserves F12"):
            parse_hotkey("F12", "Show shortcut")

    def test_duplicate_key_cannot_silently_change_which_macro_runs(self):
        step = {"kind": "shortcut", "value": "F13"}
        with self.assertRaisesRegex(ValueError, "already assigned to 'First'"):
            macros_from_data([
                {"name": "First", "steps": [step], "triggers": [{"device": "Pad", "report": "0A 22"}]},
                {"name": "Second", "steps": [step], "triggers": [{"device": "pad", "report": "0a22"}]},
            ])

    def test_same_report_keeps_independent_scopes_after_save(self):
        def macro(name, scope=None):
            return {
                "name": name, "virtual_layer": scope,
                "steps": [{"kind": "text", "value": name}],
                "triggers": [{"device": "Pad", "report": "01 4d 00"}],
            }

        macros = macros_from_data([macro("Global"), macro("Copy", "edit"), macro("Mute", "audio")])
        with TemporaryDirectory() as directory:
            path = Path(directory) / "macros.json"
            save_macros(path, macros)
            routes = trigger_index(load_macros(path))["pad", b"\x01M\0"]
        self.assertEqual({scope: item.steps for scope, item in routes.items()}, {
            None: (Text("Global"),), "edit": (Text("Copy"),), "audio": (Text("Mute"),),
        })
        with self.assertRaisesRegex(ValueError, "already assigned to 'Copy'"):
            macros_from_data([macro("Copy", "edit"), macro("Paste", "edit")])

    def test_unassigned_draft_is_valid_but_invalid_wait_and_empty_report_are_not(self):
        macro = {"name": "Draft", "steps": [{"kind": "wait", "value": 10}]}
        self.assertEqual(trigger_index(macros_from_data([macro])), {})
        with self.assertRaisesRegex(ValueError, "action 1: wait"):
            macros_from_data([{**macro, "steps": [{"kind": "wait", "value": "0"}]}])
        with self.assertRaisesRegex(ValueError, "invalid learned key"):
            macros_from_data([{**macro, "triggers": [{"device": "Pad", "report": ""}]}])


class RawHidBatchTests(unittest.TestCase):
    def test_batched_windows_reports_preserve_ids_and_strip_only_abi_padding(self):
        payload = struct.pack("<II", 4, 2) + b"\x01MA\0\x02MB\0\xaa\xbb"
        self.assertEqual(_decode_hid_payload(payload), (b"\x01MA\0", b"\x02MB\0"))

    def test_truncated_batch_cannot_fire_even_the_complete_first_report(self):
        self.assertEqual(_decode_hid_payload(struct.pack("<II", 4, 2) + b"\x01MA\0\x02M"), ())
        self.assertEqual(_decode_hid_payload(struct.pack("<II", 0, 2)), ())
