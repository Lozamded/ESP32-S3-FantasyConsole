"""Pruebas del export con el juego embebido en el ejecutable (pc_export, embed=True): formato
TURTLPAK al final del binario, sin game/, y el player real (Linux nativo / .exe bajo wine)
arrancando el juego desde si mismo sin argumentos.

    PYTHONPATH=src python3 src/turtlestudio/test_embed_export.py
"""

from __future__ import annotations

import os
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

from turtlestudio import player
from turtlestudio.build import ProjectExportError
from turtlestudio.pc_export import (
    EMBED_MAGIC,
    EMBED_SUPPORT_MARKER,
    PC_GAME_DIR_NAME,
    export_pc_package,
    export_windows_package,
)

_DEMO = Path(__file__).resolve().parents[2] / "exampleprojects" / "demo_platformer"
_FAKE_PLAYER = b"\x7fELF fake player " + EMBED_SUPPORT_MARKER + b" end"


def _read_pak(exe: Path) -> dict[str, bytes]:
    """Lector de referencia del formato (el mismo que host_platform.cpp)."""
    blob = exe.read_bytes()
    data_start, index_start, count, version = struct.unpack_from("<QQII", blob, len(blob) - 32)
    assert blob[-8:] == EMBED_MAGIC and version == 1
    files: dict[str, bytes] = {}
    pos = index_start
    for _ in range(count):
        (n,) = struct.unpack_from("<I", blob, pos)
        path = blob[pos + 4 : pos + 4 + n].decode("utf-8")
        offset, size = struct.unpack_from("<QQ", blob, pos + 4 + n)
        pos += 4 + n + 16
        files[path] = blob[data_start + offset : data_start + offset + size]
    assert pos == len(blob) - 32
    return files


def _real_linux_player() -> Path | None:
    p = player.find_portable_player() or player.find_player()
    return p if p is not None and sys.platform.startswith("linux") and EMBED_SUPPORT_MARKER in p.read_bytes() else None


def _real_windows_player() -> Path | None:
    src = player.player_source_dir()
    p = src / player.WINDOWS_BUILD_DIR_NAME / "turtleplayer.exe" if src is not None else None
    return p if p is not None and p.is_file() and EMBED_SUPPORT_MARKER in p.read_bytes() else None


