"""Translations editor tab — edit `translations/*.csv` as a key × language grid.

Ported from Semi-FantasyConsole's tortoisestudio/translation_editor.py. Same CSV
shape build.py merges into the bundle (`key,<lang>,...`, one row per key). On top
of the grid it flags what breaks on the console: values longer than the
firmware's translation buffer, characters no project font can draw, empty
translations, and keys defined more than once (build.py merges every CSV in
alphabetical order, so a key repeated in a later file silently wins).
"""

from __future__ import annotations

from pathlib import Path

from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtGui import QBrush, QColor
from PyQt6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QInputDialog,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from turtlestudio.edit_history import SnapshotHistory
from turtlestudio.i18n import tr
from turtlestudio.project import MANIFEST_NAME
from turtlestudio.translations_data import (
    TRANSLATIONS_DIR,
    cell_issues,
    list_translation_csv_paths,
    project_font_charset,
    read_table,
    write_table,
)
from turtlestudio.engine_ui import (
    bar_frame,
    engine_splitter,
    filter_box,
    hierarchy_list,
    section_title,
    side_panel,
)
from turtlestudio.theme import set_role

# Translucent tints so they read on both light and dark Qt styles.
_ISSUE_BRUSH = QBrush(QColor(232, 89, 12, 90))
_EMPTY_BRUSH = QBrush(QColor(128, 128, 128, 50))
_STEM_CHARS = set("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_-")

# (languages, rows) — rows are [key, value per language].
_State = tuple[list[str], list[list[str]]]


