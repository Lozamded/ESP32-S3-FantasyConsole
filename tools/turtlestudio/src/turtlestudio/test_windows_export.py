"""Pruebas del export a Windows (pc_export.export_windows_package): carpeta <juego>/ con el .exe
+ game/ + README (CRLF) y un .zip para compartir, desde cualquier sistema. Con wine y el
turtleplayer.exe de portable/build_windows.sh, corre el .exe exportado sin argumentos.

    PYTHONPATH=src python3 src/turtlestudio/test_windows_export.py
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

from turtlestudio import player
from turtlestudio.build import ProjectExportError
from turtlestudio.pc_export import DEFAULT_WINDOWS_EXPORT_DIR_NAME, export_windows_package

_DEMO = Path(__file__).resolve().parents[2] / "exampleprojects" / "demo_platformer"


def _real_windows_player() -> Path | None:
    src = player.player_source_dir()
    p = src / player.WINDOWS_BUILD_DIR_NAME / "turtleplayer.exe" if src is not None else None
    return p if p is not None and p.is_file() else None


@unittest.skipUnless((_DEMO / "turtlestudio.json").is_file(), "demo_platformer missing")
class WindowsExportTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.root = self.tmp / "demo"
        shutil.copytree(_DEMO, self.root, ignore=shutil.ignore_patterns("build*"))
        self.exe_dir = self.tmp / "mingw"
        self.exe_dir.mkdir()
        self.fake_exe = self.exe_dir / "turtleplayer.exe"
        self.fake_exe.write_bytes(b"MZ fake exe")

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_folder_and_zip(self) -> None:
        result = export_windows_package(self.root, self.tmp / "win", initial_scene="intro", player_path=self.fake_exe)
        folder = self.tmp / "win" / "demoplat"
        self.assertEqual(result.output_dir, folder.resolve())
        self.assertEqual(result.target_os, "windows")
        self.assertTrue(result.portable)
        self.assertEqual(result.executable.name, "demoplat.exe")
        self.assertEqual(result.game.verify_errors, ())
        readme = (folder / "README.txt").read_bytes()
        self.assertIn(b"\r\n", readme)
        self.assertIn(b"No hace falta instalar nada (Windows", readme)
        self.assertEqual(result.archive, (self.tmp / "win" / "demoplat-windows.zip").resolve())
        with zipfile.ZipFile(result.archive) as zf:
            names = set(zf.namelist())
            self.assertIn("demoplat/demoplat.exe", names)
            self.assertIn("demoplat/README.txt", names)
            self.assertIn("demoplat/game/main.turtlecart", names)
            self.assertIn("demoplat/game/title.txt", names)
            self.assertEqual(zf.read("demoplat/demoplat.exe"), b"MZ fake exe")

    def test_native_build_dlls_travel_with_exe(self) -> None:
        (self.exe_dir / "SDL2.dll").write_bytes(b"dll")
        result = export_windows_package(self.root, self.tmp / "win", player_path=self.fake_exe)
        self.assertFalse(result.portable)
        self.assertTrue((result.output_dir / "SDL2.dll").is_file())
        self.assertIn("SDL2.dll", (result.output_dir / "README.txt").read_text(encoding="utf-8"))
        with zipfile.ZipFile(result.archive) as zf:
            self.assertIn("demoplat/SDL2.dll", zf.namelist())

    def test_default_output_and_missing_player(self) -> None:
        result = export_windows_package(self.root, player_path=self.fake_exe)
        self.assertEqual(result.archive.parent, (self.root / DEFAULT_WINDOWS_EXPORT_DIR_NAME).resolve())
        with mock.patch.dict(os.environ, {player.WINDOWS_PLAYER_ENV_VAR: str(self.tmp / "nope.exe")}):
            with self.assertRaises(ProjectExportError) as cm:
                export_windows_package(self.root, self.tmp / "x")
        self.assertEqual(cm.exception.key, "build.windows_player_missing")

    def test_cli_target_windows(self) -> None:
        env = dict(os.environ, PYTHONPATH=str(Path(__file__).resolve().parents[1]),
                   **{player.WINDOWS_PLAYER_ENV_VAR: str(self.fake_exe)})
        proc = subprocess.run(
            [sys.executable, "-m", "turtlestudio", "project", "export", str(self.root),
             "-o", str(self.tmp / "cli"), "--target", "windows"],
            env=env, capture_output=True, text=True, check=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertTrue((self.tmp / "cli" / "demoplat-windows.zip").is_file())

    @unittest.skipUnless(
        _real_windows_player() is not None and shutil.which("wine") is not None and sys.platform != "win32",
        "needs wine + firmware/TurtlePlayerPC/build-windows/turtleplayer.exe",
    )
    def test_exported_exe_runs_under_wine(self) -> None:
        result = export_windows_package(self.root, self.tmp / "win", initial_scene="intro",
                                        player_path=_real_windows_player())
        env = dict(os.environ, SDL_VIDEODRIVER="dummy", WINEDEBUG="-all",
                   WINEPREFIX=str(self.tmp / "wineprefix"))
        proc = subprocess.run(
            ["wine", str(result.executable), "--exit-after", "2500"],
            cwd=self.tmp, env=env, capture_output=True, text=True, timeout=180, check=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stdout[-2000:] + proc.stderr[-2000:])
        self.assertIn('runtime escena "intro"', proc.stdout)


def _has_pyqt6() -> bool:
    try:
        import PyQt6  # noqa: F401

        return True
    except Exception:
        return False


@unittest.skipUnless(_has_pyqt6() and sys.platform != "win32" and (_DEMO / "turtlestudio.json").is_file(),
                     "requires PyQt6 + non-Windows host + demo_platformer")
class ExportTabWindowsTests(unittest.TestCase):
    def test_windows_target(self) -> None:
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PyQt6.QtWidgets import QApplication

        from turtlestudio.build_dialog import BuildDialogWidget

        _app = QApplication.instance() or QApplication([])
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "demo"
            shutil.copytree(_DEMO, root, ignore=shutil.ignore_patterns("build*"))
            exe = Path(tmp) / "turtleplayer.exe"
            exe.write_bytes(b"MZ")
            with mock.patch.dict(os.environ, {player.WINDOWS_PLAYER_ENV_VAR: str(exe)}):
                w = BuildDialogWidget(root)
                w.refresh()
                w.combo_target.setCurrentIndex(w.combo_target.findData("windows"))
                self.assertEqual(Path(w.edit_output.text()), root / DEFAULT_WINDOWS_EXPORT_DIR_NAME)
                w._action_export()
                self.assertTrue((root / DEFAULT_WINDOWS_EXPORT_DIR_NAME / "demoplat-windows.zip").is_file())
                self.assertIn("demoplat-windows.zip", w.log.toPlainText())


if __name__ == "__main__":
    unittest.main()
