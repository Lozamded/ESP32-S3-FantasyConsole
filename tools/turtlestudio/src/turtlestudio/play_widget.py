"""Pestana Jugar: exporta el proyecto (lo guardado en disco) a una carpeta temporal y lo corre en
turtleplayer, el firmware real de la consola compilado para PC (firmware/TurtlePlayerPC). El
juego se abre en su propia ventana; aqui quedan la escena inicial, Jugar/Detener y la consola
con print() de Lua y el log del firmware. Ver player.py."""

from __future__ import annotations

import json
import tempfile
from pathlib import Path

from PyQt6.QtCore import QProcess
from PyQt6.QtGui import QTextCursor
from PyQt6.QtWidgets import (
    QApplication,
    QComboBox,
    QLabel,
    QPlainTextEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from turtlestudio import player
from turtlestudio.build import ProjectExportError, export_project_package
from turtlestudio.engine_ui import bar_frame, side_panel
from turtlestudio.i18n import tr
from turtlestudio.project import manifest_path
from turtlestudio.theme import set_role

_CONSOLE_MAX_LINES = 5000
_STOP_TIMEOUT_MS = 1500


class PlayWidget(QWidget):
    def __init__(self, project_root: Path, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.project_root = project_root
        self._game: QProcess | None = None
        self._build: QProcess | None = None
        self._build_queue: list[list[str]] = []
        self._package_tmp: tempfile.TemporaryDirectory | None = None
        self._build_ui()
        app = QApplication.instance()
        if app is not None:
            app.aboutToQuit.connect(self.shutdown)
        self._update_state()

    # -- ui ---------------------------------------------------------

    def _build_ui(self) -> None:
        outer = QVBoxLayout(self)
        outer.setContentsMargins(6, 6, 6, 6)
        outer.setSpacing(6)

        top_bar, bar = bar_frame()
        bar.addWidget(QLabel(tr("play.scene_label")))
        self.scene_combo = QComboBox()
        self.scene_combo.setMinimumWidth(200)
        bar.addWidget(self.scene_combo)
        self.play_button = QPushButton("▶  " + tr("play.play_button"))
        self.play_button.setObjectName("PlayAction")
        self.play_button.setToolTip(tr("play.play_tip"))
        self.play_button.clicked.connect(self.start)
        bar.addWidget(self.play_button)
        self.stop_button = QPushButton(tr("play.stop_button"))
        self.stop_button.clicked.connect(self.stop)
        bar.addWidget(self.stop_button)
        bar.addStretch()
        self.build_button = QPushButton(tr("play.build_player_button"))
        self.build_button.setToolTip(tr("play.build_player_tip"))
        self.build_button.clicked.connect(self.build_player)
        bar.addWidget(self.build_button)
        outer.addWidget(top_bar)

        self.status_label = QLabel("")
        self.status_label.setWordWrap(True)
        set_role(self.status_label, "warning")
        outer.addWidget(self.status_label)

        console, body = side_panel("ViewportPanel", tr("play.console"), 300)
        body.setContentsMargins(0, 0, 0, 0)
        self.console = QPlainTextEdit()
        self.console.setObjectName("Console")
        self.console.setReadOnly(True)
        self.console.setMaximumBlockCount(_CONSOLE_MAX_LINES)
        self.console.setPlaceholderText(tr("play.log_placeholder"))
        body.addWidget(self.console, stretch=1)
        outer.addWidget(console, stretch=1)

        hint = QLabel(tr("play.keymap_legend"))
        hint.setWordWrap(True)
        set_role(hint, "hint")
        outer.addWidget(hint)

    # -- project ----------------------------------------------------

    def set_project_root(self, root: Path) -> None:
        if root != self.project_root:
            self.stop()
            self.console.clear()
        self.project_root = root
        self.refresh()

    def refresh(self) -> None:
        """Relee las escenas del manifest (conserva la elegida si sigue existiendo)."""
        try:
            data = json.loads(manifest_path(self.project_root).read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            data = {}
        scenes = data.get("scenes") if isinstance(data.get("scenes"), list) else []
        ids = [str(s.get("id", "")).strip() for s in scenes if isinstance(s, dict) and s.get("id")]
        previous = self.scene_combo.currentText()
        self.scene_combo.blockSignals(True)
        self.scene_combo.clear()
        self.scene_combo.addItems(ids)
        active = str(data.get("active_scene", "")).strip()
        pick = previous if previous in ids else active
        self.scene_combo.setCurrentIndex(max(0, self.scene_combo.findText(pick)))
        self.scene_combo.blockSignals(False)
        self._update_state()

    def _project_name(self) -> str | None:
        try:
            data = json.loads(manifest_path(self.project_root).read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return None
        name = str(data.get("name", "") or "").strip() if isinstance(data, dict) else ""
        return name or None

    # -- state ------------------------------------------------------

    def is_running(self) -> bool:
        return self._game is not None and self._game.state() != QProcess.ProcessState.NotRunning

    def is_building(self) -> bool:
        return self._build is not None

    def _update_state(self) -> None:
        building = self.is_building()
        exe = player.find_player()
        has_scenes = self.scene_combo.count() > 0
        self.play_button.setEnabled(has_scenes and exe is not None and not building)
        self.stop_button.setEnabled(self.is_running())
        can_build = player.player_source_dir() is not None
        self.build_button.setVisible(can_build)
        self.build_button.setEnabled(not building)
        if building:
            self.status_label.setText(tr("play.building"))
        elif exe is None:
            self.status_label.setText(
                tr("play.player_missing") if can_build else tr("play.player_missing_no_source", env=player.PLAYER_ENV_VAR)
            )
        else:
            self.status_label.setText("")
        self.status_label.setVisible(bool(self.status_label.text()))

    def _log(self, text: str) -> None:
        self.console.moveCursor(QTextCursor.MoveOperation.End)
        if self.console.toPlainText() and not self.console.toPlainText().endswith("\n"):
            self.console.insertPlainText("\n")
        self.console.insertPlainText(text.rstrip("\n") + "\n")
        self.console.ensureCursorVisible()

    def _append_output(self, proc: QProcess) -> None:
        chunk = bytes(proc.readAllStandardOutput()).decode("utf-8", errors="replace")
        if chunk:
            self.console.moveCursor(QTextCursor.MoveOperation.End)
            self.console.insertPlainText(chunk)
            self.console.ensureCursorVisible()

    # -- play -------------------------------------------------------

    def start(self) -> None:
        """Exporta lo guardado y (re)arranca el juego. Si ya corria, lo reinicia."""
        if self.is_building():
            return
        exe = player.find_player()
        if exe is None:
            self._update_state()
            return
        scene = self.scene_combo.currentText().strip() or None
        self.stop()
        self.console.clear()
        self._cleanup_package()
        self._package_tmp = tempfile.TemporaryDirectory(prefix="turtlestudio_play_")
        package_dir = Path(self._package_tmp.name) / "sd"
        self._log(tr("play.exporting", scene=scene or "?"))
        try:
            result = export_project_package(self.project_root, package_dir, initial_scene=scene)
        except ProjectExportError as e:
            self._log(tr("play.export_failed", error=tr(e.key, **e.params)))
            return
        except (ValueError, OSError) as e:
            self._log(tr("play.export_failed", error=str(e)))
            return
        for note in result.lua_export_notes:
            self._log(note)
        if result.verify_errors:
            self._log(tr("build.verify_failed_header", n=len(result.verify_errors)))
            for err in result.verify_errors:
                self._log(f"  - {err}")

        cmd = player.player_command(exe, result.package.package_dir, title=self._project_name())
        self._log(tr("play.started", cmd=" ".join(cmd)))
        game = QProcess(self)
        game.setProcessChannelMode(QProcess.ProcessChannelMode.MergedChannels)
        game.readyReadStandardOutput.connect(lambda: self._append_output(game))
        game.finished.connect(lambda code, status: self._on_game_finished(game, code, status))
        game.errorOccurred.connect(lambda err: self._on_game_error(game, err))
        self._game = game
        game.start(cmd[0], cmd[1:])
        self._update_state()

    def _on_game_finished(self, game: QProcess, code: int, status: QProcess.ExitStatus) -> None:
        self._append_output(game)
        if game is not self._game:
            return
        if status == QProcess.ExitStatus.CrashExit:
            self._log(tr("play.crashed"))
        else:
            self._log(tr("play.exited", code=code))
        self._game = None
        self._update_state()

    def _on_game_error(self, game: QProcess, err: QProcess.ProcessError) -> None:
        if err == QProcess.ProcessError.FailedToStart and game is self._game:
            self._log(tr("play.start_failed", error=game.errorString()))
            self._game = None
            self._update_state()

    def stop(self) -> None:
        game = self._game
        if game is None:
            return
        self._game = None
        if game.state() != QProcess.ProcessState.NotRunning:
            game.terminate()
            if not game.waitForFinished(_STOP_TIMEOUT_MS):
                game.kill()
                game.waitForFinished(_STOP_TIMEOUT_MS)
            self._append_output(game)
            self._log(tr("play.stopped"))
        game.deleteLater()
        self._update_state()

    def _cleanup_package(self) -> None:
        if self._package_tmp is not None:
            self._package_tmp.cleanup()
            self._package_tmp = None

    def shutdown(self) -> None:
        """Al cerrar TurtleStudio: no dejar ni el juego ni una compilacion corriendo."""
        self.stop()
        if self._build is not None:
            self._build_queue.clear()
            build = self._build
            self._build = None
            build.kill()
            build.waitForFinished(_STOP_TIMEOUT_MS)
        self._cleanup_package()

    # -- build player -----------------------------------------------

    def build_player(self) -> None:
        """Compila firmware/TurtlePlayerPC con CMake; la salida va a la consola."""
        if self.is_building():
            return
        commands = player.player_build_commands()
        if commands is None:
            self._log(tr("play.build_unavailable"))
            return
        self.stop()
        self.console.clear()
        self._build_queue = list(commands)
        self._run_next_build_step()

    def _run_next_build_step(self) -> None:
        if not self._build_queue:
            self._build = None
            ok = player.find_player() is not None
            self._log(tr("play.build_ok") if ok else tr("play.build_failed"))
            self._update_state()
            return
        cmd = self._build_queue.pop(0)
        self._log("$ " + " ".join(cmd))
        build = QProcess(self)
        build.setProcessChannelMode(QProcess.ProcessChannelMode.MergedChannels)
        build.readyReadStandardOutput.connect(lambda: self._append_output(build))
        build.finished.connect(lambda code, status: self._on_build_step_finished(build, code, status))
        build.errorOccurred.connect(lambda err: self._on_build_error(build, err))
        self._build = build
        build.start(cmd[0], cmd[1:])
        self._update_state()

    def _on_build_step_finished(self, build: QProcess, code: int, status: QProcess.ExitStatus) -> None:
        self._append_output(build)
        build.deleteLater()
        if build is not self._build:
            return
        if status != QProcess.ExitStatus.NormalExit or code != 0:
            self._build_queue.clear()
            self._build = None
            self._log(tr("play.build_failed"))
            self._update_state()
            return
        self._run_next_build_step()

    def _on_build_error(self, build: QProcess, err: QProcess.ProcessError) -> None:
        if err == QProcess.ProcessError.FailedToStart and build is self._build:
            self._build_queue.clear()
            self._build = None
            self._log(tr("play.start_failed", error=build.errorString()))
            self._update_state()
