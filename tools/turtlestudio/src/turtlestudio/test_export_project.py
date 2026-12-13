"""Pruebas de build.export_project_package (export sin GUI: pestana Exportar, CLI `project
export` y player de PC) sobre una COPIA temporal de demo_platformer.

    PYTHONPATH=src python3 src/turtlestudio/test_export_project.py
"""

from __future__ import annotations

import json
import os
import shutil
import tempfile
import unittest
from pathlib import Path

from turtlestudio.build import ProjectExportError, export_project_package

_DEMO = Path(__file__).resolve().parents[2] / "exampleprojects" / "demo_platformer"


def _cart_header(package_dir: Path, key: str) -> str | None:
    for line in (package_dir / "main.turtlecart").read_text(encoding="utf-8").splitlines():
        if line.startswith(key):
            return line[len(key):].strip()
    return None


@unittest.skipUnless((_DEMO / "turtlestudio.json").is_file(), "demo_platformer missing")
class ExportProjectPackageTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.root = self.tmp / "demo"
        shutil.copytree(_DEMO, self.root, ignore=shutil.ignore_patterns("build"))
        self.out = self.tmp / "sd"

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _manifest(self) -> dict:
        return json.loads((self.root / "turtlestudio.json").read_text(encoding="utf-8"))

    def _write_manifest(self, data: dict) -> None:
        (self.root / "turtlestudio.json").write_text(json.dumps(data, indent=2), encoding="utf-8")

    def test_export_writes_verified_package(self) -> None:
        result = export_project_package(self.root, self.out, initial_scene="intro")
        self.assertEqual(result.verify_errors, ())
        self.assertEqual(result.initial_scene, "intro")
        self.assertEqual(result.package.package_dir.resolve(), self.out.resolve())
        self.assertEqual(_cart_header(self.out, "INITIAL_SCENE:"), "intro")
        self.assertTrue((self.out / "studio" / "project_bundle.json").is_file())
        self.assertTrue(any("Verificacion: OK" in line for line in result.log_lines()))

    def test_default_scene_is_active_scene_then_first(self) -> None:
        data = self._manifest()
        data["active_scene"] = "game_over"
        self._write_manifest(data)
        self.assertEqual(export_project_package(self.root, self.out).initial_scene, "game_over")
        data["active_scene"] = "deleted_scene"
        self._write_manifest(data)
        first = data["scenes"][0]["id"]
        self.assertEqual(export_project_package(self.root, self.out).initial_scene, first)

    def test_default_output_is_project_build_dir(self) -> None:
        result = export_project_package(self.root)
        self.assertEqual(result.package.package_dir.resolve(), (self.root / "build").resolve())

    def test_manifest_global_vars_injected_into_entry(self) -> None:
        data = self._manifest()
        data["global_vars"] = [{"name": "probe_var", "type": "int", "is_array": False, "default": "7"}]
        self._write_manifest(data)
        export_project_package(self.root, self.out)
        self.assertIn("probe_var = 7", (self.out / "main.turtlecart").read_text(encoding="utf-8"))

    def test_clean_flag(self) -> None:
        self.out.mkdir()
        stray = self.out / "stale.txt"
        stray.write_text("old", encoding="utf-8")
        export_project_package(self.root, self.out, clean=False)
        self.assertTrue(stray.exists())
        export_project_package(self.root, self.out)
        self.assertFalse(stray.exists())

    def test_errors_carry_string_keys(self) -> None:
        with self.assertRaises(ProjectExportError) as cm:
            export_project_package(self.root, self.out, initial_scene="nope")
        self.assertEqual(cm.exception.key, "build.unknown_scene_msg")
        self.assertEqual(cm.exception.params, {"scene": "nope"})

        with self.assertRaises(ProjectExportError) as cm:
            export_project_package(self.tmp / "not_a_project", self.out)
        self.assertEqual(cm.exception.key, "build.no_project_msg")

        data = self._manifest()
        data["entry"] = "scripts/missing.lua"
        self._write_manifest(data)
        with self.assertRaises(ProjectExportError) as cm:
            export_project_package(self.root, self.out)
        self.assertEqual(cm.exception.key, "build.entry_missing_msg")

        data["entry"] = "scripts/global.lua"
        data["scenes"] = []
        self._write_manifest(data)
        with self.assertRaises(ProjectExportError) as cm:
            export_project_package(self.root, self.out)
        self.assertEqual(cm.exception.key, "build.no_scenes_msg")


def _has_pyqt6() -> bool:
    try:
        import PyQt6  # noqa: F401

        return True
    except Exception:
        return False


@unittest.skipUnless(_has_pyqt6() and (_DEMO / "turtlestudio.json").is_file(), "requires PyQt6 + demo_platformer")
class ExportTabTests(unittest.TestCase):
    """La pestana Exportar delega en export_project_package (mismo paquete que el CLI)."""

    def test_export_button_writes_same_package_as_headless(self) -> None:
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PyQt6.QtWidgets import QApplication

        from turtlestudio.build_dialog import BuildDialogWidget

        _app = QApplication.instance() or QApplication([])
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "demo"
            shutil.copytree(_DEMO, root, ignore=shutil.ignore_patterns("build"))
            w = BuildDialogWidget(root)
            w.refresh()
            w.combo_scene.setCurrentText("intro")
            w.edit_output.setText(str(Path(tmp) / "gui_sd"))
            w._action_export()
            self.assertIn("OK", w.log.toPlainText().splitlines()[-1])

            export_project_package(root, Path(tmp) / "cli_sd", initial_scene="intro")
            for f in sorted((Path(tmp) / "cli_sd").rglob("*")):
                if f.is_file():
                    other = Path(tmp) / "gui_sd" / f.relative_to(Path(tmp) / "cli_sd")
                    self.assertEqual(other.read_bytes(), f.read_bytes(), str(f))


if __name__ == "__main__":
    unittest.main()
