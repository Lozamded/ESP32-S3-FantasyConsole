"""GUI-layer editor tab -- edita `guilayers/*.json` (spec/gui-layer-v0.md).

Las capas son globales al proyecto (no viven bajo una escena) porque los actor VMs y el
ENTRY VM las muestran/ocultan por id en tiempo de ejecucion sin importar la escena activa
-- por eso este editor es una pestaña propia, no un panel dentro de scene_editor.
"""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path
from typing import Any

from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtGui import QColor, QImage, QMouseEvent, QPainter, QPen, QPixmap
from PyQt6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QInputDialog,
    QLabel,
    QMessageBox,
    QPushButton,
    QListWidgetItem,
    QScrollArea,
    QSpinBox,
    QSplitter,
    QStackedWidget,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from turtlestudio.build import hex_line_to_rgb01, load_palette_lines
from turtlestudio.engine_ui import (
    EngineViewport,
    InspectorPage,
    ZoomController,
    bar_frame,
    filter_box,
    fit_list_height,
    hierarchy_list,
    inspector_scroll,
    section_title,
    side_panel,
)
from turtlestudio.edit_history import SnapshotHistory
from turtlestudio.fonts import (
    blit_text_scene,
    font_metrics_from_data,
    list_font_json_stems,
    parse_font_advances,
    parse_font_glyphs,
    read_font_file,
)
from turtlestudio.guilayers import (
    BAR_DIRECTIONS,
    FILL_MODES,
    GUI_LAYER_TEXT_MAX_CHARS,
    MAX_GUI_BAR_RANGES,
    MAX_GUI_LAYER_LABELS,
    MAX_GUI_LAYER_PIP_BARS,
    MAX_GUI_LAYER_PROGRESS_BARS,
    MAX_GUI_LAYER_RECTS,
    MAX_GUI_LAYER_SPRITES,
    MAX_PIP_COUNT,
    GUI_TILE_MAX_COLS,
    GUI_TILE_MAX_ROWS,
    PIP_DIRECTIONS,
    SCENE_PIXEL_H,
    SCENE_PIXEL_W,
    GuiBarRange,
    GuiLayer,
    GuiTileGrid,
    GuiPipBar,
    GuiProgressBar,
    GuiRect,
    GuiSpriteIcon,
    GuiTextLabel,
    is_valid_gui_layer_id,
    list_gui_layer_stems,
    resize_tile_grid,
    read_gui_layer_file,
    write_gui_layer_file,
)
from turtlestudio.backgrounds import list_palette_relpaths
from turtlestudio.sprites import (
    list_sprite_json_stems,
    parse_sprite_all_frame_rows,
    read_sprite_file,
)
from turtlestudio.tiles import (
    list_tileset_json_stems,
    parse_tileset_all_tiles,
    read_tileset_file,
)
from turtlestudio.scene_editor import TilePickerWidget
from turtlestudio.i18n import tr
from turtlestudio.palette_policy import PALETTE_SIZE
from turtlestudio.theme import set_role

# Escala del preview (canvas * zoom): inicial y rango de los botones de zoom del viewport.
PREVIEW_ZOOM = 3
PREVIEW_ZOOM_MIN = 1
PREVIEW_ZOOM_MAX = 8

