"""Dialogue editor tab — edit `dialogues/*.json`: lines, branching options, actions.

Ported from Semi-FantasyConsole's tortoisestudio/dialogue_editor.py. The on-disk
shape is described in dialogues.py / spec/dialogue-v0.md. A line's text is either
literal or a single `[t[key]]` placeholder; with a key set, the content box edits
that key's translations/*.csv cell for the selected language directly (CSV edits
are written on their own debounce and are not part of the dialogue undo history).
"""

from __future__ import annotations

import copy
from pathlib import Path

from PyQt6.QtCore import Qt, QTimer, pyqtSignal
from PyQt6.QtWidgets import (
    QFrame,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QInputDialog,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QStackedWidget,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from turtlestudio.dialogues import (
    ACTION_TYPES,
    COMPARE_OPS,
    DIALOGUES_DIR,
    Action,
    Dialogue,
    DialogueLine,
    DialogueOption,
    action_to_envelope,
    envelope_to_action,
    key_placeholder,
    list_dialogue_relpaths,
    load_dialogue,
    parse_text_key,
    save_dialogue,
    validate_dialogue,
)
from turtlestudio.edit_history import SnapshotHistory
from turtlestudio.i18n import tr
from turtlestudio.project import MANIFEST_NAME
from turtlestudio.translations_data import (
    all_keys,
    all_languages,
    apply_key_values,
    dialogue_translation_target,
    find_key,
)
from turtlestudio.engine_ui import (
    InspectorPage,
    bar_frame,
    engine_splitter,
    filter_box,
    hierarchy_list,
    inspector_scroll,
    section_title,
    side_panel,
)
from turtlestudio.theme import set_role

_NO_ACTION = "(none)"
_TYPE_CHOICES: tuple[str, ...] = (_NO_ACTION, *ACTION_TYPES)
_STEM_CHARS = set("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_-")


def _parse_literal(text: str) -> object:
    """Best-effort JSON-literal inference for a plain-text field (bool/int/float/str)."""
    stripped = text.strip()
    if stripped.lower() == "true":
        return True
    if stripped.lower() == "false":
        return False
    try:
        return int(stripped)
    except ValueError:
        pass
    try:
        return float(stripped)
    except ValueError:
        pass
    return text


def _literal_to_text(value: object) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    return str(value)


def _action_summary(envelope: dict) -> str:
    action = envelope_to_action(envelope)
    if action is None:
        return tr("dialogue.no_action")
    return f"{action.type}: {action.content}"


def _readonly_item(text: str, data: object) -> QTableWidgetItem:
    item = QTableWidgetItem(text)
    item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsEditable)
    item.setData(Qt.ItemDataRole.UserRole, data)
    return item


def _op_combo(op: str, on_change) -> QComboBox:
    combo = QComboBox()
    combo.addItems(COMPARE_OPS)
    idx = combo.findText(op)
    combo.setCurrentIndex(idx if idx >= 0 else 0)
    combo.currentTextChanged.connect(lambda _t: on_change())
    return combo


class ArgsEditor(QWidget):
    """Editable list of do_action call args: each a literal or a var lookup."""

    changed = pyqtSignal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.table = QTableWidget(0, 2)
        self.table.setHorizontalHeaderLabels([tr("dialogue.arg_kind"), tr("dialogue.arg_value")])
        self.table.verticalHeader().setVisible(False)
        self.table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        self.table.setMaximumHeight(120)
        self.table.itemChanged.connect(lambda _item: self.changed.emit())

        btn_add = QPushButton(tr("dialogue.arg_add"))
        btn_add.clicked.connect(lambda: self._append_row("literal", ""))
        btn_remove = QPushButton(tr("dialogue.arg_remove"))
        btn_remove.clicked.connect(self._remove_selected)

        btn_row = QHBoxLayout()
        btn_row.addWidget(btn_add)
        btn_row.addWidget(btn_remove)
        btn_row.addStretch()

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self.table)
        layout.addLayout(btn_row)

    def _append_row(self, kind: str, value: object, *, emit: bool = True) -> None:
        row = self.table.rowCount()
        self.table.insertRow(row)
        combo = QComboBox()
        combo.addItems(["literal", "var"])
        idx = combo.findText(kind)
        combo.setCurrentIndex(idx if idx >= 0 else 0)
        combo.currentTextChanged.connect(lambda _t: self.changed.emit())
        self.table.setCellWidget(row, 0, combo)
        self.table.setItem(row, 1, QTableWidgetItem(_literal_to_text(value)))
        if emit:
            self.changed.emit()

    def _remove_selected(self) -> None:
        rows = sorted({idx.row() for idx in self.table.selectedIndexes()}, reverse=True)
        for row in rows:
            self.table.removeRow(row)
        if rows:
            self.changed.emit()

    def set_args(self, args: list) -> None:
        self.table.blockSignals(True)
        self.table.setRowCount(0)
        for arg in args:
            kind = arg.get("type", "literal") if isinstance(arg, dict) else "literal"
            value = arg.get("value") if isinstance(arg, dict) else arg
            self._append_row(kind, value, emit=False)
        self.table.blockSignals(False)

    def get_args(self) -> list[dict]:
        args = []
        for row in range(self.table.rowCount()):
            combo = self.table.cellWidget(row, 0)
            kind = combo.currentText() if combo else "literal"
            item = self.table.item(row, 1)
            text = item.text() if item else ""
            args.append({"type": kind, "value": text if kind == "var" else _parse_literal(text)})
        return args


