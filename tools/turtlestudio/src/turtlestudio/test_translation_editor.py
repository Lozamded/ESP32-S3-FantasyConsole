"""Pruebas de las validaciones de traducciones y smoke del editor de traducciones
(requiere PyQt6; se saltea si no esta).

    PYTHONPATH=src python3 src/turtlestudio/test_translation_editor.py
"""

from __future__ import annotations

import os
import shutil
import tempfile
import unittest
from pathlib import Path

from turtlestudio.translations_data import (
    TRANSLATION_MAX_BYTES,
    cell_issues,
    project_font_charset,
    read_table,
    write_table,
)

_DEMO_FONT = Path(__file__).resolve().parents[2] / "exampleprojects" / "demo_platformer" / "objects" / "Fonts" / "default.json"


class TranslationChecksTests(unittest.TestCase):
    def test_cell_issues(self) -> None:
        charset = set("abcdefghijklmnopqrstuvwxyz á")
        self.assertEqual(cell_issues("hola más", charset), [])
        self.assertIn("'€'", cell_issues("hola €", charset)[0])
        self.assertTrue(cell_issues("a" * (TRANSLATION_MAX_BYTES + 1), None))
        # Accents count as 2 bytes.
        self.assertTrue(cell_issues("á" * 32, None))
        self.assertEqual(cell_issues("a" * TRANSLATION_MAX_BYTES, None), [])

    def test_table_round_trip(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "translations" / "t.csv"
            write_table(path, ["en", "es"], [["k1", "Hi, you", "Hola"], ["k2", "", "Dos"]])
            self.assertEqual(read_table(path), (["en", "es"], [["k1", "Hi, you", "Hola"], ["k2", "", "Dos"]]))
            path.write_text("key,en,es\nshort,A\n\n,orphan,x\n", encoding="utf-8")
            self.assertEqual(read_table(path), (["en", "es"], [["short", "A", ""]]))

    @unittest.skipUnless(_DEMO_FONT.is_file(), "demo font missing")
    def test_project_font_charset(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.assertIsNone(project_font_charset(root))
            (root / "objects" / "Fonts").mkdir(parents=True)
            shutil.copy(_DEMO_FONT, root / "objects" / "Fonts" / "default.json")
            chars = project_font_charset(root)
            self.assertIn("ñ", chars)
            self.assertNotIn("€", chars)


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
class TranslationEditorSmokeTests(unittest.TestCase):
    def setUp(self) -> None:
        _ensure_qapp()
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        (self.root / "turtlestudio.json").write_text("{}", encoding="utf-8")
        self.a = self.root / "translations" / "a.csv"
        write_table(self.a, ["en", "es"], [["hello", "Hello", "Hola"], ["bye", "Bye", ""]])
        write_table(self.root / "translations" / "b.csv", ["en"], [["hello", "Hi"]])

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _widget(self):
        from turtlestudio.translation_editor import TranslationEditorWidget

        w = TranslationEditorWidget(Path("."))
        w.set_project_root(self.root)
        return w

    def test_load_flags_and_summary(self) -> None:
        w = self._widget()
        self.assertEqual(w.file_list.count(), 2)
        self.assertEqual(w.table.rowCount(), 2)
        self.assertEqual(w.table.columnCount(), 3)
        self.assertFalse(w.has_unsaved_changes())
        # "hello" is also defined in b.csv; "bye" has an empty es cell.
        self.assertIn("b.csv", w.table.item(0, 0).toolTip())
        text = w.issues_label.text()
        self.assertIn("1 duplicate key", text)
        self.assertIn("1 empty translation", text)

    def test_edit_language_undo_save(self) -> None:
        w = self._widget()
        w.table.item(1, 2).setText("Adiós")
        self.assertTrue(w.has_unsaved_changes())
        self.assertNotIn("empty", w.issues_label.text())

        w._add_row()
        self.assertEqual(w.table.item(2, 0).text(), "new_key")
        w.undo()
        self.assertEqual(w.table.rowCount(), 2)

        languages, rows = w._state()
        w._set_state(([*languages, "fr"], [[*r, ""] for r in rows]))
        w._mark_edited()
        self.assertEqual(w.table.columnCount(), 4)
        w.undo()
        self.assertEqual(w.table.columnCount(), 3)

        w.filter_edit.setText("adi")
        self.assertTrue(w.table.isRowHidden(0))
        self.assertFalse(w.table.isRowHidden(1))
        w.filter_edit.clear()

        w.save()
        self.assertFalse(w.has_unsaved_changes())
        self.assertEqual(read_table(self.a), (["en", "es"], [["hello", "Hello", "Hola"], ["bye", "Bye", "Adiós"]]))

    def test_refresh_reloads_external_edit_when_clean(self) -> None:
        w = self._widget()
        write_table(self.a, ["en", "es"], [["hello", "Hello", "Buenas"]])
        w.refresh()
        self.assertEqual(w.table.rowCount(), 1)
        self.assertEqual(w.table.item(0, 2).text(), "Buenas")


if __name__ == "__main__":
    unittest.main()