class GuiPreviewCanvas(QLabel):
    """Preview de la capa que acepta pintar con el mouse, como SceneCanvas del editor de
    escenas: clic o arrastre emite cell_clicked(x, y) en coord de framebuffer."""

    cell_clicked = pyqtSignal(int, int)
    stroke_started = pyqtSignal()
    stroke_finished = pyqtSignal()

    def __init__(self, zoom: int, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.zoom = zoom
        self.paintable = False
        self._drawing = False

    def _fb_xy(self, event: QMouseEvent) -> tuple[int, int] | None:
        x = int(event.position().x()) // self.zoom
        y = int(event.position().y()) // self.zoom
        if 0 <= x < SCENE_PIXEL_W and 0 <= y < SCENE_PIXEL_H:
            return x, y
        return None

    def mousePressEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        if not self.paintable or event.button() != Qt.MouseButton.LeftButton:
            return
        self._drawing = True
        self.stroke_started.emit()
        xy = self._fb_xy(event)
        if xy is not None:
            self.cell_clicked.emit(*xy)

    def mouseMoveEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        if not self._drawing or not (event.buttons() & Qt.MouseButton.LeftButton):
            return
        xy = self._fb_xy(event)
        if xy is not None:
            self.cell_clicked.emit(*xy)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        if not self._drawing:
            return
        # Un solo checkpoint de historial por trazo, no uno por celda (como SceneCanvas).
        self._drawing = False
        self.stroke_finished.emit()


class GuiLayerEditorWidget(QWidget):
    def __init__(self, project_root: Path, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.project_root = project_root
        self.layer_id = ""
        self.layer_x = 0
        self.layer_y = 0
        self.layer_w = SCENE_PIXEL_W
        self.layer_h = SCENE_PIXEL_H
        self.bg_color_index = 0
        self.transparent_bg = False
        self.pauses_scene = False
        self.captures_input = False
        self.z = 0
        self.rects: list[GuiRect] = []
        self.labels: list[GuiTextLabel] = []
        self.progress_bars: list[GuiProgressBar] = []
        self.pip_bars: list[GuiPipBar] = []
        self.sprites: list[GuiSpriteIcon] = []
        self._dirty = False
        self._loading = False  # evita marcar dirty al reconstruir la UI desde disco
        # Undo/redo (Ctrl+Z / Ctrl+Y via mainwindow): snapshots de la capa entera. Un trazo de
        # pintura de tiles en el preview es un solo paso (ver _in_stroke).
        self._history = SnapshotHistory()
        self._in_stroke = False
        self._build_ui()

    # ------------------------------------------------------------------
    # Public API (used by mainwindow)
    # ------------------------------------------------------------------

    def set_project_root(self, root: Path) -> None:
        self.project_root = root
        self._refresh_font_combo_choices()
        self._refresh_palette_combo()
        self.refresh_layer_list()

    def refresh_layer_list(self) -> None:
        current = self.combo_layer.currentText()
        self.combo_layer.blockSignals(True)
        self.combo_layer.clear()
        stems = list_gui_layer_stems(self.project_root)
        self.combo_layer.addItems(stems)
        self.combo_layer.blockSignals(False)
        self._rebuild_layer_list()
        if stems:
            target = current if current in stems else stems[0]
            idx = self.combo_layer.findText(target)
            self.combo_layer.setCurrentIndex(max(idx, 0))
            self.open_layer(self.combo_layer.currentText())
        else:
            self._clear_editor_state()

    def open_layer(self, stem: str) -> None:
        if not stem:
            return
        idx = self.combo_layer.findText(stem)
        if idx < 0:
            self.refresh_layer_list()
            idx = self.combo_layer.findText(stem)
        if idx >= 0:
            self.combo_layer.setCurrentIndex(idx)
        self._load_layer(stem)

    # ------------------------------------------------------------------
    # Build UI
    # ------------------------------------------------------------------

    def _build_ui(self) -> None:
        """Laid out like a game engine (styled by theme.py): a top bar, then
        Hierarchy (the project's GUI layers and the open layer's element groups) |
        Viewport (the layer's preview, paintable for tiles) | Inspector (the selected
        group's fields and tables)."""
        outer = QVBoxLayout(self)
        outer.setContentsMargins(6, 6, 6, 6)
        outer.setSpacing(6)

        top_bar, top_row = bar_frame()
        # the combo stays the model of which layer is open; the hierarchy mirrors it
        self.combo_layer = QComboBox()
        self.combo_layer.currentTextChanged.connect(self._on_layer_combo_changed)
        self.combo_layer.currentIndexChanged.connect(self._sync_layer_selection)
        self.combo_layer.setVisible(False)
        top_row.addWidget(self.combo_layer)
        self.btn_new = QPushButton(tr("common.new"))
        self.btn_new.clicked.connect(self._action_new_layer)
        top_row.addWidget(self.btn_new)
        self.btn_save = QPushButton(tr("common.save"))
        self.btn_save.clicked.connect(self._action_save)
        top_row.addWidget(self.btn_save)
        self.btn_delete = QPushButton(tr("guilayer.delete_button"))
        self.btn_delete.clicked.connect(self._action_delete)
        top_row.addWidget(self.btn_delete)
        top_row.addSpacing(12)
        top_row.addWidget(QLabel(tr("guilayer.preview_palette_label")))
        self.combo_preview_palette = QComboBox()
        self.combo_preview_palette.setMinimumWidth(160)
        self.combo_preview_palette.currentTextChanged.connect(self._on_preview_palette_changed)
        top_row.addWidget(self.combo_preview_palette)
        top_row.addStretch()
        self.lbl_status = QLabel("")
        set_role(self.lbl_status, "muted")
        top_row.addWidget(self.lbl_status)
        outer.addWidget(top_bar)

        splitter = QSplitter(Qt.Orientation.Horizontal)
        splitter.setChildrenCollapsible(False)
        outer.addWidget(splitter, stretch=1)

        # ---- inspector (pages are added by _add_inspector_page as they're built below) ----
        inspector, i_body = side_panel("InspectorPanel", tr("scene.panel_inspector"), 420)
        i_body.setContentsMargins(0, 0, 0, 0)
        self._inspector_stack = QStackedWidget()
        self._inspector_scrolls: dict[str, QScrollArea] = {}
        i_body.addWidget(self._inspector_stack, stretch=1)

        # Layer properties (meta form) -- expandido por defecto: es lo primero que un autor toca.
        sec_meta = InspectorPage(tr("guilayer.section_layer_props"))
        self._add_inspector_page("layer", sec_meta)
        meta_holder = QWidget()
        meta_form = QFormLayout(meta_holder)
        meta_form.setContentsMargins(0, 0, 0, 0)
        sec_meta.content_layout().addWidget(meta_holder)
        self.spin_x = QSpinBox()
        self.spin_x.setRange(0, SCENE_PIXEL_W - 1)
        self.spin_x.valueChanged.connect(self._on_meta_changed)
        meta_form.addRow(tr("guilayer.x_label"), self.spin_x)
        self.spin_y = QSpinBox()
        self.spin_y.setRange(0, SCENE_PIXEL_H - 1)
        self.spin_y.valueChanged.connect(self._on_meta_changed)
        meta_form.addRow(tr("guilayer.y_label"), self.spin_y)
        self.spin_w = QSpinBox()
        self.spin_w.setRange(1, SCENE_PIXEL_W)
        self.spin_w.setValue(SCENE_PIXEL_W)
        self.spin_w.valueChanged.connect(self._on_meta_changed)
        meta_form.addRow(tr("guilayer.w_label"), self.spin_w)
        self.spin_h = QSpinBox()
        self.spin_h.setRange(1, SCENE_PIXEL_H)
        self.spin_h.setValue(SCENE_PIXEL_H)
        self.spin_h.valueChanged.connect(self._on_meta_changed)
        meta_form.addRow(tr("guilayer.h_label"), self.spin_h)
        self.spin_bg = QSpinBox()
        self.spin_bg.setRange(0, PALETTE_SIZE - 1)
        self.spin_bg.valueChanged.connect(self._on_meta_changed)
        meta_form.addRow(tr("guilayer.bg_color_label"), self.spin_bg)
        self.chk_transparent = QCheckBox()
        self.chk_transparent.stateChanged.connect(self._on_meta_changed)
        meta_form.addRow(tr("guilayer.transparent_bg_label"), self.chk_transparent)
        self.chk_pauses = QCheckBox()
        self.chk_pauses.stateChanged.connect(self._on_meta_changed)
        meta_form.addRow(tr("guilayer.pauses_scene_label"), self.chk_pauses)
        self.chk_captures = QCheckBox()
        self.chk_captures.stateChanged.connect(self._on_meta_changed)
        meta_form.addRow(tr("guilayer.captures_input_label"), self.chk_captures)
        self.spin_z = QSpinBox()
        self.spin_z.setRange(-1000, 1000)
        self.spin_z.valueChanged.connect(self._on_meta_changed)
        meta_form.addRow(tr("guilayer.z_label"), self.spin_z)

        # Rects section.
        sec_rects = InspectorPage(tr("guilayer.rects_title"))
        self._add_inspector_page("rects", sec_rects)
        self.rects_table = QTableWidget(0, 5)
        self.rects_table.setHorizontalHeaderLabels(
            [
                tr("guilayer.col_x"),
                tr("guilayer.col_y"),
                tr("guilayer.col_w"),
                tr("guilayer.col_h"),
                tr("guilayer.col_color"),
            ]
        )
        self.rects_table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.rects_table.verticalHeader().setDefaultSectionSize(22)
        self.rects_table.setMinimumHeight(120)
        self.rects_table.itemChanged.connect(self._on_rects_item_changed)
        sec_rects.content_layout().addWidget(self.rects_table)
        rects_btns = QHBoxLayout()
        self.btn_rect_add = QPushButton(tr("guilayer.add_rect"))
        self.btn_rect_add.clicked.connect(self._action_add_rect)
        rects_btns.addWidget(self.btn_rect_add)
        self.btn_rect_remove = QPushButton(tr("guilayer.remove_rect"))
        self.btn_rect_remove.clicked.connect(self._action_remove_rect)
        rects_btns.addWidget(self.btn_rect_remove)
        rects_btns.addStretch()
        sec_rects.content_layout().addLayout(rects_btns)

        # Tiles section (spec/gui-layer-v0.md "Capa de tiles"): rejilla opcional de tiles que se
        # pinta celda por celda sobre el preview, como las capas de tiles del editor de escenas.
        sec_tiles = InspectorPage(tr("guilayer.tiles_title"))
        self._add_inspector_page("tiles", sec_tiles)
        tiles_holder = QWidget()
        tiles_form = QFormLayout(tiles_holder)
        tiles_form.setContentsMargins(0, 0, 0, 0)
        sec_tiles.content_layout().addWidget(tiles_holder)
        self.chk_tiles = QCheckBox()
        self.chk_tiles.toggled.connect(self._on_tiles_enabled_changed)
        tiles_form.addRow(tr("guilayer.tiles_enabled_label"), self.chk_tiles)
        self.combo_tiles_tileset = QComboBox()
        self.combo_tiles_tileset.currentTextChanged.connect(self._on_tiles_tileset_changed)
        tiles_form.addRow(tr("guilayer.col_tileset"), self.combo_tiles_tileset)
        pos_row = QHBoxLayout()
        self.spin_tiles_x = QSpinBox()
        self.spin_tiles_x.setRange(0, SCENE_PIXEL_W)
        self.spin_tiles_y = QSpinBox()
        self.spin_tiles_y.setRange(0, SCENE_PIXEL_H)
        for lbl, spin in ((tr("guilayer.col_x"), self.spin_tiles_x), (tr("guilayer.col_y"), self.spin_tiles_y)):
            pos_row.addWidget(QLabel(lbl))
            spin.valueChanged.connect(self._on_tiles_geometry_changed)
            pos_row.addWidget(spin, stretch=1)
        tiles_form.addRow(tr("guilayer.tiles_position_label"), pos_row)
        size_row = QHBoxLayout()
        self.spin_tiles_cols = QSpinBox()
        self.spin_tiles_cols.setRange(1, GUI_TILE_MAX_COLS)
        self.spin_tiles_rows = QSpinBox()
        self.spin_tiles_rows.setRange(1, GUI_TILE_MAX_ROWS)
        for lbl, spin in ((tr("guilayer.tiles_cols"), self.spin_tiles_cols),
                          (tr("guilayer.tiles_rows"), self.spin_tiles_rows)):
            size_row.addWidget(QLabel(lbl))
            spin.valueChanged.connect(self._on_tiles_geometry_changed)
            size_row.addWidget(spin, stretch=1)
        tiles_form.addRow(tr("guilayer.tiles_size_label"), size_row)
        tiles_btns = QHBoxLayout()
        self.btn_tiles_fill = QPushButton(tr("guilayer.tiles_fill_layer"))
        self.btn_tiles_fill.setToolTip(tr("guilayer.tiles_fill_layer_tooltip"))
        self.btn_tiles_fill.clicked.connect(self._action_tiles_fill_layer)
        tiles_btns.addWidget(self.btn_tiles_fill)
        self.btn_tiles_clear = QPushButton(tr("guilayer.tiles_clear"))
        self.btn_tiles_clear.clicked.connect(self._action_tiles_clear)
        tiles_btns.addWidget(self.btn_tiles_clear)
        tiles_btns.addStretch()
        sec_tiles.content_layout().addLayout(tiles_btns)
        # Pintado estilo editor de escenas: tira de tiles + clic/arrastre sobre el preview.
        self.tiles_picker = TilePickerWidget()
        self.tiles_picker.tile_selected.connect(self._on_tiles_tile_selected)
        sec_tiles.content_layout().addWidget(self.tiles_picker)
        paint_row = QHBoxLayout()
        self.chk_tiles_erase = QCheckBox(tr("common.eraser"))
        paint_row.addWidget(self.chk_tiles_erase)
        self.lbl_tiles_paint_hint = QLabel(tr("guilayer.tiles_paint_hint"))
        set_role(self.lbl_tiles_paint_hint, "muted")
        self.lbl_tiles_paint_hint.setWordWrap(True)
        paint_row.addWidget(self.lbl_tiles_paint_hint, stretch=1)
        sec_tiles.content_layout().addLayout(paint_row)
        self._tiles_paint_tile = 0
        self._tileset_tiles: list[list[list[int]]] = []
        # Rejilla en edicion. Se conserva aunque se destilde "Usar tiles" (asi re-tildar no
        # pierde lo pintado); solo se guarda si el checkbox esta activo.
        self._tile_grid: GuiTileGrid | None = None

        # Labels section.
        sec_labels = InspectorPage(tr("guilayer.labels_title"))
        self._add_inspector_page("labels", sec_labels)
        self.labels_table = QTableWidget(0, 6)
        self.labels_table.setHorizontalHeaderLabels(
            [
                tr("guilayer.col_id"),
                tr("guilayer.col_x"),
                tr("guilayer.col_y"),
                tr("guilayer.col_font"),
                tr("guilayer.col_text"),
                tr("guilayer.col_color"),
            ]
        )
        self.labels_table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.labels_table.verticalHeader().setDefaultSectionSize(22)
        self.labels_table.setMinimumHeight(120)
        self.labels_table.itemChanged.connect(self._on_labels_item_changed)
        sec_labels.content_layout().addWidget(self.labels_table)
        labels_btns = QHBoxLayout()
        self.btn_label_add = QPushButton(tr("guilayer.add_label"))
        self.btn_label_add.clicked.connect(self._action_add_label)
        labels_btns.addWidget(self.btn_label_add)
        self.btn_label_remove = QPushButton(tr("guilayer.remove_label"))
        self.btn_label_remove.clicked.connect(self._action_remove_label)
        labels_btns.addWidget(self.btn_label_remove)
        labels_btns.addStretch()
        sec_labels.content_layout().addLayout(labels_btns)

        # Progress bars section (spec/gui-layer-v0.md "Barras de progreso").
        sec_progress = InspectorPage(tr("guilayer.progress_bars_title"))
        self._add_inspector_page("progress", sec_progress)
        # Columnas: id, x, y, w, h, direction, fill_mode, fill_color, fill_sprite, bg_color,
        # border_color, value_num, value_den, ranges (leido: cantidad).
        self.progress_table = QTableWidget(0, 14)
        self.progress_table.setHorizontalHeaderLabels(
            [
                tr("guilayer.col_id"),
                tr("guilayer.col_x"),
                tr("guilayer.col_y"),
                tr("guilayer.col_w"),
                tr("guilayer.col_h"),
                tr("guilayer.col_direction"),
                tr("guilayer.col_fill_mode"),
                tr("guilayer.col_fill_color"),
                tr("guilayer.col_fill_sprite"),
                tr("guilayer.col_bg_color"),
                tr("guilayer.col_border_color"),
                tr("guilayer.col_value_num"),
                tr("guilayer.col_value_den"),
                tr("guilayer.col_ranges"),
            ]
        )
        self.progress_table.horizontalHeader().setSectionResizeMode(
            QHeaderView.ResizeMode.ResizeToContents
        )
        self.progress_table.verticalHeader().setDefaultSectionSize(24)
        self.progress_table.setMinimumHeight(120)
        self.progress_table.itemChanged.connect(self._on_progress_item_changed)
        sec_progress.content_layout().addWidget(self.progress_table)
        prog_btns = QHBoxLayout()
        self.btn_progress_add = QPushButton(tr("guilayer.add_progress_bar"))
        self.btn_progress_add.clicked.connect(self._action_add_progress_bar)
        prog_btns.addWidget(self.btn_progress_add)
        self.btn_progress_remove = QPushButton(tr("guilayer.remove_progress_bar"))
        self.btn_progress_remove.clicked.connect(self._action_remove_progress_bar)
        prog_btns.addWidget(self.btn_progress_remove)
        self.btn_progress_ranges = QPushButton(tr("guilayer.edit_ranges"))
        self.btn_progress_ranges.clicked.connect(self._action_edit_progress_ranges)
        prog_btns.addWidget(self.btn_progress_ranges)
        prog_btns.addStretch()
        sec_progress.content_layout().addLayout(prog_btns)

        # Pip bars section (spec/gui-layer-v0.md "Barras de pips").
        sec_pip = InspectorPage(tr("guilayer.pip_bars_title"))
        self._add_inspector_page("pips", sec_pip)
        # Columnas: id, x, y, sprite_full, direction, gap_px, value, max_value, ranges.
        self.pip_table = QTableWidget(0, 9)
        self.pip_table.setHorizontalHeaderLabels(
            [
                tr("guilayer.col_id"),
                tr("guilayer.col_x"),
                tr("guilayer.col_y"),
                tr("guilayer.col_sprite_full"),
                tr("guilayer.col_direction"),
                tr("guilayer.col_gap_px"),
                tr("guilayer.col_value"),
                tr("guilayer.col_max_value"),
                tr("guilayer.col_ranges"),
            ]
        )
        self.pip_table.horizontalHeader().setSectionResizeMode(
            QHeaderView.ResizeMode.ResizeToContents
        )
        self.pip_table.verticalHeader().setDefaultSectionSize(24)
        self.pip_table.setMinimumHeight(120)
        self.pip_table.itemChanged.connect(self._on_pip_item_changed)
        sec_pip.content_layout().addWidget(self.pip_table)
        pip_btns = QHBoxLayout()
        self.btn_pip_add = QPushButton(tr("guilayer.add_pip_bar"))
        self.btn_pip_add.clicked.connect(self._action_add_pip_bar)
        pip_btns.addWidget(self.btn_pip_add)
        self.btn_pip_remove = QPushButton(tr("guilayer.remove_pip_bar"))
        self.btn_pip_remove.clicked.connect(self._action_remove_pip_bar)
        pip_btns.addWidget(self.btn_pip_remove)
        self.btn_pip_ranges = QPushButton(tr("guilayer.edit_ranges"))
        self.btn_pip_ranges.clicked.connect(self._action_edit_pip_ranges)
        pip_btns.addWidget(self.btn_pip_ranges)
        pip_btns.addStretch()
        sec_pip.content_layout().addLayout(pip_btns)

        # Sprite icons section (spec/gui-layer-v0.md "Iconos sprite"). Blit 1:1 de un sprite del
        # bundle en (x, y) fija. Pensado para iconografia estatica del HUD (engranaje al lado
        # del contador, cara del jugador, icono de estado). El sprite comparte la paleta de la
        # escena; no hay paleta separada por capa GUI.
        sec_sprites = InspectorPage(tr("guilayer.sprites_title"))
        self._add_inspector_page("sprites", sec_sprites)
        # Columnas: id, x, y, sprite (combo), frame_index, flip_h (bool), flip_v (bool).
        self.sprites_table = QTableWidget(0, 7)
        self.sprites_table.setHorizontalHeaderLabels(
            [
                tr("guilayer.col_id"),
                tr("guilayer.col_x"),
                tr("guilayer.col_y"),
                tr("guilayer.col_sprite"),
                tr("guilayer.col_frame_index"),
                tr("guilayer.col_flip_h"),
                tr("guilayer.col_flip_v"),
            ]
        )
        self.sprites_table.horizontalHeader().setSectionResizeMode(
            QHeaderView.ResizeMode.ResizeToContents
        )
        self.sprites_table.verticalHeader().setDefaultSectionSize(24)
        self.sprites_table.setMinimumHeight(120)
        self.sprites_table.itemChanged.connect(self._on_sprite_item_changed)
        sec_sprites.content_layout().addWidget(self.sprites_table)
        sprites_btns = QHBoxLayout()
        self.btn_sprite_add = QPushButton(tr("guilayer.add_sprite"))
        self.btn_sprite_add.clicked.connect(self._action_add_sprite)
        sprites_btns.addWidget(self.btn_sprite_add)
        self.btn_sprite_remove = QPushButton(tr("guilayer.remove_sprite"))
        self.btn_sprite_remove.clicked.connect(self._action_remove_sprite)
        sprites_btns.addWidget(self.btn_sprite_remove)
        sprites_btns.addStretch()
        sec_sprites.content_layout().addLayout(sprites_btns)

        # ---- hierarchy: the project's layers, then the open layer's element groups ----
        hierarchy, h_body = side_panel("HierarchyPanel", tr("scene.panel_hierarchy"), 220)
        self.lbl_hier_layers = section_title(tr("guilayer.hier_layers", n=0))
        h_body.addWidget(self.lbl_hier_layers)
        self.list_layers = hierarchy_list()
        self.list_layers.currentRowChanged.connect(self._on_layer_row_changed)
        h_body.addWidget(filter_box(self.list_layers, tr("scene.object_filter_placeholder")))
        h_body.addWidget(self.list_layers, stretch=1)
        h_body.addWidget(section_title(tr("guilayer.hier_elements")))
        self.list_elements = hierarchy_list()
        for key, glyph in self._ELEMENT_NODES:
            item = QListWidgetItem(glyph)
            item.setData(Qt.ItemDataRole.UserRole, key)
            self.list_elements.addItem(item)
        self.list_elements.currentRowChanged.connect(self._on_element_row_changed)
        h_body.addWidget(self.list_elements)
        self._refresh_element_counts()
        fit_list_height(self.list_elements)
        for table in (self.rects_table, self.labels_table, self.progress_table, self.pip_table, self.sprites_table):
            model = table.model()
            model.rowsInserted.connect(self._refresh_element_counts)
            model.rowsRemoved.connect(self._refresh_element_counts)
            model.modelReset.connect(self._refresh_element_counts)

        # ---- viewport: the layer's preview (paintable when tiles are on) ----
        center = QFrame()
        center.setObjectName("ViewportPanel")
        center_col = QVBoxLayout(center)
        center_col.setContentsMargins(0, 0, 0, 0)
        center_col.setSpacing(0)
        viewport_bar, tools = bar_frame("ViewportBar")
        center_col.addWidget(viewport_bar)
        self.preview = GuiPreviewCanvas(PREVIEW_ZOOM)
        self.preview.cell_clicked.connect(self._on_preview_cell_clicked)
        self.preview.stroke_started.connect(self._on_stroke_started)
        self.preview.stroke_finished.connect(self._on_stroke_finished)
        self._set_tiles_controls_enabled(False)
        self.preview.setFixedSize(SCENE_PIXEL_W * PREVIEW_ZOOM, SCENE_PIXEL_H * PREVIEW_ZOOM)
        self.viewport = EngineViewport()
        self.viewport.setWidget(self.preview)
        center_col.addWidget(self.viewport, stretch=1)
        self.zoom = ZoomController(
            self.viewport,
            zoom_min=PREVIEW_ZOOM_MIN,
            zoom_max=PREVIEW_ZOOM_MAX,
            initial=PREVIEW_ZOOM,
            content_size=lambda: (SCENE_PIXEL_W, SCENE_PIXEL_H),
            apply=self._set_preview_zoom,
        )
        self.zoom.add_to(tools)
        tools.addStretch()
        self.lbl_preview_hint = QLabel(tr("guilayer.preview_hint"))
        self.lbl_preview_hint.setObjectName("ViewportHint")
        self.lbl_preview_hint.setWordWrap(True)
        center_col.addWidget(self.lbl_preview_hint)

        splitter.addWidget(hierarchy)
        splitter.addWidget(center)
        splitter.addWidget(inspector)
        splitter.setStretchFactor(0, 0)
        splitter.setStretchFactor(1, 1)
        splitter.setStretchFactor(2, 0)
        splitter.setSizes([230, 700, 460])
        self._show_element("layer")

    # ------------------------------------------------------------------
    # Hierarchy / inspector / viewport
    # ------------------------------------------------------------------

    # the open layer's element groups: inspector page key, glyph (label: _element_label)
    _ELEMENT_NODES: tuple[tuple[str, str], ...] = (
        ("layer", "▣"),
        ("rects", "▭"),
        ("tiles", "▦"),
        ("labels", "T"),
        ("progress", "▬"),
        ("pips", "◆"),
        ("sprites", "☺"),
    )

    # the same titles as the inspector pages
    _ELEMENT_TITLES: dict[str, str] = {
        "layer": "guilayer.section_layer_props",
        "rects": "guilayer.rects_title",
        "tiles": "guilayer.tiles_title",
        "labels": "guilayer.labels_title",
        "progress": "guilayer.progress_bars_title",
        "pips": "guilayer.pip_bars_title",
        "sprites": "guilayer.sprites_title",
    }

    def _add_inspector_page(self, key: str, page: QWidget) -> None:
        scroll = inspector_scroll(page)
        self._inspector_stack.addWidget(scroll)
        self._inspector_scrolls[key] = scroll

    def _element_label(self, key: str) -> str:
        counts = {
            "rects": self.rects_table.rowCount(),
            "labels": self.labels_table.rowCount(),
            "progress": self.progress_table.rowCount(),
            "pips": self.pip_table.rowCount(),
            "sprites": self.sprites_table.rowCount(),
        }
        title = tr(self._ELEMENT_TITLES[key])
        return f"{title} ({counts[key]})" if key in counts else title

    def _refresh_element_counts(self, *_args: object) -> None:
        for i, (key, glyph) in enumerate(self._ELEMENT_NODES):
            self.list_elements.item(i).setText(f"{glyph}  {self._element_label(key)}")

    def _on_element_row_changed(self, row: int) -> None:
        if 0 <= row < len(self._ELEMENT_NODES):
            self._show_element(self._ELEMENT_NODES[row][0])

    def _show_element(self, key: str) -> None:
        self._inspector_stack.setCurrentWidget(self._inspector_scrolls[key])
        row = next(i for i, (k, _g) in enumerate(self._ELEMENT_NODES) if k == key)
        self.list_elements.blockSignals(True)
        self.list_elements.setCurrentRow(row)
        self.list_elements.blockSignals(False)

    def _rebuild_layer_list(self) -> None:
        self.list_layers.blockSignals(True)
        self.list_layers.clear()
        for i in range(self.combo_layer.count()):
            self.list_layers.addItem(self.combo_layer.itemText(i))
        self.list_layers.blockSignals(False)
        self.lbl_hier_layers.setText(tr("guilayer.hier_layers", n=self.combo_layer.count()))
        self._sync_layer_selection()

    def _sync_layer_selection(self, *_args: object) -> None:
        if self.list_layers.count() != self.combo_layer.count():
            return  # the list is being rebuilt
        self.list_layers.blockSignals(True)
        self.list_layers.setCurrentRow(self.combo_layer.currentIndex())
        self.list_layers.blockSignals(False)

    def _on_layer_row_changed(self, row: int) -> None:
        if 0 <= row < self.combo_layer.count() and row != self.combo_layer.currentIndex():
            self.combo_layer.setCurrentIndex(row)

    def _set_preview_zoom(self, z: int) -> None:
        self.preview.zoom = z
        self.preview.setFixedSize(SCENE_PIXEL_W * z, SCENE_PIXEL_H * z)
        self._refresh_preview()

    # ------------------------------------------------------------------
    # State helpers
    # ------------------------------------------------------------------

    def _clear_editor_state(self) -> None:
        self.layer_id = ""
        self._history = SnapshotHistory()  # sin capa abierta no hay nada que deshacer
        self.rects = []
        self.labels = []
        self.progress_bars = []
        self.pip_bars = []
        self.sprites = []
        self._loading = True
        try:
            self.spin_x.setValue(0)
            self.spin_y.setValue(0)
            self.spin_w.setValue(SCENE_PIXEL_W)
            self.spin_h.setValue(SCENE_PIXEL_H)
            self.spin_bg.setValue(0)
            self.chk_transparent.setChecked(False)
            self.chk_pauses.setChecked(False)
            self.chk_captures.setChecked(False)
            self.spin_z.setValue(0)
            self.rects_table.setRowCount(0)
            self.labels_table.setRowCount(0)
            self.progress_table.setRowCount(0)
            self.pip_table.setRowCount(0)
            self.sprites_table.setRowCount(0)
            self._apply_tiles_to_controls(None)
        finally:
            self._loading = False
        self._dirty = False
        self.lbl_status.setText(tr("guilayer.no_layer_open"))
        self._refresh_preview()

    def _load_layer(self, stem: str) -> None:
        try:
            layer = read_gui_layer_file(self.project_root, stem)
        except ValueError as e:
            QMessageBox.warning(self, tr("guilayer.open_error_title"), str(e))
            return
        self._apply_layer(layer)
        self._dirty = False
        self.lbl_status.setText("")
        self._history.reset(self._current_layer())

    def _apply_layer(self, layer: GuiLayer) -> None:
        """Carga `layer` en la UI sin marcar dirty ni tocar el historial."""
        self._loading = True
        try:
            self.layer_id = layer.id
            self.spin_x.setValue(layer.x)
            self.spin_y.setValue(layer.y)
            self.spin_w.setValue(layer.w)
            self.spin_h.setValue(layer.h)
            self.spin_bg.setValue(layer.bg_color_index)
            self.chk_transparent.setChecked(layer.transparent_bg)
            self.chk_pauses.setChecked(layer.pauses_scene)
            self.chk_captures.setChecked(layer.captures_input)
            self.spin_z.setValue(layer.z)
            self.rects = list(layer.rects)
            self.labels = list(layer.text_labels)
            self.progress_bars = list(layer.progress_bars)
            self.pip_bars = list(layer.pip_bars)
            self.sprites = list(layer.sprites)
            self._rebuild_rects_table()
            self._rebuild_labels_table()
            self._rebuild_progress_table()
            self._rebuild_pip_table()
            self._rebuild_sprites_table()
            self._apply_tiles_to_controls(layer.tiles)
        finally:
            self._loading = False
        self._refresh_preview()

    def _current_layer(self) -> GuiLayer:
        return GuiLayer(
            id=self.layer_id or "unnamed",
            x=self.spin_x.value(),
            y=self.spin_y.value(),
            w=self.spin_w.value(),
            h=self.spin_h.value(),
            bg_color_index=self.spin_bg.value(),
            transparent_bg=self.chk_transparent.isChecked(),
            pauses_scene=self.chk_pauses.isChecked(),
            captures_input=self.chk_captures.isChecked(),
            z=self.spin_z.value(),
            rects=tuple(self.rects),
            text_labels=tuple(self.labels),
            progress_bars=tuple(self.progress_bars),
            pip_bars=tuple(self.pip_bars),
            sprites=tuple(self.sprites),
            tiles=self._current_tiles(),
        )

    def _mark_dirty(self) -> None:
        if self._loading:
            return
        self._dirty = True
        self.lbl_status.setText(tr("common.unsaved_changes"))
        if not self._in_stroke:
            self._history.commit(self._current_layer())

    # ------------------------------------------------------------------
    # Undo / redo
    # ------------------------------------------------------------------

    def _on_stroke_started(self) -> None:
        self._in_stroke = True

    def _on_stroke_finished(self) -> None:
        self._in_stroke = False
        if self.layer_id:
            self._history.commit(self._current_layer())

    def _restore(self, layer: GuiLayer) -> None:
        self._apply_layer(layer)
        self._dirty = True
        self.lbl_status.setText(tr("common.unsaved_changes"))

    def undo(self) -> None:
        state = self._history.undo()
        if state is not None:
            self._restore(state)

    def redo(self) -> None:
        state = self._history.redo()
        if state is not None:
            self._restore(state)

    # ------------------------------------------------------------------
    # Rects/labels tables
    # ------------------------------------------------------------------

    def _rebuild_rects_table(self) -> None:
        self.rects_table.blockSignals(True)
        try:
            self.rects_table.setRowCount(len(self.rects))
            for i, r in enumerate(self.rects):
                self._set_int_cell(self.rects_table, i, 0, r.x)
                self._set_int_cell(self.rects_table, i, 1, r.y)
                self._set_int_cell(self.rects_table, i, 2, r.w)
                self._set_int_cell(self.rects_table, i, 3, r.h)
                self._set_int_cell(self.rects_table, i, 4, r.color_index)
        finally:
            self.rects_table.blockSignals(False)

    def _rebuild_labels_table(self) -> None:
        self.labels_table.blockSignals(True)
        try:
            self.labels_table.setRowCount(len(self.labels))
            for i, lbl in enumerate(self.labels):
                self.labels_table.setItem(i, 0, QTableWidgetItem(lbl.id))
                self._set_int_cell(self.labels_table, i, 1, lbl.x)
                self._set_int_cell(self.labels_table, i, 2, lbl.y)
                combo = self._new_font_combo(lbl.font)
                self.labels_table.setCellWidget(i, 3, combo)
                self.labels_table.setItem(i, 4, QTableWidgetItem(lbl.text))
                self._set_int_cell(self.labels_table, i, 5, lbl.color_index)
        finally:
            self.labels_table.blockSignals(False)

    def _set_int_cell(self, table: QTableWidget, row: int, col: int, value: int) -> None:
        item = QTableWidgetItem(str(int(value)))
        item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
        table.setItem(row, col, item)

    def _new_font_combo(self, current_font: str) -> QComboBox:
        combo = QComboBox()
        stems = list_font_json_stems(self.project_root)
        combo.addItem("")  # dejar vacio explicito
        combo.addItems(stems)
        if current_font and current_font not in stems:
            # Fuente referida por la capa pero no presente: mostrarla igual para no perderla.
            combo.addItem(current_font)
        idx = combo.findText(current_font) if current_font else 0
        combo.setCurrentIndex(max(idx, 0))
        combo.currentTextChanged.connect(self._on_label_font_changed)
        return combo

    def _refresh_font_combo_choices(self) -> None:
        # Reconstruye las combos de la tabla de labels tras cambiar el proyecto.
        for i in range(self.labels_table.rowCount()):
            widget = self.labels_table.cellWidget(i, 3)
            if isinstance(widget, QComboBox):
                current = widget.currentText()
                widget.blockSignals(True)
                widget.clear()
                widget.addItem("")
                widget.addItems(list_font_json_stems(self.project_root))
                if current and widget.findText(current) < 0:
                    widget.addItem(current)
                idx = widget.findText(current) if current else 0
                widget.setCurrentIndex(max(idx, 0))
                widget.blockSignals(False)

    def _refresh_palette_combo(self) -> None:
        current = self.combo_preview_palette.currentText()
        self.combo_preview_palette.blockSignals(True)
        self.combo_preview_palette.clear()
        rels = list_palette_relpaths(self.project_root)
        self.combo_preview_palette.addItems(rels)
        self.combo_preview_palette.blockSignals(False)
        if rels:
            target = current if current in rels else rels[0]
            idx = self.combo_preview_palette.findText(target)
            self.combo_preview_palette.setCurrentIndex(max(idx, 0))

    # ------------------------------------------------------------------
    # Slots
    # ------------------------------------------------------------------

    def _on_layer_combo_changed(self, stem: str) -> None:
        if stem:
            self._load_layer(stem)

    def _on_meta_changed(self, *_args: Any) -> None:
        self._mark_dirty()
        self._refresh_preview()

    def _on_rects_item_changed(self, item: QTableWidgetItem) -> None:
        if self._loading:
            return
        row = item.row()
        if row < 0 or row >= len(self.rects):
            return
        try:
            v = int(item.text())
        except (TypeError, ValueError):
            v = 0
        r = self.rects[row]
        col = item.column()
        if col == 0:
            v = max(0, min(SCENE_PIXEL_W, v))
            self.rects[row] = replace(r, x=v)
        elif col == 1:
            v = max(0, min(SCENE_PIXEL_H, v))
            self.rects[row] = replace(r, y=v)
        elif col == 2:
            v = max(1, min(SCENE_PIXEL_W, v))
            self.rects[row] = replace(r, w=v)
        elif col == 3:
            v = max(1, min(SCENE_PIXEL_H, v))
            self.rects[row] = replace(r, h=v)
        elif col == 4:
            v = max(0, min(PALETTE_SIZE - 1, v))
            self.rects[row] = replace(r, color_index=v)
        # Restaurar el texto clampeado sin re-emitir itemChanged.
        self.rects_table.blockSignals(True)
        try:
            item.setText(str(v))
        finally:
            self.rects_table.blockSignals(False)
        self._mark_dirty()
        self._refresh_preview()

    def _on_labels_item_changed(self, item: QTableWidgetItem) -> None:
        if self._loading:
            return
        row = item.row()
        if row < 0 or row >= len(self.labels):
            return
        lbl = self.labels[row]
        col = item.column()
        text = item.text()
        if col == 0:
            new_id = text.strip()
            if new_id and not is_valid_gui_layer_id(new_id):
                QMessageBox.warning(
                    self, tr("guilayer.label_id_error_title"), tr("guilayer.label_id_error_msg")
                )
                self.labels_table.blockSignals(True)
                try:
                    item.setText(lbl.id)
                finally:
                    self.labels_table.blockSignals(False)
                return
            self.labels[row] = replace(lbl, id=new_id)
        elif col in (1, 2, 5):
            try:
                v = int(text)
            except (TypeError, ValueError):
                v = 0
            if col == 1:
                v = max(0, min(SCENE_PIXEL_W, v))
                self.labels[row] = replace(lbl, x=v)
            elif col == 2:
                v = max(0, min(SCENE_PIXEL_H, v))
                self.labels[row] = replace(lbl, y=v)
            else:  # 5 = color_index (-1..30)
                v = max(-1, min(PALETTE_SIZE - 2, v))  # -1..30, no 31 (transparente)
                self.labels[row] = replace(lbl, color_index=v)
            self.labels_table.blockSignals(True)
            try:
                item.setText(str(v))
            finally:
                self.labels_table.blockSignals(False)
        elif col == 4:
            if len(text) > GUI_LAYER_TEXT_MAX_CHARS:
                text = text[:GUI_LAYER_TEXT_MAX_CHARS]
                self.labels_table.blockSignals(True)
                try:
                    item.setText(text)
                finally:
                    self.labels_table.blockSignals(False)
            self.labels[row] = replace(lbl, text=text)
        self._mark_dirty()
        self._refresh_preview()

    def _on_label_font_changed(self, _text: str) -> None:
        if self._loading:
            return
        for i in range(self.labels_table.rowCount()):
            widget = self.labels_table.cellWidget(i, 3)
            if isinstance(widget, QComboBox) and i < len(self.labels):
                self.labels[i] = replace(self.labels[i], font=widget.currentText().strip())
        self._mark_dirty()
        self._refresh_preview()

    # ------------------------------------------------------------------
    # Actions
    # ------------------------------------------------------------------

    def _action_new_layer(self) -> None:
        name, ok = QInputDialog.getText(
            self, tr("guilayer.new_title"), tr("guilayer.new_id_label")
        )
        if not ok:
            return
        stem = name.strip()
        if not is_valid_gui_layer_id(stem):
            QMessageBox.warning(
                self, tr("guilayer.new_title"), tr("guilayer.new_id_invalid")
            )
            return
        existing = set(list_gui_layer_stems(self.project_root))
        if stem in existing:
            QMessageBox.warning(
                self, tr("guilayer.new_title"), tr("guilayer.new_id_exists", id=stem)
            )
            return
        layer = GuiLayer(id=stem)
        try:
            write_gui_layer_file(self.project_root, layer)
        except OSError as e:
            QMessageBox.warning(self, tr("guilayer.save_error_title"), str(e))
            return
        self.refresh_layer_list()
        self.open_layer(stem)

    def _action_save(self) -> None:
        if not self.layer_id:
            return
        # Reconciliar el nombre del archivo con el id actual (no se puede renombrar aca,
        # pero validar por si el estado se rompio de otra manera).
        try:
            write_gui_layer_file(self.project_root, self._current_layer())
        except OSError as e:
            QMessageBox.warning(self, tr("guilayer.save_error_title"), str(e))
            return
        self._dirty = False
        self.lbl_status.setText(tr("common.saved"))

    def _action_delete(self) -> None:
        if not self.layer_id:
            return
        reply = QMessageBox.question(
            self,
            tr("guilayer.delete_title"),
            tr("guilayer.delete_confirm", id=self.layer_id),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if reply != QMessageBox.StandardButton.Yes:
            return
        path = self.project_root / "guilayers" / f"{self.layer_id}.json"
        try:
            path.unlink()
        except FileNotFoundError:
            pass
        except OSError as e:
            QMessageBox.warning(self, tr("guilayer.delete_title"), str(e))
            return
        self.refresh_layer_list()

    def _action_add_rect(self) -> None:
        if len(self.rects) >= MAX_GUI_LAYER_RECTS:
            QMessageBox.information(
                self,
                tr("guilayer.rects_title"),
                tr("guilayer.rect_cap_reached", cap=MAX_GUI_LAYER_RECTS),
            )
            return
        self.rects.append(GuiRect(x=0, y=0, w=8, h=8, color_index=0))
        self._rebuild_rects_table()
        self._mark_dirty()
        self._refresh_preview()

    def _action_remove_rect(self) -> None:
        row = self.rects_table.currentRow()
        if row < 0 or row >= len(self.rects):
            return
        del self.rects[row]
        self._rebuild_rects_table()
        self._mark_dirty()
        self._refresh_preview()

    def _action_add_label(self) -> None:
        if len(self.labels) >= MAX_GUI_LAYER_LABELS:
            QMessageBox.information(
                self,
                tr("guilayer.labels_title"),
                tr("guilayer.label_cap_reached", cap=MAX_GUI_LAYER_LABELS),
            )
            return
        self.labels.append(GuiTextLabel(id="label", font="", text="", x=0, y=0, color_index=-1))
        self._rebuild_labels_table()
        self._mark_dirty()
        self._refresh_preview()

    def _action_remove_label(self) -> None:
        row = self.labels_table.currentRow()
        if row < 0 or row >= len(self.labels):
            return
        del self.labels[row]
        self._rebuild_labels_table()
        self._mark_dirty()
        self._refresh_preview()

    # ------------------------------------------------------------------
    # Progress bars
    # ------------------------------------------------------------------

    def _rebuild_progress_table(self) -> None:
        self.progress_table.blockSignals(True)
        try:
            self.progress_table.setRowCount(len(self.progress_bars))
            for i, bar in enumerate(self.progress_bars):
                self.progress_table.setItem(i, 0, QTableWidgetItem(bar.id))
                self._set_int_cell(self.progress_table, i, 1, bar.x)
                self._set_int_cell(self.progress_table, i, 2, bar.y)
                self._set_int_cell(self.progress_table, i, 3, bar.w)
                self._set_int_cell(self.progress_table, i, 4, bar.h)
                combo_dir = self._new_direction_combo(BAR_DIRECTIONS, bar.direction,
                                                     lambda _t, row=i: self._on_progress_direction_changed(row))
                self.progress_table.setCellWidget(i, 5, combo_dir)
                combo_mode = self._new_direction_combo(FILL_MODES, bar.fill_mode,
                                                      lambda _t, row=i: self._on_progress_fill_mode_changed(row))
                self.progress_table.setCellWidget(i, 6, combo_mode)
                self._set_int_cell(self.progress_table, i, 7, bar.fill_color_index)
                combo_sprite = self._new_sprite_combo(bar.fill_sprite_id, allow_empty=True,
                                                     on_change=lambda _t, row=i: self._on_progress_sprite_changed(row))
                self.progress_table.setCellWidget(i, 8, combo_sprite)
                self._set_int_cell(self.progress_table, i, 9, bar.bg_color_index)
                self._set_int_cell(self.progress_table, i, 10, bar.border_color_index)
                self._set_int_cell(self.progress_table, i, 11, bar.value_num)
                self._set_int_cell(self.progress_table, i, 12, bar.value_den)
                # Ranges: solo mostrar cantidad (edicion via dialogo).
                self._set_int_cell(self.progress_table, i, 13, len(bar.ranges))
        finally:
            self.progress_table.blockSignals(False)

    def _on_progress_item_changed(self, item: QTableWidgetItem) -> None:
        if self._loading:
            return
        row = item.row()
        if row < 0 or row >= len(self.progress_bars):
            return
        bar = self.progress_bars[row]
        col = item.column()
        if col == 0:
            new_id = item.text().strip()
            if new_id and not is_valid_gui_layer_id(new_id):
                QMessageBox.warning(self, tr("guilayer.label_id_error_title"),
                                    tr("guilayer.label_id_error_msg"))
                self.progress_table.blockSignals(True)
                try:
                    item.setText(bar.id)
                finally:
                    self.progress_table.blockSignals(False)
                return
            self.progress_bars[row] = replace(bar, id=new_id)
            self._mark_dirty()
            self._refresh_preview()
            return
        if col == 13:
            # Ranges column is read-only from the table; ignore typed edits.
            self.progress_table.blockSignals(True)
            try:
                item.setText(str(len(bar.ranges)))
            finally:
                self.progress_table.blockSignals(False)
            return
        try:
            v = int(item.text())
        except (TypeError, ValueError):
            v = 0
        if col == 1:
            v = max(0, min(SCENE_PIXEL_W, v))
            self.progress_bars[row] = replace(bar, x=v)
        elif col == 2:
            v = max(0, min(SCENE_PIXEL_H, v))
            self.progress_bars[row] = replace(bar, y=v)
        elif col == 3:
            v = max(1, min(SCENE_PIXEL_W, v))
            self.progress_bars[row] = replace(bar, w=v)
        elif col == 4:
            v = max(1, min(SCENE_PIXEL_H, v))
            self.progress_bars[row] = replace(bar, h=v)
        elif col == 7:
            v = max(0, min(PALETTE_SIZE - 1, v))
            self.progress_bars[row] = replace(bar, fill_color_index=v)
        elif col == 9:
            v = max(0, min(PALETTE_SIZE - 1, v))
            self.progress_bars[row] = replace(bar, bg_color_index=v)
        elif col == 10:
            v = max(-1, min(PALETTE_SIZE - 2, v))
            self.progress_bars[row] = replace(bar, border_color_index=v)
        elif col == 11:
            v = max(-32768, min(32767, v))
            self.progress_bars[row] = replace(bar, value_num=v)
        elif col == 12:
            v = max(1, min(32767, v))
            self.progress_bars[row] = replace(bar, value_den=v)
        self.progress_table.blockSignals(True)
        try:
            item.setText(str(v))
        finally:
            self.progress_table.blockSignals(False)
        self._mark_dirty()
        self._refresh_preview()

    def _on_progress_direction_changed(self, row: int) -> None:
        if self._loading or row >= len(self.progress_bars):
            return
        widget = self.progress_table.cellWidget(row, 5)
        if isinstance(widget, QComboBox):
            self.progress_bars[row] = replace(self.progress_bars[row], direction=widget.currentText())
            self._mark_dirty()
            self._refresh_preview()

    def _on_progress_fill_mode_changed(self, row: int) -> None:
        if self._loading or row >= len(self.progress_bars):
            return
        widget = self.progress_table.cellWidget(row, 6)
        if isinstance(widget, QComboBox):
            self.progress_bars[row] = replace(self.progress_bars[row], fill_mode=widget.currentText())
            self._mark_dirty()
            self._refresh_preview()

    def _on_progress_sprite_changed(self, row: int) -> None:
        if self._loading or row >= len(self.progress_bars):
            return
        widget = self.progress_table.cellWidget(row, 8)
        if isinstance(widget, QComboBox):
            self.progress_bars[row] = replace(self.progress_bars[row], fill_sprite_id=widget.currentText().strip())
            self._mark_dirty()
            self._refresh_preview()

    def _action_add_progress_bar(self) -> None:
        if len(self.progress_bars) >= MAX_GUI_LAYER_PROGRESS_BARS:
            QMessageBox.information(self, tr("guilayer.progress_bars_title"),
                                    tr("guilayer.progress_cap_reached", cap=MAX_GUI_LAYER_PROGRESS_BARS))
            return
        existing_ids = {bar.id for bar in self.progress_bars}
        base = "bar"
        i = 1
        while f"{base}{i}" in existing_ids:
            i += 1
        self.progress_bars.append(GuiProgressBar(id=f"{base}{i}", x=2, y=2, w=40, h=6,
                                                 value_num=1, value_den=2))
        self._rebuild_progress_table()
        self._mark_dirty()
        self._refresh_preview()

    def _action_remove_progress_bar(self) -> None:
        row = self.progress_table.currentRow()
        if row < 0 or row >= len(self.progress_bars):
            return
        del self.progress_bars[row]
        self._rebuild_progress_table()
        self._mark_dirty()
        self._refresh_preview()

    def _action_edit_progress_ranges(self) -> None:
        row = self.progress_table.currentRow()
        if row < 0 or row >= len(self.progress_bars):
            QMessageBox.information(self, tr("guilayer.edit_ranges"), tr("guilayer.no_row_selected"))
            return
        bar = self.progress_bars[row]
        new_ranges = self._edit_ranges_dialog(bar.ranges, allow_alt_color=True, allow_alt_sprite=True)
        if new_ranges is None:
            return
        self.progress_bars[row] = replace(bar, ranges=tuple(new_ranges))
        self._rebuild_progress_table()
        self._mark_dirty()
        self._refresh_preview()

    # ------------------------------------------------------------------
    # Pip bars
    # ------------------------------------------------------------------

    def _rebuild_pip_table(self) -> None:
        self.pip_table.blockSignals(True)
        try:
            self.pip_table.setRowCount(len(self.pip_bars))
            for i, bar in enumerate(self.pip_bars):
                self.pip_table.setItem(i, 0, QTableWidgetItem(bar.id))
                self._set_int_cell(self.pip_table, i, 1, bar.x)
                self._set_int_cell(self.pip_table, i, 2, bar.y)
                combo_sprite = self._new_sprite_combo(bar.sprite_full_id, allow_empty=False,
                                                     on_change=lambda _t, row=i: self._on_pip_sprite_changed(row))
                self.pip_table.setCellWidget(i, 3, combo_sprite)
                combo_dir = self._new_direction_combo(PIP_DIRECTIONS, bar.direction,
                                                     lambda _t, row=i: self._on_pip_direction_changed(row))
                self.pip_table.setCellWidget(i, 4, combo_dir)
                self._set_int_cell(self.pip_table, i, 5, bar.gap_px)
                self._set_int_cell(self.pip_table, i, 6, bar.value)
                self._set_int_cell(self.pip_table, i, 7, bar.max_value)
                self._set_int_cell(self.pip_table, i, 8, len(bar.ranges))
        finally:
            self.pip_table.blockSignals(False)

    def _on_pip_item_changed(self, item: QTableWidgetItem) -> None:
        if self._loading:
            return
        row = item.row()
        if row < 0 or row >= len(self.pip_bars):
            return
        bar = self.pip_bars[row]
        col = item.column()
        if col == 0:
            new_id = item.text().strip()
            if new_id and not is_valid_gui_layer_id(new_id):
                QMessageBox.warning(self, tr("guilayer.label_id_error_title"),
                                    tr("guilayer.label_id_error_msg"))
                self.pip_table.blockSignals(True)
                try:
                    item.setText(bar.id)
                finally:
                    self.pip_table.blockSignals(False)
                return
            self.pip_bars[row] = replace(bar, id=new_id)
            self._mark_dirty()
            self._refresh_preview()
            return
        if col == 8:
            self.pip_table.blockSignals(True)
            try:
                item.setText(str(len(bar.ranges)))
            finally:
                self.pip_table.blockSignals(False)
            return
        try:
            v = int(item.text())
        except (TypeError, ValueError):
            v = 0
        if col == 1:
            v = max(0, min(SCENE_PIXEL_W, v))
            self.pip_bars[row] = replace(bar, x=v)
        elif col == 2:
            v = max(0, min(SCENE_PIXEL_H, v))
            self.pip_bars[row] = replace(bar, y=v)
        elif col == 5:
            v = max(0, min(32, v))
            self.pip_bars[row] = replace(bar, gap_px=v)
        elif col == 6:
            v = max(0, min(bar.max_value, v))
            self.pip_bars[row] = replace(bar, value=v)
        elif col == 7:
            v = max(1, min(MAX_PIP_COUNT, v))
            new_val = min(bar.value, v)
            self.pip_bars[row] = replace(bar, max_value=v, value=new_val)
        self.pip_table.blockSignals(True)
        try:
            item.setText(str(v))
            # Reflejar value clamped en su celda si cambio.
            if col == 7 and self.pip_bars[row].value != bar.value:
                self._set_int_cell(self.pip_table, row, 6, self.pip_bars[row].value)
        finally:
            self.pip_table.blockSignals(False)
        self._mark_dirty()
        self._refresh_preview()

    def _on_pip_direction_changed(self, row: int) -> None:
        if self._loading or row >= len(self.pip_bars):
            return
        widget = self.pip_table.cellWidget(row, 4)
        if isinstance(widget, QComboBox):
            self.pip_bars[row] = replace(self.pip_bars[row], direction=widget.currentText())
            self._mark_dirty()
            self._refresh_preview()

    def _on_pip_sprite_changed(self, row: int) -> None:
        if self._loading or row >= len(self.pip_bars):
            return
        widget = self.pip_table.cellWidget(row, 3)
        if isinstance(widget, QComboBox):
            self.pip_bars[row] = replace(self.pip_bars[row], sprite_full_id=widget.currentText().strip())
            self._mark_dirty()
            self._refresh_preview()

    def _action_add_pip_bar(self) -> None:
        if len(self.pip_bars) >= MAX_GUI_LAYER_PIP_BARS:
            QMessageBox.information(self, tr("guilayer.pip_bars_title"),
                                    tr("guilayer.pip_cap_reached", cap=MAX_GUI_LAYER_PIP_BARS))
            return
        existing_ids = {bar.id for bar in self.pip_bars}
        base = "pips"
        i = 1
        while f"{base}{i}" in existing_ids:
            i += 1
        # Preselect the first sprite so the new row is valid on save.
        sprites = list_sprite_json_stems(self.project_root)
        default_sprite = sprites[0] if sprites else ""
        if not default_sprite:
            QMessageBox.warning(self, tr("guilayer.pip_bars_title"),
                                tr("guilayer.pip_needs_sprite_msg"))
            return
        self.pip_bars.append(GuiPipBar(id=f"{base}{i}", x=2, y=2, sprite_full_id=default_sprite,
                                       value=1, max_value=3))
        self._rebuild_pip_table()
        self._mark_dirty()
        self._refresh_preview()

    def _action_remove_pip_bar(self) -> None:
        row = self.pip_table.currentRow()
        if row < 0 or row >= len(self.pip_bars):
            return
        del self.pip_bars[row]
        self._rebuild_pip_table()
        self._mark_dirty()
        self._refresh_preview()

    def _action_edit_pip_ranges(self) -> None:
        row = self.pip_table.currentRow()
        if row < 0 or row >= len(self.pip_bars):
            QMessageBox.information(self, tr("guilayer.edit_ranges"), tr("guilayer.no_row_selected"))
            return
        bar = self.pip_bars[row]
        # Pip bars: alt_color no aplica (el pip es sprite); alt_sprite si.
        new_ranges = self._edit_ranges_dialog(bar.ranges, allow_alt_color=False, allow_alt_sprite=True)
        if new_ranges is None:
            return
        self.pip_bars[row] = replace(bar, ranges=tuple(new_ranges))
        self._rebuild_pip_table()
        self._mark_dirty()
        self._refresh_preview()

    # ------------------------------------------------------------------
    # Sprite icons (spec/gui-layer-v0.md "Iconos sprite")
    # ------------------------------------------------------------------

    def _rebuild_sprites_table(self) -> None:
        self.sprites_table.blockSignals(True)
        try:
            self.sprites_table.setRowCount(len(self.sprites))
            for i, icon in enumerate(self.sprites):
                self.sprites_table.setItem(i, 0, QTableWidgetItem(icon.id))
                self._set_int_cell(self.sprites_table, i, 1, icon.x)
                self._set_int_cell(self.sprites_table, i, 2, icon.y)
                combo_sprite = self._new_sprite_combo(icon.sprite_id, allow_empty=False,
                                                     on_change=lambda _t, row=i: self._on_sprite_icon_sprite_changed(row))
                self.sprites_table.setCellWidget(i, 3, combo_sprite)
                self._set_int_cell(self.sprites_table, i, 4, icon.frame_index)
                chk_h = self._new_flip_checkbox(icon.flip_h,
                                                lambda checked, row=i: self._on_sprite_icon_flip_h_changed(row, checked))
                self.sprites_table.setCellWidget(i, 5, chk_h)
                chk_v = self._new_flip_checkbox(icon.flip_v,
                                                lambda checked, row=i: self._on_sprite_icon_flip_v_changed(row, checked))
                self.sprites_table.setCellWidget(i, 6, chk_v)
        finally:
            self.sprites_table.blockSignals(False)

    def _new_flip_checkbox(self, initial: bool, on_change) -> QCheckBox:
        chk = QCheckBox()
        chk.setChecked(initial)
        chk.toggled.connect(on_change)
        return chk

    def _on_sprite_item_changed(self, item: QTableWidgetItem) -> None:
        if self._loading:
            return
        row = item.row()
        if row < 0 or row >= len(self.sprites):
            return
        icon = self.sprites[row]
        col = item.column()
        if col == 0:
            new_id = item.text().strip()
            if new_id and not is_valid_gui_layer_id(new_id):
                QMessageBox.warning(self, tr("guilayer.label_id_error_title"),
                                    tr("guilayer.label_id_error_msg"))
                self.sprites_table.blockSignals(True)
                try:
                    item.setText(icon.id)
                finally:
                    self.sprites_table.blockSignals(False)
                return
            self.sprites[row] = replace(icon, id=new_id)
            self._mark_dirty()
            self._refresh_preview()
            return
        try:
            v = int(item.text())
        except (TypeError, ValueError):
            v = 0
        if col == 1:
            v = max(0, min(SCENE_PIXEL_W, v))
            self.sprites[row] = replace(icon, x=v)
        elif col == 2:
            v = max(0, min(SCENE_PIXEL_H, v))
            self.sprites[row] = replace(icon, y=v)
        elif col == 4:
            v = max(0, min(255, v))
            self.sprites[row] = replace(icon, frame_index=v)
        self.sprites_table.blockSignals(True)
        try:
            item.setText(str(v))
        finally:
            self.sprites_table.blockSignals(False)
        self._mark_dirty()
        self._refresh_preview()

    def _on_sprite_icon_sprite_changed(self, row: int) -> None:
        if self._loading or row >= len(self.sprites):
            return
        widget = self.sprites_table.cellWidget(row, 3)
        if isinstance(widget, QComboBox):
            self.sprites[row] = replace(self.sprites[row], sprite_id=widget.currentText().strip())
            self._mark_dirty()
            self._refresh_preview()

    def _on_sprite_icon_flip_h_changed(self, row: int, checked: bool) -> None:
        if self._loading or row >= len(self.sprites):
            return
        self.sprites[row] = replace(self.sprites[row], flip_h=checked)
        self._mark_dirty()
        self._refresh_preview()

    def _on_sprite_icon_flip_v_changed(self, row: int, checked: bool) -> None:
        if self._loading or row >= len(self.sprites):
            return
        self.sprites[row] = replace(self.sprites[row], flip_v=checked)
        self._mark_dirty()
        self._refresh_preview()

    def _action_add_sprite(self) -> None:
        if len(self.sprites) >= MAX_GUI_LAYER_SPRITES:
            QMessageBox.information(self, tr("guilayer.sprites_title"),
                                    tr("guilayer.sprite_cap_reached", cap=MAX_GUI_LAYER_SPRITES))
            return
        sprites = list_sprite_json_stems(self.project_root)
        default_sprite = sprites[0] if sprites else ""
        if not default_sprite:
            QMessageBox.warning(self, tr("guilayer.sprites_title"),
                                tr("guilayer.sprite_needs_project_sprite_msg"))
            return
        existing_ids = {icon.id for icon in self.sprites}
        base = "icon"
        i = 1
        while f"{base}{i}" in existing_ids:
            i += 1
        self.sprites.append(GuiSpriteIcon(
            id=f"{base}{i}",
            sprite_id=default_sprite,
            x=2, y=2,
        ))
        self._rebuild_sprites_table()
        self._mark_dirty()
        self._refresh_preview()

    def _action_remove_sprite(self) -> None:
        row = self.sprites_table.currentRow()
        if row < 0 or row >= len(self.sprites):
            return
        del self.sprites[row]
        self._rebuild_sprites_table()
        self._mark_dirty()
        self._refresh_preview()

    # ------------------------------------------------------------------
    # Capa de tiles (spec/gui-layer-v0.md "Capa de tiles")
    # ------------------------------------------------------------------

    def _refresh_tiles_tileset_combo(self, current: str = "") -> None:
        current = current or self.combo_tiles_tileset.currentText()
        self.combo_tiles_tileset.blockSignals(True)
        try:
            self.combo_tiles_tileset.clear()
            stems = list_tileset_json_stems(self.project_root)
            self.combo_tiles_tileset.addItems(stems)
            if current and current not in stems:
                self.combo_tiles_tileset.addItem(current)
            idx = self.combo_tiles_tileset.findText(current) if current else 0
            self.combo_tiles_tileset.setCurrentIndex(max(idx, 0))
        finally:
            self.combo_tiles_tileset.blockSignals(False)

    def _set_tiles_controls_enabled(self, enabled: bool) -> None:
        for w in (self.combo_tiles_tileset, self.spin_tiles_x, self.spin_tiles_y,
                  self.spin_tiles_cols, self.spin_tiles_rows, self.btn_tiles_fill,
                  self.btn_tiles_clear, self.tiles_picker, self.chk_tiles_erase,
                  self.lbl_tiles_paint_hint):
            w.setEnabled(enabled)
        self.preview.paintable = enabled
        self.preview.setCursor(Qt.CursorShape.CrossCursor if enabled else Qt.CursorShape.ArrowCursor)

    def _tile_px(self) -> int:
        return len(self._tileset_tiles[0]) if self._tileset_tiles else 8

    def _refresh_tiles_picker(self) -> None:
        tileset = self.combo_tiles_tileset.currentText().strip()
        self._tileset_tiles = self._load_tileset_tiles(tileset) if tileset else []
        if not self._tileset_tiles:
            self.tiles_picker.clear()
            return
        self.tiles_picker.set_tiles(self._tileset_tiles, self._load_preview_palette())
        self._tiles_paint_tile = min(self._tiles_paint_tile, len(self._tileset_tiles) - 1)
        self.tiles_picker.select_index(self._tiles_paint_tile)

    def _set_geometry_spins(self, grid: GuiTileGrid) -> None:
        spins = (self.spin_tiles_x, self.spin_tiles_y, self.spin_tiles_cols, self.spin_tiles_rows)
        for spin in spins:
            spin.blockSignals(True)
        try:
            self.spin_tiles_x.setValue(grid.x)
            self.spin_tiles_y.setValue(grid.y)
            self.spin_tiles_cols.setValue(grid.cols)
            self.spin_tiles_rows.setValue(grid.rows)
        finally:
            for spin in spins:
                spin.blockSignals(False)

    def _fill_layer_grid(self, base: GuiTileGrid | None) -> GuiTileGrid:
        """Rejilla en (0,0) con las celdas justas para cubrir la capa entera (la ultima
        fila/columna parcial se recorta al pintar). Conserva lo ya pintado."""
        t = self._tile_px()
        cols = -(-self.spin_w.value() // t)
        rows = -(-self.spin_h.value() // t)
        tileset = self.combo_tiles_tileset.currentText().strip()
        grid = base or GuiTileGrid(tileset=tileset)
        grid = replace(grid, tileset=tileset, x=0, y=0)
        return resize_tile_grid(grid, cols, rows)

    def _apply_tiles_to_controls(self, grid: GuiTileGrid | None) -> None:
        """Carga la capa de tiles en los controles (llamado con _loading=True)."""
        self.chk_tiles.blockSignals(True)
        try:
            self.chk_tiles.setChecked(grid is not None)
        finally:
            self.chk_tiles.blockSignals(False)
        self._refresh_tiles_tileset_combo(grid.tileset if grid else "")
        self._refresh_tiles_picker()
        self._tile_grid = grid
        if grid is not None:
            self._set_geometry_spins(grid)
        self._set_tiles_controls_enabled(grid is not None)

    def _current_tiles(self) -> GuiTileGrid | None:
        if not self.chk_tiles.isChecked() or self._tile_grid is None:
            return None
        tileset = self.combo_tiles_tileset.currentText().strip()
        if not tileset:
            return None
        return replace(self._tile_grid, tileset=tileset)

    def _on_tiles_enabled_changed(self, checked: bool) -> None:
        if checked and not list_tileset_json_stems(self.project_root):
            QMessageBox.warning(self, tr("guilayer.tiles_title"),
                                tr("guilayer.tiles_needs_tileset_msg"))
            self.chk_tiles.blockSignals(True)
            try:
                self.chk_tiles.setChecked(False)
            finally:
                self.chk_tiles.blockSignals(False)
            return
        if checked:
            self._refresh_tiles_tileset_combo()
            self._refresh_tiles_picker()
            if self._tile_grid is None:
                # Primera vez: rejilla vacia que cubre toda la capa.
                self._tile_grid = self._fill_layer_grid(None)
                self._set_geometry_spins(self._tile_grid)
        self._set_tiles_controls_enabled(checked)
        self._on_meta_changed()

    def _on_tiles_tileset_changed(self, _text: str) -> None:
        self._refresh_tiles_picker()
        self._on_meta_changed()

    def _on_tiles_geometry_changed(self, *_args: Any) -> None:
        if self._loading or self._tile_grid is None:
            return
        grid = replace(self._tile_grid, x=self.spin_tiles_x.value(), y=self.spin_tiles_y.value())
        self._tile_grid = resize_tile_grid(grid, self.spin_tiles_cols.value(),
                                           self.spin_tiles_rows.value())
        self._on_meta_changed()

    def _action_tiles_fill_layer(self) -> None:
        if not self.chk_tiles.isChecked():
            return
        self._tile_grid = self._fill_layer_grid(self._tile_grid)
        self._set_geometry_spins(self._tile_grid)
        self._on_meta_changed()

    def _action_tiles_clear(self) -> None:
        if self._tile_grid is None:
            return
        self._tile_grid = replace(self._tile_grid, cells=(-1,) * len(self._tile_grid.cells))
        self._on_meta_changed()

    def _on_preview_palette_changed(self, _text: str) -> None:
        if hasattr(self, "tiles_picker"):
            self._refresh_tiles_picker()
        self._refresh_preview()

    def _on_tiles_tile_selected(self, index: int) -> None:
        self._tiles_paint_tile = index
        self.chk_tiles_erase.setChecked(False)

    def _on_preview_cell_clicked(self, x: int, y: int) -> None:
        """Pinta el tile seleccionado (o -1 con Borrador) en la celda bajo el cursor."""
        grid = self._tile_grid
        if not self.chk_tiles.isChecked() or grid is None or not self._tileset_tiles:
            return
        lx, ly = self.spin_x.value(), self.spin_y.value()
        lw = min(self.spin_w.value(), SCENE_PIXEL_W - lx)
        lh = min(self.spin_h.value(), SCENE_PIXEL_H - ly)
        if not (lx <= x < lx + lw and ly <= y < ly + lh):
            return  # fuera de la capa: la celda no se veria
        t = self._tile_px()
        gx, gy = x - lx - grid.x, y - ly - grid.y
        if gx < 0 or gy < 0:
            return
        col, row = gx // t, gy // t
        if col >= grid.cols or row >= grid.rows:
            return
        value = -1 if self.chk_tiles_erase.isChecked() else self._tiles_paint_tile
        i = row * grid.cols + col
        if grid.cells[i] == value:
            return  # arrastre dentro de la misma celda: no repintar el preview cada pixel
        cells = list(grid.cells)
        cells[i] = value
        self._tile_grid = replace(grid, cells=tuple(cells))
        self._on_meta_changed()

    def _load_tileset_tiles(self, stem: str) -> list[list[list[int]]]:
        try:
            data = read_tileset_file(self.project_root, stem)
        except ValueError:
            return []
        return parse_tileset_all_tiles(data, fill_index=PALETTE_SIZE - 1)

    # ------------------------------------------------------------------
    # Bar helpers
    # ------------------------------------------------------------------

    def _new_direction_combo(self, choices: tuple[str, ...], current: str, on_change) -> QComboBox:
        combo = QComboBox()
        combo.addItems(list(choices))
        idx = combo.findText(current) if current in choices else 0
        combo.setCurrentIndex(max(idx, 0))
        combo.currentTextChanged.connect(on_change)
        return combo

    def _new_sprite_combo(self, current: str, *, allow_empty: bool, on_change) -> QComboBox:
        combo = QComboBox()
        if allow_empty:
            combo.addItem("")
        stems = list_sprite_json_stems(self.project_root)
        combo.addItems(stems)
        if current and current not in stems:
            combo.addItem(current)
        idx = combo.findText(current) if current else 0
        combo.setCurrentIndex(max(idx, 0))
        combo.currentTextChanged.connect(on_change)
        return combo

    def _edit_ranges_dialog(self, current: tuple[GuiBarRange, ...], *, allow_alt_color: bool,
                            allow_alt_sprite: bool) -> list[GuiBarRange] | None:
        """Dialogo minimo: entrada por texto en formato JSON de la lista. Suficiente para v0;
        una tabla dedicada agregaria mucha UI para una operacion poco frecuente."""
        payload = [
            {k: v for k, v in {
                "min_pct": r.min_pct,
                "max_pct": r.max_pct,
                "alt_color_index": r.alt_color_index if allow_alt_color and r.alt_color_index >= 0 else None,
                "alt_sprite_id": r.alt_sprite_id if allow_alt_sprite and r.alt_sprite_id else None,
            }.items() if v is not None}
            for r in current
        ]
        text, ok = QInputDialog.getMultiLineText(
            self, tr("guilayer.edit_ranges"), tr("guilayer.edit_ranges_hint"),
            json.dumps(payload, indent=2, ensure_ascii=False),
        )
        if not ok:
            return None
        try:
            raw = json.loads(text)
        except json.JSONDecodeError as e:
            QMessageBox.warning(self, tr("guilayer.edit_ranges"), str(e))
            return None
        if not isinstance(raw, list):
            QMessageBox.warning(self, tr("guilayer.edit_ranges"),
                                tr("guilayer.edit_ranges_not_list"))
            return None
        out: list[GuiBarRange] = []
        from turtlestudio.guilayers import parse_gui_bar_range  # local import to avoid cycles
        for item in raw:
            if len(out) >= MAX_GUI_BAR_RANGES:
                break
            r = parse_gui_bar_range(item)
            if r is None:
                continue
            if not allow_alt_color and r.alt_color_index >= 0:
                r = replace(r, alt_color_index=-1)
            out.append(r)
        return out

    # ------------------------------------------------------------------
    # Preview
    # ------------------------------------------------------------------

    def _load_preview_palette(self) -> list[tuple[float, float, float]]:
        """RGBs 0..1 para pintar el preview. Fallback a grises si no hay paleta seleccionable."""
        rel = self.combo_preview_palette.currentText()
        colors: list[tuple[float, float, float]] = []
        if rel:
            try:
                hexes = load_palette_lines(self.project_root / rel)
            except OSError:
                hexes = []
            colors = [hex_line_to_rgb01(h) for h in hexes]
        # Rellenar hasta 32 con negros; el ultimo (31) queda como transparente.
        while len(colors) < PALETTE_SIZE:
            colors.append((0.0, 0.0, 0.0))
        return colors[:PALETTE_SIZE]

    def _refresh_preview(self) -> None:
        fw, fh = SCENE_PIXEL_W, SCENE_PIXEL_H
        rgba = [0.0] * (fw * fh * 4)
        # Fondo damero para distinguir zonas transparentes.
        for y in range(fh):
            for x in range(fw):
                shade = 0.22 if ((x // 8) + (y // 8)) % 2 == 0 else 0.16
                i = (y * fw + x) * 4
                rgba[i] = rgba[i + 1] = rgba[i + 2] = shade
                rgba[i + 3] = 1.0

        rgbs = self._load_preview_palette()
        lx = self.spin_x.value()
        ly = self.spin_y.value()
        lw = self.spin_w.value()
        lh = self.spin_h.value()
        # Recortar rect de la capa al framebuffer.
        lw = min(lw, fw - lx)
        lh = min(lh, fh - ly)

        def paint_rect_absolute(px: int, py: int, pw: int, ph: int, color_index: int) -> None:
            """Pinta un rect en coordenadas de framebuffer (origen top-left), ignorando la
            transparencia del color 31 -- para el preview usamos el color base literal."""
            if pw <= 0 or ph <= 0 or color_index < 0 or color_index >= len(rgbs):
                return
            r, g, b = rgbs[color_index]
            for yy in range(max(0, py), min(fh, py + ph)):
                for xx in range(max(0, px), min(fw, px + pw)):
                    i = (yy * fw + xx) * 4
                    rgba[i] = r
                    rgba[i + 1] = g
                    rgba[i + 2] = b
                    rgba[i + 3] = 1.0

        # Fondo de la capa (a menos que transparent_bg).
        if not self.chk_transparent.isChecked():
            paint_rect_absolute(lx, ly, lw, lh, self.spin_bg.value())

        # Capa de tiles: encima del fondo y debajo del resto, recortada al rect de la capa
        # (mismo algoritmo que paint_tile_grid del firmware).
        grid = self._current_tiles()
        tiles = self._load_tileset_tiles(grid.tileset) if grid else []
        if grid is not None and tiles and lw > 0 and lh > 0:
            t = len(tiles[0])
            for row in range(grid.rows):
                for col in range(grid.cols):
                    idx = grid.cell(col, row)
                    if not 0 <= idx < len(tiles):
                        continue
                    dx, dy = lx + grid.x + col * t, ly + grid.y + row * t
                    tile = tiles[idx]
                    for yy in range(max(dy, ly), min(dy + t, ly + lh)):
                        for xx in range(max(dx, lx), min(dx + t, lx + lw)):
                            v = tile[yy - dy][xx - dx]
                            if v != PALETTE_SIZE - 1:
                                paint_rect_absolute(xx, yy, 1, 1, v)

        # Rects internos (orden array, 0 primero, N-1 encima).
        for r in self.rects:
            rx = lx + r.x
            ry = ly + r.y
            rw = min(r.w, (lx + lw) - rx)
            rh = min(r.h, (ly + lh) - ry)
            paint_rect_absolute(rx, ry, rw, rh, r.color_index)

        # Progress bars y pip bars: mismo orden que firmware (rects -> progress -> pips -> labels).
        sprite_cache: dict[str, tuple[int, int, list[list[int]]]] = {}

        def load_sprite_pixels(stem: str) -> tuple[int, int, list[list[int]]] | None:
            if not stem:
                return None
            if stem in sprite_cache:
                return sprite_cache[stem]
            try:
                data = read_sprite_file(self.project_root, stem)
            except ValueError:
                return None
            from turtlestudio.sprites import sprite_pixel_dimensions
            _, pw, ph = sprite_pixel_dimensions(data)
            frames = parse_sprite_all_frame_rows(data)
            if not frames:
                return None
            frame0 = frames[0]
            sprite_cache[stem] = (pw, ph, frame0)
            return sprite_cache[stem]

        def blit_sprite_tiled(dx: int, dy: int, dw: int, dh: int, stem: str) -> None:
            info = load_sprite_pixels(stem)
            if info is None:
                # Fallback: rayado gris para senalizar sprite no resuelto.
                paint_rect_absolute(dx, dy, dw, dh, 3)
                return
            pw, ph, pixels = info
            for yy in range(dh):
                sy = yy % ph
                for xx in range(dw):
                    sx = xx % pw
                    px = pixels[sy][sx]
                    if px == PALETTE_SIZE - 1:
                        continue
                    paint_rect_absolute(dx + xx, dy + yy, 1, 1, px)

        def blit_sprite(dx: int, dy: int, stem: str) -> tuple[int, int]:
            info = load_sprite_pixels(stem)
            if info is None:
                paint_rect_absolute(dx, dy, 8, 8, 3)
                return 8, 8
            pw, ph, pixels = info
            for yy in range(ph):
                for xx in range(pw):
                    px = pixels[yy][xx]
                    if px == PALETTE_SIZE - 1:
                        continue
                    paint_rect_absolute(dx + xx, dy + yy, 1, 1, px)
            return pw, ph

        def active_range(frac_pct: int, ranges: tuple[GuiBarRange, ...]) -> GuiBarRange | None:
            for rng in ranges:
                hit = (frac_pct >= rng.min_pct) and (
                    frac_pct <= rng.max_pct if rng.max_pct >= 100 else frac_pct < rng.max_pct
                )
                if hit:
                    return rng
            return None

        for bar in self.progress_bars:
            bx = lx + bar.x
            by = ly + bar.y
            bw = min(bar.w, (lx + lw) - bx)
            bh = min(bar.h, (ly + lh) - by)
            if bw <= 0 or bh <= 0:
                continue
            # Fondo del bar (parte vacia). 31 = transparente, no pintar.
            if bar.bg_color_index != PALETTE_SIZE - 1:
                paint_rect_absolute(bx, by, bw, bh, bar.bg_color_index)
            num = max(0, min(bar.value_den, bar.value_num))
            den = max(1, bar.value_den)
            frac_pct = (num * 100) // den
            rng = active_range(frac_pct, bar.ranges)
            eff_color = bar.fill_color_index
            eff_sprite = bar.fill_sprite_id
            if rng is not None:
                if rng.alt_color_index >= 0:
                    eff_color = rng.alt_color_index
                if rng.alt_sprite_id:
                    eff_sprite = rng.alt_sprite_id
            # Sub-rect segun direction. OJO con no shadowear fw/fh (framebuffer w/h) del scope
            # exterior: se usan mas abajo para construir el QImage. Nombres locales explicitos.
            fill_x, fill_y, fill_w, fill_h = bx, by, bw, bh
            if bar.direction == "left_to_right":
                fill_w = (bw * num) // den
            elif bar.direction == "right_to_left":
                filled = (bw * num) // den
                fill_x = bx + (bw - filled)
                fill_w = filled
            elif bar.direction == "top_to_bottom":
                fill_h = (bh * num) // den
            elif bar.direction == "bottom_to_top":
                filled = (bh * num) // den
                fill_y = by + (bh - filled)
                fill_h = filled
            if fill_w > 0 and fill_h > 0:
                if bar.fill_mode == "color":
                    if eff_color != PALETTE_SIZE - 1:
                        paint_rect_absolute(fill_x, fill_y, fill_w, fill_h, eff_color)
                else:
                    blit_sprite_tiled(fill_x, fill_y, fill_w, fill_h, eff_sprite)
            # Marco 1 px por encima del relleno.
            if bar.border_color_index >= 0:
                paint_rect_absolute(bx, by, bw, 1, bar.border_color_index)
                paint_rect_absolute(bx, by + bh - 1, bw, 1, bar.border_color_index)
                paint_rect_absolute(bx, by, 1, bh, bar.border_color_index)
                paint_rect_absolute(bx + bw - 1, by, 1, bh, bar.border_color_index)

        for bar in self.pip_bars:
            val = max(0, min(bar.max_value, bar.value))
            if val == 0 or not bar.sprite_full_id:
                continue
            maxv = max(1, bar.max_value)
            frac_pct = (val * 100) // maxv
            rng = active_range(frac_pct, bar.ranges)
            eff_sprite = bar.sprite_full_id
            if rng is not None and rng.alt_sprite_id:
                eff_sprite = rng.alt_sprite_id
            info = load_sprite_pixels(eff_sprite)
            if info is None:
                # Fallback: caja gris por pip.
                for i in range(val):
                    dx = lx + bar.x + (i * (8 + bar.gap_px) if bar.direction == "horizontal" else 0)
                    dy = ly + bar.y + (i * (8 + bar.gap_px) if bar.direction == "vertical" else 0)
                    paint_rect_absolute(dx, dy, 8, 8, 3)
                continue
            sw, sh, _ = info
            step = (sw if bar.direction == "horizontal" else sh) + bar.gap_px
            for i in range(val):
                px = lx + bar.x + (i * step if bar.direction == "horizontal" else 0)
                py = ly + bar.y + (i * step if bar.direction == "vertical" else 0)
                if px + sw > lx + lw or py + sh > ly + lh:
                    break
                blit_sprite(px, py, eff_sprite)

        # Iconos sprite (spec/gui-layer-v0.md "Iconos sprite"): blit 1:1 estatico con soporte de
        # frame_index y flip_h/flip_v. Se pintan despues de pip bars y antes de labels, igual que
        # en el firmware.
        for icon in self.sprites:
            if not icon.sprite_id:
                continue
            try:
                data = read_sprite_file(self.project_root, icon.sprite_id)
            except ValueError:
                paint_rect_absolute(lx + icon.x, ly + icon.y, 8, 8, 3)
                continue
            from turtlestudio.sprites import sprite_pixel_dimensions
            _, sw, sh = sprite_pixel_dimensions(data)
            frames = parse_sprite_all_frame_rows(data)
            if not frames:
                continue
            frame_idx = max(0, min(len(frames) - 1, int(icon.frame_index)))
            pixels = frames[frame_idx]
            dx = lx + icon.x
            dy = ly + icon.y
            if dx + sw > lx + lw or dy + sh > ly + lh:
                continue  # matchea el clamp del firmware
            for yy in range(sh):
                sy = (sh - 1 - yy) if icon.flip_v else yy
                for xx in range(sw):
                    sx = (sw - 1 - xx) if icon.flip_h else xx
                    px = pixels[sy][sx]
                    if px == PALETTE_SIZE - 1:
                        continue
                    paint_rect_absolute(dx + xx, dy + yy, 1, 1, px)

        # Labels: usan blit_text_scene (mismo pipeline que scene_editor para paridad con firmware).
        for lbl in self.labels:
            if not lbl.text or not lbl.font:
                continue
            try:
                data = read_font_file(self.project_root, lbl.font)
            except ValueError:
                continue
            glyphs = parse_font_glyphs(data)
            advances = parse_font_advances(data)
            glyph_px, _lh, _bl = font_metrics_from_data(data)
            # blit_text_scene usa origen bottom-left, Y-up (convencion escena). El label da (x, y)
            # en coords de la capa; el offset (lx, ly) tambien esta en top-left. Para pasar a
            # escena Y-up debemos invertir sobre el framebuffer completo.
            scene_sx = lx + lbl.x
            scene_sy = (fh - 1) - (ly + lbl.y) - (glyph_px - 1)
            tint = lbl.color_index if lbl.color_index >= 0 else -1
            blit_text_scene(
                rgba,
                fw,
                fh,
                scene_sx,
                scene_sy,
                lbl.text,
                glyphs=glyphs,
                advances=advances,
                glyph_px=glyph_px,
                rgbs=rgbs,
                tint_index=tint,
            )

        buf = bytes(min(255, max(0, int(v * 255.0))) for v in rgba)
        img = QImage(buf, fw, fh, fw * 4, QImage.Format.Format_RGBA8888).copy()
        pix = QPixmap.fromImage(img).scaled(
            fw * self.preview.zoom,
            fh * self.preview.zoom,
            Qt.AspectRatioMode.IgnoreAspectRatio,
            Qt.TransformationMode.FastTransformation,
        )
        if self.chk_tiles.isChecked() and self._tile_grid is not None and lw > 0 and lh > 0:
            self._draw_tile_grid_overlay(pix, lx, ly, lw, lh)
        self.preview.setPixmap(pix)

    def _draw_tile_grid_overlay(self, pix: QPixmap, lx: int, ly: int, lw: int, lh: int) -> None:
        """Lineas de celda de la capa de tiles sobre el preview (solo editor, como la rejilla
        del editor de escenas), recortadas al rect de la capa."""
        grid = self._tile_grid
        assert grid is not None
        t = self._tile_px()
        z = self.preview.zoom
        gx0, gy0 = lx + grid.x, ly + grid.y
        x_end = min(gx0 + grid.cols * t, lx + lw)
        y_end = min(gy0 + grid.rows * t, ly + lh)
        if x_end <= gx0 or y_end <= gy0:
            return
        painter = QPainter(pix)
        painter.setPen(QPen(QColor(255, 255, 255, 60), 1))
        for c in range(grid.cols + 1):
            x = gx0 + c * t
            if x > x_end:
                break
            painter.drawLine(x * z, gy0 * z, x * z, y_end * z)
        for r in range(grid.rows + 1):
            y = gy0 + r * t
            if y > y_end:
                break
            painter.drawLine(gx0 * z, y * z, x_end * z, y * z)
        painter.setPen(QPen(QColor(255, 140, 40, 200), 1))
        painter.drawRect(gx0 * z, gy0 * z, (x_end - gx0) * z - 1, (y_end - gy0) * z - 1)
        painter.end()
