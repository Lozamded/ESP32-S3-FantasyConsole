"""Pruebas del modelo de dialogos (spec/dialogue-v0.md), de translations_data y
smoke del editor (requiere PyQt6; se saltea si no esta, igual que test_gui_layer_editor.py).

    PYTHONPATH=src python3 src/turtlestudio/test_dialogues.py
"""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path

from turtlestudio.dialogues import (
    Action,
    Dialogue,
    DialogueLine,
    DialogueOption,
    dialogue_from_json,
    dialogue_to_json,
    load_dialogue,
    parse_text_key,
    save_dialogue,
    validate_dialogue,
)
from turtlestudio.translations_data import (
    all_keys,
    all_languages,
    apply_key_values,
    dialogue_translation_target,
    find_key,
)


class DialogueModelTests(unittest.TestCase):
    def test_parse_text_key_forms(self) -> None:
        self.assertEqual(parse_text_key("[t[r1_d1]]"), "r1_d1")
        self.assertEqual(parse_text_key("[T[r1_d1]]"), "r1_d1")
        self.assertEqual(parse_text_key("[<[r1_d1]>]"), "r1_d1")
        self.assertEqual(parse_text_key(" [t[a]] "), "a")
        self.assertEqual(parse_text_key("hola [t[a]]"), "")
        self.assertEqual(parse_text_key("literal"), "")

    def test_round_trip(self) -> None:
        d = Dialogue([
            DialogueLine("Robot1", "[t[r1_d1]]", icon="robot_icon", id="start"),
            DialogueLine("mt", "", options=[
                DialogueOption("[t[textyes]]", Action("jumpdialog", {"id": "start"})),
                DialogueOption("No"),
            ], action=Action("var_set", {"var": "seen", "value": True})),
        ])
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "dialogues" / "x.json"
            save_dialogue(d, path)
            self.assertEqual(load_dialogue(path), d)

    def test_legacy_keys_normalized_on_load(self) -> None:
        d = dialogue_from_json({"lines": [
            {"speaker": "a", "text": "[<[k1]>]"},
            {"speaker": "a", "text": "", "options": [{"text": "[T[k2]]"}]},
        ]})
        self.assertEqual(d.lines[0].text, "[t[k1]]")
        self.assertEqual(d.lines[1].options[0].text, "[t[k2]]")

    def test_action_flag_rules(self) -> None:
        d = dialogue_from_json({"lines": [
            {"text": "a", "type": "var_set", "action_content": {"var": "v", "value": 1}},  # sin "action"
            {"text": "b", "action": False, "type": "var_set", "action_content": {}},
            {"text": "c"},
        ]})
        self.assertEqual(d.lines[0].action, Action("var_set", {"var": "v", "value": 1}))
        self.assertIsNone(d.lines[1].action)
        self.assertIsNone(d.lines[2].action)
        # Al guardar, el sobre queda explicito.
        self.assertTrue(dialogue_to_json(d)["lines"][0]["action"])

    def test_validate(self) -> None:
        d = Dialogue([
            DialogueLine(id="a"),
            DialogueLine(id="a"),
            DialogueLine(action=Action("jumpdialog", {"id": "missing"})),
            DialogueLine(action=Action("var_set", {"var": "x" * 40, "value": "chips"})),
            DialogueLine(action=Action("var_compare_number", {
                "var": "hp", "cases": [{"op": "<", "threshold": 1, "action": {
                    "action": True, "type": "jumpdialog", "action_content": {"id": "nope"}}}],
                "default": {"action": False},
            })),
            DialogueLine(action=Action("var_set", {"var": "ok", "value": True})),
        ])
        w = "\n".join(validate_dialogue(d))
        self.assertIn("duplicate id 'a'", w)
        self.assertIn("'missing' not found", w)
        self.assertIn("longer than 31", w)
        self.assertIn("'chips'", w)
        self.assertIn("'nope' not found", w)
        self.assertNotIn("line 6", w)


