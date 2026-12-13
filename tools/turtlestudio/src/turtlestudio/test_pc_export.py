"""Pruebas del export a PC (pc_export.py): carpeta = player renombrado + game/ (paquete SD) +
README, sobre una COPIA temporal de demo_platformer. Con el turtleplayer real compilado, corre
el ejecutable exportado sin argumentos (como un doble clic) y sin ventana.

    PYTHONPATH=src python3 src/turtlestudio/test_pc_export.py
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from turtlestudio import player
from turtlestudio.build import ProjectExportError
from turtlestudio.pc_export import (
    DEFAULT_PC_EXPORT_DIR_NAME,
    PC_GAME_DIR_NAME,
    export_pc_package,
    pc_executable_stem,
)

_DEMO = Path(__file__).resolve().parents[2] / "exampleprojects" / "demo_platformer"


def _real_player() -> Path | None:
    build_dir = player.player_build_dir()
    if build_dir is None:
        return None
    p = build_dir / player.player_binary_name()
    return p if p.is_file() else None


class ExecutableNameTests(unittest.TestCase):
    def test_prefers_short_name_and_sanitizes(self) -> None:
        self.assertEqual(pc_executable_stem({"short_name": "demoplat", "name": "Demo"}), "demoplat")
        self.assertEqual(pc_executable_stem({"name": "Mecha Turtle: Ep. 1!"}), "Mecha_Turtle_Ep_1")
        self.assertEqual(pc_executable_stem({"short_name": "  ", "name": "***"}), "game")
        self.assertEqual(pc_executable_stem({}), "game")


@unittest.skipUnless((_DEMO / "turtlestudio.json").is_file(), "demo_platformer missing")
class PcExportTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.root = self.tmp / "demo"
        shutil.copytree(_DEMO, self.root, ignore=shutil.ignore_patterns("build", "build_pc"))
        self.fake_player = self.tmp / ("fakeplayer" + (".exe" if sys.platform == "win32" else ""))
        self.fake_player.write_bytes(b"not really a binary")

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_layout(self) -> None:
        out = self.tmp / "pc"
        result = export_pc_package(self.root, out, initial_scene="intro", player_path=self.fake_player)
        self.assertEqual(result.game.verify_errors, ())
        self.assertEqual(result.output_dir, out.resolve())
        self.assertEqual(result.executable.name, "demoplat" + self.fake_player.suffix)
        self.assertEqual(result.executable.read_bytes(), b"not really a binary")
        if sys.platform != "win32":
            self.assertTrue(os.access(result.executable, os.X_OK))
        game = out / PC_GAME_DIR_NAME
        self.assertTrue((game / "main.turtlecart").is_file())
        self.assertTrue((game / "studio" / "project_bundle.json").is_file())
        self.assertEqual((game / "title.txt").read_text(encoding="utf-8").strip(), "Demo Platformer")
        self.assertIn("demoplat", (out / "README.txt").read_text(encoding="utf-8"))
        self.assertTrue(any("Export a PC OK" in line for line in result.log_lines()))

    def test_default_output_and_clean(self) -> None:
        stale = self.root / DEFAULT_PC_EXPORT_DIR_NAME / "stale.txt"
        stale.parent.mkdir()
        stale.write_text("old", encoding="utf-8")
        result = export_pc_package(self.root, player_path=self.fake_player)
        self.assertEqual(result.output_dir, (self.root / DEFAULT_PC_EXPORT_DIR_NAME).resolve())
        self.assertFalse(stale.exists())

    @unittest.skipUnless(sys.platform.startswith("linux"), "portable player is Linux-only")
    def test_prefers_portable_player_on_linux(self) -> None:
        from unittest import mock

        portable = self.tmp / "portable_player"
        portable.write_bytes(b"portable")
        with mock.patch.dict(os.environ, {player.PORTABLE_PLAYER_ENV_VAR: str(portable),
                                          player.PLAYER_ENV_VAR: str(self.fake_player)}):
            result = export_pc_package(self.root, self.tmp / "pc")
        self.assertTrue(result.portable)
        self.assertEqual(result.executable.read_bytes(), b"portable")
        self.assertIn("No hace falta instalar nada", (self.tmp / "pc" / "README.txt").read_text(encoding="utf-8"))
        with mock.patch.dict(os.environ, {player.PORTABLE_PLAYER_ENV_VAR: str(self.tmp / "nope"),
                                          player.PLAYER_ENV_VAR: str(self.fake_player)}):
            result = export_pc_package(self.root, self.tmp / "pc")
        self.assertFalse(result.portable)
        self.assertIn("SDL2", (self.tmp / "pc" / "README.txt").read_text(encoding="utf-8"))

    def test_missing_player(self) -> None:
        with self.assertRaises(ProjectExportError) as cm:
            export_pc_package(self.root, self.tmp / "pc", player_path=self.tmp / "nope")
        self.assertEqual(cm.exception.key, "build.pc_player_missing")

    def test_cli_target_pc(self) -> None:
        env = dict(os.environ, PYTHONPATH=str(Path(__file__).resolve().parents[1]),
                   **{player.PLAYER_ENV_VAR: str(self.fake_player)})
        out = self.tmp / "cli_pc"
        proc = subprocess.run(
            [sys.executable, "-m", "turtlestudio", "project", "export", str(self.root),
             "-o", str(out), "--target", "pc"],
            env=env, capture_output=True, text=True, check=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertTrue((out / ("demoplat" + self.fake_player.suffix)).is_file())
        self.assertTrue((out / PC_GAME_DIR_NAME / "main.turtlecart").is_file())

    @unittest.skipUnless(_real_player() is not None, "turtleplayer not built (firmware/TurtlePlayerPC/build)")
    def test_exported_game_runs_without_arguments(self) -> None:
        result = export_pc_package(self.root, self.tmp / "pc", initial_scene="intro", player_path=_real_player())
        proc = subprocess.run(
            [str(result.executable), "--exit-after", "1500"],
            cwd=self.tmp,  # not the export folder: game/ must be found next to the executable
            env=dict(os.environ, SDL_VIDEODRIVER="dummy"),
            capture_output=True, text=True, timeout=30, check=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn('runtime escena "intro"', proc.stdout)


def _has_pyqt6() -> bool:
    try:
        import PyQt6  # noqa: F401

        return True
    except Exception:
        return False


@unittest.skipUnless(_has_pyqt6() and (_DEMO / "turtlestudio.json").is_file(), "requires PyQt6 + demo_platformer")
class ExportTabTargetTests(unittest.TestCase):
    def test_pc_target_swaps_default_output_and_exports(self) -> None:
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PyQt6.QtWidgets import QApplication

        from turtlestudio.build_dialog import BuildDialogWidget

        _app = QApplication.instance() or QApplication([])
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "demo"
            shutil.copytree(_DEMO, root, ignore=shutil.ignore_patterns("build", "build_pc"))
            fake = Path(tmp) / "fakeplayer"
            fake.write_bytes(b"x")
            os.environ[player.PLAYER_ENV_VAR] = str(fake)
            try:
                w = BuildDialogWidget(root)
                w.refresh()
                self.assertEqual(Path(w.edit_output.text()), root / "build")
                w.combo_target.setCurrentIndex(w.combo_target.findData("pc"))
                self.assertEqual(Path(w.edit_output.text()), root / DEFAULT_PC_EXPORT_DIR_NAME)
                w._action_export()
                self.assertTrue((root / DEFAULT_PC_EXPORT_DIR_NAME / "demoplat").is_file())
                # a custom folder is kept when switching back
                w.edit_output.setText(str(Path(tmp) / "custom"))
                w.combo_target.setCurrentIndex(w.combo_target.findData("sd"))
                self.assertEqual(Path(w.edit_output.text()), Path(tmp) / "custom")
            finally:
                del os.environ[player.PLAYER_ENV_VAR]


if __name__ == "__main__":
    unittest.main()