class ActionEditorWidget(QWidget):
    """Editable action envelope: a type picker plus type-specific fields.

    Handles every type in dialogues.ACTION_TYPES; an unknown type round-trips
    unchanged so a hand-authored file never loses data just by being opened here.
    """

    changed = pyqtSignal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._other_content: dict = {}
        self._dialogue_choices: list[str] = []
        self._default_envelope: dict = {"action": False}

        self.combo_type = QComboBox()
        self.combo_type.addItems(_TYPE_CHOICES)
        self.combo_type.currentTextChanged.connect(self._on_type_changed)

        self.stack = QStackedWidget()
        self.stack.addWidget(self._hint_label(tr("dialogue.action_none_hint")))

        # var_set
        page = QWidget()
        form = QFormLayout(page)
        self.field_var = QLineEdit()
        self.field_var.setPlaceholderText(tr("dialogue.var_placeholder"))
        self.field_var.textChanged.connect(lambda _t: self.changed.emit())
        form.addRow(tr("dialogue.variable"), self.field_var)
        self.field_value = QLineEdit()
        self.field_value.setPlaceholderText(tr("dialogue.value_placeholder"))
        self.field_value.textChanged.connect(lambda _t: self.changed.emit())
        form.addRow(tr("dialogue.value"), self.field_value)
        self.stack.addWidget(page)

        # do_action
        page = QWidget()
        form = QFormLayout(page)
        self.field_function = QLineEdit()
        self.field_function.textChanged.connect(lambda _t: self.changed.emit())
        form.addRow(tr("dialogue.function"), self.field_function)
        self.args_editor = ArgsEditor()
        self.args_editor.changed.connect(self.changed.emit)
        form.addRow(tr("dialogue.args"), self.args_editor)
        self.stack.addWidget(page)

        # jumpdialog
        page = QWidget()
        form = QFormLayout(page)
        self.field_jump_id = QLineEdit()
        self.field_jump_id.setPlaceholderText(tr("dialogue.jump_placeholder"))
        self.field_jump_id.textChanged.connect(lambda _t: self.changed.emit())
        form.addRow(tr("dialogue.line_id"), self.field_jump_id)
        self.stack.addWidget(page)

        # changedialog
        page = QWidget()
        form = QFormLayout(page)
        self.field_change_path = QComboBox()
        self.field_change_path.setEditable(True)
        self.field_change_path.currentTextChanged.connect(lambda _t: self.changed.emit())
        form.addRow(tr("dialogue.dialogue_file"), self.field_change_path)
        self.stack.addWidget(page)

        # finishdialog
        self.stack.addWidget(self._hint_label(tr("dialogue.finish_hint")))

        # var_compare_text
        page = QWidget()
        col = QVBoxLayout(page)
        form = QFormLayout()
        self.field_compare_var = QLineEdit()
        self.field_compare_var.textChanged.connect(lambda _t: self.changed.emit())
        form.addRow(tr("dialogue.variable"), self.field_compare_var)
        col.addLayout(form)
        self.cases_table = QTableWidget(0, 2)
        self.cases_table.setHorizontalHeaderLabels([tr("dialogue.case_value"), tr("dialogue.action")])
        self.cases_table.verticalHeader().setVisible(False)
        self.cases_table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.cases_table.itemChanged.connect(lambda item: item.column() == 0 and self.changed.emit())
        self.cases_table.itemDoubleClicked.connect(
            lambda item: item.column() == 1 and self._edit_case_action(self.cases_table, 1)
        )
        col.addWidget(self.cases_table)
        row = QHBoxLayout()
        for label, slot in (
            (tr("dialogue.case_add"), self._add_text_case),
            (tr("dialogue.case_remove"), lambda: self._remove_selected_rows(self.cases_table)),
            (tr("dialogue.case_edit_action"), lambda: self._edit_case_action(self.cases_table, 1)),
        ):
            btn = QPushButton(label)
            btn.clicked.connect(slot)
            row.addWidget(btn)
        row.addStretch()
        col.addLayout(row)
        self.stack.addWidget(page)

        # var_compare_number
        page = QWidget()
        col = QVBoxLayout(page)
        form = QFormLayout()
        self.field_compare_number_var = QLineEdit()
        self.field_compare_number_var.textChanged.connect(lambda _t: self.changed.emit())
        form.addRow(tr("dialogue.variable"), self.field_compare_number_var)
        col.addLayout(form)
        col.addWidget(QLabel(tr("dialogue.cases_order_hint")))
        self.number_cases_table = QTableWidget(0, 3)
        self.number_cases_table.setHorizontalHeaderLabels(
            [tr("dialogue.case_op"), tr("dialogue.case_threshold"), tr("dialogue.action")]
        )
        self.number_cases_table.verticalHeader().setVisible(False)
        self.number_cases_table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        self.number_cases_table.itemChanged.connect(lambda item: item.column() == 1 and self.changed.emit())
        self.number_cases_table.itemDoubleClicked.connect(
            lambda item: item.column() == 2 and self._edit_case_action(self.number_cases_table, 2)
        )
        col.addWidget(self.number_cases_table)
        row = QHBoxLayout()
        for label, slot in (
            (tr("dialogue.case_add"), self._add_number_case),
            (tr("dialogue.case_remove"), lambda: self._remove_selected_rows(self.number_cases_table)),
            (tr("dialogue.move_up"), lambda: self._move_number_case(-1)),
            (tr("dialogue.move_down"), lambda: self._move_number_case(1)),
            (tr("dialogue.case_edit_action"), lambda: self._edit_case_action(self.number_cases_table, 2)),
        ):
            btn = QPushButton(label)
            btn.clicked.connect(slot)
            row.addWidget(btn)
        row.addStretch()
        col.addLayout(row)
        default_group = QGroupBox(tr("dialogue.default_group"))
        default_layout = QHBoxLayout(default_group)
        self.default_summary_label = QLabel(_action_summary(self._default_envelope))
        btn_default = QPushButton(tr("dialogue.default_edit"))
        btn_default.clicked.connect(self._edit_default_action)
        default_layout.addWidget(self.default_summary_label, stretch=1)
        default_layout.addWidget(btn_default)
        col.addWidget(default_group)
        self.stack.addWidget(page)

        # Unknown type (kept as-is) — always the last page.
        self._unknown_label = self._hint_label("")
        set_role(self._unknown_label, "attention")
        self.stack.addWidget(self._unknown_label)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        type_row = QHBoxLayout()
        type_row.addWidget(QLabel(tr("dialogue.action_type")))
        type_row.addWidget(self.combo_type, stretch=1)
        layout.addLayout(type_row)
        layout.addWidget(self.stack)

    @staticmethod
    def _hint_label(text: str) -> QLabel:
        label = QLabel(text)
        set_role(label, "muted")
        label.setWordWrap(True)
        return label

    def set_dialogue_choices(self, paths: list[str]) -> None:
        self._dialogue_choices = paths
        current = self.field_change_path.currentText()
        self.field_change_path.blockSignals(True)
        self.field_change_path.clear()
        self.field_change_path.addItems(paths)
        self.field_change_path.setEditText(current)
        self.field_change_path.blockSignals(False)

    def _on_type_changed(self, text: str) -> None:
        if text in _TYPE_CHOICES:
            self.stack.setCurrentIndex(_TYPE_CHOICES.index(text))
        else:
            self.stack.setCurrentIndex(self.stack.count() - 1)
        self.changed.emit()

    # -- case tables ----------------------------------------------------------

    def _add_text_case(self, value: str = "value", envelope: dict | None = None, *, emit: bool = True) -> None:
        envelope = envelope or {"action": False}
        row = self.cases_table.rowCount()
        self.cases_table.insertRow(row)
        self.cases_table.setItem(row, 0, QTableWidgetItem(value))
        self.cases_table.setItem(row, 1, _readonly_item(_action_summary(envelope), envelope))
        if emit:
            self.changed.emit()

    def _add_number_case(self, op: str = "==", threshold: object = 0, envelope: dict | None = None, *, emit: bool = True) -> None:
        envelope = envelope or {"action": False}
        row = self.number_cases_table.rowCount()
        self.number_cases_table.insertRow(row)
        self.number_cases_table.setCellWidget(row, 0, _op_combo(op, self.changed.emit))
        self.number_cases_table.setItem(row, 1, QTableWidgetItem(_literal_to_text(threshold)))
        self.number_cases_table.setItem(row, 2, _readonly_item(_action_summary(envelope), envelope))
        if emit:
            self.changed.emit()

    def _remove_selected_rows(self, table: QTableWidget) -> None:
        rows = sorted({idx.row() for idx in table.selectedIndexes()}, reverse=True)
        for row in rows:
            table.removeRow(row)
        if rows:
            self.changed.emit()

    def _move_number_case(self, delta: int) -> None:
        table = self.number_cases_table
        row = table.currentRow()
        target = row + delta
        if row < 0 or not (0 <= target < table.rowCount()):
            return
        combo = table.cellWidget(row, 0)
        op = combo.currentText() if combo else COMPARE_OPS[0]
        threshold_item = table.takeItem(row, 1)
        action_item = table.takeItem(row, 2)
        table.removeRow(row)
        table.insertRow(target)
        table.setCellWidget(target, 0, _op_combo(op, self.changed.emit))
        table.setItem(target, 1, threshold_item)
        table.setItem(target, 2, action_item)
        table.setCurrentCell(target, 1)
        self.changed.emit()

    def _edit_case_action(self, table: QTableWidget, column: int) -> None:
        row = table.currentRow()
        if row < 0:
            return
        item = table.item(row, column)
        envelope = item.data(Qt.ItemDataRole.UserRole) or {"action": False}
        dialog = ActionDialog(envelope_to_action(envelope), tr("dialogue.edit_case_action_title"), self, self._dialogue_choices)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            new_envelope = action_to_envelope(dialog.result_action())
            item.setData(Qt.ItemDataRole.UserRole, new_envelope)
            item.setText(_action_summary(new_envelope))
            self.changed.emit()

    def _edit_default_action(self) -> None:
        dialog = ActionDialog(
            envelope_to_action(self._default_envelope), tr("dialogue.edit_default_action_title"), self, self._dialogue_choices
        )
        if dialog.exec() == QDialog.DialogCode.Accepted:
            self._default_envelope = action_to_envelope(dialog.result_action())
            self.default_summary_label.setText(_action_summary(self._default_envelope))
            self.changed.emit()

    # -- load / save ----------------------------------------------------------

    def set_action(self, action: Action | None) -> None:
        self.blockSignals(True)
        self._other_content = {}
        for field in (self.field_var, self.field_value, self.field_function, self.field_jump_id,
                      self.field_compare_var, self.field_compare_number_var):
            field.clear()
        self.args_editor.set_args([])
        self.field_change_path.setEditText("")
        self.cases_table.setRowCount(0)
        self.number_cases_table.setRowCount(0)
        self._default_envelope = {"action": False}
        # Drop any unknown type a previous action added to the combo.
        while self.combo_type.count() > len(_TYPE_CHOICES):
            self.combo_type.removeItem(self.combo_type.count() - 1)

        content = action.content if action is not None else {}
        kind = action.type if action is not None else _NO_ACTION
        if kind == "var_set":
            self.field_var.setText(str(content.get("var", "")))
            self.field_value.setText(_literal_to_text(content.get("value", "")))
        elif kind == "do_action":
            self.field_function.setText(str(content.get("function", "")))
            self.args_editor.set_args(list(content.get("value", []) or []))
        elif kind == "jumpdialog":
            self.field_jump_id.setText(str(content.get("id", "")))
        elif kind == "changedialog":
            self.field_change_path.setEditText(str(content.get("path", "")))
        elif kind == "var_compare_text":
            self.field_compare_var.setText(str(content.get("var", "")))
            for value, envelope in (content.get("values") or {}).items():
                self._add_text_case(str(value), envelope if isinstance(envelope, dict) else None, emit=False)
        elif kind == "var_compare_number":
            self.field_compare_number_var.setText(str(content.get("var", "")))
            for case in content.get("cases") or []:
                if isinstance(case, dict):
                    env = case.get("action")
                    self._add_number_case(
                        str(case.get("op", COMPARE_OPS[0])), case.get("threshold", 0),
                        env if isinstance(env, dict) else None, emit=False,
                    )
            default = content.get("default")
            self._default_envelope = default if isinstance(default, dict) else {"action": False}
        elif kind not in _TYPE_CHOICES:
            self._other_content = content
            self.combo_type.addItem(kind)
            self._unknown_label.setText(tr("dialogue.unknown_action_type", type=kind))
        self.default_summary_label.setText(_action_summary(self._default_envelope))
        self.combo_type.setCurrentText(kind)
        self._on_type_changed(kind)
        self.blockSignals(False)

    def get_action(self) -> Action | None:
        t = self.combo_type.currentText()
        if t == _NO_ACTION:
            return None
        if t == "var_set":
            return Action("var_set", {"var": self.field_var.text().strip(), "value": _parse_literal(self.field_value.text())})
        if t == "do_action":
            return Action("do_action", {"function": self.field_function.text().strip(), "value": self.args_editor.get_args()})
        if t == "jumpdialog":
            return Action("jumpdialog", {"id": self.field_jump_id.text().strip()})
        if t == "changedialog":
            return Action("changedialog", {"path": self.field_change_path.currentText().strip()})
        if t == "finishdialog":
            return Action("finishdialog", {})
        if t == "var_compare_text":
            values = {}
            for row in range(self.cases_table.rowCount()):
                key_item = self.cases_table.item(row, 0)
                key = key_item.text().strip() if key_item else ""
                if key:
                    action_item = self.cases_table.item(row, 1)
                    values[key] = action_item.data(Qt.ItemDataRole.UserRole) if action_item else {"action": False}
            return Action("var_compare_text", {"var": self.field_compare_var.text().strip(), "values": values})
        if t == "var_compare_number":
            cases = []
            for row in range(self.number_cases_table.rowCount()):
                combo = self.number_cases_table.cellWidget(row, 0)
                threshold_item = self.number_cases_table.item(row, 1)
                action_item = self.number_cases_table.item(row, 2)
                cases.append({
                    "op": combo.currentText() if combo else COMPARE_OPS[0],
                    "threshold": _parse_literal(threshold_item.text() if threshold_item else "0"),
                    "action": action_item.data(Qt.ItemDataRole.UserRole) if action_item else {"action": False},
                })
            return Action("var_compare_number", {
                "var": self.field_compare_number_var.text().strip(),
                "cases": cases,
                "default": self._default_envelope,
            })
        return Action(t, copy.deepcopy(self._other_content))