class TranslationEditorWidget(QWidget):
    """Laid out like the other engine-style editors: Hierarchy (translations/*.csv) |
    the open file's key/language grid, with its tools bar."""

    saved = pyqtSignal(Path)

    def __init__(self, project_root: Path, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.project_root = project_root
        self._current_path: Path | None = None
        self._loaded_mtime: float | None = None
        self._languages: list[str] = []
        self._dirty = False
        self._loading = False
        self._charset: set[str] | None = None
        self._history = SnapshotHistory()

        self.file_list = hierarchy_list()
        self.file_list.currentItemChanged.connect(self._on_file_selected)

        self.btn_new_file = QPushButton(tr("translation.new_file"))
        self.btn_new_file.clicked.connect(self._new_file)
        self.btn_delete_file = QPushButton(tr("translation.delete_file"))
        self.btn_delete_file.clicked.connect(self._delete_file)

        file_btn_row = QHBoxLayout()
        file_btn_row.addWidget(self.btn_new_file)
        file_btn_row.addWidget(self.btn_delete_file)

        hierarchy, file_col = side_panel("HierarchyPanel", tr("scene.panel_hierarchy"), 200)
        file_col.addWidget(section_title(f"{TRANSLATIONS_DIR}/*.csv"))
        file_col.addWidget(filter_box(self.file_list, tr("scene.object_filter_placeholder")))
        file_col.addWidget(self.file_list, stretch=1)
        file_col.addLayout(file_btn_row)

        self.table = QTableWidget(0, 1)
        self.table.verticalHeader().setVisible(False)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        self.table.horizontalHeader().setStretchLastSection(True)
        self.table.setWordWrap(True)
        self.table.itemChanged.connect(self._on_item_changed)

        self.btn_add_row = QPushButton(tr("translation.key_add"))
        self.btn_add_row.clicked.connect(self._add_row)
        self.btn_remove_row = QPushButton(tr("translation.key_remove"))
        self.btn_remove_row.clicked.connect(self._remove_selected_rows)
        self.btn_add_language = QPushButton(tr("translation.language_add"))
        self.btn_add_language.clicked.connect(self._add_language)
        self.btn_remove_language = QPushButton(tr("translation.language_remove"))
        self.btn_remove_language.clicked.connect(self._remove_selected_language)
        self.filter_edit = QLineEdit()
        self.filter_edit.setPlaceholderText(tr("translation.filter_placeholder"))
        self.filter_edit.setClearButtonEnabled(True)
        self.filter_edit.setMaximumWidth(220)
        self.filter_edit.textChanged.connect(lambda _t: self._apply_filter())
        self.btn_save = QPushButton(tr("translation.save"))
        self.btn_save.clicked.connect(self.save)

        table_bar, table_btn_row = bar_frame("ViewportBar")
        for w in (self.btn_add_row, self.btn_remove_row, self.btn_add_language, self.btn_remove_language):
            table_btn_row.addWidget(w)
        table_btn_row.addStretch()
        table_btn_row.addWidget(self.filter_edit)

        self.issues_label = QLabel()
        set_role(self.issues_label, "attention")
        self.issues_label.setWordWrap(True)
        self.issues_label.setVisible(False)

        self.status_label = QLabel(tr("translation.no_project"))
        set_role(self.status_label, "hint")

        top_bar, top_row = bar_frame()
        top_row.addWidget(self.btn_save)
        top_row.addStretch()
        top_row.addWidget(self.status_label)

        center = QFrame()
        center.setObjectName("ViewportPanel")
        table_col = QVBoxLayout(center)
        table_col.setContentsMargins(0, 0, 0, 0)
        table_col.setSpacing(0)
        table_col.addWidget(table_bar)
        table_col.addWidget(self.table, stretch=1)
        self.issues_label.setContentsMargins(8, 4, 8, 4)
        table_col.addWidget(self.issues_label)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(6, 6, 6, 6)
        layout.setSpacing(6)
        layout.addWidget(top_bar)
        layout.addWidget(engine_splitter(hierarchy, center, sizes=[220, 1100]), stretch=1)

        self._set_table_enabled(False)

    # -- project / file list ------------------------------------------------

    def set_project_root(self, project_root: Path) -> None:
        self.project_root = project_root
        self._current_path = None
        self._dirty = False
        self.refresh()

    def refresh(self) -> None:
        """Re-read the file list, fonts, and — unless it has unsaved edits — the open CSV
        (the Dialogues tab writes CSV cells directly)."""
        self._charset = project_font_charset(self.project_root)
        files = list_translation_csv_paths(self.project_root)

        previous = self._current_path
        self.file_list.blockSignals(True)
        self.file_list.clear()
        for f in files:
            item = QListWidgetItem(f.stem)
            item.setData(Qt.ItemDataRole.UserRole, str(f))
            item.setToolTip(f.relative_to(self.project_root).as_posix())
            self.file_list.addItem(item)
        self.file_list.blockSignals(False)

        if previous is not None and self._select_file(previous, emit=False):
            if not self._dirty:
                self._load_csv(previous)
        else:
            self._clear_open_file()
            if self.file_list.count():
                self.file_list.setCurrentRow(0)

        self.status_label.setText(tr("translation.file_count", n=len(files), dir=TRANSLATIONS_DIR))

    def open_translation(self, stem: str) -> None:
        self.refresh()
        self._select_file(self.project_root / TRANSLATIONS_DIR / f"{stem}.csv")

    def _select_file(self, path: Path, *, emit: bool = True) -> bool:
        for row in range(self.file_list.count()):
            item = self.file_list.item(row)
            if item.data(Qt.ItemDataRole.UserRole) == str(path):
                self.file_list.blockSignals(not emit)
                self.file_list.setCurrentItem(item)
                self.file_list.blockSignals(False)
                return True
        return False

    def has_unsaved_changes(self) -> bool:
        return self._dirty

    def _set_table_enabled(self, enabled: bool) -> None:
        for w in (self.table, self.btn_add_row, self.btn_remove_row, self.btn_add_language,
                  self.btn_remove_language, self.filter_edit, self.btn_save):
            w.setEnabled(enabled)

    def _clear_open_file(self) -> None:
        self._current_path = None
        self._languages = []
        self.table.setRowCount(0)
        self.table.setColumnCount(1)
        self._set_table_enabled(False)
        self._update_issues()

    # -- loading / selecting a file -------------------------------------------

    def _on_file_selected(self, current: QListWidgetItem | None, previous: QListWidgetItem | None) -> None:
        if current is previous:
            return
        if self._dirty and previous is not None:
            reply = QMessageBox.question(
                self,
                tr("common.unsaved_changes"),
                tr("translation.unsaved_switch"),
                QMessageBox.StandardButton.Save
                | QMessageBox.StandardButton.Discard
                | QMessageBox.StandardButton.Cancel,
            )
            if reply == QMessageBox.StandardButton.Save:
                self.save()
            elif reply == QMessageBox.StandardButton.Cancel:
                self.file_list.blockSignals(True)
                self.file_list.setCurrentItem(previous)
                self.file_list.blockSignals(False)
                return
        if current is None:
            self._clear_open_file()
            return
        self._load_csv(Path(current.data(Qt.ItemDataRole.UserRole)))

    def _load_csv(self, path: Path) -> None:
        languages, rows = read_table(path)
        self._current_path = path
        self._loaded_mtime = path.stat().st_mtime if path.is_file() else None
        self._dirty = False
        self._set_table_enabled(True)
        self._set_state((languages, rows))
        self._history.reset(self._state())

    # -- grid <-> state ---------------------------------------------------------

    def _state(self) -> _State:
        rows = []
        for r in range(self.table.rowCount()):
            rows.append([
                (self.table.item(r, c).text() if self.table.item(r, c) else "")
                for c in range(self.table.columnCount())
            ])
        return list(self._languages), rows

    def _set_state(self, state: _State) -> None:
        languages, rows = state
        self._languages = list(languages)
        self._loading = True
        self.table.setColumnCount(1 + len(languages))
        self.table.setHorizontalHeaderLabels([tr("translation.key_column"), *languages])
        self.table.setRowCount(len(rows))
        for r, row in enumerate(rows):
            for c in range(1 + len(languages)):
                self.table.setItem(r, c, QTableWidgetItem(row[c] if c < len(row) else ""))
        self._loading = False
        self.table.resizeColumnToContents(0)
        self._apply_filter()
        self._update_issues()

    def _on_item_changed(self, _item: QTableWidgetItem) -> None:
        if self._loading:
            return
        self._mark_edited()

    def _mark_edited(self) -> None:
        self._dirty = True
        self._history.commit(self._state())
        self._update_issues()

    # -- checks ---------------------------------------------------------------

    def _other_file_keys(self) -> dict[str, str]:
        """key -> file name, for every key defined in a CSV other than the open one."""
        found: dict[str, str] = {}
        for path in list_translation_csv_paths(self.project_root):
            if path == self._current_path:
                continue
            for row in read_table(path)[1]:
                found.setdefault(row[0], path.name)
        return found

    def _update_issues(self) -> None:
        """Tint and tooltip problem cells; summarize counts under the grid."""
        if self._current_path is None:
            self.issues_label.setVisible(False)
            return
        others = self._other_file_keys()
        seen: dict[str, int] = {}
        n_cells = n_empty = n_keys = 0
        self._loading = True
        for r in range(self.table.rowCount()):
            key_item = self.table.item(r, 0)
            key = key_item.text().strip() if key_item else ""
            key_problems = []
            if key in seen:
                key_problems.append(tr("translation.issue_duplicate_key", row=seen[key] + 1))
            elif key:
                seen[key] = r
            if key in others:
                key_problems.append(tr("translation.issue_key_in_other_file", file=others[key]))
            if key_item is not None:
                key_item.setBackground(_ISSUE_BRUSH if key_problems else QBrush())
                key_item.setToolTip("\n".join(key_problems))
            n_keys += bool(key_problems)
            for c in range(1, self.table.columnCount()):
                item = self.table.item(r, c)
                if item is None:
                    continue
                value = item.text()
                problems = cell_issues(value, self._charset)
                if problems:
                    item.setBackground(_ISSUE_BRUSH)
                    n_cells += 1
                elif not value.strip():
                    item.setBackground(_EMPTY_BRUSH)
                    n_empty += 1
                else:
                    item.setBackground(QBrush())
                item.setToolTip("\n".join(problems) or tr("translation.bytes", n=len(value.encode("utf-8"))))
        self._loading = False

        parts = []
        if n_cells:
            parts.append(tr("translation.summary_cells", n=n_cells))
        if n_keys:
            parts.append(tr("translation.summary_keys", n=n_keys))
        if n_empty:
            parts.append(tr("translation.summary_empty", n=n_empty))
        self.issues_label.setText("⚠ " + " · ".join(parts) if parts else "")
        self.issues_label.setVisible(bool(parts))

    def _apply_filter(self) -> None:
        needle = self.filter_edit.text().strip().lower()
        for r in range(self.table.rowCount()):
            if not needle:
                self.table.setRowHidden(r, False)
                continue
            texts = (self.table.item(r, c).text().lower() for c in range(self.table.columnCount()) if self.table.item(r, c))
            self.table.setRowHidden(r, not any(needle in t for t in texts))

    # -- row / column editing -------------------------------------------------

    def _add_row(self) -> None:
        if self._current_path is None:
            return
        existing = {self.table.item(r, 0).text() for r in range(self.table.rowCount()) if self.table.item(r, 0)}
        key, n = "new_key", 2
        while key in existing:
            key, n = f"new_key_{n}", n + 1
        self.filter_edit.clear()
        row = self.table.rowCount()
        self._loading = True
        self.table.insertRow(row)
        self.table.setItem(row, 0, QTableWidgetItem(key))
        for c in range(1, self.table.columnCount()):
            self.table.setItem(row, c, QTableWidgetItem(""))
        self._loading = False
        self._mark_edited()
        self.table.setCurrentCell(row, 0)
        self.table.editItem(self.table.item(row, 0))

    def _remove_selected_rows(self) -> None:
        rows = sorted({idx.row() for idx in self.table.selectedIndexes()}, reverse=True)
        if not rows:
            return
        for row in rows:
            self.table.removeRow(row)
        self._mark_edited()

    def _add_language(self) -> None:
        if self._current_path is None:
            return
        code, ok = QInputDialog.getText(self, tr("translation.language_add_title"), tr("translation.language_add_label"))
        code = code.strip()
        if not ok or not code:
            return
        if code in self._languages or "," in code:
            QMessageBox.warning(self, tr("translation.language_add_title"), tr("translation.language_exists", code=code))
            return
        languages, rows = self._state()
        self._set_state(([*languages, code], [[*row, ""] for row in rows]))
        self._mark_edited()

    def _remove_selected_language(self) -> None:
        col = self.table.currentColumn()
        if col <= 0:
            QMessageBox.information(self, tr("translation.language_remove_title"), tr("translation.language_remove_pick"))
            return
        name = self._languages[col - 1]
        reply = QMessageBox.question(
            self,
            tr("translation.language_remove_title"),
            tr("translation.language_remove_confirm", code=name),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )
        if reply != QMessageBox.StandardButton.Yes:
            return
        languages, rows = self._state()
        del languages[col - 1]
        self._set_state((languages, [row[:col] + row[col + 1:] for row in rows]))
        self._mark_edited()

    # -- undo / redo ------------------------------------------------------------

    def undo(self) -> None:
        self._restore(self._history.undo())

    def redo(self) -> None:
        self._restore(self._history.redo())

    def _restore(self, state: _State | None) -> None:
        if state is None or self._current_path is None:
            return
        self._set_state(state)
        self._dirty = True

    # -- file management ------------------------------------------------------

    def _new_file(self) -> None:
        if not (self.project_root / MANIFEST_NAME).is_file():
            QMessageBox.warning(self, tr("translation.new_title"), tr("translation.open_project_first"))
            return
        name, ok = QInputDialog.getText(self, tr("translation.new_title"), tr("translation.new_name_label"))
        name = name.strip()
        if not ok or not name:
            return
        if not name[0].isalpha() or not set(name) <= _STEM_CHARS or len(name) > 64:
            QMessageBox.warning(self, tr("translation.new_title"), tr("translation.invalid_name", name=name))
            return
        dest = self.project_root / TRANSLATIONS_DIR / f"{name}.csv"
        if dest.exists():
            QMessageBox.warning(self, tr("translation.new_title"), tr("translation.already_exists", name=dest.name))
            return
        # Seed with the languages the project already uses, so files stay aligned.
        languages: list[str] = []
        for path in list_translation_csv_paths(self.project_root):
            for code in read_table(path)[0]:
                if code not in languages:
                    languages.append(code)
        write_table(dest, languages or ["en"], [])
        self.refresh()
        self._select_file(dest)

    def _delete_file(self) -> None:
        item = self.file_list.currentItem()
        if item is None:
            return
        path = Path(item.data(Qt.ItemDataRole.UserRole))
        reply = QMessageBox.question(
            self,
            tr("translation.delete_title"),
            tr("translation.delete_confirm", name=path.name),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )
        if reply != QMessageBox.StandardButton.Yes:
            return
        try:
            path.unlink()
        except OSError as exc:
            QMessageBox.warning(self, tr("translation.delete_title"), tr("translation.delete_error", name=path.name, error=exc))
            return
        self._current_path = None
        self._dirty = False
        self.refresh()

    # -- save ---------------------------------------------------------------

    def save(self) -> None:
        if self._current_path is None:
            return
        path = self._current_path
        if path.is_file() and self._loaded_mtime is not None and path.stat().st_mtime != self._loaded_mtime:
            # Most likely the Dialogues tab wrote a cell since this grid was loaded.
            reply = QMessageBox.question(
                self,
                tr("translation.changed_on_disk_title"),
                tr("translation.changed_on_disk", name=path.name),
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            )
            if reply != QMessageBox.StandardButton.Yes:
                return
        languages, rows = self._state()
        rows = [[cell.strip() for cell in row] for row in rows if row and row[0].strip()]
        write_table(path, languages, rows)
        self._loaded_mtime = path.stat().st_mtime
        self._dirty = False
        self.saved.emit(path)
        self.status_label.setText(tr("translation.saved", rel=path.relative_to(self.project_root).as_posix()))