class TranslationsDataTests(unittest.TestCase):
    def test_find_apply_and_target(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            csv_path = root / "translations" / "translations_0.csv"
            csv_path.parent.mkdir()
            csv_path.write_text('key,en,es\nhello,"Hi, you",Hola\n', encoding="utf-8")

            loc = find_key(root, "hello")
            self.assertIsNotNone(loc)
            self.assertEqual(loc.values, {"en": "Hi, you", "es": "Hola"})
            self.assertEqual(all_languages(root), ["en", "es"])

            target = dialogue_translation_target(root, "robot1")
            self.assertEqual(target.name, "robot1.csv")
            apply_key_values(target, {("r1_d1", "es"): "Hola, bienvenido", ("r1_d1", "en"): "Hello"})
            self.assertEqual(all_keys(root), ["hello", "r1_d1"])
            self.assertEqual(find_key(root, "r1_d1").values["es"], "Hola, bienvenido")

            apply_key_values(csv_path, {("hello", "es"): "Buenas"})
            self.assertEqual(find_key(root, "hello").values, {"en": "Hi, you", "es": "Buenas"})


def _has_pyqt6() -> bool:
    try:
        import PyQt6  # noqa: F401

        return True
    except Exception:
        return False


_app = None


def _ensure_qapp():
    global _app
    if _app is not None:
        return _app
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PyQt6.QtWidgets import QApplication

    _app = QApplication.instance() or QApplication([])
    return _app


@unittest.skipUnless(_has_pyqt6(), "requires PyQt6 for the editor widget")
class DialogueEditorSmokeTests(unittest.TestCase):
    def setUp(self) -> None:
        _ensure_qapp()
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        (self.root / "turtlestudio.json").write_text("{}", encoding="utf-8")
        (self.root / "translations").mkdir()
        (self.root / "translations" / "t.csv").write_text("key,en,es\nk1,One,Uno\n", encoding="utf-8")
        self.path = self.root / "dialogues" / "robot1.json"
        self.path.parent.mkdir()
        self.path.write_text(json.dumps({"lines": [
            {"speaker": "Robot1", "text": "[<[k1]>]"},
            {"speaker": "mt", "text": "", "options": [
                {"text": "Yes", "action": True, "type": "jumpdialog", "action_content": {"id": "end"}},
            ]},
            {"id": "end", "speaker": "Robot1", "text": "Bye",
             "type": "var_set", "action_content": {"var": "done", "value": True}},
        ]}), encoding="utf-8")

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_load_edit_undo_save(self) -> None:
        from turtlestudio.dialogue_editor import DialogueEditorWidget

        w = DialogueEditorWidget(Path("."))
        w.set_project_root(self.root)
        self.assertEqual(w.file_list.count(), 1)
        self.assertEqual(w.lines_list.count(), 3)
        # Linea 0: clave legacy resuelta contra el CSV.
        self.assertEqual(w.line_panel.field_text_key.currentText(), "k1")
        self.assertEqual(w.line_panel.field_text_content.toPlainText(), "One")
        self.assertFalse(w.warnings_label.isVisibleTo(w))

        w.lines_list.setCurrentRow(2)
        self.assertEqual(w.line_panel.action_editor.combo_type.currentText(), "var_set")
        w.line_panel.field_speaker.setText("Robot2")
        self.assertTrue(w.has_unsaved_changes())

        w._add_line()
        self.assertEqual(w.lines_list.count(), 4)
        w.undo()
        self.assertEqual(w.lines_list.count(), 3)
        self.assertEqual(w._dialogue.lines[2].speaker, "Robot2")
        w.undo()
        self.assertEqual(w._dialogue.lines[2].speaker, "Robot1")
        w.redo()

        w.save()
        saved = json.loads(self.path.read_text(encoding="utf-8"))
        self.assertEqual(saved["lines"][0]["text"], "[t[k1]]")
        self.assertEqual(saved["lines"][2]["speaker"], "Robot2")
        self.assertEqual(saved["lines"][2]["action"], True)
        self.assertEqual(saved["lines"][1]["options"][0]["action_content"], {"id": "end"})

    def test_new_key_creates_csv_row(self) -> None:
        from turtlestudio.dialogue_editor import DialogueEditorWidget

        w = DialogueEditorWidget(Path("."))
        w.set_project_root(self.root)
        w.lines_list.setCurrentRow(2)
        panel = w.line_panel
        panel.field_text_key.setCurrentText("bye_key")
        panel._commit_key_field()
        panel.field_text_content.setPlainText("Goodbye")
        w.flush_pending_translation_edits()
        loc = find_key(self.root, "bye_key")
        self.assertIsNotNone(loc)
        self.assertEqual(loc.path.name, "robot1.csv")
        self.assertEqual(loc.values.get("en"), "Goodbye")
        self.assertEqual(w._dialogue.lines[2].text, "[t[bye_key]]")


if __name__ == "__main__":
    unittest.main()