@unittest.skipUnless((_DEMO / "turtlestudio.json").is_file(), "demo_platformer missing")
class EmbedExportTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.root = self.tmp / "demo"
        shutil.copytree(_DEMO, self.root, ignore=shutil.ignore_patterns("build*"))
        self.fake = self.tmp / "turtleplayer"
        self.fake.write_bytes(_FAKE_PLAYER)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_layout_and_format(self) -> None:
        r = export_pc_package(self.root, self.tmp / "pc", initial_scene="intro", player_path=self.fake, embed=True)
        self.assertTrue(r.embedded)
        self.assertFalse((r.output_dir / PC_GAME_DIR_NAME).exists())
        self.assertEqual(sorted(p.name for p in r.output_dir.iterdir()), ["README.txt", "demoplat"])
        self.assertTrue(r.executable.read_bytes().startswith(_FAKE_PLAYER))
        files = _read_pak(r.executable)
        self.assertIn("main.turtlecart", files)
        self.assertIn("studio/project_bundle.json", files)
        self.assertEqual(files["title.txt"].decode().strip(), "Demo Platformer")
        self.assertTrue(files["main.turtlecart"].startswith(b"TURTLECART:0"))
        self.assertIn("dentro del ejecutable", (r.output_dir / "README.txt").read_text(encoding="utf-8"))
        self.assertIn("juego embebido", "\n".join(r.log_lines()))
        self.assertTrue(any("Verificacion" in line for line in r.game_log))

    def test_windows_zip_is_single_exe(self) -> None:
        exe = self.tmp / "turtleplayer.exe"
        exe.write_bytes(_FAKE_PLAYER)
        r = export_windows_package(self.root, self.tmp / "win", player_path=exe, embed=True)
        with zipfile.ZipFile(r.archive) as zf:
            self.assertEqual(sorted(zf.namelist()), ["demoplat/README.txt", "demoplat/demoplat.exe"])
        self.assertIn("main.turtlecart", _read_pak(r.executable))

    def test_old_player_is_refused(self) -> None:
        old = self.tmp / "old_player"
        old.write_bytes(b"\x7fELF no marker")
        with self.assertRaises(ProjectExportError) as cm:
            export_pc_package(self.root, self.tmp / "pc", player_path=old, embed=True)
        self.assertEqual(cm.exception.key, "build.embed_player_too_old")
        # Sin embed, un player viejo sigue sirviendo.
        export_pc_package(self.root, self.tmp / "pc2", player_path=old)

    def test_cli_embed(self) -> None:
        env = dict(os.environ, PYTHONPATH=str(Path(__file__).resolve().parents[1]))
        base = [sys.executable, "-m", "turtlestudio", "project", "export", str(self.root)]
        bad = subprocess.run(base + ["-o", str(self.tmp / "x"), "--embed"], env=env, capture_output=True, text=True)
        self.assertEqual(bad.returncode, 2)
        env[player.WINDOWS_PLAYER_ENV_VAR] = str(self.fake)
        ok = subprocess.run(base + ["-o", str(self.tmp / "w"), "--target", "windows", "--embed"],
                            env=env, capture_output=True, text=True)
        self.assertEqual(ok.returncode, 0, ok.stderr)
        self.assertIn("main.turtlecart", _read_pak(self.tmp / "w" / "demoplat" / "demoplat.exe"))

    def _run_and_check(self, cmd: list[str], env: dict[str, str]) -> None:
        env = dict(env, SDL_VIDEODRIVER="dummy")
        proc = subprocess.run(cmd + ["--hold", "START:1500:1700", "--exit-after", "3500"], cwd=self.tmp,
                              env=env, capture_output=True, text=True, timeout=180, check=False)
        self.assertEqual(proc.returncode, 0, proc.stdout[-2000:] + proc.stderr[-2000:])
        self.assertIn("SD: /main.turtlecart OK", proc.stdout)
        self.assertIn('cambio de escena a "Lvl_1"', proc.stdout)

    @unittest.skipUnless(_real_linux_player() is not None, "needs a Linux turtleplayer with embed support")
    def test_real_player_runs_embedded_game(self) -> None:
        r = export_pc_package(self.root, self.tmp / "pc", initial_scene="intro",
                              player_path=_real_linux_player(), embed=True)
        self._run_and_check([str(r.executable)], dict(os.environ))

    @unittest.skipUnless(
        _real_windows_player() is not None and shutil.which("wine") is not None and sys.platform != "win32",
        "needs wine + build-windows/turtleplayer.exe with embed support",
    )
    def test_real_exe_runs_embedded_game_under_wine(self) -> None:
        r = export_windows_package(self.root, self.tmp / "win", initial_scene="intro",
                                   player_path=_real_windows_player(), embed=True)
        env = dict(os.environ, WINEDEBUG="-all", WINEPREFIX=str(self.tmp / "wineprefix"))
        self._run_and_check(["wine", str(r.executable)], env)


def _has_pyqt6() -> bool:
    try:
        import PyQt6  # noqa: F401

        return True
    except Exception:
        return False


@unittest.skipUnless(_has_pyqt6() and (_DEMO / "turtlestudio.json").is_file(), "requires PyQt6 + demo_platformer")
class ExportTabEmbedTests(unittest.TestCase):
    def test_checkbox(self) -> None:
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from unittest import mock

        from PyQt6.QtWidgets import QApplication

        from turtlestudio.build_dialog import BuildDialogWidget

        _app = QApplication.instance() or QApplication([])
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "demo"
            shutil.copytree(_DEMO, root, ignore=shutil.ignore_patterns("build*"))
            fake = Path(tmp) / "turtleplayer"
            fake.write_bytes(_FAKE_PLAYER)
            w = BuildDialogWidget(root)
            w.refresh()
            self.assertFalse(w.chk_embed.isEnabled())  # sd
            w.combo_target.setCurrentIndex(w.combo_target.findData("pc"))
            self.assertTrue(w.chk_embed.isEnabled())
            w.chk_embed.setChecked(True)
            with mock.patch("turtlestudio.pc_export.player.find_portable_player", return_value=fake), \
                 mock.patch("turtlestudio.pc_export.player.find_player", return_value=fake):
                w._action_export()
            out = Path(w.edit_output.text())
            self.assertFalse((out / PC_GAME_DIR_NAME).exists())
            self.assertIn("main.turtlecart", _read_pak(out / "demoplat"))
            self.assertIn("demoplat has the game inside" if "PC export" in w.log.toPlainText() else "demoplat lleva el juego dentro", w.log.toPlainText())
            self.assertEqual(w.log.toPlainText().count("Verific"), 1)


if __name__ == "__main__":
    unittest.main()
