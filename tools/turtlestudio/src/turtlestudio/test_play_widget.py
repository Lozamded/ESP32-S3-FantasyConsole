"""Pruebas de la pestana Jugar (play_widget.py) y de player.py: localizar turtleplayer, exportar
y lanzarlo, transmitir su salida a la consola, detenerlo. Usa un player falso (script) y, si
esta compilado, el turtleplayer real sin ventana (SDL_VIDEODRIVER=dummy).

    PYTHONPATH=src python3 src/turtlestudio/test_play_widget.py
"""

from __future__ import annotations

import os
import shutil
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from turtlestudio import player

_DEMO = Path(__file__).resolve().parents[2] / "exampleprojects" / "demo_platformer"


def _has_pyqt6() -> bool:
    try:
        import PyQt6  # noqa: F401

        return True
    except Exception:
        return False


def _write_script(path: Path, body: str) -> Path:
    path.write_text(f"#!{sys.executable}\n{body}", encoding="utf-8")
    path.chmod(0o755)
    return path


class PlayerLocatorTests(unittest.TestCase):
    def test_source_dir_is_repo_player(self) -> None:
        src = player.player_source_dir()
        self.assertIsNotNone(src)
        self.assertTrue((src / "CMakeLists.txt").is_file())
        self.assertEqual(src.name, "TurtlePlayerPC")

    def test_env_var_wins_and_missing_file_means_none(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            fake = Path(tmp) / "myplayer"
            fake.write_text("", encoding="utf-8")
            with mock.patch.dict(os.environ, {player.PLAYER_ENV_VAR: str(fake)}):
                self.assertEqual(player.find_player(), fake)
            with mock.patch.dict(os.environ, {player.PLAYER_ENV_VAR: str(Path(tmp) / "nope")}):
                self.assertIsNone(player.find_player())

    def test_build_commands_configure_then_build(self) -> None:
        cmds = player.player_build_commands()
        if cmds is None:
            self.skipTest("cmake not on PATH")
        self.assertEqual(len(cmds), 2)
        self.assertIn("-S", cmds[0])
        self.assertIn("--build", cmds[1])

    def test_player_command(self) -> None:
        cmd = player.player_command(Path("/x/turtleplayer"), Path("/tmp/pkg"), scale=3)
        self.assertEqual(cmd, ["/x/turtleplayer", "/tmp/pkg", "--scale", "3"])


@unittest.skipUnless(
    _has_pyqt6() and sys.platform != "win32" and (_DEMO / "turtlestudio.json").is_file(),
    "requires PyQt6 + POSIX + demo_platformer",
)
class PlayWidgetTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PyQt6.QtWidgets import QApplication

        cls.app = QApplication.instance() or QApplication([])

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.root = self.tmp / "demo"
        shutil.copytree(_DEMO, self.root, ignore=shutil.ignore_patterns("build"))

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _widget(self, player_path: Path):
        from turtlestudio.play_widget import PlayWidget

        self._env = mock.patch.dict(os.environ, {player.PLAYER_ENV_VAR: str(player_path)})
        self._env.start()
        self.addCleanup(self._env.stop)
        w = PlayWidget(self.root)
        self.addCleanup(w.shutdown)
        w.refresh()
        return w

    def _wait(self, cond, timeout: float = 15.0) -> None:
        deadline = time.monotonic() + timeout
        while not cond():
            self.assertLess(time.monotonic(), deadline, "timeout")
            self.app.processEvents()
            time.sleep(0.01)
        self.app.processEvents()

    def test_runs_exported_package_and_streams_output(self) -> None:
        fake = _write_script(
            self.tmp / "fakeplayer",
            "import sys, pathlib\n"
            "pkg = pathlib.Path(sys.argv[1])\n"
            "print('cart:', (pkg / 'main.turtlecart').is_file())\n"
            "print('title:', sys.argv[sys.argv.index('--title') + 1])\n"
            "print('scene:', [l for l in (pkg / 'main.turtlecart').read_text().splitlines()"
            " if l.startswith('INITIAL_SCENE:')][0])\n",
        )
        w = self._widget(fake)
        self.assertTrue(w.play_button.isEnabled())
        w.scene_combo.setCurrentText("intro")
        w.start()
        self._wait(lambda: w._game is None)
        text = w.console.toPlainText()
        self.assertIn("cart: True", text)
        self.assertIn("title: Demo Platformer", text)
        self.assertIn("scene: INITIAL_SCENE:intro", text)
        from turtlestudio.i18n import tr

        self.assertIn(tr("play.exited", code=0), text)
        self.assertFalse(w.stop_button.isEnabled())

    def test_stop_kills_running_game_and_restart_replaces_it(self) -> None:
        fake = _write_script(self.tmp / "slowplayer", "import time\nprint('up', flush=True)\ntime.sleep(60)\n")
        w = self._widget(fake)
        w.start()
        self._wait(lambda: "up" in w.console.toPlainText())
        first = w._game
        w.start()  # restart: the old process is stopped, a new one starts
        self.assertIsNot(w._game, first)
        self._wait(lambda: "up" in w.console.toPlainText())
        self.assertTrue(w.stop_button.isEnabled())
        w.stop()
        self.assertFalse(w.is_running())
        self.assertFalse(w.stop_button.isEnabled())

    def test_export_error_is_logged_and_nothing_runs(self) -> None:
        (self.root / "scripts" / "global.lua").unlink()
        fake = _write_script(self.tmp / "fakeplayer", "print('should not run')\n")
        w = self._widget(fake)
        w.start()
        self.assertIsNone(w._game)
        self.assertIn("global.lua", w.console.toPlainText())

    def test_missing_player_disables_play(self) -> None:
        w = self._widget(self.tmp / "does_not_exist")
        self.assertFalse(w.play_button.isEnabled())
        self.assertTrue(w.status_label.text())

    def test_build_player_button_runs_cmake(self) -> None:
        if player.player_build_commands() is None or player.find_player() is None:
            self.skipTest("needs cmake and an already-configured player build (fast no-op rebuild)")
        from turtlestudio.i18n import tr

        w = self._widget(player.find_player())
        w.build_player()
        self.assertTrue(w.is_building())
        self.assertFalse(w.play_button.isEnabled())
        self._wait(lambda: not w.is_building(), timeout=300)
        self.assertIn(tr("play.build_ok"), w.console.toPlainText())
        self.assertTrue(w.play_button.isEnabled())

    def test_real_turtleplayer_boots_demo(self) -> None:
        real = None
        build_dir = player.player_build_dir()
        if build_dir is not None:
            candidate = build_dir / player.player_binary_name()
            real = candidate if candidate.is_file() else None
        if real is None:
            self.skipTest("turtleplayer not built (firmware/TurtlePlayerPC/build)")
        wrapper = _write_script(
            self.tmp / "headless_player",
            "import os, sys\n"
            "os.environ['SDL_VIDEODRIVER'] = 'dummy'\n"
            f"os.execv({str(real)!r}, [{str(real)!r}, sys.argv[1], '--exit-after', '1500'])\n",
        )
        w = self._widget(wrapper)
        w.scene_combo.setCurrentText("intro")
        w.start()
        self._wait(lambda: w._game is None, timeout=30)
        text = w.console.toPlainText()
        self.assertIn("Hola desde TurtleStudio", text)
        self.assertIn('runtime escena "intro"', text)


if __name__ == "__main__":
    unittest.main()