class ActionDialog(QDialog):
    """Modal wrapper around ActionEditorWidget, used for option and case actions."""

    def __init__(
        self,
        action: Action | None,
        title: str,
        parent: QWidget | None = None,
        dialogue_choices: list[str] | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle(title)
        self.editor = ActionEditorWidget()
        self.editor.set_dialogue_choices(dialogue_choices or [])
        self.editor.set_action(action)

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)

        layout = QVBoxLayout(self)
        layout.addWidget(self.editor)
        layout.addWidget(buttons)
        self.resize(460, 380)

    def result_action(self) -> Action | None:
        return self.editor.get_action()


class OptionsEditor(QWidget):
    """Editable list of a line's branching options (text + per-option action)."""

    changed = pyqtSignal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._dialogue_choices: list[str] = []

        self.table = QTableWidget(0, 2)
        self.table.setHorizontalHeaderLabels([tr("dialogue.option_text"), tr("dialogue.action")])
        self.table.verticalHeader().setVisible(False)
        self.table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.table.setToolTip(tr("dialogue.option_text_tooltip"))
        self.table.itemChanged.connect(lambda _item: self.changed.emit())
        self.table.itemDoubleClicked.connect(lambda item: item.column() == 1 and self._edit_selected_action())

        btn_row = QHBoxLayout()
        for label, slot in (
            (tr("dialogue.option_add"), self._add_option),
            (tr("dialogue.option_remove"), self._remove_selected),
            (tr("dialogue.option_edit_action"), self._edit_selected_action),
        ):
            btn = QPushButton(label)
            btn.clicked.connect(slot)
            btn_row.addWidget(btn)
        btn_row.addStretch()

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self.table)
        layout.addLayout(btn_row)

    def set_dialogue_choices(self, paths: list[str]) -> None:
        self._dialogue_choices = paths

    @staticmethod
    def _action_item(action: Action | None) -> QTableWidgetItem:
        return _readonly_item(tr("dialogue.no_action") if action is None else action.type, action)

    def _append(self, option: DialogueOption) -> None:
        row = self.table.rowCount()
        self.table.insertRow(row)
        self.table.setItem(row, 0, QTableWidgetItem(option.text))
        self.table.setItem(row, 1, self._action_item(option.action))

    def _add_option(self) -> None:
        self._append(DialogueOption(text=tr("dialogue.option_default_text")))
        self.changed.emit()

    def _remove_selected(self) -> None:
        rows = sorted({idx.row() for idx in self.table.selectedIndexes()}, reverse=True)
        for row in rows:
            self.table.removeRow(row)
        if rows:
            self.changed.emit()

    def _edit_selected_action(self) -> None:
        row = self.table.currentRow()
        if row < 0:
            return
        item = self.table.item(row, 1)
        current = item.data(Qt.ItemDataRole.UserRole) if item else None
        dialog = ActionDialog(current, tr("dialogue.edit_option_action_title"), self, self._dialogue_choices)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            self.table.setItem(row, 1, self._action_item(dialog.result_action()))
            self.changed.emit()

    def set_options(self, options: list[DialogueOption]) -> None:
        self.table.blockSignals(True)
        self.table.setRowCount(0)
        for option in options:
            self._append(option)
        self.table.blockSignals(False)

    def get_options(self) -> list[DialogueOption]:
        options = []
        for row in range(self.table.rowCount()):
            text_item = self.table.item(row, 0)
            action_item = self.table.item(row, 1)
            options.append(DialogueOption(
                text=text_item.text() if text_item else "",
                action=copy.deepcopy(action_item.data(Qt.ItemDataRole.UserRole)) if action_item else None,
            ))
        return options


