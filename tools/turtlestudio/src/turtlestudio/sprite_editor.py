"""Sprite editor tab — paint `objects/Sprites/*.json` sprites, frame by frame."""

from __future__ import annotations

from enum import Enum
from pathlib import Path
from typing import Any

from PyQt6.QtCore import QSize, Qt, pyqtSignal
from PyQt6.QtGui import QColor, QIcon, QMouseEvent, QPainter, QPen
from PyQt6.QtWidgets import (
    QComboBox,
    QDialog,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QMenu,
    QMessageBox,
    QPushButton,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from turtlestudio.build import hex_line_to_rgb01, load_palette_lines
from turtlestudio.edit_history import SnapshotHistory
from turtlestudio.i18n import tr
from turtlestudio.palette_editor import PaletteGridWidget
from turtlestudio.palette_policy import (
    PALETTE_SIZE,
    TRANSPARENT_PALETTE_INDEX,
    clamp_paint_palette_index,
)
from turtlestudio.project import DEFAULT_EXAMPLE_PALETTE_REL
from turtlestudio.scene_editor import _tool_icon
from turtlestudio.sprite_import_dialog import SpriteImportDialog
from turtlestudio.sprite_picker_dialog import SpritePickerDialog
from turtlestudio.sprite_png_export import export_sprite_frames_to_png_dir
from turtlestudio.sprites import (
    MAX_BLOCKS_PER_AXIS,
    MAX_CELL_PX,
    MAX_SPRITE_FRAMES,
    MIN_CELL_PX,
    CELL_PX_STEP,
    DEFAULT_CELL_PX,
    list_sprite_json_stems,
    normalize_palette_rows,
    parse_sprite_all_frame_rows,
    read_sprite_file,
    save_indexed_pixels_sprite_json,
    sprite_pixel_dimensions,
    validate_sprite_id,
    write_empty_sprite_json,
)
from turtlestudio.engine_ui import (
    AssetHierarchy,
    InspectorPage,
    ZoomController,
    bar_frame,
    below_viewport_row,
    engine_splitter,
    inspector_panel,
    viewport_panel,
)
from turtlestudio.theme import set_role


class Tool(str, Enum):
    PENCIL = "pencil"
    ERASER = "eraser"
    EYEDROPPER = "eyedropper"
    BUCKET = "bucket"


class SpriteCanvas(QWidget):
    """Zoomed pixel-index grid; paints with the palette color at `current_index`."""

    changed = pyqtSignal()
    stroke_finished = pyqtSignal()
    tool_context_menu_requested = pyqtSignal(object)  # QPoint (global)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.rows: list[list[int]] = []
        self.palette: list[tuple[int, int, int]] = []
        self.cell_px = DEFAULT_CELL_PX
        self.zoom = 16
        self.tool = Tool.PENCIL
        self.current_index = 0
        self.origin_x = 0
        self.origin_y = 0
        self._drawing = False
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)

    def pixel_size(self) -> tuple[int, int]:
        ph = len(self.rows)
        pw = len(self.rows[0]) if ph else 0
        return pw, ph

    def set_sprite(
        self,
        rows: list[list[int]],
        palette: list[tuple[int, int, int]],
        *,
        cell_px: int,
        origin_x: int,
        origin_y: int,
    ) -> None:
        self.rows = rows
        self.palette = palette
        self.cell_px = max(1, cell_px)
        self.origin_x = origin_x
        self.origin_y = origin_y
        self._update_minimum_size()
        self.update()

    def set_zoom(self, zoom: int) -> None:
        self.zoom = max(1, min(48, zoom))
        self._update_minimum_size()
        self.update()

    def set_tool(self, tool: Tool) -> None:
        self.tool = tool

    def set_color_index(self, index: int) -> None:
        self.current_index = index

    def _update_minimum_size(self) -> None:
        pw, ph = self.pixel_size()
        # a fixed size, so the engine viewport (engine_ui.EngineViewport) centres it
        self.setFixedSize(max(1, pw) * self.zoom, max(1, ph) * self.zoom)

    def paintEvent(self, event) -> None:  # noqa: N802
        painter = QPainter(self)
        pw, ph = self.pixel_size()
        z = self.zoom
        painter.fillRect(self.rect(), QColor(26, 26, 46))
        for y in range(ph):
            row = self.rows[y]
            for x in range(pw):
                idx = row[x] if x < len(row) else TRANSPARENT_PALETTE_INDEX
                if idx == TRANSPARENT_PALETTE_INDEX:
                    shade = 60 if (x // 4 + y // 4) % 2 == 0 else 45
                    painter.fillRect(x * z, y * z, z, z, QColor(shade, shade, shade))
                elif idx < len(self.palette):
                    r, g, b = self.palette[idx]
                    painter.fillRect(x * z, y * z, z, z, QColor(r, g, b))

        if z >= 8:
            pen = QPen(QColor(0, 0, 0, 60))
            painter.setPen(pen)
            for x in range(0, pw + 1, self.cell_px):
                painter.drawLine(x * z, 0, x * z, ph * z)
            for y in range(0, ph + 1, self.cell_px):
                painter.drawLine(0, y * z, pw * z, y * z)

        # origin marker (sprite-space, bottom-left convention flipped to top-left for drawing)
        oy_top = ph - 1 - self.origin_y
        pen = QPen(QColor(255, 230, 50, 230))
        pen.setWidth(2)
        painter.setPen(pen)
        cx, cy = self.origin_x * z + z // 2, oy_top * z + z // 2
        painter.drawLine(cx - 6, cy, cx + 6, cy)
        painter.drawLine(cx, cy - 6, cx, cy + 6)
        painter.end()

    def _flood_fill(self, x0: int, y0: int) -> None:
        target = self.rows[y0][x0]
        if target == self.current_index:
            return
        pw, ph = self.pixel_size()
        stack = [(x0, y0)]
        seen: set[tuple[int, int]] = set()
        while stack:
            x, y = stack.pop()
            if (x, y) in seen or not (0 <= x < pw and 0 <= y < ph):
                continue
            if self.rows[y][x] != target:
                continue
            seen.add((x, y))
            self.rows[y][x] = self.current_index
            stack.extend(((x + 1, y), (x - 1, y), (x, y + 1), (x, y - 1)))
        self.changed.emit()
        self.update()

    def _paint_at(self, pos) -> None:
        pw, ph = self.pixel_size()
        if pw == 0 or ph == 0:
            return
        x = int(pos.x()) // self.zoom
        y = int(pos.y()) // self.zoom
        if not (0 <= x < pw and 0 <= y < ph):
            return
        if self.tool == Tool.EYEDROPPER:
            self.current_index = self.rows[y][x]
            return
        if self.tool == Tool.BUCKET:
            self._flood_fill(x, y)
            return
        idx = TRANSPARENT_PALETTE_INDEX if self.tool == Tool.ERASER else self.current_index
        if self.rows[y][x] != idx:
            self.rows[y][x] = idx
            self.changed.emit()
            self.update()

    def mousePressEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        if event.button() != Qt.MouseButton.LeftButton:
            return
        self._drawing = True
        self._paint_at(event.position())

    def mouseMoveEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        if self._drawing and self.tool != Tool.BUCKET:
            self._paint_at(event.position())

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        was_drawing = self._drawing
        self._drawing = False
        if was_drawing:
            # Un solo checkpoint de historial por trazo, no uno por pixel (`changed`
            # se emite por cada pixel pintado durante el arrastre).
            self.stroke_finished.emit()

    def contextMenuEvent(self, event) -> None:  # noqa: N802
        self.tool_context_menu_requested.emit(event.globalPos())
        event.accept()


def _sprite_icon_for(editor: "SpriteEditorWidget"):
    """Hierarchy icons: each sprite's thumbnail (in the open project)."""

    def icon_for(sprite_id: str) -> QIcon | None:
        from turtlestudio.sprite_picker_dialog import _build_thumbnail

        pix = _build_thumbnail(editor.project_root, sprite_id)
        return QIcon(pix) if pix is not None else None

    return icon_for


class SpriteEditorWidget(QWidget):
    saved = pyqtSignal(Path)

    def __init__(self, project_root: Path, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.project_root = project_root
        self.sprite_id: str = ""
        self.cell_px = DEFAULT_CELL_PX
        self.blocks_w = 1
        self.blocks_h = 1
        self.origin_x = 0
        self.origin_y = 0
        self.palette_rel = DEFAULT_EXAMPLE_PALETTE_REL
        self._frames: list[list[list[int]]] = []
        self._frame_index = 0
        self._dirty = False
        self._history = SnapshotHistory()
        self._restoring = False
        self._build_ui()

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def set_project_root(self, root: Path) -> None:
        self.project_root = root
        self.refresh_sprite_list()

    def refresh_sprite_list(self) -> None:
        current = self.combo_sprite.currentText()
        self.combo_sprite.blockSignals(True)
        self.combo_sprite.clear()
        stems = list_sprite_json_stems(self.project_root)
        self.combo_sprite.addItems(stems)
        self.combo_sprite.blockSignals(False)
        if stems:
            target = current if current in stems else stems[0]
            idx = self.combo_sprite.findText(target)
            self.combo_sprite.setCurrentIndex(max(idx, 0))
            self.open_sprite(self.combo_sprite.currentText())

    def open_sprite(self, stem: str) -> None:
        if not stem:
            return
        idx = self.combo_sprite.findText(stem)
        if idx < 0:
            self.refresh_sprite_list()
            idx = self.combo_sprite.findText(stem)
        if idx >= 0:
            self.combo_sprite.setCurrentIndex(idx)
        self._load_sprite(stem)

    def has_unsaved_changes(self) -> bool:
        return self._dirty

    # ------------------------------------------------------------------
    # Build UI
    # ------------------------------------------------------------------

    def _build_ui(self) -> None:
        outer = QVBoxLayout(self)
        outer.setContentsMargins(6, 6, 6, 6)

        top_bar, top_row = bar_frame()
        self.combo_sprite = QComboBox()
        self.combo_sprite.currentTextChanged.connect(self._on_sprite_combo_changed)
        top_row.addWidget(self.combo_sprite)
        self.btn_browse_sprite = QPushButton(tr("sprite.browse"))
        self.btn_browse_sprite.clicked.connect(self._action_browse_sprite)
        top_row.addWidget(self.btn_browse_sprite)
        self.btn_new = QPushButton(tr("common.new"))
        self.btn_new.clicked.connect(self._action_new_sprite)
        top_row.addWidget(self.btn_new)
        self.btn_save = QPushButton(tr("common.save"))
        self.btn_save.clicked.connect(self._action_save)
        top_row.addWidget(self.btn_save)
        top_row.addStretch()
        self.lbl_status = QLabel("")
        set_role(self.lbl_status, "muted")
        top_row.addWidget(self.lbl_status)
        outer.addWidget(top_bar)

        self.canvas = SpriteCanvas()
        self.canvas.changed.connect(self._mark_dirty)
        self.canvas.stroke_finished.connect(self._commit_history)
        self.canvas.tool_context_menu_requested.connect(self._on_canvas_context_menu)
        # Hierarchy (the project's sprites) | Viewport (tools, canvas, frames) | Inspector
        center, canvas_col, tools, self.viewport = viewport_panel(self.canvas, hint=tr("viewport.paint_hint"))
        self.btn_pencil = QPushButton(tr("common.pencil"))
        self.btn_pencil.setIcon(_tool_icon("pencil"))
        self.btn_pencil.setIconSize(QSize(18, 18))
        self.btn_pencil.setCheckable(True)
        self.btn_pencil.setChecked(True)
        self.btn_pencil.clicked.connect(lambda: self._set_tool(Tool.PENCIL))
        tools.addWidget(self.btn_pencil)
        self.btn_eraser = QPushButton(tr("common.eraser"))
        self.btn_eraser.setIcon(_tool_icon("eraser"))
        self.btn_eraser.setIconSize(QSize(18, 18))
        self.btn_eraser.setCheckable(True)
        self.btn_eraser.clicked.connect(lambda: self._set_tool(Tool.ERASER))
        tools.addWidget(self.btn_eraser)
        self.btn_dropper = QPushButton(tr("common.eyedropper"))
        self.btn_dropper.setIcon(_tool_icon("eyedropper"))
        self.btn_dropper.setIconSize(QSize(18, 18))
        self.btn_dropper.setCheckable(True)
        self.btn_dropper.clicked.connect(lambda: self._set_tool(Tool.EYEDROPPER))
        tools.addWidget(self.btn_dropper)
        self.btn_bucket = QPushButton(tr("common.bucket"))
        self.btn_bucket.setIcon(_tool_icon("bucket"))
        self.btn_bucket.setIconSize(QSize(18, 18))
        self.btn_bucket.setCheckable(True)
        self.btn_bucket.clicked.connect(lambda: self._set_tool(Tool.BUCKET))
        tools.addWidget(self.btn_bucket)
        tools.addSpacing(8)
        tools.addWidget(QLabel(tr("scene.current_tool_label")))
        self.lbl_current_tool_icon = QLabel()
        self.lbl_current_tool_icon.setFixedSize(26, 26)
        tools.addWidget(self.lbl_current_tool_icon)
        self._update_current_tool_icon()
        tools.addSpacing(8)
        self.zoom = ZoomController(
            self.viewport, zoom_min=4, zoom_max=48, initial=16,
            content_size=self.canvas.pixel_size, apply=self.canvas.set_zoom,
        )
        self.canvas.set_zoom(16)
        self.zoom.add_to(tools)
        tools.addStretch()

        frame_row = below_viewport_row(canvas_col)
        frame_row.addWidget(QLabel(tr("sprite.frame_label")))
        self.frame_spin = QSpinBox()
        self.frame_spin.setRange(1, MAX_SPRITE_FRAMES)
        self.frame_spin.valueChanged.connect(self._on_frame_spin_changed)
        frame_row.addWidget(self.frame_spin)
        self.lbl_frame_count = QLabel(tr("sprite.frame_count", n=1))
        frame_row.addWidget(self.lbl_frame_count)
        self.btn_add_frame = QPushButton(tr("sprite.add_frame"))
        self.btn_add_frame.clicked.connect(self._action_add_frame)
        frame_row.addWidget(self.btn_add_frame)
        self.btn_del_frame = QPushButton(tr("sprite.remove_frame"))
        self.btn_del_frame.clicked.connect(self._action_remove_frame)
        frame_row.addWidget(self.btn_del_frame)
        frame_row.addStretch()

        inspector, pages = inspector_panel()
        sprite_page = InspectorPage(tr("sprite.inspector_title"))
        pages.addWidget(sprite_page)
        side = sprite_page.content_layout()
        form = QFormLayout()
        self.spin_blocks_w = QSpinBox()
        self.spin_blocks_w.setRange(1, MAX_BLOCKS_PER_AXIS)
        form.addRow(tr("sprite.blocks_w"), self.spin_blocks_w)
        self.spin_blocks_h = QSpinBox()
        self.spin_blocks_h.setRange(1, MAX_BLOCKS_PER_AXIS)
        form.addRow(tr("sprite.blocks_h"), self.spin_blocks_h)
        self.spin_cell_px = QSpinBox()
        self.spin_cell_px.setRange(MIN_CELL_PX, MAX_CELL_PX)
        self.spin_cell_px.setSingleStep(CELL_PX_STEP)
        self.spin_cell_px.setValue(DEFAULT_CELL_PX)
        form.addRow(tr("sprite.px_per_block"), self.spin_cell_px)
        self.btn_resize = QPushButton(tr("common.resize"))
        self.btn_resize.clicked.connect(self._action_resize)
        form.addRow(self.btn_resize)
        self.btn_import = QPushButton(tr("sprite.import_button"))
        self.btn_import.clicked.connect(self._action_import_image)
        form.addRow(self.btn_import)
        self.btn_export_png = QPushButton(tr("sprite.export_png_button"))
        self.btn_export_png.clicked.connect(self._action_export_png)
        form.addRow(self.btn_export_png)
        self.spin_origin_x = QSpinBox()
        self.spin_origin_x.setRange(0, MAX_BLOCKS_PER_AXIS * 64)
        self.spin_origin_x.valueChanged.connect(self._on_origin_changed)
        form.addRow(tr("sprite.origin_x"), self.spin_origin_x)
        self.spin_origin_y = QSpinBox()
        self.spin_origin_y.setRange(0, MAX_BLOCKS_PER_AXIS * 64)
        self.spin_origin_y.valueChanged.connect(self._on_origin_changed)
        form.addRow(tr("sprite.origin_y"), self.spin_origin_y)
        side.addLayout(form)

        palette_page = InspectorPage(tr("sprite.inspector_palette"))
        pages.addWidget(palette_page)
        hint = QLabel(tr("sprite.palette_hint"))
        set_role(hint, "hint")
        hint.setWordWrap(True)
        palette_page.content_layout().addWidget(hint)
        self.grid = PaletteGridWidget()
        self.grid.slot_selected.connect(self._on_slot_selected)
        palette_page.content_layout().addWidget(self.grid)
        pages.addStretch(1)

        self.hierarchy = AssetHierarchy(self.combo_sprite, "sprite.hier_title", icon_for=_sprite_icon_for(self))
        outer.addWidget(engine_splitter(self.hierarchy, center, inspector, sizes=[220, 820, 360]), stretch=1)

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    def _current_rows(self) -> list[list[int]]:
        return self._frames[self._frame_index]

    def _load_palette_colors(self, palette_rel: str) -> list[tuple[int, int, int]]:
        path = self.project_root / palette_rel
        try:
            hexes = load_palette_lines(path)
        except OSError:
            hexes = []
        rgbs01 = [hex_line_to_rgb01(h) for h in hexes] if hexes else []
        colors = [(round(r * 255), round(g * 255), round(b * 255)) for r, g, b in rgbs01]
        if len(colors) < PALETTE_SIZE:
            colors += [(0, 0, 0)] * (PALETTE_SIZE - len(colors))
        return colors[:PALETTE_SIZE]

    def _load_sprite(self, stem: str) -> None:
        try:
            data = read_sprite_file(self.project_root, stem)
        except ValueError as e:
            QMessageBox.warning(self, tr("sprite.open_error_title"), str(e))
            return
        cell_px, pw, ph = sprite_pixel_dimensions(data)
        self.sprite_id = stem
        self.cell_px = cell_px
        self.blocks_w = max(1, pw // cell_px)
        self.blocks_h = max(1, ph // cell_px)
        self.origin_x = int(data.get("origin_x", 0) or 0)
        self.origin_y = int(data.get("origin_y", 0) or 0)
        self.palette_rel = str(data.get("palette") or DEFAULT_EXAMPLE_PALETTE_REL)
        self._frames = parse_sprite_all_frame_rows(data, fill_index=TRANSPARENT_PALETTE_INDEX)
        self._frame_index = 0
        self._dirty = False

        self.spin_blocks_w.blockSignals(True)
        self.spin_blocks_w.setValue(self.blocks_w)
        self.spin_blocks_w.blockSignals(False)
        self.spin_blocks_h.blockSignals(True)
        self.spin_blocks_h.setValue(self.blocks_h)
        self.spin_blocks_h.blockSignals(False)
        self.spin_cell_px.blockSignals(True)
        self.spin_cell_px.setValue(self.cell_px)
        self.spin_cell_px.blockSignals(False)
        self.spin_origin_x.blockSignals(True)
        self.spin_origin_x.setValue(self.origin_x)
        self.spin_origin_x.blockSignals(False)
        self.spin_origin_y.blockSignals(True)
        self.spin_origin_y.setValue(self.origin_y)
        self.spin_origin_y.blockSignals(False)

        self.frame_spin.blockSignals(True)
        self.frame_spin.setValue(1)
        self.frame_spin.blockSignals(False)
        self.lbl_frame_count.setText(tr("sprite.frame_count", n=len(self._frames)))

        self.grid.set_colors(self._load_palette_colors(self.palette_rel))
        self._refresh_canvas()
        self.lbl_status.setText("")
        self._history.reset(self._snapshot())

    def _refresh_canvas(self) -> None:
        self.canvas.set_sprite(
            self._current_rows(),
            self.grid.colors(),
            cell_px=self.cell_px,
            origin_x=self.origin_x,
            origin_y=self.origin_y,
        )

    def _mark_dirty(self) -> None:
        self._dirty = True
        self.lbl_status.setText(tr("common.unsaved_changes"))

    # ------------------------------------------------------------------
    # Undo/redo
    # ------------------------------------------------------------------

    def _snapshot(self) -> dict[str, Any]:
        return {
            "frames": self._frames,
            "frame_index": self._frame_index,
            "blocks_w": self.blocks_w,
            "blocks_h": self.blocks_h,
            "cell_px": self.cell_px,
            "origin_x": self.origin_x,
            "origin_y": self.origin_y,
        }

    def _commit_history(self) -> None:
        if self._restoring:
            return
        self._history.commit(self._snapshot())

    def _restore(self, state: dict[str, Any]) -> None:
        self._restoring = True
        try:
            self._frames = state["frames"]
            self._frame_index = min(int(state["frame_index"]), len(self._frames) - 1)
            self.blocks_w = int(state["blocks_w"])
            self.blocks_h = int(state["blocks_h"])
            self.cell_px = int(state["cell_px"])
            self.origin_x = int(state["origin_x"])
            self.origin_y = int(state["origin_y"])

            for spin, value in (
                (self.spin_blocks_w, self.blocks_w),
                (self.spin_blocks_h, self.blocks_h),
                (self.spin_cell_px, self.cell_px),
                (self.spin_origin_x, self.origin_x),
                (self.spin_origin_y, self.origin_y),
            ):
                spin.blockSignals(True)
                spin.setValue(value)
                spin.blockSignals(False)

            self.frame_spin.blockSignals(True)
            self.frame_spin.setRange(1, len(self._frames))
            self.frame_spin.setValue(self._frame_index + 1)
            self.frame_spin.blockSignals(False)
            self.lbl_frame_count.setText(tr("sprite.frame_count", n=len(self._frames)))

            self._refresh_canvas()
        finally:
            self._restoring = False
        self._mark_dirty()

    def undo(self) -> None:
        state = self._history.undo()
        if state is not None:
            self._restore(state)

    def redo(self) -> None:
        state = self._history.redo()
        if state is not None:
            self._restore(state)

    def _set_tool(self, tool: Tool) -> None:
        self.canvas.set_tool(tool)
        self.btn_pencil.setChecked(tool == Tool.PENCIL)
        self.btn_eraser.setChecked(tool == Tool.ERASER)
        self.btn_dropper.setChecked(tool == Tool.EYEDROPPER)
        self.btn_bucket.setChecked(tool == Tool.BUCKET)
        self._update_current_tool_icon()

    def _update_current_tool_icon(self) -> None:
        self.lbl_current_tool_icon.setPixmap(_tool_icon(self.canvas.tool.value, size=24).pixmap(QSize(24, 24)))

    def _tool_menu_specs(self) -> tuple[tuple[Tool, str, QPushButton], ...]:
        return (
            (Tool.PENCIL, "common.pencil", self.btn_pencil),
            (Tool.ERASER, "common.eraser", self.btn_eraser),
            (Tool.EYEDROPPER, "common.eyedropper", self.btn_dropper),
            (Tool.BUCKET, "common.bucket", self.btn_bucket),
        )

    def _build_tool_menu(self) -> tuple[QMenu, dict[Any, QPushButton]]:
        menu = QMenu(self)
        action_to_button: dict[Any, QPushButton] = {}
        for tool, label_key, btn in self._tool_menu_specs():
            act = menu.addAction(_tool_icon(tool.value), tr(label_key))
            act.setCheckable(True)
            act.setChecked(self.canvas.tool == tool)
            action_to_button[act] = btn
        return menu, action_to_button

    def _on_canvas_context_menu(self, global_pos: Any) -> None:
        menu, action_to_button = self._build_tool_menu()
        chosen = menu.exec(global_pos)
        if chosen is not None and chosen in action_to_button:
            action_to_button[chosen].click()

    # ------------------------------------------------------------------
    # Slots
    # ------------------------------------------------------------------

    def _on_sprite_combo_changed(self, stem: str) -> None:
        if stem:
            self._load_sprite(stem)

    def _on_slot_selected(self, index: int) -> None:
        if index == TRANSPARENT_PALETTE_INDEX:
            return
        self.canvas.set_color_index(index)

    def _on_origin_changed(self, _value: int) -> None:
        self.origin_x = self.spin_origin_x.value()
        self.origin_y = self.spin_origin_y.value()
        self.canvas.origin_x = self.origin_x
        self.canvas.origin_y = self.origin_y
        self.canvas.update()
        self._mark_dirty()
        self._commit_history()

    def _on_frame_spin_changed(self, value: int) -> None:
        idx = value - 1
        if 0 <= idx < len(self._frames):
            self._frame_index = idx
            self._refresh_canvas()

    # ------------------------------------------------------------------
    # Actions
    # ------------------------------------------------------------------

    def _action_browse_sprite(self) -> None:
        dlg = SpritePickerDialog(self.project_root, self.sprite_id, parent=self)
        if dlg.exec() and dlg.selected_sprite_id:
            self.open_sprite(dlg.selected_sprite_id)

    def _action_new_sprite(self) -> None:
        name, ok = QInputDialog.getText(self, tr("sprite.new_title"), tr("sprite.new_id_label"))
        if not ok or not name.strip():
            return
        try:
            sid = validate_sprite_id(name.strip())
            write_empty_sprite_json(self.project_root, sid)
        except ValueError as e:
            QMessageBox.warning(self, tr("sprite.new_title"), str(e))
            return
        self.refresh_sprite_list()
        self.open_sprite(sid)

    def _action_resize(self) -> None:
        new_bw = self.spin_blocks_w.value()
        new_bh = self.spin_blocks_h.value()
        new_cp = self.spin_cell_px.value()
        pw, ph = new_bw * new_cp, new_bh * new_cp
        self._frames = [
            normalize_palette_rows(fr, pw, ph, fill_index=TRANSPARENT_PALETTE_INDEX)
            for fr in self._frames
        ]
        self.blocks_w, self.blocks_h, self.cell_px = new_bw, new_bh, new_cp
        self._mark_dirty()
        self._refresh_canvas()
        self._commit_history()

    def _action_import_image(self) -> None:
        if not self.sprite_id:
            QMessageBox.warning(self, tr("sprite.import_button"), tr("sprite.import_no_sprite_open"))
            return
        pw, ph = self.canvas.pixel_size()
        rgbs01 = [(r / 255.0, g / 255.0, b / 255.0) for r, g, b in self.grid.colors()]
        dlg = SpriteImportDialog(
            self.project_root,
            pw,
            ph,
            rgbs01,
            frame_index=self._frame_index,
            frame_count=len(self._frames),
            parent=self,
        )
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        rows = dlg.result_rows()
        if rows is None:
            return
        self._frames[self._frame_index] = rows
        self._mark_dirty()
        self._refresh_canvas()
        self._commit_history()

    def _action_export_png(self) -> None:
        if not self.sprite_id:
            QMessageBox.warning(self, tr("sprite.export_png_button"), tr("sprite.import_no_sprite_open"))
            return
        out_dir = QFileDialog.getExistingDirectory(self, tr("sprite.export_png_dir_title"), str(self.project_root))
        if not out_dir:
            return
        rgbs01 = [(r / 255.0, g / 255.0, b / 255.0) for r, g, b in self.grid.colors()]
        try:
            written = export_sprite_frames_to_png_dir(out_dir, self.sprite_id, self._frames, rgbs01)
        except (ValueError, OSError) as e:
            QMessageBox.warning(self, tr("sprite.export_png_button"), str(e))
            return
        names = "\n".join(p.name for p in written)
        QMessageBox.information(self, tr("sprite.export_png_button"), tr("sprite.export_png_ok", files=names))

    def _action_add_frame(self) -> None:
        if len(self._frames) >= MAX_SPRITE_FRAMES:
            return
        pw, ph = self.canvas.pixel_size()
        self._frames.insert(
            self._frame_index + 1,
            [[TRANSPARENT_PALETTE_INDEX] * pw for _ in range(ph)],
        )
        self._frame_index += 1
        self.frame_spin.setRange(1, len(self._frames))
        self.frame_spin.blockSignals(True)
        self.frame_spin.setValue(self._frame_index + 1)
        self.frame_spin.blockSignals(False)
        self.lbl_frame_count.setText(tr("sprite.frame_count", n=len(self._frames)))
        self._mark_dirty()
        self._refresh_canvas()
        self._commit_history()

    def _action_remove_frame(self) -> None:
        if len(self._frames) <= 1:
            return
        del self._frames[self._frame_index]
        self._frame_index = max(0, self._frame_index - 1)
        self.frame_spin.setRange(1, len(self._frames))
        self.frame_spin.blockSignals(True)
        self.frame_spin.setValue(self._frame_index + 1)
        self.frame_spin.blockSignals(False)
        self.lbl_frame_count.setText(tr("sprite.frame_count", n=len(self._frames)))
        self._mark_dirty()
        self._refresh_canvas()
        self._commit_history()

    def _action_save(self) -> None:
        if not self.sprite_id:
            return
        try:
            save_indexed_pixels_sprite_json(
                self.project_root,
                self.sprite_id,
                palette_rel=self.palette_rel,
                blocks_w=self.blocks_w,
                blocks_h=self.blocks_h,
                rows=self._frames[0],
                frame_rows=self._frames,
                cell_px=self.cell_px,
                origin_x=self.origin_x,
                origin_y=self.origin_y,
            )
        except ValueError as e:
            QMessageBox.warning(self, tr("sprite.save_error_title"), str(e))
            return
        self._dirty = False
        self.lbl_status.setText(tr("common.saved"))
        self.saved.emit(self.project_root)
