import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from macroscope.session import Presentation, Session
from macroscope.settings import PadKey, config_from_dict, load_config, save_config


def settings():
    return {
        "show_hotkey": "Ctrl+F13",
        "show_mode": "timed",
        "show_duration_ms": 1000,
        "layer_duration_ms": 500,
        "layers": [
            {"name": "Base", "signal": "F14", "layout": "M0: Copy | M1: Paste"},
            {"name": "Media", "signal": "F15", "layout": "M0: Mute"},
            {"name": "Calls", "signal": "F16", "layout": "M0: Join"},
        ],
    }


class OverlaySessionTests(unittest.TestCase):
    def test_timed_shortcut_restarts_deadline(self):
        config = config_from_dict(settings())
        session = Session(config)
        session.trigger(config.show_hotkey, 1.0)
        session.trigger(config.show_hotkey, 1.25)
        self.assertEqual(session.presentation(2.0), Presentation(0, 0, False))
        self.assertIsNone(session.presentation(2.25))
        self.assertIsNone(session.refresh_ms(2.25))

    def test_layer_timer_and_hotkey_timer_do_not_cancel_each_other(self):
        config = config_from_dict(settings())
        session = Session(config)
        session.trigger(config.show_hotkey, 1.0)
        session.trigger(config.layers[1].signal, 1.125)
        self.assertEqual(session.presentation(1.75), Presentation(1, 1, False))
        self.assertIsNone(session.presentation(2.0))
        session.trigger(config.layers[0].signal, 3.0)
        self.assertEqual(session.presentation(3.25), Presentation(0, 0, False))
        self.assertIsNone(session.presentation(3.5))

    def test_hold_survives_layer_change_but_release_respects_layer_timeout(self):
        config = config_from_dict({**settings(), "show_mode": "hold"})
        session = Session(config)
        session.trigger(config.show_hotkey, 1.0)
        self.assertEqual(session.presentation(12.0), Presentation(0, 0, False))
        self.assertEqual(session.refresh_ms(12.0), 25)
        session.trigger(config.layers[1].signal, 12.0)
        session.release()
        self.assertEqual(session.presentation(12.25), Presentation(1, 1, False))
        self.assertIsNone(session.presentation(12.5))
        session.trigger(config.show_hotkey, 13.0)
        session.release()
        self.assertIsNone(session.presentation(13.125))

    def test_tray_preview_wraps_without_changing_active_layer(self):
        config = config_from_dict(settings())
        session = Session(config)
        session.pin()
        session.browse(-1)
        self.assertEqual(session.presentation(1.0), Presentation(0, 2, True))
        session.trigger(config.layers[1].signal, 2.0)
        self.assertEqual(session.presentation(20.0), Presentation(1, 2, True))
        session.follow_active()
        self.assertEqual(session.presentation(20.0), Presentation(1, 1, True))
        session.close()
        self.assertIsNone(session.presentation(20.0))
        session.trigger(config.show_hotkey, 21.0)
        self.assertEqual(session.presentation(21.0), Presentation(1, 1, False))

    def test_settings_reorder_keeps_reported_layer_even_when_renamed(self):
        config = config_from_dict(settings())
        session = Session(config)
        session.trigger(config.layers[1].signal, 1.0)
        draft = settings()
        draft["layers"][1]["name"] = "Sound"
        draft["layers"].reverse()
        draft["layers"].append(draft["layers"].pop(1))
        session.configure(config_from_dict(draft))
        session.pin()
        self.assertEqual(session.config.layers[session.presentation(2.0).shown].name, "Sound")
        self.assertEqual(session.presentation(2.0).shown, 2)


class SettingsTests(unittest.TestCase):
    def test_round_trip_preserves_labels_positions_and_disabled_shortcut(self):
        draft = settings()
        draft["show_hotkey"] = ""
        draft["layers"][0]["layout"] = ' | "M0: Café | \'bar\'" | M1\nM2: Open: recent ||'
        config = config_from_dict(draft)
        with TemporaryDirectory() as directory:
            path = Path(directory, "Macroscope", "settings.json")
            save_config(path, config)
            restored = load_config(path)
        self.assertIsNone(restored.show_hotkey)
        self.assertEqual(restored.layers[0].rows, (
            (None, PadKey("M0", "Café | 'bar'"), PadKey("M1", "")),
            (PadKey("M2", "Open: recent"), None, None),
        ))

    def test_shortcut_collisions_are_case_and_modifier_order_insensitive(self):
        draft = settings()
        draft["show_hotkey"] = "Ctrl+Shift+F13"
        draft["layers"][0]["signal"] = "shift + CTRL + f13"
        with self.assertRaisesRegex(ValueError, "already used"):
            config_from_dict(draft)

    def test_unclosed_layout_quotes_report_the_affected_layer_and_row(self):
        draft = settings()
        draft["layers"][0]["layout"] = 'M0\nM1 | "M2: Invalid'
        with self.assertRaisesRegex(ValueError, "Base, row 2:.*quotes"):
            config_from_dict(draft)