class DialogueLinePanel(QWidget):
    """Editor for a single DialogueLine: speaker/icon/id, text, action, options.

    The Text group shows a "translation key" field plus a language picker and a
    content box bound to that (key, language) CSV cell. Clearing the key falls
    back to literal text, edited directly in the content box.
    """

    changed = pyqtSignal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._loading = False
        self.project_root = Path(".")
        self._current_key_path: Path | None = None
        self._key_target_cache: dict[str, Path] = {}
        self._last_applied_key = ""
        self._active_language = ""
        self._content_dirty = False
        self._dialogue_stem = ""

        self._flush_timer = QTimer(self)
        self._flush_timer.setSingleShot(True)
        self._flush_timer.setInterval(500)
        self._flush_timer.timeout.connect(self.flush_pending_content)

        form = QFormLayout()
        self.field_speaker = QLineEdit()
        self.field_speaker.textChanged.connect(self._emit_changed)
        form.addRow(tr("dialogue.speaker"), self.field_speaker)

        self.field_icon = QLineEdit()
        self.field_icon.setPlaceholderText(tr("dialogue.icon_placeholder"))
        self.field_icon.textChanged.connect(self._emit_changed)
        form.addRow(tr("dialogue.icon"), self.field_icon)

        self.field_id = QLineEdit()
        self.field_id.setPlaceholderText(tr("dialogue.line_id_placeholder"))
        self.field_id.textChanged.connect(self._emit_changed)
        form.addRow(tr("dialogue.line_id"), self.field_id)

        text_group = QGroupBox(tr("dialogue.text_group"))
        text_layout = QVBoxLayout(text_group)
        key_row = QHBoxLayout()
        key_row.addWidget(QLabel(tr("dialogue.translation_key")))
        self.field_text_key = QComboBox()
        self.field_text_key.setEditable(True)
        self.field_text_key.setMaximumWidth(220)
        self.field_text_key.lineEdit().setPlaceholderText(tr("dialogue.key_placeholder"))
        # Resolve on commit (Enter/blur/pick), not per keystroke — otherwise each
        # partial key would be looked up (and new CSV rows created) mid-typing.
        self.field_text_key.lineEdit().editingFinished.connect(self._commit_key_field)
        self.field_text_key.textActivated.connect(lambda _t: self._commit_key_field())
        key_row.addWidget(self.field_text_key)

        self.field_text_key_file = QLineEdit()
        self.field_text_key_file.setReadOnly(True)
        self.field_text_key_file.setPlaceholderText(tr("dialogue.key_file_placeholder"))
        set_role(self.field_text_key_file, "muted")
        self.field_text_key_file.setToolTip(tr("dialogue.key_file_tooltip"))
        key_row.addWidget(self.field_text_key_file)
        key_row.addStretch()
        key_row.addWidget(QLabel(tr("dialogue.language")))
        self.language_selector = QComboBox()
        self.language_selector.currentTextChanged.connect(self._on_language_changed)
        key_row.addWidget(self.language_selector)
        text_layout.addLayout(key_row)

        self.field_text_content = QPlainTextEdit()
        self.field_text_content.setMinimumHeight(90)
        self.field_text_content.setPlaceholderText(tr("dialogue.content_placeholder"))
        self.field_text_content.textChanged.connect(self._on_content_changed)
        text_layout.addWidget(self.field_text_content)

        action_group = QGroupBox(tr("dialogue.line_action_group"))
        action_layout = QVBoxLayout(action_group)
        self.action_editor = ActionEditorWidget()
        self.action_editor.changed.connect(self._emit_changed)
        action_layout.addWidget(self.action_editor)

        options_group = QGroupBox(tr("dialogue.options_group"))
        options_layout = QVBoxLayout(options_group)
        self.options_editor = OptionsEditor()
        self.options_editor.changed.connect(self._emit_changed)
        options_layout.addWidget(self.options_editor)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addLayout(form)
        layout.addWidget(text_group)
        layout.addWidget(action_group)
        layout.addWidget(options_group, stretch=1)

    def set_project_root(self, project_root: Path) -> None:
        self.project_root = project_root
        self._key_target_cache = {}
        self.refresh_known_keys()

    def refresh_known_keys(self) -> None:
        current = self.field_text_key.currentText()
        self.field_text_key.blockSignals(True)
        self.field_text_key.clear()
        self.field_text_key.addItems(all_keys(self.project_root))
        self.field_text_key.setCurrentText(current)
        self.field_text_key.blockSignals(False)

    def reload_key_content(self) -> None:
        """Re-read the current key's row (file, languages, text) after the CSVs
        were edited elsewhere, e.g. in the Translations tab."""
        self.flush_pending_content()
        self._key_target_cache = {}
        self.refresh_known_keys()
        if self._last_applied_key:
            self._apply_key(self._last_applied_key)

    def set_dialogue_choices(self, paths: list[str]) -> None:
        self.action_editor.set_dialogue_choices(paths)
        self.options_editor.set_dialogue_choices(paths)

    def set_current_dialogue_stem(self, stem: str) -> None:
        """Stem of the open dialogue file — where a brand-new key typed here is
        filed (see translations_data.dialogue_translation_target)."""
        self._dialogue_stem = stem

    def _emit_changed(self) -> None:
        if not self._loading:
            self.changed.emit()

    # -- translation key / language / content ---------------------------------

    def _resolve_target_path(self, key: str) -> Path:
        if key in self._key_target_cache:
            return self._key_target_cache[key]
        loc = find_key(self.project_root, key)
        path = loc.path if loc is not None else dialogue_translation_target(
            self.project_root, self._dialogue_stem or "dialogue"
        )
        self._key_target_cache[key] = path
        return path

    def _apply_key(self, key: str) -> None:
        # Any pending edit belongs to the previously active (key, language).
        self.flush_pending_content()
        if not key:
            self._current_key_path = None
            self._active_language = ""
            self.language_selector.setEnabled(False)
            self.field_text_key_file.clear()
            self._loading = True
            self.language_selector.clear()
            self._loading = False
            return
        path = self._resolve_target_path(key)
        self._current_key_path = path
        try:
            self.field_text_key_file.setText(path.relative_to(self.project_root).as_posix())
        except ValueError:
            self.field_text_key_file.setText(str(path))
        loc = find_key(self.project_root, key)
        languages = loc.languages if loc else (all_languages(self.project_root) or ["en"])
        self._loading = True
        current = self.language_selector.currentText()
        self.language_selector.clear()
        self.language_selector.addItems(languages)
        idx = self.language_selector.findText(current)
        self.language_selector.setCurrentIndex(idx if idx >= 0 else 0)
        self._loading = False
        self.language_selector.setEnabled(True)
        self._refresh_content_for_current_language()

    def _refresh_content_for_current_language(self) -> None:
        key = self.field_text_key.currentText().strip()
        lang = self.language_selector.currentText()
        value = ""
        if key and lang:
            loc = find_key(self.project_root, key)
            if loc is not None:
                value = loc.values.get(lang, "")
        self._loading = True
        self.field_text_content.setPlainText(value)
        self._loading = False
        self._active_language = lang
        self._content_dirty = False

    def _commit_key_field(self) -> None:
        if self._loading:
            return
        key = self.field_text_key.currentText().strip()
        if key == self._last_applied_key:
            return
        self.flush_pending_content()
        self._last_applied_key = key
        self._apply_key(key)
        self._emit_changed()

    def _on_language_changed(self, _text: str) -> None:
        if self._loading:
            return
        self.flush_pending_content()
        self._refresh_content_for_current_language()

    def _on_content_changed(self) -> None:
        if self._loading:
            return
        if self._last_applied_key:
            self._content_dirty = True
            self._flush_timer.start()
        else:
            self._emit_changed()

    def flush_pending_content(self) -> None:
        self._flush_timer.stop()
        if not self._content_dirty:
            return
        key = self._last_applied_key
        lang = self._active_language
        self._content_dirty = False
        if not key or not lang or self._current_key_path is None:
            return
        apply_key_values(self._current_key_path, {(key, lang): self.field_text_content.toPlainText()})

    # -- line load / save -----------------------------------------------------

    def set_line(self, line: DialogueLine) -> None:
        self.flush_pending_content()
        self._loading = True
        self.field_speaker.setText(line.speaker)
        self.field_icon.setText(line.icon)
        self.field_id.setText(line.id)
        key = parse_text_key(line.text)
        self.field_text_key.setCurrentText(key)
        self._last_applied_key = key
        if not key:
            self.field_text_content.setPlainText(line.text)
            self.language_selector.clear()
            self.language_selector.setEnabled(False)
            self.field_text_key_file.clear()
            self._current_key_path = None
        self.action_editor.set_action(line.action)
        self.options_editor.set_options(line.options)
        self._loading = False
        if key:
            self._apply_key(key)

    def get_line(self) -> DialogueLine:
        key = self._last_applied_key
        text = key_placeholder(key) if key else self.field_text_content.toPlainText()
        return DialogueLine(
            speaker=self.field_speaker.text(),
            text=text,
            icon=self.field_icon.text().strip(),
            id=self.field_id.text().strip(),
            options=self.options_editor.get_options(),
            action=self.action_editor.get_action(),
        )


