# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Telegram presentation tests. No credentials, service or network needed."""

from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from h_agent import telegram_ui as ui


INFO = {
    "model": {"allowed": None, "preferences": [{"model": "demo"}, {"model": "demo"}]},
    "efforts": ["", "low", "high"], "turns": {"default": 3, "max": 5},
}


def buttons(menu):
    return [button for row in menu["markup"]["inline_keyboard"] for button in row]


class TelegramUITests(unittest.TestCase):
    def test_sticky_buttons_round_trip_even_after_settings_change(self):
        keyboard = ui.keyboard({"claude": INFO, "codex": INFO}, {"provider": "claude", "model": "🟠" * 25,
                                                                   "effort": "high", "history_turns": 0})
        self.assertTrue(keyboard["resize_keyboard"] and keyboard["is_persistent"])
        labels = [button["text"] for row in keyboard["keyboard"] for button in row]
        self.assertEqual(list(map(ui.command, labels)),
                         ["cli:claude", "cli:codex", "model", "effort", "memory", "usage", "sessions", "new",
                          "activity", "settings", "help"])
        self.assertEqual(labels[:2], ["🤖 Claude ●", "⚙️ Codex"])
        labels = labels[2:]
        self.assertTrue(labels[0].endswith("🟠" * 21 + "…"))
        self.assertIn("high", labels[1])
        self.assertIn("Off", labels[2])
        self.assertEqual(labels[6], "🛠 Activity · On")
        self.assertEqual(ui.settings(INFO, {}),
                         {"model": "Default", "effort": "Default", "memory": "3 turns", "activity": "On"})
        voice_kb = ui.keyboard({"claude": INFO}, {"provider": "claude", "activity": False}, voice=True)
        voice_labels = [button["text"] for row in voice_kb["keyboard"] for button in row]
        self.assertIn("🛠 Activity · Off", voice_labels)
        self.assertIn("🔊 Voice · On", voice_labels)
        self.assertEqual(ui.command("🛠 Activity · Off"), "activity")

    def test_commands_and_path_prompts(self):
        self.assertEqual(ui.command("/MODEL@my_bot"), "model")
        self.assertEqual(ui.command("/help extra"), "help")
        self.assertEqual(ui.command("🧠 Recall · ✓"), "recall")
        for prompt in ["/var/log/messages is missing", "/tmp/file.json", "📊 Usage statistics?", "hello"]:
            self.assertIsNone(ui.command(prompt))

    def test_capability_choices_obey_fixed_model_and_explicit_empty_grants(self):
        self.assertEqual(ui.options(INFO, "model"), ["demo"])
        self.assertEqual(ui.options({"model": {**INFO["model"], "allowed": []}}, "model"), [])
        local = {**INFO, "model": {"fixed": "local-only"}}
        self.assertEqual(ui.options(local, "model"), [])
        self.assertEqual(ui.settings(local, {"model": "old"})["model"], "local-only")
        self.assertEqual(ui.options(INFO, "effort"), ["low", "high"])

    def test_picker_marks_selection_and_maps_default_back_to_none(self):
        menu = ui.picker("effort", INFO, {"effort": "low"})
        self.assertEqual([b["text"] for b in buttons(menu)], ["Service default", "● low", "high", "Cancel"])
        self.assertEqual(menu["actions"], [{"value": None}, {"value": "low"}, {"value": "high"}, {"dismiss": True}])

    def test_large_picker_has_opaque_per_menu_callbacks_and_no_missing_choices(self):
        models = [f"model-{i}-" + "x" * 100 for i in range(15)]
        info = {"model": {"allowed": models}}
        pages = [ui.picker("model", info, {}, page) for page in range(3)]
        self.assertEqual(len({menu["id"] for menu in pages}), 3)
        seen = []
        for menu in pages:
            self.assertEqual(len(menu["actions"]), len(buttons(menu)))
            for index, button in enumerate(buttons(menu)):
                data = button["callback_data"]
                self.assertEqual(data, f"{menu['id']}:{index}")
                self.assertLessEqual(len(data.encode()), 64)
                action = menu["actions"][index]
                if "value" in action:
                    seen.append(action["value"])
        self.assertEqual(seen, [None, *models])
        self.assertEqual([a["page"] for a in pages[1]["actions"] if "page" in a], [0, 2])

    def test_new_requires_explicit_confirmation(self):
        chat = {"session": "existing"}
        menu = ui.picker("new", INFO, chat)
        self.assertEqual(menu["actions"], [{"reset": True}, {"dismiss": True}])
        self.assertEqual(chat["session"], "existing")

    def test_usage_keeps_zero_partial_and_nested_counters_only(self):
        usage = {"input": 0, "details": [{"cache": 7}], "bill": 0.125, "flag": True, "note": "private"}
        self.assertEqual(ui.usage_text({"usage": usage, "usage_is_incomplete": True}),
                         "Last run (partial)\ninput: 0\ndetails.0.cache: 7\nbill: 0.125")
        for result in [{}, {"usage": {}}, {"usage": {"note": "private"}}]:
            self.assertEqual(ui.usage_text(result), "No usage reported for the last run.")

    def test_memory_choices_respect_service_max(self):
        menu = ui.picker("memory", INFO, {"history_turns": 1})
        self.assertEqual([a["value"] for a in menu["actions"] if "value" in a], [None, 0, 1, 2, 3, 4, 5])
        self.assertIn("● 1 turn", [b["text"] for b in buttons(menu)])
