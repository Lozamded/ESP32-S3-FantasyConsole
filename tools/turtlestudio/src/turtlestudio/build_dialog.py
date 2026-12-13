"""Export tab — wraps build.py's full project -> `.turtlecart`/SD-package pipeline."""

from __future__ import annotations

import json
import re
import subprocess
import sys
from pathlib import Path

from PyQt6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QFormLayout,
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from turtlestudio.build import (
    DEFAULT_PACKAGE_DIR_NAME,
    ProjectExportError,
    export_project_package,
    format_cart_package_log,
)
from turtlestudio.i18n import tr
from turtlestudio.appimage_export import (
    DEFAULT_APPIMAGE_EXPORT_DIR_NAME,
    appimage_supported_here,
    export_appimage,
)
from turtlestudio.pc_export import (
    DEFAULT_PC_EXPORT_DIR_NAME,
    DEFAULT_WINDOWS_EXPORT_DIR_NAME,
    export_pc_package,
    export_windows_package,
    host_os,
    platform_label,
)

# Export target -> (exporter, default output folder name under the project).
_TARGETS = {
    "sd": (export_project_package, DEFAULT_PACKAGE_DIR_NAME),
    "pc": (export_pc_package, DEFAULT_PC_EXPORT_DIR_NAME),
    "appimage": (export_appimage, DEFAULT_APPIMAGE_EXPORT_DIR_NAME),
    "windows": (export_windows_package, DEFAULT_WINDOWS_EXPORT_DIR_NAME),
}
from turtlestudio.project import manifest_path
from turtlestudio.engine_ui import InspectorPage, bar_frame, engine_splitter, inspector_panel, side_panel
from turtlestudio.theme import compact

_VALID_LUA_IDENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_GV_TYPES = ("int", "float", "string", "bool")