def _line_summary(line: DialogueLine, index: int) -> str:
    speaker = line.speaker or tr("dialogue.no_speaker")
    text = (line.text[:40] + "…") if len(line.text) > 40 else line.text
    tag = f" [{line.id}]" if line.id else ""
    branch = "  ⤷ " + tr("dialogue.options_count", n=len(line.options)) if line.options else ""
    action = f"  ⚙ {line.action.type}" if line.action else ""
    return f"{index + 1}. {speaker}{tag}: {text}{branch}{action}"


class DialogueEditorWidget(QWidget):
    """Laid out like the other engine-style editors: Hierarchy (dialogues/*.json) |
    the open dialogue's lines, in order | Inspector (the selected line)."""

    saved = pyqtSignal(Path)

    def __init__(self, project_root: Path, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.project_root = project_root
        self._dialogue: Dialogue | None = None
        self._current_path: Path | None = None
        self._current_line_index: int | None = None
        self._dirty = False
        self._loading = False
        self._history = SnapshotHistory()

        # Field edits are grouped into one undo step once typing pauses.
        self._commit_timer = QTimer(self)
        self._commit_timer.setSingleShot(True)
        self._commit_timer.setInterval(600)
        self._commit_timer.timeout.connect(self._commit_history)

        self.file_list = hierarchy_list()
        self.file_list.currentItemChanged.connect(self._on_file_selected)

        self.btn_new_file = QPushButton(tr("dialogue.new_file"))
        self.btn_new_file.clicked.connect(self._new_file)
        self.btn_delete_file = QPushButton(tr("dialogue.delete_file"))
        self.btn_delete_file.clicked.connect(self._delete_file)

        file_btn_row = QVBoxLayout()
        file_btn_row.setSpacing(4)
        file_btn_row.addWidget(self.btn_new_file)
        file_btn_row.addWidget(self.btn_delete_file)

        hierarchy, file_col = side_panel("HierarchyPanel", tr("scene.panel_hierarchy"), 200)
        file_col.addWidget(section_title(f"{DIALOGUES_DIR}/*.json"))
        file_col.addWidget(filter_box(self.file_list, tr("scene.object_filter_placeholder")))
        file_col.addWidget(self.file_list, stretch=1)
        file_col.addLayout(file_btn_row)

        self.lines_list = QListWidget()
        self.lines_list.setObjectName("ScriptList")
        self.lines_list.setWordWrap(True)
        self.lines_list.currentRowChanged.connect(self._on_line_selected)

        self.btn_add_line = QPushButton(tr("dialogue.line_add"))
        self.btn_add_line.clicked.connect(self._add_line)
        self.btn_remove_line = QPushButton(tr("dialogue.line_remove"))
        self.btn_remove_line.clicked.connect(self._remove_line)
        self.btn_move_up = QPushButton(tr("dialogue.move_up"))
        self.btn_move_up.clicked.connect(lambda: self._move_line(-1))
        self.btn_move_down = QPushButton(tr("dialogue.move_down"))
        self.btn_move_down.clicked.connect(lambda: self._move_line(1))

        lines_bar, lines_btn_row = bar_frame("ViewportBar")
        lines_btn_row.addWidget(section_title(tr("dialogue.lines")))
        lines_btn_row.addSpacing(8)
        for btn in (self.btn_add_line, self.btn_remove_line, self.btn_move_up, self.btn_move_down):
            lines_btn_row.addWidget(btn)
        lines_btn_row.addStretch()

        self.line_panel = DialogueLinePanel()
        self.line_panel.changed.connect(self._on_line_panel_changed)

        line_page = InspectorPage(tr("dialogue.inspector_line"))
        line_page.content_layout().addWidget(self.line_panel)
        # the line panel's translation row is wide: size the inspector to fit it
        inspector, i_body = side_panel(
            "InspectorPanel", tr("scene.panel_inspector"), max(380, self.line_panel.minimumSizeHint().width() + 40)
        )
        i_body.setContentsMargins(0, 0, 0, 0)
        i_body.addWidget(inspector_scroll(line_page), stretch=1)

        self.btn_save = QPushButton(tr("dialogue.save"))
        self.btn_save.clicked.connect(self.save)

        self.warnings_label = QLabel()
        set_role(self.warnings_label, "attention")
        self.warnings_label.setWordWrap(True)
        self.warnings_label.setVisible(False)

        self.status_label = QLabel(tr("dialogue.no_project"))
        set_role(self.status_label, "hint")

        top_bar, top_row = bar_frame()
        top_row.addWidget(self.btn_save)
        top_row.addStretch()
        top_row.addWidget(self.status_label)

        center = QFrame()
        center.setObjectName("ViewportPanel")
        center_col = QVBoxLayout(center)
        center_col.setContentsMargins(0, 0, 0, 0)
        center_col.setSpacing(0)
        center_col.addWidget(lines_bar)
        center_col.addWidget(self.lines_list, stretch=1)
        self.warnings_label.setContentsMargins(8, 4, 8, 4)
        center_col.addWidget(self.warnings_label)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(6, 6, 6, 6)
        layout.setSpacing(6)
        layout.addWidget(top_bar)
        layout.addWidget(engine_splitter(hierarchy, center, inspector, sizes=[220, 560, 560]), stretch=1)

        self._set_dialogue_enabled(False)

    # -- project / file list ------------------------------------------------

    def set_project_root(self, project_root: Path) -> None:
        self.project_root = project_root
        self._current_path = None
        self._dialogue = None
        self._dirty = False
        self.line_panel.set_project_root(project_root)
        self.refresh()

    def flush_pending_translation_edits(self) -> None:
        """Commit any in-flight [t[key]] content edit to its CSV now. Call before
        leaving this tab via the workspace tab bar, which bypasses this widget's
        own line/file-switch flush points."""
        self.line_panel.flush_pending_content()

    def reload_translations(self) -> None:
        self.line_panel.reload_key_content()

    def refresh(self) -> None:
        dialogues_dir = self.project_root / DIALOGUES_DIR
        files = sorted(dialogues_dir.glob("*.json")) if dialogues_dir.is_dir() else []

        previous = self._current_path
        self.file_list.blockSignals(True)
        self.file_list.clear()
        for f in files:
            item = QListWidgetItem(f.stem)
            item.setData(Qt.ItemDataRole.UserRole, str(f))
            item.setToolTip(f.relative_to(self.project_root).as_posix())
            self.file_list.addItem(item)
        self.file_list.blockSignals(False)

        self.line_panel.set_dialogue_choices(list_dialogue_relpaths(self.project_root))
        self.line_panel.refresh_known_keys()

        if previous is None or not self._select_file(previous, emit=False):
            self._clear_open_dialogue()
            if self.file_list.count():
                self.file_list.setCurrentRow(0)

        self.status_label.setText(tr("dialogue.file_count", n=len(files), dir=DIALOGUES_DIR))

    def open_dialogue(self, stem: str) -> None:
        self.refresh()
        self._select_file(self.project_root / DIALOGUES_DIR / f"{stem}.json")

    def _select_file(self, path: Path, *, emit: bool = True) -> bool:
        for row in range(self.file_list.count()):
            item = self.file_list.item(row)
            if item.data(Qt.ItemDataRole.UserRole) == str(path):
                if not emit:
                    self.file_list.blockSignals(True)
                self.file_list.setCurrentItem(item)
                self.file_list.blockSignals(False)
                return True
        return False

    def has_unsaved_changes(self) -> bool:
        return self._dirty

    def _set_dialogue_enabled(self, enabled: bool) -> None:
        for w in (self.lines_list, self.btn_add_line, self.btn_remove_line,
                  self.btn_move_up, self.btn_move_down, self.line_panel, self.btn_save):
            w.setEnabled(enabled)

    def _clear_open_dialogue(self) -> None:
        self._current_path = None
        self._dialogue = None
        self._current_line_index = None
        self.lines_list.clear()
        self._set_dialogue_enabled(False)
        self.line_panel.set_current_dialogue_stem("")
        self._update_warnings()

    # -- loading / selecting a file -------------------------------------------

    def _on_file_selected(self, current: QListWidgetItem | None, previous: QListWidgetItem | None) -> None:
        if current is previous:
            return
        self.line_panel.flush_pending_content()
        if self._dirty and previous is not None:
            reply = QMessageBox.question(
                self,
                tr("common.unsaved_changes"),
                tr("dialogue.unsaved_switch"),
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
            self._clear_open_dialogue()
            return
        self._load_dialogue(Path(current.data(Qt.ItemDataRole.UserRole)))

    def _load_dialogue(self, path: Path) -> None:
        try:
            dialogue = load_dialogue(path)
        except (OSError, ValueError) as exc:
            QMessageBox.warning(self, tr("dialogue.load_error_title"), tr("dialogue.load_error", name=path.name, error=exc))
            self._clear_open_dialogue()
            return
        self._dialogue = dialogue
        self._current_path = path
        self.line_panel.set_current_dialogue_stem(path.stem)
        self._current_line_index = None
        self._dirty = False
        self._set_dialogue_enabled(True)
        self._history.reset(self._snapshot())
        self._rebuild_lines_list(0 if dialogue.lines else None)

    def _rebuild_lines_list(self, select_row: int | None) -> None:
        self._loading = True
        self.lines_list.blockSignals(True)
        self.lines_list.clear()
        for i, line in enumerate(self._dialogue.lines):
            self.lines_list.addItem(_line_summary(line, i))
        self.lines_list.blockSignals(False)
        self._loading = False
        if select_row is not None and 0 <= select_row < self.lines_list.count():
            # Signals blocked + explicit call: setCurrentRow wouldn't fire when the
            # row number is unchanged, yet the line at that row may be different.
            self.lines_list.blockSignals(True)
            self.lines_list.setCurrentRow(select_row)
            self.lines_list.blockSignals(False)
            self._on_line_selected(select_row)
        else:
            self._current_line_index = None
            self.line_panel.set_line(DialogueLine())
            self.line_panel.setEnabled(False)
        self._update_warnings()

    def _update_warnings(self) -> None:
        warnings = validate_dialogue(self._dialogue) if self._dialogue is not None else []
        self.warnings_label.setVisible(bool(warnings))
        self.warnings_label.setText("⚠ " + "\n⚠ ".join(warnings) if warnings else "")

    # -- line selection / editing ---------------------------------------------

    def _on_line_selected(self, row: int) -> None:
        if self._loading or self._dialogue is None:
            return
        self._flush_commit()
        self._current_line_index = row if 0 <= row < len(self._dialogue.lines) else None
        if self._current_line_index is None:
            return
        self.line_panel.setEnabled(True)
        self.line_panel.set_line(self._dialogue.lines[self._current_line_index])

    def _on_line_panel_changed(self) -> None:
        if self._dialogue is None or self._current_line_index is None:
            return
        idx = self._current_line_index
        self._dialogue.lines[idx] = self.line_panel.get_line()
        self._dirty = True
        self._loading = True
        self.lines_list.item(idx).setText(_line_summary(self._dialogue.lines[idx], idx))
        self._loading = False
        self._update_warnings()
        self._commit_timer.start()

    def _structural_edit(self, select_row: int | None) -> None:
        self._dirty = True
        self._rebuild_lines_list(select_row)
        self._commit_history()

    def _add_line(self) -> None:
        if self._dialogue is None:
            return
        self._flush_commit()
        insert_at = self._current_line_index + 1 if self._current_line_index is not None else len(self._dialogue.lines)
        self._dialogue.lines.insert(insert_at, DialogueLine())
        self._structural_edit(insert_at)

    def _remove_line(self) -> None:
        if self._dialogue is None or self._current_line_index is None:
            return
        self._flush_commit()
        row = self._current_line_index
        del self._dialogue.lines[row]
        self._structural_edit(min(row, len(self._dialogue.lines) - 1) if self._dialogue.lines else None)

    def _move_line(self, delta: int) -> None:
        if self._dialogue is None or self._current_line_index is None:
            return
        row = self._current_line_index
        target = row + delta
        if not (0 <= target < len(self._dialogue.lines)):
            return
        self._flush_commit()
        lines = self._dialogue.lines
        lines[row], lines[target] = lines[target], lines[row]
        self._structural_edit(target)

    # -- undo / redo ------------------------------------------------------------

    def _snapshot(self) -> list[DialogueLine]:
        return copy.deepcopy(self._dialogue.lines) if self._dialogue is not None else []

    def _commit_history(self) -> None:
        self._commit_timer.stop()
        if self._dialogue is not None:
            self._history.commit(self._snapshot())

    def _flush_commit(self) -> None:
        if self._commit_timer.isActive():
            self._commit_history()

    def _restore(self, state: list[DialogueLine] | None) -> None:
        if state is None or self._dialogue is None:
            return
        row = self._current_line_index
        self._dialogue.lines = state
        self._dirty = True
        if row is not None and state:
            row = min(row, len(state) - 1)
        self._rebuild_lines_list(row if state else None)

    def undo(self) -> None:
        self.line_panel.flush_pending_content()
        self._flush_commit()
        self._restore(self._history.undo())

    def redo(self) -> None:
        self._flush_commit()
        self._restore(self._history.redo())

    # -- file management ------------------------------------------------------

    def _new_file(self) -> None:
        if not (self.project_root / MANIFEST_NAME).is_file():
            QMessageBox.warning(self, tr("dialogue.new_title"), tr("dialogue.open_project_first"))
            return
        name, ok = QInputDialog.getText(self, tr("dialogue.new_title"), tr("dialogue.new_name_label"))
        name = name.strip()
        if not ok or not name:
            return
        if not name[0].isalpha() or not set(name) <= _STEM_CHARS or len(name) > 64:
            QMessageBox.warning(self, tr("dialogue.new_title"), tr("dialogue.invalid_name", name=name))
            return
        dest = self.project_root / DIALOGUES_DIR / f"{name}.json"
        if dest.exists():
            QMessageBox.warning(self, tr("dialogue.new_title"), tr("dialogue.already_exists", name=dest.name))
            return
        save_dialogue(Dialogue(lines=[]), dest)
        self.refresh()
        self._select_file(dest)

    def _delete_file(self) -> None:
        item = self.file_list.currentItem()
        if item is None:
            return
        path = Path(item.data(Qt.ItemDataRole.UserRole))
        reply = QMessageBox.question(
            self,
            tr("dialogue.delete_title"),
            tr("dialogue.delete_confirm", name=path.name),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )
        if reply != QMessageBox.StandardButton.Yes:
            return
        try:
            path.unlink()
        except OSError as exc:
            QMessageBox.warning(self, tr("dialogue.delete_title"), tr("dialogue.delete_error", name=path.name, error=exc))
            return
        self._current_path = None
        self._dialogue = None
        self._dirty = False
        self.refresh()

    # -- save ---------------------------------------------------------------

    def save(self) -> None:
        if self._current_path is None or self._dialogue is None:
            return
        self.line_panel.flush_pending_content()
        if self._current_line_index is not None:
            self._dialogue.lines[self._current_line_index] = self.line_panel.get_line()
        self._flush_commit()
        save_dialogue(self._dialogue, self._current_path)
        self._dirty = False
        self.saved.emit(self._current_path)
        self.status_label.setText(
            tr("dialogue.saved", rel=self._current_path.relative_to(self.project_root).as_posix())
        )
