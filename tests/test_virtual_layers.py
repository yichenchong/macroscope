import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from macroscope.session import Presentation, Session
from macroscope.settings import config_from_dict, load_config, save_config


def settings():
    return {
        "show_hotkey": "F13",
        "show_mode": "timed",
        "show_duration_ms": 1000,
        "layer_duration_ms": 500,
        "next_virtual_hotkey": "F17",
        "layers": [
            {"name": "Editing", "kind": "virtual", "virtual_id": "editing", "signal": "F16", "layout": "M0: Undo"},
            {"name": "Base", "signal": "F14", "layout": "M0: Copy"},
            {"name": "Audio", "kind": "virtual", "virtual_id": "audio", "signal": "F18", "layout": "M0: Mute"},
            {"name": "Media", "signal": "F15", "layout": "M0: Next track"},
        ],
    }


class VirtualLayerTests(unittest.TestCase):
    def test_enter_cycle_wrap_and_exit_with_an_ordinary_non_base_layer_key(self):
        config = config_from_dict(settings())
        session = Session(config)
        session.trigger(config.next_virtual_hotkey, 1.0)
        self.assertEqual(session.active, 1)
        self.assertIsNone(session.presentation(1.0))

        session.trigger(config.layers[0].signal, 2.0)
        self.assertEqual(session.virtual_id, "editing")
        self.assertEqual(session.presentation(2.0), Presentation(0, 0, False))
        session.trigger(config.next_virtual_hotkey, 2.25)
        self.assertEqual(session.virtual_id, "audio")
        self.assertEqual(session.presentation(2.5), Presentation(2, 2, False))
        self.assertIsNone(session.presentation(2.75))
        session.trigger(config.next_virtual_hotkey, 3.0)
        self.assertEqual(session.virtual_id, "editing")
        session.trigger(config.layers[2].signal, 3.125)
        self.assertEqual(session.virtual_id, "audio")

        session.trigger(config.layers[3].signal, 3.25)
        self.assertIsNone(session.virtual_id)
        self.assertEqual(session.presentation(3.25), Presentation(3, 3, False))
        session.trigger(config.next_virtual_hotkey, 3.5)
        self.assertIsNone(session.presentation(3.75))
        session.trigger(config.show_hotkey, 4.0)
        self.assertEqual(session.presentation(4.0), Presentation(3, 3, False))

    def test_tray_preview_does_not_activate_a_virtual_layer(self):
        config = config_from_dict(settings())
        session = Session(config)
        session.pin()
        session.browse(1)
        self.assertEqual(session.presentation(1.0), Presentation(1, 2, True))
        self.assertIsNone(session.virtual_id)
        session.trigger(config.layers[0].signal, 2.0)
        self.assertEqual(session.presentation(2.0), Presentation(0, 2, True))
        self.assertEqual(session.virtual_id, "editing")
        session.trigger(config.layers[1].signal, 3.0)
        session.follow_active()
        self.assertEqual(session.presentation(3.0), Presentation(1, 1, True))
        self.assertIsNone(session.virtual_id)

    def test_renaming_and_reordering_virtual_layers_preserves_active_id_on_save(self):
        draft = settings()
        config = config_from_dict(draft)
        session = Session(config)
        session.trigger(config.layers[2].signal, 1.0)
        draft["layers"][2].update(name="Recording", signal="F19")
        draft["layers"].insert(0, draft["layers"].pop(2))
        with TemporaryDirectory() as directory:
            path = Path(directory) / "settings.json"
            save_config(path, config_from_dict(draft))
            restored = load_config(path)
        session.configure(restored)
        self.assertEqual(session.virtual_id, "audio")
        self.assertEqual(session.config.layers[session.active].name, "Recording")
        self.assertEqual(dict(restored.virtual_options()), {"audio": "Recording", "editing": "Editing"})

    def test_settings_disallow_reserved_shortcut_and_layer_identity_collisions(self):
        draft = settings()
        with self.assertRaisesRegex(ValueError, "already used"):
            config_from_dict({**draft, "next_virtual_hotkey": "F13"})
        with self.assertRaisesRegex(ValueError, "already used"):
            config_from_dict({**draft, "next_virtual_hotkey": "F14"})
        with self.assertRaisesRegex(ValueError, "at least one Physical layer"):
            config_from_dict({**draft, "layers": [draft["layers"][0], draft["layers"][2]]})
        draft["layers"][2]["virtual_id"] = "editing"
        with self.assertRaisesRegex(ValueError, "virtual layer ID is already in use"):
            config_from_dict(draft)
