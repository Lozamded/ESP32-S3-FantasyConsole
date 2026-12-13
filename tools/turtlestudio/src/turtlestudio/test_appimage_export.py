"""Pruebas del export AppImage (appimage_export.py) sobre una COPIA temporal de demo_platformer.

El runtime de AppImage se reemplaza por bytes conocidos: se comprueba la estructura (runtime +
squashfs) y el contenido del AppDir extrayendolo con unsquashfs, sin ejecutar ningun runtime.
Con el turtleplayer portable compilado, ademas corre el AppRun extraido sin ventana.

    PYTHONPATH=src python3 src/turtlestudio/test_appimage_export.py
"""

from __future__ import annotations

import os
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from turtlestudio import player
from turtlestudio.appimage_export import (
    DEFAULT_APPIMAGE_EXPORT_DIR_NAME,
    appimage_supported_here,
    default_icon_png,
    export_appimage,
)
from turtlestudio.build import ProjectExportError

_DEMO = Path(__file__).resolve().parents[2] / "exampleprojects" / "demo_platformer"
_FAKE_RUNTIME = b"\x7fELF-fake-runtime-for-tests" + b"\x00" * 64
_HAS_TOOLS = shutil.which("mksquashfs") is not None and shutil.which("unsquashfs") is not None


def _png_size(data: bytes) -> tuple[int, int]:
    assert data[:8] == b"\x89PNG\r\n\x1a\n" and data[12:16] == b"IHDR"
    return struct.unpack(">II", data[16:24])


class IconTests(unittest.TestCase):
    def test_default_icon_is_128px_png(self) -> None:
        self.assertEqual(_png_size(default_icon_png()), (128, 128))