class _GVRow(QWidget):
    """One row in the global vars table: name | type dropdown | array checkbox | delete."""

    def __init__(
        self,
        on_change,
        on_delete,
        *,
        name: str = "",
        type_: str = "int",
        is_array: bool = False,
        default: str = "",
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        row = QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(4)

        self.edit_name = QLineEdit(name)
        self.edit_name.setPlaceholderText(tr("build.gv_name_placeholder"))
        self.edit_name.editingFinished.connect(on_change)
        row.addWidget(self.edit_name, stretch=2)

        self.combo_type = QComboBox()
        self.combo_type.addItems(_GV_TYPES)
        if type_ in _GV_TYPES:
            self.combo_type.setCurrentText(type_)
        self.combo_type.currentTextChanged.connect(self._on_type_changed)
        self.combo_type.currentTextChanged.connect(on_change)
        row.addWidget(self.combo_type, stretch=1)

        self.edit_default = QLineEdit(default)
        self.edit_default.editingFinished.connect(on_change)
        row.addWidget(self.edit_default, stretch=1)

        self.chk_array = QCheckBox(tr("build.gv_col_array"))
        self.chk_array.setChecked(is_array)
        self.chk_array.stateChanged.connect(self._on_array_changed)
        self.chk_array.stateChanged.connect(on_change)
        row.addWidget(self.chk_array)

        btn_del = QPushButton("×")
        btn_del.setFixedWidth(26)
        compact(btn_del)
        btn_del.setToolTip(tr("build.gv_delete_tooltip"))
        btn_del.clicked.connect(on_delete)
        row.addWidget(btn_del)

        self._update_default_placeholder()

    def _type_default_placeholder(self) -> str:
        if self.chk_array.isChecked():
            return "{}"
        return {"int": "0", "float": "0.0", "string": '""', "bool": "false"}.get(
            self.combo_type.currentText(), "0"
        )

    def _update_default_placeholder(self) -> None:
        self.edit_default.setPlaceholderText(self._type_default_placeholder())

    def _on_type_changed(self) -> None:
        self._update_default_placeholder()

    def _on_array_changed(self) -> None:
        self._update_default_placeholder()

    def to_dict(self) -> dict | None:
        name = self.edit_name.text().strip()
        if not _VALID_LUA_IDENT.match(name):
            return None
        default = self.edit_default.text().strip()
        return {
            "name": name,
            "type": self.combo_type.currentText(),
            "is_array": self.chk_array.isChecked(),
            "default": default,
        }


class BuildDialogWidget(QWidget):
    def __init__(self, project_root: Path, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.project_root = project_root
        self._gv_rows: list[_GVRow] = []
        self._build_ui()

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def set_project_root(self, root: Path) -> None:
        self.project_root = root
        self.refresh()

    def refresh(self) -> None:
        data = self._read_manifest()
        self.edit_name.setText(str(data.get("name", "")))
        self.edit_shortname.setText(str(data.get("short_name", "")))
        self.combo_scene.blockSignals(True)
        self.combo_scene.clear()
        scenes = data.get("scenes") if isinstance(data.get("scenes"), list) else []
        ids = [str(s.get("id", "")).strip() for s in scenes if isinstance(s, dict) and s.get("id")]
        self.combo_scene.addItems(ids)
        active = str(data.get("active_scene", "")).strip()
        idx = self.combo_scene.findText(active)
        self.combo_scene.setCurrentIndex(max(0, idx))
        self.combo_scene.blockSignals(False)
        if not self.edit_output.text().strip():
            self.edit_output.setText(str(self._default_output(self._target())))
        self._load_global_vars_ui(data.get("global_vars", []))
        self.log.clear()

    # ------------------------------------------------------------------
    # Build UI
    # ------------------------------------------------------------------

    def _build_ui(self) -> None:
        """Engine-style: a bar with Export (and its options), the build output as a
        console in the middle, and the cartridge's settings in the Inspector."""
        outer = QVBoxLayout(self)
        outer.setContentsMargins(6, 6, 6, 6)
        outer.setSpacing(6)

        top_bar, btn_row = bar_frame()
        self.btn_export = QPushButton("⇩  " + tr("build.export_button"))
        self.btn_export.setObjectName("PlayAction")
        self.btn_export.clicked.connect(self._action_export)
        btn_row.addWidget(self.btn_export)
        self.btn_open_folder = QPushButton(tr("build.open_folder"))
        self.btn_open_folder.clicked.connect(self._action_open_folder)
        btn_row.addWidget(self.btn_open_folder)
        btn_row.addSpacing(12)
        self.chk_clean = QCheckBox(tr("build.clean_checkbox"))
        self.chk_clean.setChecked(True)
        btn_row.addWidget(self.chk_clean)
        btn_row.addStretch()
        outer.addWidget(top_bar)

        # --- centre: the build output ---
        output, o_body = side_panel("ViewportPanel", tr("build.output_title"), 300)
        o_body.setContentsMargins(0, 0, 0, 0)
        self.log = QPlainTextEdit()
        self.log.setObjectName("Console")
        self.log.setReadOnly(True)
        o_body.addWidget(self.log, stretch=1)

        # --- inspector: cartridge settings, global variables ---
        inspector, pages = inspector_panel(400)
        cart_page = InspectorPage(tr("build.cartridge_title"))
        pages.addWidget(cart_page)
        form = QFormLayout()
        cart_page.content_layout().addLayout(form)
        self.edit_name = QLineEdit()
        self.edit_name.editingFinished.connect(self._on_name_edited)
        form.addRow(tr("build.name_label"), self.edit_name)
        self.edit_shortname = QLineEdit()
        self.edit_shortname.editingFinished.connect(self._on_shortname_edited)
        form.addRow(tr("build.short_name_label"), self.edit_shortname)
        out_row = QHBoxLayout()
        self.edit_output = QLineEdit()
        out_row.addWidget(self.edit_output, stretch=1)
        self.btn_browse = QPushButton(tr("build.browse"))
        self.btn_browse.clicked.connect(self._action_browse_output)
        out_row.addWidget(self.btn_browse)
        self.combo_target = QComboBox()
        self.combo_target.addItem(tr("build.target_sd"), "sd")
        self.combo_target.addItem(tr("build.target_pc", platform=platform_label()), "pc")
        if appimage_supported_here():
            self.combo_target.addItem(tr("build.target_appimage"), "appimage")
        if host_os() != "windows":  # on Windows, "PC" already is the Windows export
            self.combo_target.addItem(tr("build.target_windows"), "windows")
        self.combo_target.setToolTip(tr("build.target_tip"))
        self.combo_target.currentIndexChanged.connect(self._on_target_changed)
        form.addRow(tr("build.target_label"), self.combo_target)
        self.chk_embed = QCheckBox(tr("build.embed_checkbox"))
        self.chk_embed.setToolTip(tr("build.embed_tip"))
        form.addRow("", self.chk_embed)
        self.chk_embed.setEnabled(self._target() in ("pc", "windows"))
        form.addRow(tr("build.output_label"), out_row)
        self.combo_scene = QComboBox()
        form.addRow(tr("build.initial_scene_label"), self.combo_scene)

        gv_page = InspectorPage(tr("build.global_vars_group"))
        pages.addWidget(gv_page)
        gv_outer = gv_page.content_layout()
        gv_outer.setSpacing(4)

        hdr_row = QHBoxLayout()
        hdr_row.addWidget(QLabel(tr("build.gv_col_name")), stretch=2)
        hdr_row.addWidget(QLabel(tr("build.gv_col_type")), stretch=1)
        hdr_row.addWidget(QLabel(tr("build.gv_col_default")), stretch=1)
        hdr_row.addSpacing(80)  # array checkbox + delete button
        gv_outer.addLayout(hdr_row)

        self._gv_scroll = QScrollArea()
        self._gv_scroll.setWidgetResizable(True)
        self._gv_scroll.setMinimumHeight(140)
        self._gv_container = QWidget()
        self._gv_layout = QVBoxLayout(self._gv_container)
        self._gv_layout.setContentsMargins(0, 0, 0, 0)
        self._gv_layout.setSpacing(2)
        self._gv_layout.addStretch(1)
        self._gv_scroll.setWidget(self._gv_container)
        gv_outer.addWidget(self._gv_scroll)

        btn_add = QPushButton(tr("build.gv_add"))
        btn_add.clicked.connect(self._action_add_global_var)
        gv_outer.addWidget(btn_add)
        pages.addStretch(1)

        outer.addWidget(engine_splitter(output, inspector, sizes=[900, 460]), stretch=1)

    # ------------------------------------------------------------------
    # Global vars helpers
    # ------------------------------------------------------------------

    def _load_global_vars_ui(self, raw: object) -> None:
        for row in list(self._gv_rows):
            self._remove_row_widget(row)
        self._gv_rows.clear()
        if not isinstance(raw, list):
            return
        for v in raw:
            if not isinstance(v, dict):
                continue
            self._append_row(
                name=str(v.get("name", "")),
                type_=str(v.get("type", "int")),
                is_array=bool(v.get("is_array", False)),
                default=str(v.get("default", "")),
            )

    def _append_row(self, *, name: str = "", type_: str = "int", is_array: bool = False, default: str = "") -> _GVRow:
        row = _GVRow(
            self._on_global_vars_changed,
            lambda: self._action_delete_global_var(row),
            name=name,
            type_=type_,
            is_array=is_array,
            default=default,
        )
        self._gv_rows.append(row)
        # insert before the trailing stretch
        self._gv_layout.insertWidget(self._gv_layout.count() - 1, row)
        return row

    def _remove_row_widget(self, row: _GVRow) -> None:
        self._gv_layout.removeWidget(row)
        row.setParent(None)  # type: ignore[arg-type]
        row.deleteLater()

    def _collect_global_vars(self) -> list[dict]:
        result = []
        seen: set[str] = set()
        for row in self._gv_rows:
            d = row.to_dict()
            if d is None or d["name"] in seen:
                continue
            seen.add(d["name"])
            result.append(d)
        return result

    def _on_global_vars_changed(self) -> None:
        self._write_manifest_field("global_vars", self._collect_global_vars())

    def _action_add_global_var(self) -> None:
        self._append_row()
        self._on_global_vars_changed()

    def _action_delete_global_var(self, row: _GVRow) -> None:
        if row in self._gv_rows:
            self._gv_rows.remove(row)
        self._remove_row_widget(row)
        self._on_global_vars_changed()

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    def _read_manifest(self) -> dict:
        try:
            return json.loads(manifest_path(self.project_root).read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return {}

    def _append_log(self, text: str) -> None:
        self.log.appendPlainText(text)

    def _write_manifest_field(self, key: str, value) -> None:
        mp = manifest_path(self.project_root)
        data = self._read_manifest()
        data[key] = value
        mp.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

    # ------------------------------------------------------------------
    # Slots / actions
    # ------------------------------------------------------------------

    def _on_name_edited(self) -> None:
        name = self.edit_name.text().strip()
        if not name:
            self.edit_name.setText(str(self._read_manifest().get("name", "")))
            return
        self.edit_name.setText(name)
        self._write_manifest_field("name", name)

    def _on_shortname_edited(self) -> None:
        short_name = self.edit_shortname.text().strip()
        self.edit_shortname.setText(short_name)
        self._write_manifest_field("short_name", short_name)

    def _action_browse_output(self) -> None:
        start = self.edit_output.text().strip() or str(self.project_root)
        path = QFileDialog.getExistingDirectory(self, tr("build.browse_title"), start)
        if path:
            self.edit_output.setText(path)

    def _target(self) -> str:
        return self.combo_target.currentData() or "sd"

    def _default_output(self, target: str) -> Path:
        return self.project_root / _TARGETS[target][1]

    def _on_target_changed(self) -> None:
        # Swap the output folder only while it is still the other target's default, so a PC
        # export never overwrites the SD package (or vice versa) by accident.
        target = self._target()
        current = self.edit_output.text().strip()
        defaults = {self._default_output(t) for t in _TARGETS if t != target}
        if not current or Path(current) in defaults:
            self.edit_output.setText(str(self._default_output(target)))
        self.chk_embed.setEnabled(target in ("pc", "windows"))

    def _action_open_folder(self) -> None:
        folder = Path(self.edit_output.text().strip() or str(self._default_output(self._target())))
        folder.mkdir(parents=True, exist_ok=True)
        if sys.platform == "win32":
            subprocess.Popen(["explorer", str(folder)])
        elif sys.platform == "darwin":
            subprocess.Popen(["open", str(folder)])
        else:
            subprocess.Popen(["xdg-open", str(folder)])

    def _action_export(self) -> None:
        self.log.clear()
        target = self._target()
        output_text = self.edit_output.text().strip() or str(self._default_output(target))
        export = _TARGETS[target][0]
        try:
            exported = export(
                self.project_root,
                Path(output_text),
                initial_scene=self.combo_scene.currentText().strip() or None,
                global_vars=self._collect_global_vars(),
                clean=self.chk_clean.isChecked(),
                **({"embed": self.chk_embed.isChecked()} if target in ("pc", "windows") else {}),
            )
        except ProjectExportError as e:
            QMessageBox.warning(self, tr("build.export_error_title"), tr(e.key, **e.params))
            return
        except (ValueError, OSError) as e:
            QMessageBox.warning(self, tr("build.export_error_title"), str(e))
            self._append_log(f"ERROR: {e}")
            return

        if target == "appimage":
            # The game package was packed into the AppImage (its temp folder is gone).
            result = exported
        elif target in ("pc", "windows"):
            # Summary taken at export time: with embed the package temp folder is gone.
            result = exported.game
            self._append_log(exported.package_summary)
        else:
            result = exported
            self._append_log(format_cart_package_log(result.package, initial_scene=result.initial_scene))
        if result.lua_export_notes:
            self._append_log(tr("build.lua_notes_header"))
            for note in result.lua_export_notes:
                self._append_log(note)
        if result.verify_errors:
            self._append_log(tr("build.verify_failed_header", n=len(result.verify_errors)))
            for e in result.verify_errors:
                self._append_log(f"  - {e}")
        else:
            self._append_log(tr("build.verify_ok"))
        if target == "appimage":
            self._append_log("")
            self._append_log(
                tr(
                    "build.appimage_export_ok",
                    file=exported.appimage,
                    mib=f"{exported.appimage.stat().st_size / (1024 * 1024):.1f}",
                    scene=exported.initial_scene,
                )
            )
        if target == "pc":
            self._append_log("")
            self._append_log(
                tr(
                    "build.pc_export_embedded_ok" if exported.embedded else "build.pc_export_ok",
                    folder=exported.output_dir,
                    exe=exported.executable.name,
                )
            )
        elif target == "windows":
            self._append_log("")
            self._append_log(
                tr("build.windows_export_ok", zip=exported.archive, exe=exported.executable.name)
            )