@unittest.skipUnless(
    appimage_supported_here() and _HAS_TOOLS and (_DEMO / "turtlestudio.json").is_file(),
    "requires Linux x86_64, squashfs-tools and demo_platformer",
)
class AppImageExportTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.root = self.tmp / "demo"
        shutil.copytree(_DEMO, self.root, ignore=shutil.ignore_patterns("build*"))
        self.runtime = self.tmp / "runtime"
        self.runtime.write_bytes(_FAKE_RUNTIME)
        self.fake_player = self.tmp / "turtleplayer"
        self.fake_player.write_bytes(b"player-binary")

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _extract(self, appimage: Path) -> Path:
        data = appimage.read_bytes()
        self.assertTrue(data.startswith(_FAKE_RUNTIME))
        self.assertEqual(data[len(_FAKE_RUNTIME):len(_FAKE_RUNTIME) + 4], b"hsqs")
        dest = self.tmp / "extract"
        subprocess.run(
            ["unsquashfs", "-q", "-o", str(len(_FAKE_RUNTIME)), "-d", str(dest), str(appimage)],
            check=True, capture_output=True,
        )
        return dest

    def test_layout(self) -> None:
        result = export_appimage(
            self.root, self.tmp / "out", initial_scene="intro",
            player_path=self.fake_player, runtime_path=self.runtime,
        )
        self.assertEqual(result.appimage.name, "demoplat-x86_64.AppImage")
        self.assertTrue(os.access(result.appimage, os.X_OK))
        self.assertEqual(result.verify_errors, ())
        self.assertEqual(result.initial_scene, "intro")
        self.assertTrue(any("Export AppImage OK" in line for line in result.log_lines()))

        app = self._extract(result.appimage)
        self.assertTrue(os.access(app / "AppRun", os.X_OK))
        self.assertEqual((app / "usr" / "bin" / "turtleplayer").read_bytes(), b"player-binary")
        self.assertTrue(os.access(app / "usr" / "bin" / "turtleplayer", os.X_OK))
        game = app / "usr" / "share" / "turtlegame"
        self.assertTrue((game / "main.turtlecart").is_file())
        self.assertEqual((game / "title.txt").read_text(encoding="utf-8").strip(), "Demo Platformer")
        desktop = (app / "demoplat.desktop").read_text(encoding="utf-8")
        self.assertIn("Name=Demo Platformer", desktop)
        self.assertIn("Icon=demoplat", desktop)
        self.assertEqual(_png_size((app / "demoplat.png").read_bytes()), (128, 128))
        self.assertEqual(os.readlink(app / ".DirIcon"), "demoplat.png")

    def test_project_icon_and_default_output(self) -> None:
        icon = default_icon_png()[:16] + b"\x00\x00\x00\x40\x00\x00\x00\x40" + default_icon_png()[24:]
        (self.root / "icon.png").write_bytes(icon)
        result = export_appimage(self.root, player_path=self.fake_player, runtime_path=self.runtime)
        self.assertEqual(result.appimage.parent, (self.root / DEFAULT_APPIMAGE_EXPORT_DIR_NAME).resolve())
        self.assertIn("icon.png", result.icon_source)
        app = self._extract(result.appimage)
        self.assertEqual((app / "demoplat.png").read_bytes(), icon)

    def test_missing_pieces(self) -> None:
        with self.assertRaises(ProjectExportError) as cm:
            export_appimage(self.root, self.tmp / "o", player_path=self.tmp / "nope", runtime_path=self.runtime)
        self.assertEqual(cm.exception.key, "build.appimage_player_missing")
        with self.assertRaises(ProjectExportError) as cm:
            export_appimage(self.root, self.tmp / "o", player_path=self.fake_player, runtime_path=self.tmp / "nope")
        self.assertEqual(cm.exception.key, "build.appimage_runtime_missing")
        with mock.patch("turtlestudio.appimage_export.shutil.which", return_value=None):
            with self.assertRaises(ProjectExportError) as cm:
                export_appimage(self.root, self.tmp / "o", player_path=self.fake_player, runtime_path=self.runtime)
        self.assertEqual(cm.exception.key, "build.appimage_mksquashfs_missing")

    def test_cli_target_appimage(self) -> None:
        env = dict(
            os.environ,
            PYTHONPATH=str(Path(__file__).resolve().parents[1]),
            **{player.PORTABLE_PLAYER_ENV_VAR: str(self.fake_player),
               player.APPIMAGE_RUNTIME_ENV_VAR: str(self.runtime)},
        )
        proc = subprocess.run(
            [sys.executable, "-m", "turtlestudio", "project", "export", str(self.root),
             "-o", str(self.tmp / "cli"), "--target", "appimage"],
            env=env, capture_output=True, text=True, check=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertTrue((self.tmp / "cli" / "demoplat-x86_64.AppImage").is_file())

    @unittest.skipUnless(player.find_portable_player() is not None, "portable turtleplayer not built")
    def test_extracted_appimage_runs_the_game(self) -> None:
        result = export_appimage(
            self.root, self.tmp / "out", initial_scene="intro",
            player_path=player.find_portable_player(), runtime_path=self.runtime,
        )
        app = self._extract(result.appimage)
        proc = subprocess.run(
            [str(app / "AppRun"), "--hold", "START:2000:2200", "--exit-after", "4000"],
            cwd=self.tmp, env=dict(os.environ, SDL_VIDEODRIVER="dummy"),
            capture_output=True, text=True, timeout=30, check=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn('cambio de escena a "Lvl_1"', proc.stdout)


def _has_pyqt6() -> bool:
    try:
        import PyQt6  # noqa: F401

        return True
    except Exception:
        return False


@unittest.skipUnless(
    _has_pyqt6() and appimage_supported_here() and _HAS_TOOLS and (_DEMO / "turtlestudio.json").is_file(),
    "requires PyQt6, Linux x86_64, squashfs-tools and demo_platformer",
)
class ExportTabAppImageTests(unittest.TestCase):
    def test_appimage_target(self) -> None:
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PyQt6.QtWidgets import QApplication

        from turtlestudio.build_dialog import BuildDialogWidget

        _app = QApplication.instance() or QApplication([])
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "demo"
            shutil.copytree(_DEMO, root, ignore=shutil.ignore_patterns("build*"))
            runtime = Path(tmp) / "runtime"
            runtime.write_bytes(_FAKE_RUNTIME)
            fake = Path(tmp) / "turtleplayer"
            fake.write_bytes(b"x")
            with mock.patch.dict(os.environ, {player.PORTABLE_PLAYER_ENV_VAR: str(fake),
                                              player.APPIMAGE_RUNTIME_ENV_VAR: str(runtime)}):
                w = BuildDialogWidget(root)
                w.refresh()
                w.combo_target.setCurrentIndex(w.combo_target.findData("appimage"))
                self.assertEqual(Path(w.edit_output.text()), root / DEFAULT_APPIMAGE_EXPORT_DIR_NAME)
                w._action_export()
                self.assertTrue((root / DEFAULT_APPIMAGE_EXPORT_DIR_NAME / "demoplat-x86_64.AppImage").is_file())
                self.assertIn("demoplat-x86_64.AppImage", w.log.toPlainText())
                # switching to PC swaps the default folder (it was AppImage's default)
                w.combo_target.setCurrentIndex(w.combo_target.findData("pc"))
                self.assertEqual(Path(w.edit_output.text()).name, "build_pc")


if __name__ == "__main__":
    unittest.main()
