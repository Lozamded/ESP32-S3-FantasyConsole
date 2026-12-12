"""Scene editor tab — scenes live in the project manifest, not per-file.

Composites background layers + an optional background asset + up to four
tile layers + object placements + the camera viewport into one preview,
reusing the pure-Python RGBA compositing helpers from scene_tiles.py /
scene_camera.py (no live gameplay simulation exists on PC for TurtleStudio,
unlike TortoiseStudio's pygame-embedded viewport — see project.py's
SceneEntry for the full field set this editor edits).
"""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any

from PyQt6.QtCore import QEvent, QMimeData, QPointF, QRectF, QSettings, QSize, Qt, QTimer, pyqtSignal
from PyQt6.QtGui import QColor, QDrag, QIcon, QImage, QMouseEvent, QPainter, QPen, QPixmap, QPolygonF
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QButtonGroup,
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QFormLayout,
    QFrame,
    QGroupBox,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMenu,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSpinBox,
    QSplitter,
    QStackedWidget,
    QTabWidget,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from turtlestudio.backgrounds import (
    background_is_indexed_pixels,
    background_scene_preview_data,
    list_background_stems_for_palette,
    list_palette_relpaths,
    parse_background_palette_rows,
    parse_background_solid_palette_index,
)
from turtlestudio.build import load_palette_rgb01_for_preview
from turtlestudio.edit_history import SnapshotHistory
from turtlestudio.engine_ui import (
    EngineViewport,
    InspectorPage,
    ZoomController,
    fit_list_height,
    inspector_scroll,
    panel_title,
    section_title,
)
from turtlestudio.fonts import (
    blit_text_scene,
    font_metrics_from_data,
    list_font_json_stems,
    parse_font_advances,
    parse_font_glyphs,
    read_font_file,
)
from turtlestudio.guilayers import (
    GuiLayer,
    is_valid_gui_layer_id,
    list_gui_layer_stems,
    write_gui_layer_file,
)
from turtlestudio.i18n import tr
from turtlestudio.objects import list_object_ids_for_scene_palette, read_object_file
from turtlestudio.palette_editor import PaletteGridWidget
from turtlestudio.palette_policy import (
    PALETTE_SIZE,
    TRANSPARENT_PALETTE_INDEX,
    is_transparent_palette_index,
    resolve_palette_color,
)
from turtlestudio.project import (
    DEFAULT_INITIAL_SCENE_ID,
    FIRMWARE_INSTANCE_ID_MAX_LEN,
    LINK_NAME_RE,
    MANIFEST_NAME,
    MAX_LINKS_PER_PLACEMENT,
    MAX_TAGS_PER_PLACEMENT,
    SCENE_PIXEL_H,
    SCENE_PIXEL_W,
    TAG_MAX_LEN,
    TEXT_LABEL_BLINK_MS_MAX,
    TEXT_LABEL_TEXT_MAX_LEN,
    WORLD_STEPS_MAX,
    WORLD_STEPS_MIN,
    background_layers_to_json_list,
    clamp_world_steps,
    ensure_scene_script_file,
    manifest_path,
    _extract_links,
    next_unique_placement_id,
    parse_background_layers,
    parse_scene_objects_raw,
    parse_scene_text_labels_raw,
    parse_viewport_from_manifest,
    rename_link_targets,
    scene_link_problems,
    save_project,
    scene_world_pixel_size,
    validate_object_tags,
    validate_placement_instance_id,
    validate_text_label_id,
)
from turtlestudio.scene_camera import (
    CAMERA_MODE_FIXED,
    CAMERA_MODE_FOLLOW,
    VIEWPORT_PIXEL_H,
    VIEWPORT_PIXEL_W,
    draw_scene_camera_viewport_on_rgba,
    draw_scene_hud_border_on_rgba,
    parse_scene_camera_from_row,
    resolve_scene_camera_viewport,
    scene_camera_to_json,
)
from turtlestudio.scene_parallax import (
    MAX_PARALLAX_BANDS,
    SceneParallaxBand,
    clamp_parallax_band,
    draw_scene_parallax_bands_on_rgba,
    parse_scene_parallax_bands_from_row,
    scene_parallax_band_to_json,
    scene_parallax_bands_to_json,
)
from turtlestudio.scene_tiles import (
    TILE_LAYER_COUNT,
    draw_scene_step_bounds_on_rgba,
    draw_scene_tile_grid_on_rgba,
    empty_tile_cells,
    flood_fill_cell_index,
    get_cell_index,
    list_tileset_stems_for_palette,
    normalize_collision_tile_layer,
    paint_tile_layers_on_rgba_blocked,
    parse_tile_layers,
    scene_coords_to_cell,
    scene_tile_grid_dimensions,
    set_cell_index,
    tile_block_key,
    tile_layers_to_json_list,
)
from turtlestudio.sprites import (
    normalize_palette_rel,
    parse_palette_rows_image,
    parse_sprite_origin,
    read_sprite_file,
    sprite_blit_bottom_left,
    sprite_is_indexed_pixels,
    sprite_pixel_dimensions,
)
from turtlestudio.tiles import (
    list_tileset_json_stems,
    parse_tile_px_from_manifest,
    parse_tileset_all_tiles,
    read_tileset_file,
    tileset_file_pixel_dimensions,
)
from turtlestudio.theme import TOKENS, compact, set_role

_ORIGIN_CROSS_RGB = (1.0, 0.9, 0.2)
_SELECTION_FRAME_RGB = (0.2, 0.9, 1.0)


# ----------------------------------------------------------------------
# Pure-data compositing (no Qt) — mirrors old gui.py's scene-preview path
# ----------------------------------------------------------------------


def _fill_rect_rgba(rgba: list[float], fw: int, fh: int, r: float, g: float, b: float, alpha: float) -> None:
    if alpha >= 0.999:
        row = [r, g, b, 1.0] * fw
        for y in range(fh):
            base = y * fw * 4
            rgba[base : base + fw * 4] = row
        return
    from turtlestudio.scene_tiles import _blend_rgba_pixel_inplace

    for i in range(0, len(rgba), 4):
        _blend_rgba_pixel_inplace(rgba, i, r, g, b, alpha)


def _fill_rect_rgba_region(
    rgba: list[float], fw: int, fh: int, sx0: int, sy0: int, w: int, h: int, r: float, g: float, b: float,
    alpha: float = 1.0,
) -> None:
    for sy in range(max(0, sy0), min(fh, sy0 + h)):
        ty = (fh - 1) - sy
        if ty < 0 or ty >= fh:
            continue
        base = ty * fw * 4
        for sx in range(max(0, sx0), min(fw, sx0 + w)):
            i = base + sx * 4
            rgba[i] = r
            rgba[i + 1] = g
            rgba[i + 2] = b
            rgba[i + 3] = alpha


def _blit_indexed_rows_scene(
    rgba: list[float],
    fw: int,
    fh: int,
    sx0: int,
    sy_bottom: int,
    rows: list[list[int]],
    rgbs: list[tuple[float, float, float]],
    alpha: float = 1.0,
) -> None:
    """(sx0, sy_bottom) = bottom-left corner of the bbox, in scene space."""
    ph = len(rows)
    pw = len(rows[0]) if rows else 0
    for py in range(ph):
        scene_y = sy_bottom + (ph - 1 - py)
        row = rows[py] if py < len(rows) else []
        for lx in range(pw):
            scene_x = sx0 + lx
            if scene_x < 0 or scene_x >= fw or scene_y < 0 or scene_y >= fh:
                continue
            try:
                idx = int(row[lx]) if lx < len(row) else TRANSPARENT_PALETTE_INDEX
            except (TypeError, ValueError):
                continue
            if is_transparent_palette_index(idx):
                continue
            col = resolve_palette_color(idx, rgbs)
            if col is None:
                continue
            r, g, b = col
            ty = (fh - 1) - scene_y
            i = (ty * fw + scene_x) * 4
            rgba[i] = r
            rgba[i + 1] = g
            rgba[i + 2] = b
            rgba[i + 3] = alpha


def _draw_cross_on_rgba(rgba: list[float], fw: int, fh: int, sx: int, sy: int) -> None:
    ty = (fh - 1) - sy
    r, g, b = _ORIGIN_CROSS_RGB
    for dx, dy in ((0, 0), (-1, 0), (1, 0), (0, -1), (0, 1), (-2, 0), (2, 0), (0, -2), (0, 2)):
        x, y = sx + dx, ty + dy
        if 0 <= x < fw and 0 <= y < fh:
            i = (y * fw + x) * 4
            rgba[i] = r
            rgba[i + 1] = g
            rgba[i + 2] = b
            rgba[i + 3] = 1.0


def _draw_rect_outline_on_rgba(
    rgba: list[float], fw: int, fh: int, sx0: int, sy0: int, w: int, h: int, r: float, g: float, b: float
) -> None:
    """1px border around the scene-space bbox (sx0, sy0)=bottom-left, w x h, expanded
    1px outward so it frames the sprite instead of overlapping its edge pixels."""
    x0, y0 = sx0 - 1, sy0 - 1
    x1, y1 = sx0 + w, sy0 + h

    def set_px(sx: int, sy: int) -> None:
        if sx < 0 or sx >= fw or sy < 0 or sy >= fh:
            return
        ty = (fh - 1) - sy
        i = (ty * fw + sx) * 4
        rgba[i] = r
        rgba[i + 1] = g
        rgba[i + 2] = b
        rgba[i + 3] = 1.0

    for sx in range(x0, x1 + 1):
        set_px(sx, y0)
        set_px(sx, y1)
    for sy in range(y0, y1 + 1):
        set_px(x0, sy)
        set_px(x1, sy)


def _paint_background_stem(
    rgba: list[float],
    fw: int,
    fh: int,
    project_root: Path,
    stem: str,
    scene_palette_rel: str,
    rgbs: list[tuple[float, float, float]],
) -> None:
    if not stem:
        return
    got = background_scene_preview_data(project_root, stem, scene_palette_rel=scene_palette_rel)
    if got is None:
        return
    pw, ph, data = got
    if background_is_indexed_pixels(data):
        rows = parse_background_palette_rows(data)
        if rows:
            _blit_indexed_rows_scene(rgba, fw, fh, 0, 0, rows, rgbs)
        return
    pi = parse_background_solid_palette_index(data)
    col = resolve_palette_color(pi, rgbs)
    if col is not None:
        r, g, b = col
        _fill_rect_rgba_region(rgba, fw, fh, 0, 0, pw, ph, r, g, b)


def _resolve_object_sprite_preview(project_root: Path, object_id: str) -> dict[str, Any]:
    fb: dict[str, Any] = {
        "mode": "solid",
        "pw": 8,
        "ph": 8,
        "rgb": (0.42, 0.42, 0.48),
        "origin_x": 0,
        "origin_y": 0,
    }
    oid = object_id.strip()
    if not oid:
        return fb
    try:
        od = read_object_file(project_root, oid)
    except ValueError:
        return fb
    spr = str(od.get("sprite_id", "")).strip()
    if not spr:
        return fb
    try:
        sd = read_sprite_file(project_root, spr)
    except ValueError:
        return fb
    _, pw0, ph0 = sprite_pixel_dimensions(sd)
    pw = max(1, min(pw0, SCENE_PIXEL_W))
    ph = max(1, min(ph0, SCENE_PIXEL_H))
    raw_pal = str(sd.get("palette", "")).strip()
    pal_file = None
    if raw_pal:
        rel = normalize_palette_rel(raw_pal)
        cand = (project_root / rel).resolve()
        if cand.is_file():
            pal_file = cand
    rgbs, _ = load_palette_rgb01_for_preview(pal_file)
    if not rgbs:
        rgbs = [(0.5, 0.5, 0.5)]
    ox, oy = parse_sprite_origin(sd, pw=pw, ph=ph)
    if sprite_is_indexed_pixels(sd):
        rows = parse_palette_rows_image(sd)
        if rows:
            return {"mode": "indexed", "pw": pw, "ph": ph, "rows": rows, "rgbs": rgbs, "origin_x": ox, "origin_y": oy}
    pi = 0
    render = sd.get("render")
    if isinstance(render, dict):
        try:
            pi = int(render.get("palette_index", 0))
        except (TypeError, ValueError):
            pi = 0
    pi = max(0, min(len(rgbs) - 1, pi))
    r, g, b = rgbs[pi]
    return {"mode": "solid", "pw": pw, "ph": ph, "rgb": (r, g, b), "origin_x": ox, "origin_y": oy}


def _render_object_sprite_qimage(info: dict[str, Any]) -> QImage:
    """RGBA render of an already-resolved object sprite (see _resolve_object_sprite_preview),
    at its native pixel size -- shared by the canvas drag ghost and the objects-list icons."""
    pw, ph = int(info["pw"]), int(info["ph"])
    rgba = [0.0] * (pw * ph * 4)
    if info["mode"] == "indexed":
        _blit_indexed_rows_scene(rgba, pw, ph, 0, 0, info["rows"], info["rgbs"])
    else:
        r, g, b = info["rgb"]
        for i in range(0, len(rgba), 4):
            rgba[i] = r
            rgba[i + 1] = g
            rgba[i + 2] = b
            rgba[i + 3] = 1.0
    return _rgba_floats_to_qimage(rgba, pw, ph)


def _object_drag_preview_pixmap(project_root: Path, object_id: str) -> tuple[QPixmap, int, int] | None:
    """Standalone sprite render for the live drag-and-drop ghost (see SceneCanvas
    dragMoveEvent/paintEvent): without this, the drop point had zero visual feedback
    even though it lands as the sprite's bottom-left anchor, not its visual center --
    users would systematically drop objects floating above where they meant them to sit
    (reported: placeholders resting on floor tiles in editor showed a full tile above the
    floor once played, because the anchor, not the sprite's look, was what got aimed)."""
    info = _resolve_object_sprite_preview(project_root, object_id)
    if int(info["pw"]) <= 0 or int(info["ph"]) <= 0:
        return None
    img = _render_object_sprite_qimage(info)
    return QPixmap.fromImage(img), int(info["origin_x"]), int(info["origin_y"])


def _object_list_icon(project_root: Path, object_id: str, *, size: int = 20) -> QIcon:
    """Small preview icon for the placed-objects list (self.list_objects) -- same sprite
    render as the drag ghost, scaled with nearest-neighbor so pixel art stays crisp."""
    info = _resolve_object_sprite_preview(project_root, object_id)
    if int(info["pw"]) <= 0 or int(info["ph"]) <= 0:
        return QIcon()
    img = _render_object_sprite_qimage(info)
    pix = QPixmap.fromImage(img).scaled(
        size, size, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.FastTransformation
    )
    return QIcon(pix)


def _resolve_label_font_render_data(project_root: Path, font_id: str) -> dict[str, Any] | None:
    """spec/scene-text-labels-v0.md: mismos datos que PlaySession.get_font_data usa para el
    overlay de texto de actor -- glifos + advances + rgbs de la paleta propia de la fuente."""
    try:
        data = read_font_file(project_root, font_id)
    except ValueError:
        return None
    glyphs = parse_font_glyphs(data)
    advances = parse_font_advances(data)
    px, _lh, _bl = font_metrics_from_data(data)
    font_pal_rel = str(data.get("palette", "")).strip()
    font_pal_path = (project_root / normalize_palette_rel(font_pal_rel)).resolve() if font_pal_rel else None
    font_rgbs, _ = load_palette_rgb01_for_preview(font_pal_path if font_pal_path and font_pal_path.is_file() else None)
    return {"glyphs": glyphs, "advances": advances, "glyph_px": px, "rgbs": font_rgbs}


def _label_scene_bounds(project_root: Path, lbl: dict[str, Any]) -> tuple[int, int, int, int] | None:
    """Bounding box (x0, y0, w, h) en espacio escena del texto de una etiqueta, o None si su
    fuente no resuelve -- usado tanto para pintar como para el hit-test de seleccion."""
    text = str(lbl.get("text", ""))
    font_id = str(lbl.get("font", "")).strip()
    if not text or not font_id:
        return None
    render = _resolve_label_font_render_data(project_root, font_id)
    if render is None:
        return None
    px = int(render["glyph_px"])
    advances = render["advances"]
    w = sum(advances.get(ch, px) for ch in text)
    x0 = int(lbl.get("x", 0))
    y0 = int(lbl.get("y", 0))
    return x0, y0, max(1, w), px


def _paint_scene_text_labels(
    rgba: list[float],
    fw: int,
    fh: int,
    project_root: Path,
    labels: list[dict[str, Any]],
    scene_rgbs: list[tuple[float, float, float]],
    *,
    selected_index: int | None = None,
) -> None:
    """spec/scene-text-labels-v0.md "Orden de pintado": mismo lugar relativo que el firmware
    (turtle_scene_begin_runtime/paint_scene_static_layers) -- despues de tiles, antes de los
    sprites de objetos.

    color_index >= 0 se resuelve contra `scene_rgbs` (paleta ACTIVA de la escena), no contra
    la paleta propia de la fuente -- en el firmware solo existe una paleta activa a la vez
    (`.tfn` no lleva paleta embebida, ver turtle_font.cpp), asi que un color_index elegido en
    el selector de color de TurtleStudio (que muestra los colores de la escena, no los de la
    fuente) tiene que verse igual aca. Sin tinte (-1) sigue usando la paleta propia de la
    fuente para los glifos "de fabrica", igual que el overlay de texto de actor."""
    for i, lbl in enumerate(labels):
        if not isinstance(lbl, dict):
            continue
        text = str(lbl.get("text", ""))
        font_id = str(lbl.get("font", "")).strip()
        if not text or not font_id:
            continue
        render = _resolve_label_font_render_data(project_root, font_id)
        if render is None:
            continue
        try:
            color_index = int(lbl.get("color_index", -1))
        except (TypeError, ValueError):
            color_index = -1
        blit_text_scene(
            rgba,
            fw,
            fh,
            int(lbl.get("x", 0)),
            int(lbl.get("y", 0)),
            text,
            glyphs=render["glyphs"],
            advances=render["advances"],
            glyph_px=render["glyph_px"],
            rgbs=scene_rgbs if color_index >= 0 else render["rgbs"],
            tint_index=color_index,
        )
        if selected_index == i:
            bounds = _label_scene_bounds(project_root, lbl)
            if bounds is not None:
                bx, by, bw, bh = bounds
                _draw_rect_outline_on_rgba(rgba, fw, fh, bx, by, bw, bh, *_SELECTION_FRAME_RGB)


def _parse_prop_value(raw: str) -> bool | int | float | str:
    """Infiere tipo de una cadena de valor de prop: bool > int > float > str."""
    s = raw.strip()
    if s.lower() == "true":
        return True
    if s.lower() == "false":
        return False
    try:
        return int(s)
    except ValueError:
        pass
    try:
        return float(s)
    except ValueError:
        pass
    return s


class _PropsWidget(QWidget):
    """Lista dinamica de filas [nombre] : [valor] con botones + / - por fila."""

    changed = pyqtSignal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._rows: list[tuple[QLineEdit, QLineEdit]] = []
        self._blocking = False

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(2)

        header = QHBoxLayout()
        header.setContentsMargins(0, 0, 0, 0)
        lbl = QLabel(tr("scene.object_props_label"))
        header.addWidget(lbl)
        header.addStretch()
        btn_add = QPushButton("+")
        btn_add.setFixedSize(22, 22)
        compact(btn_add)
        btn_add.setToolTip(tr("scene.object_props_add_tooltip"))
        btn_add.clicked.connect(self._add_row)
        header.addWidget(btn_add)
        outer.addLayout(header)

        self._rows_widget = QWidget()
        self._rows_layout = QVBoxLayout(self._rows_widget)
        self._rows_layout.setContentsMargins(0, 0, 0, 0)
        self._rows_layout.setSpacing(2)
        outer.addWidget(self._rows_widget)

    def load(self, props: dict[str, Any]) -> None:
        self._blocking = True
        self._clear_rows()
        for k, v in props.items():
            self._append_row(str(k), str(v) if not isinstance(v, bool) else ("true" if v else "false"))
        self._blocking = False

    def get_props(self) -> dict[str, Any]:
        result: dict[str, Any] = {}
        for key_ed, val_ed in self._rows:
            k = key_ed.text().strip()
            if k:
                result[k] = _parse_prop_value(val_ed.text())
        return result

    def _clear_rows(self) -> None:
        for key_ed, val_ed in self._rows:
            key_ed.setParent(None)  # type: ignore[call-overload]
            val_ed.setParent(None)  # type: ignore[call-overload]
        self._rows.clear()
        while self._rows_layout.count():
            item = self._rows_layout.takeAt(0)
            if item and item.widget():
                item.widget().deleteLater()

    def _append_row(self, key: str = "", value: str = "") -> None:
        row_widget = QWidget()
        row_layout = QHBoxLayout(row_widget)
        row_layout.setContentsMargins(0, 0, 0, 0)
        row_layout.setSpacing(4)

        key_ed = QLineEdit(key)
        key_ed.setPlaceholderText("nombre")
        key_ed.setMinimumWidth(80)
        val_ed = QLineEdit(value)
        val_ed.setPlaceholderText("valor")

        btn_del = QPushButton("−")
        btn_del.setFixedSize(22, 22)
        compact(btn_del)

        row_layout.addWidget(key_ed, 2)
        row_layout.addWidget(QLabel(":"))
        row_layout.addWidget(val_ed, 3)
        row_layout.addWidget(btn_del)

        self._rows.append((key_ed, val_ed))
        self._rows_layout.addWidget(row_widget)

        key_ed.textEdited.connect(self._on_edited)
        val_ed.textEdited.connect(self._on_edited)
        btn_del.clicked.connect(lambda: self._remove_row(row_widget, key_ed, val_ed))

    def _add_row(self) -> None:
        self._append_row()
        self.changed.emit()

    def _remove_row(self, row_widget: QWidget, key_ed: QLineEdit, val_ed: QLineEdit) -> None:
        if (key_ed, val_ed) in self._rows:
            self._rows.remove((key_ed, val_ed))
        row_widget.deleteLater()
        if not self._blocking:
            self.changed.emit()

    def _on_edited(self) -> None:
        if not self._blocking:
            self.changed.emit()


class _LinksWidget(QWidget):
    """spec/scene-object-links-v0.md: filas [nombre] -> [instancia destino] con + / - por fila.
    El destino es un combo editable con los ids de las demas instancias de la escena; un destino
    que no existe (o que el firmware truncaria) se pinta en naranja con tooltip."""

    changed = pyqtSignal()

    _BROKEN_STYLE = f"QComboBox {{ color: {TOKENS['attention']}; }}"

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._rows: list[tuple[QWidget, QLineEdit, QComboBox]] = []
        self._targets: list[str] = []
        self._self_id = ""
        self._blocking = False

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(2)

        header = QHBoxLayout()
        header.setContentsMargins(0, 0, 0, 0)
        header.addWidget(QLabel(tr("scene.object_links_label")))
        header.addStretch()
        self.btn_add = QPushButton("+")
        self.btn_add.setFixedSize(22, 22)
        compact(self.btn_add)
        self.btn_add.setToolTip(tr("scene.object_links_add_tooltip"))
        self.btn_add.clicked.connect(self._add_row)
        header.addWidget(self.btn_add)
        outer.addLayout(header)

        self._rows_layout = QVBoxLayout()
        self._rows_layout.setContentsMargins(0, 0, 0, 0)
        self._rows_layout.setSpacing(2)
        outer.addLayout(self._rows_layout)

    def load(self, links: dict[str, str], self_id: str, other_ids: list[str]) -> None:
        self._blocking = True
        self._self_id = self_id
        self._targets = sorted(other_ids)
        for row_widget, _n, _t in self._rows:
            row_widget.setParent(None)  # type: ignore[call-overload]
            row_widget.deleteLater()
        self._rows.clear()
        for name, target in links.items():
            self._append_row(name, target)
        self._blocking = False
        self._update_add_enabled()

    def get_links(self) -> dict[str, str]:
        result: dict[str, str] = {}
        for _w, name_ed, target_cb in self._rows:
            name = name_ed.text().strip()
            target = target_cb.currentText().strip()
            if name and target and LINK_NAME_RE.match(name) and name not in result:
                result[name] = target
        return result

    def _append_row(self, name: str = "", target: str = "") -> None:
        row_widget = QWidget()
        row_layout = QHBoxLayout(row_widget)
        row_layout.setContentsMargins(0, 0, 0, 0)
        row_layout.setSpacing(4)

        name_ed = QLineEdit(name)
        name_ed.setPlaceholderText(tr("scene.object_links_name_placeholder"))
        name_ed.setMaxLength(15)
        name_ed.setMinimumWidth(70)
        target_cb = QComboBox()
        target_cb.setEditable(True)
        target_cb.addItems(self._targets)
        target_cb.setCurrentText(target)
        btn_del = QPushButton("−")
        btn_del.setFixedSize(22, 22)
        compact(btn_del)

        row_layout.addWidget(name_ed, 2)
        row_layout.addWidget(QLabel("→"))
        row_layout.addWidget(target_cb, 3)
        row_layout.addWidget(btn_del)
        self._rows.append((row_widget, name_ed, target_cb))
        self._rows_layout.addWidget(row_widget)
        self._style_row(name_ed, target_cb)

        name_ed.editingFinished.connect(lambda: self._on_edited(name_ed, target_cb))
        target_cb.currentTextChanged.connect(lambda _t: self._on_edited(name_ed, target_cb))
        btn_del.clicked.connect(lambda: self._remove_row(row_widget))

    def _style_row(self, name_ed: QLineEdit, target_cb: QComboBox) -> None:
        name = name_ed.text().strip()
        target = target_cb.currentText().strip()
        name_ed.setStyleSheet("" if not name or LINK_NAME_RE.match(name) else f"QLineEdit {{ color: {TOKENS['attention']}; }}")
        name_ed.setToolTip("" if not name or LINK_NAME_RE.match(name) else tr("scene.object_links_bad_name"))
        problem = ""
        if target:
            if target == self._self_id:
                problem = tr("scene.object_links_self")
            elif target not in self._targets:
                problem = tr("scene.object_links_missing", target=target)
            elif len(target) > FIRMWARE_INSTANCE_ID_MAX_LEN:
                problem = tr("scene.object_links_too_long", n=FIRMWARE_INSTANCE_ID_MAX_LEN)
        target_cb.setStyleSheet(self._BROKEN_STYLE if problem else "")
        target_cb.setToolTip(problem)

    def _add_row(self) -> None:
        if len(self._rows) >= MAX_LINKS_PER_PLACEMENT:
            return
        default_name = "owner" if not any(n.text().strip() == "owner" for _w, n, _t in self._rows) else ""
        self._append_row(default_name, "")
        self._update_add_enabled()
        # Sin destino todavia: no cambia los datos guardados hasta que se elija uno.

    def _remove_row(self, row_widget: QWidget) -> None:
        self._rows = [r for r in self._rows if r[0] is not row_widget]
        row_widget.setParent(None)  # type: ignore[call-overload]
        row_widget.deleteLater()
        self._update_add_enabled()
        if not self._blocking:
            self.changed.emit()

    def _on_edited(self, name_ed: QLineEdit, target_cb: QComboBox) -> None:
        self._style_row(name_ed, target_cb)
        if not self._blocking:
            self.changed.emit()

    def _update_add_enabled(self) -> None:
        self.btn_add.setEnabled(len(self._rows) < MAX_LINKS_PER_PLACEMENT)


def _draw_dashed_line_on_rgba(
    rgba: list[float], fw: int, fh: int, sx0: int, sy0: int, sx1: int, sy1: int, r: float, g: float, b: float
) -> None:
    """Linea punteada 1px (3 on / 2 off) entre dos puntos en espacio escena (Y hacia arriba)."""
    dx, dy = abs(sx1 - sx0), -abs(sy1 - sy0)
    stx = 1 if sx0 < sx1 else -1
    sty = 1 if sy0 < sy1 else -1
    err = dx + dy
    x, y, step = sx0, sy0, 0
    while True:
        if step % 5 < 3 and 0 <= x < fw and 0 <= y < fh:
            i = (((fh - 1) - y) * fw + x) * 4
            rgba[i], rgba[i + 1], rgba[i + 2], rgba[i + 3] = r, g, b, 1.0
        if x == sx1 and y == sy1:
            break
        e2 = 2 * err
        if e2 >= dy:
            err += dy
            x += stx
        if e2 <= dx:
            err += dx
            y += sty
        step += 1


def _paint_scene_objects(
    rgba: list[float], fw: int, fh: int, project_root: Path, placements: list[dict[str, Any]]
) -> None:
    for p in sorted(placements, key=lambda p: int(p.get("z_index", 0)) if isinstance(p, dict) else 0):
        if not isinstance(p, dict):
            continue
        oid = str(p.get("object", "")).strip()
        if not oid:
            continue
        try:
            sx = int(p.get("x", 0))
            sy = int(p.get("y", 0))
        except (TypeError, ValueError):
            continue
        sx = max(0, min(fw - 1, sx))
        sy = max(0, min(fh - 1, sy))
        # spec/scene-object-visibility-v0.md: invisible al arrancar la escena -- se blittea
        # con alpha reducido para que el objeto siga siendo ubicable en el editor, pero quede
        # claro que no sera visible al inicio del juego. La cruz de origen se dibuja siempre.
        visible = bool(p.get("visible", True))
        sprite_alpha = 1.0 if visible else 0.35
        info = _resolve_object_sprite_preview(project_root, oid)
        bx, by = sprite_blit_bottom_left(sx, sy, int(info["origin_x"]), int(info["origin_y"]))
        if info["mode"] == "indexed":
            _blit_indexed_rows_scene(rgba, fw, fh, bx, by, info["rows"], info["rgbs"], sprite_alpha)
        else:
            r, g, b = info["rgb"]
            _fill_rect_rgba_region(rgba, fw, fh, bx, by, int(info["pw"]), int(info["ph"]), r, g, b, sprite_alpha)
        _draw_cross_on_rgba(rgba, fw, fh, sx, sy)


def render_scene_rgba(
    project_root: Path,
    row: dict[str, Any],
    tile_px: int,
    *,
    viewport_w: int = SCENE_PIXEL_W,
    viewport_h: int = SCENE_PIXEL_H,
    paint_layer_index: int | None = None,
    hover_cell: tuple[int, int] | None = None,
    selected_parallax_band_index: int | None = None,
    selected_object_index: int | None = None,
    selected_text_label_index: int | None = None,
    tile_block_cache: dict[tuple[int, int], tuple[list[float], int, int]] | None = None,
) -> tuple[list[float], int, int]:
    wsx = clamp_world_steps(row.get("world_steps_x", 1))
    wsy = clamp_world_steps(row.get("world_steps_y", 1))
    fw, fh = scene_world_pixel_size(wsx, wsy, base_w=viewport_w, base_h=viewport_h)
    rgba = [0.0] * (fw * fh * 4)
    for i in range(3, len(rgba), 4):
        rgba[i] = 1.0

    palette_rel = str(row.get("palette", "")).strip()
    pal_path = (project_root / palette_rel).resolve() if palette_rel else None
    rgbs, _ = load_palette_rgb01_for_preview(pal_path if pal_path and pal_path.is_file() else None)

    # spec/scene-v0.md "Capas de fondo con imagen": capa 1 (indice 0) es la capa base -- se
    # hornea junto a los tiles en el mundo estatico del firmware y es la unica elegible para
    # `parallax_bands` -- las capas 2-4 son independientes. La vista previa no distingue el
    # costo de render de cada una; solo importa el orden (0 abajo, 3 arriba).
    for ld in row.get("background_layers") or []:
        if not isinstance(ld, dict) or not ld.get("enabled"):
            continue
        layer_stem = str(ld.get("background", "") or "").strip()
        if layer_stem:
            # Ancla abajo-izquierda (igual que paint_bg_image_layers/paint_cached_world_background
            # en firmware); sin mezcla alfa -- opacity solo aplica al color plano de respaldo
            # de abajo, no a la imagen.
            _paint_background_stem(rgba, fw, fh, project_root, layer_stem, palette_rel, rgbs)
            continue
        try:
            ci = int(ld.get("color_index", 1))
            op = max(0, min(255, int(ld.get("opacity", 255)))) / 255.0
        except (TypeError, ValueError):
            continue
        if op <= 0.0:
            continue
        col = resolve_palette_color(ci, rgbs)
        if col is None:
            continue
        r, g, b = col
        _fill_rect_rgba(rgba, fw, fh, r, g, b, op)

    layers = parse_tile_layers(row.get("tile_layers"), tile_px=tile_px, world_w=fw, world_h=fh)
    paint_tile_layers_on_rgba_blocked(
        rgba, fw, fh, layers, project_root, rgbs, tile_px=tile_px, block_cache=tile_block_cache
    )

    # spec/scene-text-labels-v0.md "Orden de pintado": encima de fondo/tiles, debajo de
    # objetos/actores -- mismo lugar relativo que el firmware.
    text_labels = row.get("text_labels") or []
    _paint_scene_text_labels(
        rgba, fw, fh, project_root, text_labels, rgbs, selected_index=selected_text_label_index
    )

    placements = row.get("objects") or []
    _paint_scene_objects(rgba, fw, fh, project_root, placements)

    if paint_layer_index is not None:
        draw_scene_tile_grid_on_rgba(rgba, fw, fh, tile_px, hover_cell=hover_cell, full_grid=True)

    # Las bandas solo afectan la Capa 1 (ver comentario arriba); si esa capa esta
    # desactivada no tienen efecto, asi que no se dibuja la superposicion (igual que el
    # grupo "Bandas de parallax" del panel, que tambien se oculta con la capa apagada).
    bg_layers_raw = row.get("background_layers") or []
    layer0_enabled = bool(bg_layers_raw[0].get("enabled")) if bg_layers_raw and isinstance(bg_layers_raw[0], dict) else False
    if layer0_enabled:
        parallax_bands = parse_scene_parallax_bands_from_row(row, world_h=fh)
        if parallax_bands:
            draw_scene_parallax_bands_on_rgba(
                rgba, fw, fh, parallax_bands, selected_index=selected_parallax_band_index
            )

    # spec/hud-border-v0.md: parse siempre (aunque el mundo no tenga scroll), asi la HUD
    # tambien se marca en escenas single-screen. En scroll, resolve_scene_camera_viewport
    # da la posicion actual de la camara; sin scroll, cam esta anclada en (0, 0).
    hud_cam = parse_scene_camera_from_row(row)
    if fw > viewport_w or fh > viewport_h:
        draw_scene_step_bounds_on_rgba(rgba, fw, fh, step_w=viewport_w, step_h=viewport_h)
        cam_x, cam_y = resolve_scene_camera_viewport(
            hud_cam, world_w=fw, world_h=fh, objects=list(placements), viewport_w=viewport_w, viewport_h=viewport_h
        )
        draw_scene_camera_viewport_on_rgba(rgba, fw, fh, cam_x, cam_y, viewport_w=viewport_w, viewport_h=viewport_h)
    else:
        cam_x, cam_y = 0, 0
    if not hud_cam.hud_border.is_zero():
        # spec/hud-border-v0.md: si `bg_color_index >= 0`, mostrar el color HUD solido (mismo
        # que el firmware pinta al arrancar la escena) en vez del tinte azul semitransparente.
        bg_solid = None
        bg_idx = int(hud_cam.hud_border.bg_color_index)
        if bg_idx >= 0:
            col = resolve_palette_color(bg_idx, rgbs)
            if col is not None:
                bg_solid = (col[0], col[1], col[2], 1.0)
        draw_scene_hud_border_on_rgba(
            rgba, fw, fh, cam_x, cam_y, hud_cam.hud_border,
            viewport_w=viewport_w, viewport_h=viewport_h,
            bg_solid_rgba=bg_solid,
        )

    # Se dibuja al final, encima de todo (tiles, capas, limites de mundo, viewport de
    # camara), para que el marco de seleccion siempre sea visible sin importar que
    # otras superposiciones esten activas.
    if selected_object_index is not None and 0 <= selected_object_index < len(placements):
        sel = placements[selected_object_index]
        if isinstance(sel, dict):
            sel_oid = str(sel.get("object", "")).strip()
            if sel_oid:
                try:
                    sel_sx = int(sel.get("x", 0))
                    sel_sy = int(sel.get("y", 0))
                except (TypeError, ValueError):
                    sel_sx = sel_sy = None
                if sel_sx is not None:
                    sel_info = _resolve_object_sprite_preview(project_root, sel_oid)
                    sbx, sby = sprite_blit_bottom_left(sel_sx, sel_sy, int(sel_info["origin_x"]), int(sel_info["origin_y"]))
                    _draw_rect_outline_on_rgba(
                        rgba, fw, fh, sbx, sby, int(sel_info["pw"]), int(sel_info["ph"]), *_SELECTION_FRAME_RGB
                    )
                    # spec/scene-object-links-v0.md: linea punteada a cada destino de sus enlaces.
                    by_id = {str(o.get("id", "")): o for o in placements if isinstance(o, dict)}
                    for target in _extract_links(sel).values():
                        dst = by_id.get(target)
                        if dst is None or dst is sel:
                            continue
                        try:
                            tx, ty = int(dst.get("x", 0)), int(dst.get("y", 0))
                        except (TypeError, ValueError):
                            continue
                        _draw_dashed_line_on_rgba(rgba, fw, fh, sel_sx, sel_sy, tx, ty, *_SELECTION_FRAME_RGB)

    return rgba, fw, fh


def _rgba_floats_to_qimage(rgba: list[float], w: int, h: int) -> QImage:
    buf = bytes(min(255, max(0, int(v * 255.0))) for v in rgba)
    img = QImage(buf, w, h, w * 4, QImage.Format.Format_RGBA8888)
    return img.copy()


def _tile_icon(rows: list[list[int]], rgbs: list[tuple[float, float, float]], *, size: int = 32) -> QIcon:
    ph = len(rows)
    pw = len(rows[0]) if rows else 0
    pw = max(1, pw)
    ph = max(1, ph)
    tile_rgba = [0.0] * (pw * ph * 4)
    for y in range(ph):
        row = rows[y] if y < len(rows) else []
        for x in range(pw):
            idx = row[x] if x < len(row) else TRANSPARENT_PALETTE_INDEX
            col = resolve_palette_color(idx, rgbs)
            i = (y * pw + x) * 4
            if col is None:
                shade = 0.28 if (x // 2 + y // 2) % 2 == 0 else 0.2
                tile_rgba[i] = tile_rgba[i + 1] = tile_rgba[i + 2] = shade
                tile_rgba[i + 3] = 1.0
            else:
                r, g, b = col
                tile_rgba[i] = r
                tile_rgba[i + 1] = g
                tile_rgba[i + 2] = b
                tile_rgba[i + 3] = 1.0
    img = _rgba_floats_to_qimage(tile_rgba, pw, ph)
    pix = QPixmap.fromImage(img).scaled(
        size, size, Qt.AspectRatioMode.IgnoreAspectRatio, Qt.TransformationMode.FastTransformation
    )
    return QIcon(pix)


# ----------------------------------------------------------------------
# Pixel-editor tool icons (procedural, no image assets -- same house convention
# as _tile_icon above). Each _draw_*_icon function paints into a fixed 20x20
# coordinate space; _tool_icon scales that space to the requested pixel size.
# Shared by every Pencil/Eraser/Eyedropper/Bucket toolbar in the app (scene
# tile-paint, sprite, background, font glyph, tileset editors) -- imported from
# here the same way font_editor.py already imports _tile_icon from this module.
# ----------------------------------------------------------------------


def _draw_brush_tool_icon(p: QPainter) -> None:
    pen = QPen(QColor(214, 176, 110))
    pen.setWidthF(4.5)
    pen.setCapStyle(Qt.PenCapStyle.RoundCap)
    p.setPen(pen)
    p.drawLine(QPointF(4, 16), QPointF(12, 8))
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QColor(50, 50, 50))
    p.drawPolygon(QPolygonF([QPointF(11, 9), QPointF(16, 4), QPointF(14, 7)]))
    p.setBrush(QColor(232, 120, 130))
    p.drawEllipse(QPointF(4, 16), 2.0, 2.0)


def _draw_eraser_tool_icon(p: QPainter) -> None:
    p.save()
    p.translate(10, 11)
    p.rotate(-35)
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QColor(235, 120, 150))
    p.drawRoundedRect(QRectF(-7, -4, 14, 8), 2, 2)
    p.setBrush(QColor(250, 250, 250))
    p.drawRect(QRectF(-7, -4, 5, 8))
    p.restore()


def _draw_eyedropper_tool_icon(p: QPainter) -> None:
    pen = QPen(QColor(150, 150, 160))
    pen.setWidthF(3.2)
    pen.setCapStyle(Qt.PenCapStyle.RoundCap)
    p.setPen(pen)
    p.drawLine(QPointF(6, 16), QPointF(14, 6))
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QColor(120, 190, 230))
    p.drawEllipse(QPointF(15, 5), 3.2, 3.2)
    p.setBrush(QColor(90, 170, 220))
    p.drawEllipse(QPointF(5, 17), 1.6, 1.6)


def _draw_bucket_tool_icon(p: QPainter) -> None:
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QColor(170, 170, 178))
    p.drawPolygon(QPolygonF([QPointF(4, 8), QPointF(16, 8), QPointF(13, 17), QPointF(7, 17)]))
    pen = QPen(QColor(90, 90, 95))
    pen.setWidthF(1.6)
    p.setPen(pen)
    p.setBrush(Qt.BrushStyle.NoBrush)
    p.drawArc(QRectF(5, 2, 10, 10), 0, 180 * 16)
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QColor(90, 190, 235))
    p.drawPolygon(QPolygonF([QPointF(15, 15), QPointF(18, 15), QPointF(16.5, 19)]))


_TOOL_ICON_DRAWERS = {
    "brush": _draw_brush_tool_icon,
    "pencil": _draw_brush_tool_icon,  # sprite/background/font/tileset editors call the same tool "pencil"
    "eraser": _draw_eraser_tool_icon,
    "eyedropper": _draw_eyedropper_tool_icon,
    "bucket": _draw_bucket_tool_icon,
}


def _tool_icon(tool: str, *, size: int = 20) -> QIcon:
    draw = _TOOL_ICON_DRAWERS.get(tool)
    if draw is None:
        return QIcon()
    pm = QPixmap(size, size)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    p.scale(size / 20.0, size / 20.0)
    draw(p)
    p.end()
    return QIcon(pm)


# ----------------------------------------------------------------------
# Widgets
# ----------------------------------------------------------------------


class TilePickerWidget(QListWidget):
    """Thumbnail strip of a tileset's tiles; emits tile_selected(index)."""

    tile_selected = pyqtSignal(int)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setViewMode(QListWidget.ViewMode.IconMode)
        self.setFlow(QListWidget.Flow.LeftToRight)
        self.setWrapping(False)
        self.setResizeMode(QListWidget.ResizeMode.Adjust)
        self.setIconSize(QSize(32, 32))
        self.setFixedHeight(56)
        self.setSelectionMode(QListWidget.SelectionMode.SingleSelection)
        self.currentRowChanged.connect(self._on_row_changed)

    def set_tiles(self, tiles: list[list[list[int]]], rgbs: list[tuple[float, float, float]]) -> None:
        # Update icons in-place rather than clear()+rebuild to avoid the
        # deferred currentRowChanged(last_item) that Qt queues after clear(),
        # which would reset the canvas to the wrong tile after paste/load.
        self.blockSignals(True)
        n = len(tiles)
        while self.count() > n:
            self.takeItem(self.count() - 1)
        for i, rows in enumerate(tiles):
            icon = _tile_icon(rows, rgbs)
            if i < self.count():
                self.item(i).setIcon(icon)
            else:
                self.addItem(QListWidgetItem(icon, str(i)))
        self.blockSignals(False)

    def _on_row_changed(self, row: int) -> None:
        if row >= 0:
            self.tile_selected.emit(row)

    def select_index(self, index: int) -> None:
        self.blockSignals(True)
        self.setCurrentRow(index)
        self.blockSignals(False)


# the viewport's zoom steps (integer: pixel-perfect), and how close together arrow-key
# nudges must be to count as one undo step
ZOOM_MIN = 1
ZOOM_MAX = 8
NUDGE_MERGE_MS = 700


class SceneCanvas(QWidget):
    """Displays the composited scene RGBA and reports clicks in scene space."""

    cell_clicked = pyqtSignal(int, int)
    stroke_finished = pyqtSignal()
    object_drag_started = pyqtSignal(int, int)
    object_drag_moved = pyqtSignal(int, int)
    object_drag_finished = pyqtSignal()
    object_dropped = pyqtSignal(str, int, int)  # object id, scene-space x, y
    object_drag_enter = pyqtSignal(str)  # object id, so the owner can resolve a preview sprite
    tool_context_menu_requested = pyqtSignal(object)  # QPoint (global), avoids importing QPoint just for the hint
    pan_requested = pyqtSignal(int, int)  # middle-drag: pixels moved (the viewport scrolls the other way)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._image: QImage | None = None
        self._fw = 0
        self._fh = 0
        self.zoom = 2
        self.paintable = False
        # Modo Editor (no pintando tiles): clic+arrastre sobre un objeto lo selecciona
        # y lo mueve, en vez de pintar celdas -- ver object_drag_* mas arriba. Tambien
        # el unico modo en que se aceptan drops desde el catalogo (ver dropEvent).
        self.object_mode = False
        self._drawing = False
        # Ghost del objeto arrastrado desde el catalogo (ver dragEnterEvent/dropEvent):
        # sin esto el punto de drop no tenia ninguna senal visual pese a caer como el
        # ancla inferior-izquierda del sprite (no su centro visual) -- causaba que los
        # objetos quedaran flotando por encima de donde el usuario apuntaba con el mouse.
        self._drag_preview_pixmap: QPixmap | None = None
        self._drag_preview_origin = (0, 0)
        self._drag_preview_pos: tuple[int, int] | None = None
        self.setMouseTracking(True)
        self.setAcceptDrops(True)
        # clicking the canvas gives it the keyboard (arrows / Delete / zoom keys, see
        # SceneEditorWidget.eventFilter)
        self.setFocusPolicy(Qt.FocusPolicy.ClickFocus)
        # middle-button drag pans the viewport, like an engine's (last global position)
        self._pan_from: QPointF | None = None

    def set_drag_preview_sprite(self, pixmap: QPixmap | None, origin_x: int, origin_y: int) -> None:
        self._drag_preview_pixmap = pixmap
        self._drag_preview_origin = (origin_x, origin_y)
        self.update()

    def set_frame(self, image: QImage, fw: int, fh: int) -> None:
        self._image = image
        self._fw = fw
        self._fh = fh
        # setFixedSize (not setMinimumSize): the containing QScrollArea has
        # widgetResizable(True), which stretches a widget that only has a
        # minimum size to fill the whole viewport -- pinning the drawn image
        # in its top-left corner instead of letting AlignCenter center it.
        self.setFixedSize(max(1, fw) * self.zoom, max(1, fh) * self.zoom)
        self.update()

    def set_zoom(self, zoom: int) -> None:
        self.zoom = max(ZOOM_MIN, min(ZOOM_MAX, zoom))
        self.setFixedSize(max(1, self._fw) * self.zoom, max(1, self._fh) * self.zoom)
        self.update()

    def paintEvent(self, event) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.fillRect(self.rect(), Qt.GlobalColor.black)
        if self._image is not None:
            painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, False)
            target = self._image.scaled(
                self._fw * self.zoom,
                self._fh * self.zoom,
                Qt.AspectRatioMode.IgnoreAspectRatio,
                Qt.TransformationMode.FastTransformation,
            )
            painter.drawImage(0, 0, target)
        if self._drag_preview_pixmap is not None and self._drag_preview_pos is not None:
            self._paint_drag_preview(painter)
        painter.end()

    def _paint_drag_preview(self, painter: QPainter) -> None:
        assert self._drag_preview_pixmap is not None and self._drag_preview_pos is not None
        sx, sy = self._drag_preview_pos
        ox, oy = self._drag_preview_origin
        pw, ph = self._drag_preview_pixmap.width(), self._drag_preview_pixmap.height()
        # Bottom-left of the sprite bbox in scene space (same anchor math as the drop
        # itself, see sprite_blit_bottom_left) -> top-left row in image space (row 0 = top).
        bx, by = sx - ox, sy - oy
        img_x = bx * self.zoom
        img_y = (self._fh - ph - by) * self.zoom
        painter.setOpacity(0.6)
        painter.drawPixmap(img_x, img_y, pw * self.zoom, ph * self.zoom, self._drag_preview_pixmap)
        painter.setOpacity(1.0)
        # Ancla real (donde realmente cae x,y) -- el ghost del sprite ya la muestra
        # implicitamente, pero la cruz deja explicito el punto exacto que se esta apuntando.
        ty = (self._fh - 1) - sy
        ax = sx * self.zoom + self.zoom // 2
        ay = ty * self.zoom + self.zoom // 2
        pen = QPen(QColor(255, 140, 40))
        pen.setWidth(1)
        painter.setPen(pen)
        painter.drawLine(ax - 5, ay, ax + 5, ay)
        painter.drawLine(ax, ay - 5, ax, ay + 5)

    def _scene_xy_at(self, pos) -> tuple[int, int] | None:
        if self._fw <= 0 or self._fh <= 0:
            return None
        x_img = int(pos.x()) // self.zoom
        y_img = int(pos.y()) // self.zoom
        if not (0 <= x_img < self._fw and 0 <= y_img < self._fh):
            return None
        return x_img, (self._fh - 1) - y_img

    def mousePressEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.MiddleButton:
            self._pan_from = event.globalPosition()
            self.setCursor(Qt.CursorShape.ClosedHandCursor)
            return
        if event.button() != Qt.MouseButton.LeftButton:
            return
        if not self.paintable and not self.object_mode:
            return
        xy = self._scene_xy_at(event.position())
        if xy is None:
            return
        self._drawing = True
        if self.paintable:
            self.cell_clicked.emit(*xy)
        else:
            self.object_drag_started.emit(*xy)

    def mouseMoveEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        if self._pan_from is not None and event.buttons() & Qt.MouseButton.MiddleButton:
            d = event.globalPosition() - self._pan_from
            self._pan_from = event.globalPosition()
            self.pan_requested.emit(int(d.x()), int(d.y()))
            return
        if not (event.buttons() & Qt.MouseButton.LeftButton):
            return
        xy = self._scene_xy_at(event.position())
        if xy is None:
            return
        if self.paintable:
            self.cell_clicked.emit(*xy)
        elif self.object_mode and self._drawing:
            self.object_drag_moved.emit(*xy)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.MiddleButton:
            self._pan_from = None
            self.unsetCursor()
            return
        was_drawing = self._drawing
        self._drawing = False
        if not was_drawing:
            return
        if self.paintable:
            # Un solo checkpoint de historial por trazo de pintura de tiles, no uno
            # por celda (cell_clicked se emite por cada celda tocada al arrastrar).
            self.stroke_finished.emit()
        elif self.object_mode:
            self.object_drag_finished.emit()

    def contextMenuEvent(self, event) -> None:  # noqa: N802
        if not self.paintable:
            return
        self.tool_context_menu_requested.emit(event.globalPos())
        event.accept()

    def dragEnterEvent(self, event) -> None:  # noqa: N802
        if self.object_mode and event.mimeData().hasText():
            event.acceptProposedAction()
            oid = event.mimeData().text().strip()
            if oid:
                # El dueno (SceneEditorWidget) resuelve el sprite y llama a
                # set_drag_preview_sprite -- una sola vez por drag, no en cada dragMoveEvent.
                self.object_drag_enter.emit(oid)

    def dragMoveEvent(self, event) -> None:  # noqa: N802
        if self.object_mode and event.mimeData().hasText():
            event.acceptProposedAction()
            self._drag_preview_pos = self._scene_xy_at(event.position())
            self.update()

    def dragLeaveEvent(self, event) -> None:  # noqa: N802
        self._drag_preview_pixmap = None
        self._drag_preview_pos = None
        self.update()

    def dropEvent(self, event) -> None:  # noqa: N802
        self._drag_preview_pixmap = None
        self._drag_preview_pos = None
        self.update()
        if not self.object_mode:
            return
        oid = event.mimeData().text().strip()
        if not oid:
            return
        xy = self._scene_xy_at(event.position())
        if xy is None:
            return
        self.object_dropped.emit(oid, *xy)
        event.acceptProposedAction()


class _ObjectCatalogList(QListWidget):
    """Object-id catalog for the "add object" panel.

    Items are draggable onto SceneCanvas (see SceneCanvas.object_dropped) to
    place that object at the drop point; QListWidget's built-in item drag only
    carries an internal model index, so startDrag is overridden to hand the
    canvas the object id as plain text instead.
    """

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setDragEnabled(True)
        self.setDragDropMode(QAbstractItemView.DragDropMode.DragOnly)

    def startDrag(self, supportedActions: Qt.DropAction) -> None:  # noqa: N802
        item = self.currentItem()
        if item is None:
            return
        mime = QMimeData()
        mime.setText(item.text())
        drag = QDrag(self)
        drag.setMimeData(mime)
        drag.exec(Qt.DropAction.CopyAction)


# ----------------------------------------------------------------------
# Main editor widget
# ----------------------------------------------------------------------


def _default_camera_dict() -> dict[str, Any]:
    return {"mode": CAMERA_MODE_FOLLOW, "x": 0, "y": 0, "target": "", "margin_x": 64, "margin_y": 48}


def _new_scene_row(sid: str, palette_rel: str, tile_px: int) -> dict[str, Any]:
    return {
        "id": sid,
        "palette": palette_rel,
        "background_index": 1,
        "background_layers": background_layers_to_json_list(parse_background_layers(None, legacy_flat_index=1, n_colors=PALETTE_SIZE)),
        "script": sid,
        "objects": [],
        "text_labels": [],
        "tile_layers": tile_layers_to_json_list(parse_tile_layers(None, tile_px=tile_px)),
        "world_steps_x": 1,
        "world_steps_y": 1,
        "camera": _default_camera_dict(),
    }


def _normalize_row(
    row: dict[str, Any],
    tile_px: int,
    *,
    viewport_w: int = SCENE_PIXEL_W,
    viewport_h: int = SCENE_PIXEL_H,
) -> dict[str, Any]:
    """Round-trip a raw manifest scene row through the parse/serialize helpers."""
    r = dict(row)
    wsx = clamp_world_steps(r.get("world_steps_x", 1))
    wsy = clamp_world_steps(r.get("world_steps_y", 1))
    ww, wh = scene_world_pixel_size(wsx, wsy, base_w=viewport_w, base_h=viewport_h)
    r["world_steps_x"] = wsx
    r["world_steps_y"] = wsy
    layers = parse_background_layers(
        r.get("background_layers"), legacy_flat_index=int(r.get("background_index", 1) or 1), n_colors=PALETTE_SIZE
    )
    # Migracion: fondo suelto pre-unificacion -> background_layers[0].background (capa base).
    # Validacion real de que el stem exista pasa despues, al poblar los combos de la capa.
    legacy_bg = str(r.get("background", "") or "").strip()
    if legacy_bg and not layers[0].background:
        from dataclasses import replace as _replace

        layers = (_replace(layers[0], background=legacy_bg, enabled=True),) + layers[1:]
    r["background_layers"] = background_layers_to_json_list(layers)
    r.pop("background", None)
    tile_layers = parse_tile_layers(r.get("tile_layers"), tile_px=tile_px, world_w=ww, world_h=wh)
    r["tile_layers"] = tile_layers_to_json_list(tile_layers)
    raw_objs_list = r.get("objects") or []
    raw_by_id: dict[str, Any] = {}
    for ro in raw_objs_list:
        if isinstance(ro, dict):
            rid = str(ro.get("id", ""))
            if rid:
                raw_by_id[rid] = ro
    placements = parse_scene_objects_raw(raw_objs_list, world_w=ww, world_h=wh)
    norm_objs: list[dict[str, Any]] = []
    for p in placements:
        entry: dict[str, Any] = {"object": p.object_id, "id": p.id, "x": p.x, "y": p.y, "tags": list(p.tags), "visible": p.visible, "z_index": p.z_index}
        raw_ro = raw_by_id.get(p.id)
        if isinstance(raw_ro, dict):
            rp = raw_ro.get("props")
            if isinstance(rp, dict) and rp:
                entry["props"] = {k: v for k, v in rp.items() if isinstance(k, str) and isinstance(v, (str, int, float, bool))}
            links = _extract_links(raw_ro)
            if links:
                entry["links"] = links
        norm_objs.append(entry)
    r["objects"] = norm_objs
    labels = parse_scene_text_labels_raw(r.get("text_labels"), world_w=ww, world_h=wh)
    r["text_labels"] = [
        {
            "id": lbl.id,
            "text": lbl.text,
            "x": lbl.x,
            "y": lbl.y,
            "font": lbl.font,
            "color_index": lbl.color_index,
            "blink_ms": lbl.blink_ms,
        }
        for lbl in labels
    ]
    cam = parse_scene_camera_from_row(r)
    r["camera"] = scene_camera_to_json(cam)
    r["script"] = str(r.get("script", r.get("id", DEFAULT_INITIAL_SCENE_ID)) or r.get("id", DEFAULT_INITIAL_SCENE_ID))
    return r


HUD_LAYER_DEFAULT_BG_COLOR_INDEX = 0
HUD_LAYER_DEFAULT_Z = 50


def compute_hud_layer_rect(
    side: str,
    hud_top: int,
    hud_bottom: int,
    hud_left: int,
    hud_right: int,
    *,
    w: int = SCENE_PIXEL_W,
    h: int = SCENE_PIXEL_H,
) -> tuple[int, int, int, int]:
    """(x, y, w, h) para una capa GUI que cubre EXACTAMENTE la franja HUD del lado `side`.

    Layout no solapante: `top` y `bottom` toman el ancho completo; `left` y `right` toman
    solo la franja central (excluyendo top/bottom) para que las esquinas queden en la capa
    horizontal, no en las verticales -- el patron NES-style habitual. Si el usuario mueve
    otro borde despues, el layer NO se re-ajusta solo; para eso re-clickean el boton (que
    lo abre en el editor, no lo recrea)."""
    if side == "top":
        return (0, 0, w, max(1, hud_top))
    if side == "bottom":
        return (0, h - max(1, hud_bottom), w, max(1, hud_bottom))
    mid_y = max(0, min(h - 1, hud_top))
    mid_h = max(1, h - hud_top - hud_bottom)
    if side == "left":
        return (0, mid_y, max(1, hud_left), mid_h)
    if side == "right":
        return (w - max(1, hud_right), mid_y, max(1, hud_right), mid_h)
    raise ValueError(f"lado HUD desconocido: {side}")


def hud_layer_stem(scene_id: str, side: str) -> str:
    """Nombre estable de la capa scaffold para un lado de HUD de una escena.

    Determinista para poder ser idempotente (dos clicks NO crean dos archivos)."""
    base = scene_id if is_valid_gui_layer_id(scene_id) else "scene"
    return f"{base}_hud_{side}"


class SceneEditorWidget(QWidget):
    saved = pyqtSignal(Path)
    request_open_gui_layer = pyqtSignal(str)
    # the Maximize button: the main window hides its chrome while it's on
    maximize_toggled = pyqtSignal(bool)

    def __init__(self, project_root: Path, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.project_root = project_root
        self._scenes: list[dict[str, Any]] = []
        self._active_id = ""
        self._current_index = -1
        self._tile_px = 16
        self._viewport_w = SCENE_PIXEL_W
        self._viewport_h = SCENE_PIXEL_H
        self._dirty = False
        self._paint_layer: int | None = None
        self._paint_tile_index = 0
        self._paint_tool = "brush"  # "brush" | "eyedropper" | "bucket"
        self._hover_cell: tuple[int, int] | None = None
        self._dragging_object_index: int | None = None
        self._drag_offset: tuple[int, int] | None = None
        self._suspend = False
        # Cache de render de tiles por bloque (perf editor con world_steps grandes, no
        # firmware): dropeado entero cuando cambia algo estructural (ver _tile_cache_
        # signature); invalidado bloque-a-bloque al pintar una sola celda (ver
        # _on_canvas_cell_clicked).
        self._tile_block_cache: dict[tuple[int, int], tuple[list[float], int, int]] = {}
        self._tile_cache_signature_value: tuple[Any, ...] | None = None
        self._history = SnapshotHistory()
        self._restoring = False
        self._build_ui()

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def set_project_root(self, root: Path) -> None:
        self.project_root = root
        self.refresh()

    def refresh(self) -> None:
        try:
            data = json.loads(manifest_path(self.project_root).read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as e:
            QMessageBox.warning(self, tr("scene.read_error_title"), tr("scene.read_error_msg", manifest=MANIFEST_NAME, e=e))
            return
        self._tile_px = parse_tile_px_from_manifest(data)
        self._viewport_w, self._viewport_h = parse_viewport_from_manifest(data)
        raw_scenes = data.get("scenes") if isinstance(data.get("scenes"), list) else []
        self._scenes = [
            _normalize_row(s, self._tile_px, viewport_w=self._viewport_w, viewport_h=self._viewport_h)
            for s in raw_scenes
            if isinstance(s, dict) and s.get("id")
        ]
        self._active_id = str(data.get("active_scene", "")).strip()
        if not self._scenes:
            self._current_index = -1
        else:
            ids = [s["id"] for s in self._scenes]
            self._current_index = ids.index(self._active_id) if self._active_id in ids else 0
        self._dirty = False
        self._refresh_scene_combo()
        self._load_current_into_form()
        self._history.reset(self._snapshot())

    def open_scene(self, scene_id: str) -> None:
        ids = [s["id"] for s in self._scenes]
        if scene_id in ids:
            self._current_index = ids.index(scene_id)
            self._load_current_into_form()
            self._history.reset(self._snapshot())

    def refresh_object_catalog(self) -> None:
        """Re-scan `objects/Objects/*.json` for the "add object" combo.

        Cheap, non-destructive counterpart to `refresh()`: it doesn't touch
        `_scenes`/undo history, so it's safe to call whenever this tab
        regains focus, picking up objects created/removed from the Object
        Editor tab in the same session without reloading the whole scene.
        """
        row = self._current_row()
        palette_rel = str(row.get("palette", "")) if row is not None else ""
        self._refresh_object_combo(palette_rel)

    # ------------------------------------------------------------------
    # UI construction
    # ------------------------------------------------------------------

    def _build_ui(self) -> None:
        """Laid out like a game engine's scene view (the look comes from theme.py):
        a scene bar on top, then Hierarchy | Viewport | Inspector. The hierarchy lists
        the scene's settings, its placed objects and text labels, and the object
        library; the inspector shows the fields of whatever is selected there (or on
        the canvas). Both side panels can be hidden from the viewport bar."""
        outer = QVBoxLayout(self)
        outer.setContentsMargins(6, 6, 6, 6)
        outer.setSpacing(6)

        scene_bar = QFrame()
        scene_bar.setObjectName("SubBar")
        top_row = QHBoxLayout(scene_bar)
        top_row.setContentsMargins(8, 4, 8, 4)
        top_row.addWidget(QLabel(tr("scene.label")))
        self.combo_scene = QComboBox()
        self.combo_scene.setMinimumWidth(160)
        self.combo_scene.currentIndexChanged.connect(self._on_scene_combo_changed)
        top_row.addWidget(self.combo_scene)
        self.btn_new_scene = QPushButton(tr("scene.new_scene_button"))
        self.btn_new_scene.clicked.connect(self._action_new_scene)
        top_row.addWidget(self.btn_new_scene)
        self.btn_del_scene = QPushButton(tr("scene.delete_button"))
        self.btn_del_scene.clicked.connect(self._action_delete_scene)
        top_row.addWidget(self.btn_del_scene)
        self.btn_set_active = QPushButton(tr("scene.activate_button"))
        self.btn_set_active.clicked.connect(self._action_set_active)
        top_row.addWidget(self.btn_set_active)
        self.btn_save = QPushButton(tr("common.save"))
        self.btn_save.clicked.connect(self._action_save)
        top_row.addWidget(self.btn_save)
        top_row.addStretch()
        self.lbl_status = QLabel("")
        set_role(self.lbl_status, "muted")
        top_row.addWidget(self.lbl_status)
        outer.addWidget(scene_bar)
        self.scene_bar = scene_bar

        splitter = QSplitter(Qt.Orientation.Horizontal)
        splitter.setChildrenCollapsible(False)
        outer.addWidget(splitter, stretch=1)

        # ---- inspector pages (built first: they create the widgets the hierarchy shows) ----
        self._inspector_pages: dict[str, QWidget] = {
            "scene": self._build_properties_group(),
            "background": self._build_background_group(),
            "tiles": self._build_tile_layers_group(),
            "camera": self._build_camera_group(),
            "gui": self._build_gui_layers_group(),
            "object": self._build_objects_group(),
            "label": self._build_text_labels_group(),
        }
        self._inspector_key = "scene"

        # ---- left: hierarchy ----
        self.hierarchy_panel = self._build_hierarchy_panel()
        splitter.addWidget(self.hierarchy_panel)

        # ---- center: viewport bar + composite canvas ----
        right = QFrame()
        right.setObjectName("ViewportPanel")
        right_layout = QVBoxLayout(right)
        right_layout.setContentsMargins(0, 0, 0, 0)
        right_layout.setSpacing(0)
        viewport_bar = QFrame()
        viewport_bar.setObjectName("ViewportBar")
        canvas_tools = QHBoxLayout(viewport_bar)
        canvas_tools.setContentsMargins(6, 4, 6, 4)
        self.btn_panel_hierarchy = QToolButton()
        self.btn_panel_hierarchy.setText(tr("scene.panel_hierarchy"))
        self.btn_panel_hierarchy.setCheckable(True)
        canvas_tools.addWidget(self.btn_panel_hierarchy)
        canvas_tools.addSpacing(8)
        zoom_slot = QHBoxLayout()  # the zoom controls go here once the viewport exists
        canvas_tools.addLayout(zoom_slot)
        canvas_tools.addSpacing(12)
        self.btn_mode_editor = QPushButton(tr("scene.mode_editor"))
        self.btn_mode_editor.setCheckable(True)
        self.btn_mode_editor.setChecked(True)
        self.btn_mode_draw = QPushButton(tr("scene.mode_draw"))
        self.btn_mode_draw.setCheckable(True)
        self._mode_group = QButtonGroup(self)
        self._mode_group.setExclusive(True)
        self._mode_group.addButton(self.btn_mode_editor)
        self._mode_group.addButton(self.btn_mode_draw)
        self.btn_mode_draw.toggled.connect(self._on_mode_toggled)
        canvas_tools.addWidget(self.btn_mode_editor)
        canvas_tools.addWidget(self.btn_mode_draw)
        canvas_tools.addStretch()
        self.btn_maximize = QToolButton()
        self.btn_maximize.setText(tr("scene.maximize"))
        self.btn_maximize.setToolTip(tr("scene.maximize_tip"))
        self.btn_maximize.setCheckable(True)
        self.btn_maximize.toggled.connect(self._on_maximize_toggled)
        canvas_tools.addWidget(self.btn_maximize)
        self.btn_panel_inspector = QToolButton()
        self.btn_panel_inspector.setText(tr("scene.panel_inspector"))
        self.btn_panel_inspector.setCheckable(True)
        canvas_tools.addWidget(self.btn_panel_inspector)
        right_layout.addWidget(viewport_bar)

        draw_tools = QHBoxLayout()
        draw_tools.setContentsMargins(6, 4, 6, 4)
        draw_tools.addWidget(QLabel(tr("scene.paint_layer_label")))
        self.combo_paint_layer = QComboBox()
        self.combo_paint_layer.addItem(tr("scene.paint_layer_none"), None)
        for i in range(TILE_LAYER_COUNT):
            self.combo_paint_layer.addItem(tr("scene.layer_n", n=i + 1), i)
        self.combo_paint_layer.currentIndexChanged.connect(self._on_paint_layer_combo_changed)
        draw_tools.addWidget(self.combo_paint_layer)
        draw_tools.addSpacing(12)
        self.btn_tool_brush = QPushButton(tr("scene.tool_brush"))
        self.btn_tool_brush.setCheckable(True)
        self.btn_tool_brush.setChecked(True)
        self.btn_tool_eyedropper = QPushButton(tr("scene.tool_eyedropper"))
        self.btn_tool_eyedropper.setCheckable(True)
        self.btn_tool_bucket = QPushButton(tr("scene.tool_bucket"))
        self.btn_tool_bucket.setCheckable(True)
        self._tool_group = QButtonGroup(self)
        self._tool_group.setExclusive(True)
        for btn, tool in (
            (self.btn_tool_brush, "brush"),
            (self.btn_tool_eyedropper, "eyedropper"),
            (self.btn_tool_bucket, "bucket"),
        ):
            btn.setIcon(_tool_icon(tool))
            btn.setIconSize(QSize(18, 18))
            self._tool_group.addButton(btn)
            draw_tools.addWidget(btn)
            btn.toggled.connect(lambda checked, t=tool: checked and self._on_paint_tool_changed(t))
        self.chk_erase = QCheckBox(tr("common.eraser"))
        draw_tools.addWidget(self.chk_erase)
        draw_tools.addSpacing(12)
        draw_tools.addWidget(QLabel(tr("scene.current_tool_label")))
        self.lbl_current_tool_icon = QLabel()
        self.lbl_current_tool_icon.setFixedSize(26, 26)
        draw_tools.addWidget(self.lbl_current_tool_icon)
        draw_tools.addStretch()
        self._update_current_tool_icon()
        self.draw_tools_row = QWidget()
        self.draw_tools_row.setLayout(draw_tools)
        right_layout.addWidget(self.draw_tools_row)

        self.tile_picker = TilePickerWidget()
        self.tile_picker.tile_selected.connect(self._on_tile_picker_selected)
        right_layout.addWidget(self.tile_picker)

        # Modo Editor por defecto: el area de pintura de tiles solo aparece en modo Dibujar.
        self.draw_tools_row.setVisible(False)
        self.tile_picker.setVisible(False)

        self.canvas = SceneCanvas()
        self.canvas.cell_clicked.connect(self._on_canvas_cell_clicked)
        self.canvas.stroke_finished.connect(self._commit_history)
        self.canvas.object_drag_started.connect(self._on_object_drag_started)
        self.canvas.object_drag_moved.connect(self._on_object_drag_moved)
        self.canvas.object_drag_finished.connect(self._on_object_drag_finished)
        self.canvas.object_dropped.connect(self._on_object_dropped)
        self.canvas.object_drag_enter.connect(self._on_object_drag_enter)
        self.canvas.tool_context_menu_requested.connect(self._on_canvas_context_menu)
        canvas_scroll = EngineViewport()
        canvas_scroll.setWidget(self.canvas)
        self.viewport = canvas_scroll
        self.zoom = ZoomController(
            canvas_scroll,
            zoom_min=ZOOM_MIN,
            zoom_max=ZOOM_MAX,
            initial=self.canvas.zoom,
            content_size=lambda: (self.canvas._fw, self.canvas._fh),
            apply=self.canvas.set_zoom,
        )
        self.zoom.add_to(zoom_slot)
        self.canvas.pan_requested.connect(canvas_scroll.pan_by)
        self.canvas.installEventFilter(self)
        self.list_objects.installEventFilter(self)
        self.list_labels.installEventFilter(self)
        right_layout.addWidget(canvas_scroll, stretch=1)
        keys_hint = QLabel(tr("scene.viewport_keys_hint"))
        keys_hint.setObjectName("ViewportHint")
        right_layout.addWidget(keys_hint)
        # arrow-key nudges are one undo step while the presses follow each other
        self._nudge_timer = QTimer(self)
        self._nudge_timer.setSingleShot(True)
        self._nudge_timer.setInterval(NUDGE_MERGE_MS)
        self._nudge_timer.timeout.connect(self._commit_history)
        splitter.addWidget(right)

        # ---- right: inspector (one page per hierarchy entry, each scrolling on its own) ----
        self.inspector_panel = QFrame()
        self.inspector_panel.setObjectName("InspectorPanel")
        self.inspector_panel.setMinimumWidth(340)
        inspector_layout = QVBoxLayout(self.inspector_panel)
        inspector_layout.setContentsMargins(0, 0, 0, 0)
        inspector_layout.setSpacing(0)
        inspector_layout.addWidget(panel_title(tr("scene.panel_inspector")))
        self._inspector_stack = QStackedWidget()
        self._inspector_scrolls: dict[str, QScrollArea] = {}
        for key, page in self._inspector_pages.items():
            # pages fit the panel's width (rows wrap or squeeze; only vertical scrolling)
            scroll = inspector_scroll(page)
            self._inspector_stack.addWidget(scroll)
            self._inspector_scrolls[key] = scroll
        inspector_layout.addWidget(self._inspector_stack, stretch=1)
        splitter.addWidget(self.inspector_panel)

        splitter.setStretchFactor(0, 0)
        splitter.setStretchFactor(1, 1)
        splitter.setStretchFactor(2, 0)
        splitter.setSizes([250, 780, 380])

        # which side panels are shown, remembered between sessions (both by default)
        self._settings = QSettings("TurtleStudio", "TurtleStudio")
        for btn, panel, key in (
            (self.btn_panel_hierarchy, self.hierarchy_panel, "scene_editor/show_hierarchy"),
            (self.btn_panel_inspector, self.inspector_panel, "scene_editor/show_inspector"),
        ):
            shown = str(self._settings.value(key, "true")).lower() != "false"
            btn.setChecked(shown)
            panel.setVisible(shown)
            btn.toggled.connect(lambda on, p=panel, k=key: self._on_panel_toggled(p, k, on))
        self._show_inspector("scene")

    # ------------------------------------------------------------------
    # Viewport: zoom, keys, maximize
    # ------------------------------------------------------------------

    def _on_maximize_toggled(self, on: bool) -> None:
        # the main window hides its own chrome (menu, toolbar, tabs); this editor hides
        # its scene bar, so the viewport and the two panels take the whole window
        self.scene_bar.setVisible(not on)
        self.maximize_toggled.emit(on)

    def set_maximized(self, on: bool) -> None:
        self.btn_maximize.setChecked(on)

    def eventFilter(self, obj, event) -> bool:  # noqa: N802
        """The viewport's keys, like an engine's (only on the canvas and the hierarchy's
        lists, never while typing in a field):
        - Delete / Backspace remove the selected object or text label;
        - on the canvas: the arrows move it 1 px (Shift: one tile), as one undo step
          while the presses follow each other; + / - zoom, 0 fits."""
        if event.type() != QEvent.Type.KeyPress:
            return super().eventFilter(obj, event)
        key = event.key()
        if key in (Qt.Key.Key_Delete, Qt.Key.Key_Backspace):
            if self.list_objects.currentRow() >= 0:
                self._action_remove_object()
                return True
            if self.list_labels.currentRow() >= 0:
                self._action_remove_label()
                return True
            return False
        if obj is not self.canvas:
            return False
        arrows = {Qt.Key.Key_Left: (-1, 0), Qt.Key.Key_Right: (1, 0), Qt.Key.Key_Up: (0, 1), Qt.Key.Key_Down: (0, -1)}
        if key in arrows:
            step = self._tile_px if event.modifiers() & Qt.KeyboardModifier.ShiftModifier else 1
            dx, dy = arrows[key]
            self._nudge_selection(dx * step, dy * step)
            return True
        if key in (Qt.Key.Key_Plus, Qt.Key.Key_Equal):
            self.zoom.step(1)
            return True
        if key in (Qt.Key.Key_Minus, Qt.Key.Key_Underscore):
            self.zoom.step(-1)
            return True
        if key == Qt.Key.Key_0:
            self.zoom.set_fit()
            return True
        return False

    def _nudge_selection(self, dx: int, dy: int) -> None:
        """Move the selected object or text label by (dx, dy) scene pixels (Y up),
        inside the world; the undo step is committed by _nudge_timer."""
        row = self._current_row()
        if row is None:
            return
        ws_x = int(row.get("world_steps_x", 1))
        ws_y = int(row.get("world_steps_y", 1))
        ww, wh = scene_world_pixel_size(ws_x, ws_y, base_w=self._viewport_w, base_h=self._viewport_h)
        oi, li = self.list_objects.currentRow(), self.list_labels.currentRow()
        objs = row.get("objects") or []
        labels = row.get("text_labels") or []
        if 0 <= oi < len(objs):
            is_object = True
            target, spin_x, spin_y = objs[oi], self.spin_obj_x, self.spin_obj_y
        elif 0 <= li < len(labels):
            is_object = False
            target, spin_x, spin_y = labels[li], self.spin_label_x, self.spin_label_y
        else:
            return
        nx = max(0, min(ww - 1, int(target.get("x", 0)) + dx))
        ny = max(0, min(wh - 1, int(target.get("y", 0)) + dy))
        target["x"], target["y"] = nx, ny
        for spin, v in ((spin_x, nx), (spin_y, ny)):
            spin.blockSignals(True)
            spin.setValue(v)
            spin.blockSignals(False)
        lst = self.list_objects if is_object else self.list_labels
        item = lst.item(oi if is_object else li)
        if item is not None:
            text = self._object_list_item_text(target) if is_object else self._label_list_item_text(target)
            lst.blockSignals(True)
            item.setText(text)
            lst.blockSignals(False)
        self._dirty = True
        self.lbl_status.setText(tr("common.unsaved_changes"))
        self._nudge_timer.start()
        self._refresh_canvas()

    # ------------------------------------------------------------------
    # Hierarchy / inspector
    # ------------------------------------------------------------------

    # hierarchy rows for the scene's own settings: inspector page key, glyph, label key
    _SCENE_NODES: tuple[tuple[str, str, str], ...] = (
        ("scene", "▣", "scene.node_scene"),
        ("background", "▨", "scene.background_group"),
        ("tiles", "▦", "scene.tile_layers_group"),
        ("camera", "◎", "scene.node_camera"),
        ("gui", "▤", "scene.gui_layers_group"),
    )

    def _build_hierarchy_panel(self) -> QFrame:
        panel = QFrame()
        panel.setObjectName("HierarchyPanel")
        panel.setMinimumWidth(220)
        v = QVBoxLayout(panel)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(0)
        v.addWidget(panel_title(tr("scene.panel_hierarchy")))

        body = QVBoxLayout()
        body.setContentsMargins(6, 6, 6, 6)
        body.setSpacing(4)
        v.addLayout(body, stretch=1)

        self.list_scene_nodes = QListWidget()
        self.list_scene_nodes.setObjectName("HierarchyList")
        for key, glyph, label_key in self._SCENE_NODES:
            item = QListWidgetItem(f"{glyph}  {tr(label_key)}")
            item.setData(Qt.ItemDataRole.UserRole, key)
            self.list_scene_nodes.addItem(item)
        fit_list_height(self.list_scene_nodes)
        self.list_scene_nodes.currentRowChanged.connect(self._on_scene_node_selected)
        body.addWidget(self.list_scene_nodes)

        self.lbl_hier_objects = section_title("")
        body.addWidget(self.lbl_hier_objects)
        self.list_objects.setObjectName("HierarchyList")
        body.addWidget(self.list_objects, stretch=3)
        body.addWidget(self.btn_remove_object)

        self.lbl_hier_labels = section_title("")
        body.addWidget(self.lbl_hier_labels)
        self.list_labels.setObjectName("HierarchyList")
        self.list_labels.setMaximumHeight(110)
        body.addWidget(self.list_labels)
        label_row = QHBoxLayout()
        label_row.addWidget(self.btn_add_label)
        label_row.addWidget(self.btn_remove_label)
        body.addLayout(label_row)

        body.addWidget(section_title(tr("scene.library_title")))
        body.addWidget(self.edit_object_filter)
        self.list_object_catalog.setObjectName("HierarchyList")
        body.addWidget(self.list_object_catalog, stretch=2)
        body.addWidget(self.btn_add_object)
        hint = QLabel(tr("scene.object_catalog_label"))
        set_role(hint, "hint")
        hint.setWordWrap(True)
        body.addWidget(hint)
        self._refresh_hierarchy_counts()
        return panel

    def _refresh_hierarchy_counts(self) -> None:
        self.lbl_hier_objects.setText(tr("scene.hier_objects", n=self.list_objects.count()))
        self.lbl_hier_labels.setText(tr("scene.hier_labels", n=self.list_labels.count()))

    def _on_panel_toggled(self, panel: QWidget, key: str, on: bool) -> None:
        panel.setVisible(on)
        self._settings.setValue(key, "true" if on else "false")

    def _on_scene_node_selected(self, row: int) -> None:
        item = self.list_scene_nodes.item(row) if row >= 0 else None
        if item is not None:
            self._show_inspector(str(item.data(Qt.ItemDataRole.UserRole)))

    def _show_inspector(self, key: str) -> None:
        """Show `key`'s inspector page and keep one selection across the hierarchy's
        lists (a scene setting, an object or a text label), like an engine's."""
        self._inspector_key = key
        self._inspector_stack.setCurrentWidget(self._inspector_scrolls[key])
        cleared = False
        for lst, own in ((self.list_objects, "object"), (self.list_labels, "label")):
            if key != own and lst.currentRow() >= 0:
                lst.blockSignals(True)
                lst.setCurrentRow(-1)
                lst.clearSelection()
                lst.blockSignals(False)
                cleared = True
        node_row = next((i for i, (k, _g, _l) in enumerate(self._SCENE_NODES) if k == key), -1)
        self.list_scene_nodes.blockSignals(True)
        self.list_scene_nodes.setCurrentRow(node_row)
        if node_row < 0:
            self.list_scene_nodes.clearSelection()
        self.list_scene_nodes.blockSignals(False)
        if cleared:
            # the canvas highlights the selected object/label: drop that highlight
            self._refresh_canvas()

    def _inspector_lost_selection(self) -> None:
        """After a list was reloaded (signals blocked, so no current row any more): an
        object/label page with nothing selected falls back to the scene's page."""
        if (self._inspector_key == "object" and self.list_objects.currentRow() < 0) or (
            self._inspector_key == "label" and self.list_labels.currentRow() < 0
        ):
            self._show_inspector("scene")

    def _build_properties_group(self) -> InspectorPage:
        section = InspectorPage(tr("scene.properties_group"))
        form = QFormLayout()
        section.content_layout().addLayout(form)
        self.lbl_scene_id = QLabel("—")
        form.addRow(tr("scene.id_label"), self.lbl_scene_id)
        self.combo_palette = QComboBox()
        self.combo_palette.currentTextChanged.connect(self._on_palette_changed)
        form.addRow(tr("scene.palette_label"), self.combo_palette)
        script_row = QHBoxLayout()
        self.edit_script = QLineEdit()
        self.edit_script.editingFinished.connect(self._on_script_edited)
        script_row.addWidget(self.edit_script)
        self.btn_create_script = QPushButton(tr("scene.create_script_button"))
        self.btn_create_script.clicked.connect(self._action_create_scene_script)
        script_row.addWidget(self.btn_create_script)
        form.addRow(tr("scene.script_label"), script_row)
        self.spin_world_x = QSpinBox()
        self.spin_world_x.setRange(WORLD_STEPS_MIN, WORLD_STEPS_MAX)
        self.spin_world_x.setKeyboardTracking(False)
        self.spin_world_x.valueChanged.connect(self._on_world_steps_changed)
        form.addRow(tr("scene.world_steps_x"), self.spin_world_x)
        self.spin_world_y = QSpinBox()
        self.spin_world_y.setRange(WORLD_STEPS_MIN, WORLD_STEPS_MAX)
        self.spin_world_y.setKeyboardTracking(False)
        self.spin_world_y.valueChanged.connect(self._on_world_steps_changed)
        form.addRow(tr("scene.world_steps_y"), self.spin_world_y)
        return section

    def _build_background_group(self) -> InspectorPage:
        section = InspectorPage(tr("scene.background_group"))
        layout = section.content_layout()

        hint = QLabel(tr("scene.bg_layer_image_hint"))
        set_role(hint, "muted")
        hint.setWordWrap(True)
        layout.addWidget(hint)

        self.bg_layer_rows: list[dict[str, Any]] = []
        for i in range(4):
            lrow = QHBoxLayout()
            chk = QCheckBox(tr("scene.layer_n", n=i + 1))
            chk.toggled.connect(lambda v, idx=i: self._on_bg_layer_changed(idx))
            lrow.addWidget(chk)
            lrow.addWidget(QLabel(tr("scene.color_label")))
            spin_color = QSpinBox()
            spin_color.setRange(0, PALETTE_SIZE - 2)
            spin_color.valueChanged.connect(lambda v, idx=i: self._on_bg_layer_changed(idx))
            lrow.addWidget(spin_color)
            lrow.addWidget(QLabel(tr("scene.opacity_label")))
            spin_op = QSpinBox()
            spin_op.setRange(0, 255)
            spin_op.valueChanged.connect(lambda v, idx=i: self._on_bg_layer_changed(idx))
            lrow.addWidget(spin_op)
            layout.addLayout(lrow)

            img_row = QHBoxLayout()
            img_row.addWidget(QLabel(tr("scene.background_asset_label")))
            combo_bg = QComboBox()
            combo_bg.currentIndexChanged.connect(lambda v, idx=i: self._on_bg_layer_changed(idx))
            img_row.addWidget(combo_bg, stretch=1)
            layout.addLayout(img_row)
            # second line, so the row fits the inspector's width
            img_row = QHBoxLayout()
            img_row.addSpacing(20)
            img_row.addWidget(QLabel(tr("scene.parallax_x_label")))
            spin_px = QDoubleSpinBox()
            spin_px.setRange(0.0, 2.0)
            spin_px.setSingleStep(0.05)
            spin_px.setDecimals(2)
            spin_px.valueChanged.connect(lambda v, idx=i: self._on_bg_layer_changed(idx))
            img_row.addWidget(spin_px)
            chk_fixed = QCheckBox(tr("scene.parallax_fixed_label"))
            chk_fixed.toggled.connect(lambda v, idx=i: self._on_bg_layer_changed(idx))
            img_row.addWidget(chk_fixed)
            chk_repeat = QCheckBox(tr("scene.parallax_repeat_x_label"))
            chk_repeat.toggled.connect(lambda v, idx=i: self._on_bg_layer_changed(idx))
            img_row.addWidget(chk_repeat)
            img_row.addStretch(1)
            layout.addLayout(img_row)

            row_widgets: dict[str, Any] = {
                "enabled": chk,
                "color": spin_color,
                "opacity": spin_op,
                "background": combo_bg,
                "parallax_x": spin_px,
                "fixed": chk_fixed,
                "repeat_x": chk_repeat,
            }

            if i == 0:
                # Capa base: se hornea en el mundo estatico del firmware y usa el grupo de
                # escena "Bandas de parallax" en vez de un Parallax X por capa (spec/scene-v0.md).
                disabled_hint = tr("scene.bg_layer1_parallax_disabled_hint")
                for w in (spin_px, chk_fixed, chk_repeat):
                    w.setEnabled(False)
                    w.setToolTip(disabled_hint)

                # Anidado bajo la Capa 1 (a la que aplica) y visible solo si esa capa esta
                # activada, para que sea obvio a que capa afecta (antes vivia suelto al final
                # del panel, separado de la fila que realmente controla).
                nested_row = QHBoxLayout()
                nested_row.addSpacing(20)
                self.parallax_bands_box = self._build_parallax_bands_group()
                self.parallax_bands_box.setVisible(chk.isChecked())
                chk.toggled.connect(self.parallax_bands_box.setVisible)
                nested_row.addWidget(self.parallax_bands_box, stretch=1)
                layout.addLayout(nested_row)
            else:
                # spec/scene-v1.md "Bandas propias por capas 2-4": misma idea que el grupo de
                # Capa 1 de arriba, pero anidada en esta entrada de background_layers y con su
                # propio "parallax_bands" (anula Parallax X/Fija/Repetir X de esta capa).
                nested_row = QHBoxLayout()
                nested_row.addSpacing(20)
                bands_box, bands_widgets = self._build_layer_parallax_bands_group(i)
                bands_box.setVisible(chk.isChecked())
                chk.toggled.connect(bands_box.setVisible)
                nested_row.addWidget(bands_box, stretch=1)
                layout.addLayout(nested_row)
                row_widgets["bands"] = bands_widgets

            self.bg_layer_rows.append(row_widgets)
        return section

    def _build_layer_parallax_bands_group(self, layer_idx: int) -> tuple[QGroupBox, dict[str, Any]]:
        """Grupo de bandas anidado bajo background_layers[layer_idx] (capas 2-4). Misma
        estructura que _build_parallax_bands_group (Capa 1), parametrizada por indice de
        capa; los widgets viven en `self.bg_layer_rows[layer_idx]["bands"]`, no como
        atributos sueltos, para no repetir `self.list_parallax_bands` etc. tres veces."""
        box = QGroupBox(tr("scene.parallax_group_layer_n", n=layer_idx + 1))
        layout = QVBoxLayout(box)
        hint = QLabel(tr("scene.parallax_hint_layer"))
        set_role(hint, "muted")
        hint.setWordWrap(True)
        layout.addWidget(hint)

        chk_enabled = QCheckBox(tr("scene.parallax_enabled_label"))
        chk_enabled.toggled.connect(lambda v, idx=layer_idx: self._on_layer_bands_enabled_toggled(idx, v))
        layout.addWidget(chk_enabled)

        list_bands = QListWidget()
        list_bands.currentRowChanged.connect(lambda v, idx=layer_idx: self._on_layer_band_selected(idx, v))
        layout.addWidget(list_bands)

        band_btn_row = QHBoxLayout()
        btn_add = QPushButton(tr("scene.parallax_add_band"))
        btn_add.clicked.connect(lambda _v, idx=layer_idx: self._action_add_layer_band(idx))
        band_btn_row.addWidget(btn_add)
        btn_remove = QPushButton(tr("scene.parallax_remove_band"))
        btn_remove.clicked.connect(lambda _v, idx=layer_idx: self._action_remove_layer_band(idx))
        band_btn_row.addWidget(btn_remove)
        layout.addLayout(band_btn_row)

        edit_form = QFormLayout()
        max_y = SCENE_PIXEL_H * WORLD_STEPS_MAX - 1
        spin_y0 = QSpinBox()
        spin_y0.setRange(0, max_y)
        spin_y0.valueChanged.connect(lambda _v, idx=layer_idx: self._on_layer_band_edited(idx))
        edit_form.addRow(tr("scene.parallax_y0_label"), spin_y0)
        spin_y1 = QSpinBox()
        spin_y1.setRange(0, max_y)
        spin_y1.valueChanged.connect(lambda _v, idx=layer_idx: self._on_layer_band_edited(idx))
        edit_form.addRow(tr("scene.parallax_y1_label"), spin_y1)
        spin_x = QDoubleSpinBox()
        spin_x.setRange(0.0, 2.0)
        spin_x.setSingleStep(0.05)
        spin_x.setDecimals(2)
        spin_x.valueChanged.connect(lambda _v, idx=layer_idx: self._on_layer_band_edited(idx))
        edit_form.addRow(tr("scene.parallax_x_label"), spin_x)
        layout.addLayout(edit_form)
        flags_row = QHBoxLayout()
        chk_fixed = QCheckBox(tr("scene.parallax_fixed_label"))
        chk_fixed.toggled.connect(lambda _v, idx=layer_idx: self._on_layer_band_edited(idx))
        flags_row.addWidget(chk_fixed)
        chk_repeat_x = QCheckBox(tr("scene.parallax_repeat_x_label"))
        chk_repeat_x.toggled.connect(lambda _v, idx=layer_idx: self._on_layer_band_edited(idx))
        flags_row.addWidget(chk_repeat_x)
        layout.addLayout(flags_row)

        widgets: dict[str, Any] = {
            "box": box,
            "enabled": chk_enabled,
            "list": list_bands,
            "add": btn_add,
            "remove": btn_remove,
            "y0": spin_y0,
            "y1": spin_y1,
            "x": spin_x,
            "fixed": chk_fixed,
            "repeat_x": chk_repeat_x,
        }
        widgets["editor_widgets"] = [list_bands, btn_add, btn_remove, spin_y0, spin_y1, spin_x, chk_fixed, chk_repeat_x]
        return box, widgets

    def _build_tile_layers_group(self) -> InspectorPage:
        section = InspectorPage(tr("scene.tile_layers_group"))
        layout = section.content_layout()
        self.tile_layer_rows: list[dict[str, Any]] = []
        for i in range(TILE_LAYER_COUNT):
            lrow = QHBoxLayout()
            chk = QCheckBox(tr("scene.layer_n_active", n=i + 1))
            chk.toggled.connect(lambda v, idx=i: self._on_tile_layer_changed(idx))
            lrow.addWidget(chk)
            combo = QComboBox()
            combo.currentTextChanged.connect(lambda v, idx=i: self._on_tile_layer_changed(idx))
            lrow.addWidget(combo, stretch=1)
            layout.addLayout(lrow)
            warning = QLabel()
            set_role(warning, "warning")
            warning.setWordWrap(True)
            warning.setVisible(False)
            layout.addWidget(warning)
            self.tile_layer_rows.append({"enabled": chk, "tileset": combo, "warning": warning})
        hint = QLabel(tr("scene.tile_layer_hint"))
        set_role(hint, "muted")
        hint.setWordWrap(True)
        layout.addWidget(hint)

        coll_row = QHBoxLayout()
        coll_row.addWidget(QLabel(tr("scene.collision_layer_label")))
        self.combo_collision_layer = QComboBox()
        for i in range(TILE_LAYER_COUNT):
            self.combo_collision_layer.addItem(tr("scene.layer_n", n=i + 1), i)
        self.combo_collision_layer.currentIndexChanged.connect(self._on_collision_tile_layer_changed)
        coll_row.addWidget(self.combo_collision_layer, stretch=1)
        layout.addLayout(coll_row)
        coll_hint = QLabel(tr("scene.collision_layer_hint"))
        set_role(coll_hint, "muted")
        coll_hint.setWordWrap(True)
        layout.addWidget(coll_hint)
        return section

    def _update_tile_layer_warning(self, idx: int) -> None:
        widgets = self.tile_layer_rows[idx]
        warning = widgets["warning"]
        stem = widgets["tileset"].currentText().strip()
        if not stem:
            warning.setVisible(False)
            return
        try:
            data = read_tileset_file(self.project_root, stem)
        except ValueError:
            warning.setVisible(False)
            return
        tileset_px = tileset_file_pixel_dimensions(data)
        if tileset_px == self._tile_px:
            warning.setVisible(False)
            return
        warning.setText(tr("scene.tile_layer_px_mismatch", tileset_px=tileset_px, project_px=self._tile_px))
        warning.setVisible(True)

    def _build_objects_group(self) -> InspectorPage:
        section = InspectorPage(tr("scene.objects_group"))
        layout = section.content_layout()
        # the placed instances (with a visibility checkbox each) live in the hierarchy
        # panel, not on this page -- see _build_hierarchy_panel
        self.list_objects = QListWidget()
        self.list_objects.setIconSize(QSize(20, 20))
        self.list_objects.currentRowChanged.connect(self._on_object_selected)
        self.list_objects.itemChanged.connect(self._on_object_visibility_changed)

        self.lbl_link_problems = QLabel()
        set_role(self.lbl_link_problems, "attention")
        self.lbl_link_problems.setWordWrap(True)
        self.lbl_link_problems.setVisible(False)
        layout.addWidget(self.lbl_link_problems)

        id_row = QHBoxLayout()
        id_row.addWidget(QLabel(tr("scene.object_id_label")))
        self.edit_object_id = QLineEdit()
        self.edit_object_id.setToolTip(tr("scene.object_id_tooltip"))
        self.edit_object_id.editingFinished.connect(self._on_object_id_edited)
        id_row.addWidget(self.edit_object_id)
        layout.addLayout(id_row)

        tags_row = QHBoxLayout()
        tags_row.addWidget(QLabel(tr("scene.object_tags_label")))
        self.edit_object_tags = QLineEdit()
        self.edit_object_tags.setMaxLength((TAG_MAX_LEN + 2) * MAX_TAGS_PER_PLACEMENT)
        self.edit_object_tags.setPlaceholderText(tr("scene.object_tags_placeholder"))
        self.edit_object_tags.setToolTip(tr("scene.object_tags_tooltip"))
        self.edit_object_tags.editingFinished.connect(self._on_object_tags_edited)
        tags_row.addWidget(self.edit_object_tags)
        layout.addLayout(tags_row)

        self.props_widget = _PropsWidget()
        self.props_widget.changed.connect(self._on_object_props_edited)
        layout.addWidget(self.props_widget)

        self.links_widget = _LinksWidget()
        self.links_widget.changed.connect(self._on_object_links_edited)
        layout.addWidget(self.links_widget)

        pos_row = QHBoxLayout()
        pos_row.addWidget(QLabel(tr("scene.x_label")))
        self.spin_obj_x = QSpinBox()
        self.spin_obj_x.setRange(0, SCENE_PIXEL_W * WORLD_STEPS_MAX)
        self.spin_obj_x.valueChanged.connect(self._on_object_xy_changed)
        pos_row.addWidget(self.spin_obj_x)
        pos_row.addWidget(QLabel(tr("scene.y_label")))
        self.spin_obj_y = QSpinBox()
        self.spin_obj_y.setRange(0, SCENE_PIXEL_H * WORLD_STEPS_MAX)
        self.spin_obj_y.valueChanged.connect(self._on_object_xy_changed)
        pos_row.addWidget(self.spin_obj_y)
        pos_row.addWidget(QLabel(tr("scene.z_label")))
        self.spin_obj_z = QSpinBox()
        self.spin_obj_z.setRange(-999, 999)
        self.spin_obj_z.setValue(0)
        self.spin_obj_z.valueChanged.connect(self._on_object_z_changed)
        pos_row.addWidget(self.spin_obj_z)
        layout.addLayout(pos_row)

        # the object library (catalog to drag onto the canvas) and the add/remove buttons
        # are placed in the hierarchy panel by _build_hierarchy_panel
        self.edit_object_filter = QLineEdit()
        self.edit_object_filter.setPlaceholderText(tr("scene.object_filter_placeholder"))
        self.edit_object_filter.textChanged.connect(self._apply_object_filter)

        self._object_catalog_ids: list[str] = []
        self.list_object_catalog = _ObjectCatalogList()
        self.list_object_catalog.setIconSize(QSize(20, 20))
        self.list_object_catalog.setToolTip(tr("scene.object_catalog_drag_hint"))

        self.btn_add_object = QPushButton(tr("scene.add_object"))
        self.btn_add_object.clicked.connect(self._action_add_object)
        self.btn_remove_object = QPushButton(tr("scene.remove_object"))
        self.btn_remove_object.clicked.connect(self._action_remove_object)
        return section

    def _build_text_labels_group(self) -> InspectorPage:
        """spec/scene-text-labels-v0.md: texto estatico de escena. Edicion por lista +
        spinbox (sin arrastre en canvas, a diferencia de _build_objects_group -- no hace
        falta un sprite/catalogo que arrastrar, y el texto/fuente/color ya necesitan sus
        propios campos, asi que el flujo de lista es mas directo aca)."""
        section = InspectorPage(tr("scene.text_labels_group"))
        layout = section.content_layout()
        # list + add/remove live in the hierarchy panel (_build_hierarchy_panel)
        self.list_labels = QListWidget()
        self.list_labels.currentRowChanged.connect(self._on_label_selected)
        self.btn_add_label = QPushButton(tr("scene.add_label"))
        self.btn_add_label.clicked.connect(self._action_add_label)
        self.btn_remove_label = QPushButton(tr("scene.remove_label"))
        self.btn_remove_label.clicked.connect(self._action_remove_label)

        form = QFormLayout()
        self.edit_label_id = QLineEdit()
        self.edit_label_id.editingFinished.connect(self._on_label_fields_changed)
        form.addRow(tr("scene.label_id_label"), self.edit_label_id)
        self.edit_label_text = QLineEdit()
        self.edit_label_text.setMaxLength(TEXT_LABEL_TEXT_MAX_LEN)
        self.edit_label_text.textChanged.connect(self._on_label_fields_changed)
        form.addRow(tr("scene.label_text_label"), self.edit_label_text)
        self.combo_label_font = QComboBox()
        self.combo_label_font.currentTextChanged.connect(self._on_label_fields_changed)
        form.addRow(tr("scene.label_font_label"), self.combo_label_font)
        layout.addLayout(form)

        layout.addWidget(QLabel(tr("scene.label_color_label")))
        self.chk_label_color_auto = QCheckBox(tr("scene.label_color_auto"))
        self.chk_label_color_auto.toggled.connect(self._on_label_color_auto_toggled)
        layout.addWidget(self.chk_label_color_auto)
        self.grid_label_color = PaletteGridWidget()
        self.grid_label_color.slot_selected.connect(self._on_label_fields_changed)
        layout.addWidget(self.grid_label_color)

        pos_row = QHBoxLayout()
        pos_row.addWidget(QLabel(tr("scene.x_label")))
        self.spin_label_x = QSpinBox()
        self.spin_label_x.setRange(0, SCENE_PIXEL_W * WORLD_STEPS_MAX)
        self.spin_label_x.valueChanged.connect(self._on_label_fields_changed)
        pos_row.addWidget(self.spin_label_x)
        pos_row.addWidget(QLabel(tr("scene.y_label")))
        self.spin_label_y = QSpinBox()
        self.spin_label_y.setRange(0, SCENE_PIXEL_H * WORLD_STEPS_MAX)
        self.spin_label_y.valueChanged.connect(self._on_label_fields_changed)
        pos_row.addWidget(self.spin_label_y)
        layout.addLayout(pos_row)

        blink_form = QFormLayout()
        self.spin_label_blink_ms = QSpinBox()
        self.spin_label_blink_ms.setRange(0, TEXT_LABEL_BLINK_MS_MAX)
        self.spin_label_blink_ms.setSpecialValueText(tr("scene.label_blink_off"))
        self.spin_label_blink_ms.setSuffix(" ms")
        self.spin_label_blink_ms.valueChanged.connect(self._on_label_fields_changed)
        blink_form.addRow(tr("scene.label_blink_label"), self.spin_label_blink_ms)
        layout.addLayout(blink_form)
        return section

    def _build_camera_group(self) -> InspectorPage:
        section = InspectorPage(tr("scene.camera_group"))
        form = QFormLayout()
        section.content_layout().addLayout(form)
        self.combo_camera_mode = QComboBox()
        self.combo_camera_mode.addItems([CAMERA_MODE_FOLLOW, CAMERA_MODE_FIXED])
        self.combo_camera_mode.currentTextChanged.connect(self._on_camera_changed)
        form.addRow(tr("scene.mode_label"), self.combo_camera_mode)
        self.spin_cam_x = QSpinBox()
        self.spin_cam_x.setRange(0, SCENE_PIXEL_W * WORLD_STEPS_MAX)
        self.spin_cam_x.valueChanged.connect(self._on_camera_changed)
        form.addRow(tr("scene.x_label"), self.spin_cam_x)
        self.spin_cam_y = QSpinBox()
        self.spin_cam_y.setRange(0, SCENE_PIXEL_H * WORLD_STEPS_MAX)
        self.spin_cam_y.valueChanged.connect(self._on_camera_changed)
        form.addRow(tr("scene.y_label"), self.spin_cam_y)
        self.edit_cam_target = QLineEdit()
        self.edit_cam_target.setPlaceholderText(tr("scene.camera_target_placeholder"))
        self.edit_cam_target.editingFinished.connect(self._on_camera_changed)
        form.addRow(tr("scene.camera_target_label"), self.edit_cam_target)
        self.spin_cam_margin_x = QSpinBox()
        self.spin_cam_margin_x.setRange(0, VIEWPORT_PIXEL_W)
        self.spin_cam_margin_x.valueChanged.connect(self._on_camera_changed)
        form.addRow(tr("scene.margin_x_label"), self.spin_cam_margin_x)
        self.spin_cam_margin_y = QSpinBox()
        self.spin_cam_margin_y.setRange(0, VIEWPORT_PIXEL_H)
        self.spin_cam_margin_y.valueChanged.connect(self._on_camera_changed)
        form.addRow(tr("scene.margin_y_label"), self.spin_cam_margin_y)
        # spec/hud-border-v0.md: cuatro spinbox por borde. Rango firme por eje
        # (VIEWPORT/2 - 1) para respetar HUD_MIN_PLAYFIELD; el clamp final vive en
        # scene_camera.clamp_hud_border al momento de serializar.
        max_v = max(0, VIEWPORT_PIXEL_H // 2 - 1)
        max_h = max(0, VIEWPORT_PIXEL_W // 2 - 1)
        self.spin_hud_top = QSpinBox()
        self.spin_hud_top.setRange(0, max_v)
        self.spin_hud_top.valueChanged.connect(self._on_camera_changed)
        form.addRow(tr("scene.hud_border_top_label"), self._hud_border_row(self.spin_hud_top, "top"))
        self.spin_hud_bottom = QSpinBox()
        self.spin_hud_bottom.setRange(0, max_v)
        self.spin_hud_bottom.valueChanged.connect(self._on_camera_changed)
        form.addRow(tr("scene.hud_border_bottom_label"), self._hud_border_row(self.spin_hud_bottom, "bottom"))
        self.spin_hud_left = QSpinBox()
        self.spin_hud_left.setRange(0, max_h)
        self.spin_hud_left.valueChanged.connect(self._on_camera_changed)
        form.addRow(tr("scene.hud_border_left_label"), self._hud_border_row(self.spin_hud_left, "left"))
        self.spin_hud_right = QSpinBox()
        self.spin_hud_right.setRange(0, max_h)
        self.spin_hud_right.valueChanged.connect(self._on_camera_changed)
        form.addRow(tr("scene.hud_border_right_label"), self._hud_border_row(self.spin_hud_right, "right"))
        # spec/hud-border-v0.md: color de la region HUD (pintada una sola vez al comenzar la
        # escena, antes de _hud_init). -1 = no pintar (comportamiento pre-v0), 0..30 = color plano.
        self.spin_hud_bg = QSpinBox()
        self.spin_hud_bg.setRange(-1, 30)
        self.spin_hud_bg.setSpecialValueText(tr("scene.hud_border_bg_none"))
        self.spin_hud_bg.valueChanged.connect(self._on_camera_changed)
        form.addRow(tr("scene.hud_border_bg_label"), self.spin_hud_bg)
        # spec/hud-border-v0.md "overlay": permite que el actor entre a la region HUD sin que
        # el mundo se encoja al playfield. Su sprite en la franja HUD queda invisible por el
        # clip de playfield -- efecto Metroid.
        self.chk_hud_overlay = QCheckBox()
        self.chk_hud_overlay.setToolTip(tr("scene.hud_border_overlay_tooltip"))
        self.chk_hud_overlay.stateChanged.connect(self._on_camera_changed)
        form.addRow(tr("scene.hud_border_overlay_label"), self.chk_hud_overlay)
        return section

    def _hud_border_row(self, spin: QSpinBox, side: str) -> QWidget:
        """Fila spinbox + boton "+" que crea o abre la capa GUI para ese lado."""
        row = QWidget()
        h = QHBoxLayout(row)
        h.setContentsMargins(0, 0, 0, 0)
        h.setSpacing(4)
        h.addWidget(spin, stretch=1)
        btn = QPushButton("+")
        btn.setFixedWidth(24)
        compact(btn)
        btn.setToolTip(tr("scene.hud_scaffold_tooltip"))
        btn.clicked.connect(lambda _c=False, s=side: self._action_scaffold_hud_layer(s))
        h.addWidget(btn)
        return row

    # spec/gui-layer-v0.md "Auto-show por escena": checklist de capas GUI. Marcar = incluir el
    # id en `gui_layers_autoshow` de la escena; el firmware las muestra al arrancar sin codigo
    # Lua. Menus modales (pausa, dialogo) NO se marcan aca -- se disparan desde Lua.
    def _build_gui_layers_group(self) -> InspectorPage:
        section = InspectorPage(tr("scene.gui_layers_group"))
        v = QVBoxLayout()
        section.content_layout().addLayout(v)
        hint = QLabel(tr("scene.gui_layers_hint"))
        set_role(hint, "muted")
        hint.setWordWrap(True)
        v.addWidget(hint)
        self.list_gui_layers_autoshow = QListWidget()
        self.list_gui_layers_autoshow.itemChanged.connect(self._on_gui_layers_autoshow_changed)
        v.addWidget(self.list_gui_layers_autoshow)
        return section

    def _build_parallax_bands_group(self) -> QGroupBox:
        box = QGroupBox(tr("scene.parallax_group"))
        layout = QVBoxLayout(box)
        hint = QLabel(tr("scene.parallax_hint"))
        set_role(hint, "muted")
        hint.setWordWrap(True)
        layout.addWidget(hint)

        self.chk_parallax_enabled = QCheckBox(tr("scene.parallax_enabled_label"))
        self.chk_parallax_enabled.toggled.connect(self._on_parallax_enabled_toggled)
        layout.addWidget(self.chk_parallax_enabled)

        self.list_parallax_bands = QListWidget()
        self.list_parallax_bands.currentRowChanged.connect(self._on_parallax_band_selected)
        layout.addWidget(self.list_parallax_bands)

        band_btn_row = QHBoxLayout()
        self.btn_add_parallax_band = QPushButton(tr("scene.parallax_add_band"))
        self.btn_add_parallax_band.clicked.connect(self._action_add_parallax_band)
        band_btn_row.addWidget(self.btn_add_parallax_band)
        self.btn_remove_parallax_band = QPushButton(tr("scene.parallax_remove_band"))
        self.btn_remove_parallax_band.clicked.connect(self._action_remove_parallax_band)
        band_btn_row.addWidget(self.btn_remove_parallax_band)
        layout.addLayout(band_btn_row)

        edit_form = QFormLayout()
        max_y = SCENE_PIXEL_H * WORLD_STEPS_MAX - 1
        self.spin_parallax_y0 = QSpinBox()
        self.spin_parallax_y0.setRange(0, max_y)
        self.spin_parallax_y0.valueChanged.connect(self._on_parallax_band_edited)
        edit_form.addRow(tr("scene.parallax_y0_label"), self.spin_parallax_y0)
        self.spin_parallax_y1 = QSpinBox()
        self.spin_parallax_y1.setRange(0, max_y)
        self.spin_parallax_y1.valueChanged.connect(self._on_parallax_band_edited)
        edit_form.addRow(tr("scene.parallax_y1_label"), self.spin_parallax_y1)
        self.spin_parallax_x = QDoubleSpinBox()
        self.spin_parallax_x.setRange(0.0, 2.0)
        self.spin_parallax_x.setSingleStep(0.05)
        self.spin_parallax_x.setDecimals(2)
        self.spin_parallax_x.valueChanged.connect(self._on_parallax_band_edited)
        edit_form.addRow(tr("scene.parallax_x_label"), self.spin_parallax_x)
        layout.addLayout(edit_form)
        flags_row = QHBoxLayout()
        self.chk_parallax_fixed = QCheckBox(tr("scene.parallax_fixed_label"))
        self.chk_parallax_fixed.toggled.connect(self._on_parallax_band_edited)
        flags_row.addWidget(self.chk_parallax_fixed)
        self.chk_parallax_repeat_x = QCheckBox(tr("scene.parallax_repeat_x_label"))
        self.chk_parallax_repeat_x.toggled.connect(self._on_parallax_band_edited)
        flags_row.addWidget(self.chk_parallax_repeat_x)
        layout.addLayout(flags_row)

        self._parallax_editor_widgets: list[Any] = [
            self.list_parallax_bands,
            self.btn_add_parallax_band,
            self.btn_remove_parallax_band,
            self.spin_parallax_y0,
            self.spin_parallax_y1,
            self.spin_parallax_x,
            self.chk_parallax_fixed,
            self.chk_parallax_repeat_x,
        ]
        return box

    # ------------------------------------------------------------------
    # Loading state into the form
    # ------------------------------------------------------------------

    def _current_row(self) -> dict[str, Any] | None:
        if 0 <= self._current_index < len(self._scenes):
            return self._scenes[self._current_index]
        return None

    def _refresh_scene_combo(self) -> None:
        self.combo_scene.blockSignals(True)
        self.combo_scene.clear()
        for s in self._scenes:
            label = s["id"] + (tr("scene.active_suffix") if s["id"] == self._active_id else "")
            self.combo_scene.addItem(label, s["id"])
        if 0 <= self._current_index < len(self._scenes):
            self.combo_scene.setCurrentIndex(self._current_index)
        self.combo_scene.blockSignals(False)

    def _load_current_into_form(self) -> None:
        row = self._current_row()
        self._suspend = True
        try:
            self._refresh_palette_combo(row)
            if row is None:
                self.lbl_scene_id.setText("—")
                self.list_objects.clear()
                self._inspector_lost_selection()
                self.edit_object_id.clear()
                self.edit_object_tags.clear()
                self.spin_obj_z.setValue(0)
                self.list_labels.clear()
                self._inspector_lost_selection()
                self.canvas.set_frame(QImage(), 0, 0)
                self.btn_create_script.setVisible(False)
                return
            self.lbl_scene_id.setText(row["id"])
            self.edit_script.setText(str(row.get("script", "")))
            self._refresh_script_button_state()
            self.spin_world_x.setValue(int(row.get("world_steps_x", 1)))
            self.spin_world_y.setValue(int(row.get("world_steps_y", 1)))

            palette_rel = str(row.get("palette", ""))
            self._load_bg_layers(row, palette_rel=palette_rel)
            self._refresh_tileset_combos(palette_rel)
            self._load_tile_layers(row)
            self._refresh_object_combo(palette_rel)
            self._load_objects(row)
            self._refresh_label_font_combo()
            self._refresh_label_color_grid(palette_rel)
            self._load_text_labels(row)
            self._load_camera(row)
            self._load_gui_layers_autoshow(row)
            self._load_parallax_bands(row)
        finally:
            self._suspend = False
        self._refresh_tile_picker()
        self._refresh_canvas()

    def _refresh_palette_combo(self, row: dict[str, Any] | None) -> None:
        self.combo_palette.blockSignals(True)
        self.combo_palette.clear()
        rels = list_palette_relpaths(self.project_root)
        self.combo_palette.addItems(rels)
        if row is not None:
            pal = str(row.get("palette", ""))
            idx = self.combo_palette.findText(pal)
            if idx < 0 and pal:
                self.combo_palette.addItem(pal)
                idx = self.combo_palette.findText(pal)
            self.combo_palette.setCurrentIndex(max(0, idx))
        self.combo_palette.blockSignals(False)

    def _refresh_bg_layer_combos(self, palette_rel: str) -> None:
        stems = list_background_stems_for_palette(self.project_root, palette_rel)
        for widgets in self.bg_layer_rows:
            combo = widgets["background"]
            current = combo.currentData()
            combo.blockSignals(True)
            combo.clear()
            combo.addItem(tr("scene.no_background"), "")
            for stem in stems:
                combo.addItem(stem, stem)
            idx = combo.findData(current)
            combo.setCurrentIndex(max(0, idx))
            combo.blockSignals(False)

    def _load_bg_layers(self, row: dict[str, Any], *, palette_rel: str) -> None:
        self._refresh_bg_layer_combos(palette_rel)
        layers = row.get("background_layers") or []
        for i, widgets in enumerate(self.bg_layer_rows):
            d = layers[i] if i < len(layers) and isinstance(layers[i], dict) else {}
            uniform_widgets = [w for k, w in widgets.items() if k != "bands"]
            for w in uniform_widgets:
                w.blockSignals(True)
            widgets["enabled"].setChecked(bool(d.get("enabled")))
            widgets["color"].setValue(int(d.get("color_index", 1)))
            widgets["opacity"].setValue(int(d.get("opacity", 255)))
            idx = widgets["background"].findData(str(d.get("background", "")))
            widgets["background"].setCurrentIndex(max(0, idx))
            widgets["parallax_x"].setValue(float(d.get("parallax_x", 1.0)))
            widgets["fixed"].setChecked(bool(d.get("fixed", False)))
            widgets["repeat_x"].setChecked(bool(d.get("repeat_x", False)))
            for w in uniform_widgets:
                w.blockSignals(False)
            if i == 0:
                self.parallax_bands_box.setVisible(widgets["enabled"].isChecked())
            else:
                self._load_layer_bands(i, d)
                widgets["bands"]["box"].setVisible(widgets["enabled"].isChecked())

    def _refresh_tileset_combos(self, palette_rel: str) -> None:
        stems = list_tileset_stems_for_palette(self.project_root, palette_rel)
        for widgets in self.tile_layer_rows:
            combo = widgets["tileset"]
            current = combo.currentText()
            combo.blockSignals(True)
            combo.clear()
            combo.addItem("", "")
            combo.addItems(stems)
            idx = combo.findText(current)
            combo.setCurrentIndex(max(0, idx))
            combo.blockSignals(False)

    def _load_tile_layers(self, row: dict[str, Any]) -> None:
        layers = row.get("tile_layers") or []
        for i, widgets in enumerate(self.tile_layer_rows):
            d = layers[i] if i < len(layers) and isinstance(layers[i], dict) else {}
            widgets["enabled"].blockSignals(True)
            widgets["enabled"].setChecked(bool(d.get("enabled")))
            widgets["enabled"].blockSignals(False)
            combo = widgets["tileset"]
            combo.blockSignals(True)
            ts = str(d.get("tileset", ""))
            idx = combo.findText(ts)
            if idx < 0 and ts:
                combo.addItem(ts)
                idx = combo.findText(ts)
            combo.setCurrentIndex(max(0, idx))
            combo.blockSignals(False)
            self._update_tile_layer_warning(i)
        self._load_collision_layer(row)

    def _load_collision_layer(self, row: dict[str, Any]) -> None:
        layer = normalize_collision_tile_layer(row.get("collision_tile_layer", 0))
        self.combo_collision_layer.blockSignals(True)
        idx = self.combo_collision_layer.findData(layer)
        self.combo_collision_layer.setCurrentIndex(max(0, idx))
        self.combo_collision_layer.blockSignals(False)

    def _refresh_object_combo(self, palette_rel: str) -> None:
        self._object_catalog_ids = list_object_ids_for_scene_palette(self.project_root, palette_rel)
        self._apply_object_filter()

    def _apply_object_filter(self) -> None:
        needle = self.edit_object_filter.text().strip().lower()
        ids = [oid for oid in self._object_catalog_ids if needle in oid.lower()] if needle else self._object_catalog_ids
        self.list_object_catalog.blockSignals(True)
        self.list_object_catalog.clear()
        for oid in ids:
            icon = _object_list_icon(self.project_root, oid)
            self.list_object_catalog.addItem(QListWidgetItem(icon, oid))
        self.list_object_catalog.blockSignals(False)

    @staticmethod
    def _object_list_item_text(p: dict[str, Any]) -> str:
        iid = str(p.get("id", ""))
        oid = str(p.get("object", ""))
        tags = [str(t) for t in (p.get("tags") or []) if isinstance(t, str)]
        tag_suffix = f"  #{','.join(tags)}" if tags else ""
        return f"{iid}  [{oid}]  ({p.get('x', 0)}, {p.get('y', 0)}){tag_suffix}"

    def _load_objects(self, row: dict[str, Any]) -> None:
        self.list_objects.blockSignals(True)
        self.list_objects.clear()
        for p in row.get("objects") or []:
            if not isinstance(p, dict):
                continue
            icon = _object_list_icon(self.project_root, str(p.get("object", "")))
            item = QListWidgetItem(icon, self._object_list_item_text(p))
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            item.setCheckState(Qt.CheckState.Checked if p.get("visible", True) else Qt.CheckState.Unchecked)
            self.list_objects.addItem(item)
        self.list_objects.blockSignals(False)
        self._refresh_link_problems(row)
        if hasattr(self, "lbl_hier_objects"):
            self._refresh_hierarchy_counts()
            self._inspector_lost_selection()

    def _refresh_link_problems(self, row: dict[str, Any]) -> None:
        problems = scene_link_problems(row.get("objects") or [])
        lines = [
            tr(f"scene.link_problem_{reason}", id=iid, name=name, n=FIRMWARE_INSTANCE_ID_MAX_LEN)
            for iid, name, reason in problems
        ]
        self.lbl_link_problems.setText("\n".join("⚠ " + line for line in lines))
        self.lbl_link_problems.setVisible(bool(lines))

    def _refresh_label_font_combo(self) -> None:
        current = self.combo_label_font.currentText()
        self.combo_label_font.blockSignals(True)
        self.combo_label_font.clear()
        self.combo_label_font.addItems(list_font_json_stems(self.project_root))
        idx = self.combo_label_font.findText(current)
        self.combo_label_font.setCurrentIndex(max(0, idx))
        self.combo_label_font.blockSignals(False)

    def _refresh_label_color_grid(self, palette_rel: str) -> None:
        """spec/scene-text-labels-v0.md: color_index de una etiqueta se resuelve contra la
        paleta ACTIVA de la escena en tiempo de ejecucion (igual que color_index de capas de
        fondo/tiles), no contra la paleta propia de la fuente -- por eso el grid usa los
        colores de la escena, no los de fonts.read_font_file(...)['palette']."""
        pal_path = (self.project_root / palette_rel).resolve() if palette_rel else None
        rgbs, _ = load_palette_rgb01_for_preview(pal_path if pal_path and pal_path.is_file() else None)
        colors = [(round(r * 255), round(g * 255), round(b * 255)) for r, g, b in rgbs]
        if len(colors) < PALETTE_SIZE:
            colors += [(0, 0, 0)] * (PALETTE_SIZE - len(colors))
        self.grid_label_color.set_colors(colors[:PALETTE_SIZE])

    @staticmethod
    def _label_list_item_text(lbl: dict[str, Any]) -> str:
        blink_ms = int(lbl.get("blink_ms", 0) or 0)
        blink_suffix = f"  [blink {blink_ms}ms]" if blink_ms > 0 else ""
        return f"{lbl.get('id', '')}  \"{lbl.get('text', '')}\"  ({lbl.get('x', 0)}, {lbl.get('y', 0)}){blink_suffix}"

    def _load_text_labels(self, row: dict[str, Any]) -> None:
        self.list_labels.blockSignals(True)
        self.list_labels.clear()
        for lbl in row.get("text_labels") or []:
            if not isinstance(lbl, dict):
                continue
            self.list_labels.addItem(self._label_list_item_text(lbl))
        self.list_labels.blockSignals(False)
        if hasattr(self, "lbl_hier_labels"):
            self._refresh_hierarchy_counts()
            self._inspector_lost_selection()

    def _load_camera(self, row: dict[str, Any]) -> None:
        cam = row.get("camera") or {}
        hud = cam.get("hud_border") or {}
        self.combo_camera_mode.blockSignals(True)
        self.spin_cam_x.blockSignals(True)
        self.spin_cam_y.blockSignals(True)
        self.edit_cam_target.blockSignals(True)
        self.spin_cam_margin_x.blockSignals(True)
        self.spin_cam_margin_y.blockSignals(True)
        self.spin_hud_top.blockSignals(True)
        self.spin_hud_bottom.blockSignals(True)
        self.spin_hud_left.blockSignals(True)
        self.spin_hud_right.blockSignals(True)
        self.spin_hud_bg.blockSignals(True)
        self.chk_hud_overlay.blockSignals(True)
        idx = self.combo_camera_mode.findText(str(cam.get("mode", CAMERA_MODE_FOLLOW)))
        self.combo_camera_mode.setCurrentIndex(max(0, idx))
        self.spin_cam_x.setValue(int(cam.get("x", 0)))
        self.spin_cam_y.setValue(int(cam.get("y", 0)))
        self.edit_cam_target.setText(str(cam.get("target", "")))
        self.spin_cam_margin_x.setValue(int(cam.get("margin_x", 64)))
        self.spin_cam_margin_y.setValue(int(cam.get("margin_y", 48)))
        self.spin_hud_top.setValue(int(hud.get("top", 0) or 0))
        self.spin_hud_bottom.setValue(int(hud.get("bottom", 0) or 0))
        self.spin_hud_left.setValue(int(hud.get("left", 0) or 0))
        self.spin_hud_right.setValue(int(hud.get("right", 0) or 0))
        hud_bg_raw = hud.get("bg_color_index", -1)
        try:
            hud_bg = int(hud_bg_raw)
        except (TypeError, ValueError):
            hud_bg = -1
        if hud_bg < -1 or hud_bg > 30:
            hud_bg = -1
        self.spin_hud_bg.setValue(hud_bg)
        self.chk_hud_overlay.setChecked(bool(hud.get("overlay", False)))
        self.combo_camera_mode.blockSignals(False)
        self.spin_cam_x.blockSignals(False)
        self.spin_cam_y.blockSignals(False)
        self.edit_cam_target.blockSignals(False)
        self.spin_cam_margin_x.blockSignals(False)
        self.spin_cam_margin_y.blockSignals(False)
        self.spin_hud_top.blockSignals(False)
        self.spin_hud_bottom.blockSignals(False)
        self.spin_hud_left.blockSignals(False)
        self.spin_hud_right.blockSignals(False)
        self.spin_hud_bg.blockSignals(False)
        self.chk_hud_overlay.blockSignals(False)

    def _load_gui_layers_autoshow(self, row: dict[str, Any]) -> None:
        """Reconstruye el checklist de capas GUI para la escena activa.
        La lista de stems se re-consulta cada vez (una capa nueva creada en el editor de GUI
        aparece al reabrir la escena sin necesidad de reiniciar la app)."""
        raw = row.get("gui_layers_autoshow") or []
        selected: set[str] = set()
        if isinstance(raw, list):
            for item in raw:
                if isinstance(item, str) and item.strip():
                    selected.add(item.strip())
        self.list_gui_layers_autoshow.blockSignals(True)
        try:
            self.list_gui_layers_autoshow.clear()
            for stem in list_gui_layer_stems(self.project_root):
                lwi = QListWidgetItem(stem)
                lwi.setFlags(lwi.flags() | Qt.ItemFlag.ItemIsUserCheckable)
                lwi.setCheckState(
                    Qt.CheckState.Checked if stem in selected else Qt.CheckState.Unchecked
                )
                self.list_gui_layers_autoshow.addItem(lwi)
            # Preserva ids seleccionados que ya no existen en el proyecto -- mostrados con
            # aviso para que el autor los limpie o cree la capa faltante. Sin este renglon,
            # abrir + guardar los borraria silenciosamente.
            existing = {
                self.list_gui_layers_autoshow.item(i).text()
                for i in range(self.list_gui_layers_autoshow.count())
            }
            for missing in sorted(selected - existing):
                lwi = QListWidgetItem(f"{missing}  ({tr('scene.gui_layers_missing_suffix')})")
                lwi.setData(Qt.ItemDataRole.UserRole, missing)
                lwi.setFlags(lwi.flags() | Qt.ItemFlag.ItemIsUserCheckable)
                lwi.setCheckState(Qt.CheckState.Checked)
                lwi.setForeground(Qt.GlobalColor.darkYellow)
                self.list_gui_layers_autoshow.addItem(lwi)
        finally:
            self.list_gui_layers_autoshow.blockSignals(False)

    def _collect_gui_layers_autoshow(self) -> list[str]:
        out: list[str] = []
        for i in range(self.list_gui_layers_autoshow.count()):
            lwi = self.list_gui_layers_autoshow.item(i)
            if lwi.checkState() != Qt.CheckState.Checked:
                continue
            # Items faltantes guardan el id real en UserRole; los normales lo llevan en text().
            raw = lwi.data(Qt.ItemDataRole.UserRole)
            stem = raw if isinstance(raw, str) and raw else lwi.text()
            out.append(str(stem))
        return out

    def _on_gui_layers_autoshow_changed(self, _item: QListWidgetItem) -> None:
        if self._suspend:
            return
        row = self._current_row()
        if row is None:
            return
        row["gui_layers_autoshow"] = self._collect_gui_layers_autoshow()
        self._mark_dirty()

    def _action_scaffold_hud_layer(self, side: str) -> None:
        """Crea (o abre, si ya existe) la capa GUI que rellena la franja HUD del lado `side`
        para la escena activa. Idempotente: si el archivo ya existe se reutiliza, no se
        sobreescribe (para no perder cambios que el autor haya hecho a mano en el editor
        de capas GUI)."""
        row = self._current_row()
        if row is None:
            return
        hud_top = self.spin_hud_top.value()
        hud_bottom = self.spin_hud_bottom.value()
        hud_left = self.spin_hud_left.value()
        hud_right = self.spin_hud_right.value()
        size_map = {"top": hud_top, "bottom": hud_bottom, "left": hud_left, "right": hud_right}
        if size_map.get(side, 0) <= 0:
            QMessageBox.information(
                self,
                tr("scene.hud_scaffold_title"),
                tr("scene.hud_scaffold_zero_border", side=side),
            )
            return
        scene_id = str(row.get("id") or "").strip()
        stem = hud_layer_stem(scene_id, side)
        target = self.project_root / "guilayers" / f"{stem}.json"
        created = False
        if not target.is_file():
            x, y, w, h = compute_hud_layer_rect(
                side,
                hud_top,
                hud_bottom,
                hud_left,
                hud_right,
                w=self._viewport_w,
                h=self._viewport_h,
            )
            layer = GuiLayer(
                id=stem,
                x=x, y=y, w=w, h=h,
                bg_color_index=HUD_LAYER_DEFAULT_BG_COLOR_INDEX,
                z=HUD_LAYER_DEFAULT_Z,
            )
            try:
                write_gui_layer_file(self.project_root, layer)
            except OSError as e:
                QMessageBox.warning(self, tr("scene.hud_scaffold_title"), str(e))
                return
            created = True
        # Asegurar que el stem este en la lista auto-show de esta escena (idempotente).
        current = list(row.get("gui_layers_autoshow") or [])
        if stem not in current:
            current.append(stem)
            row["gui_layers_autoshow"] = current
            self._mark_dirty()
        self._load_gui_layers_autoshow(row)
        # Log discreto en el status bar (evita popup que interrumpa el flujo cuando existia
        # pero interrumpe SI se acaba de crear para confirmar la accion).
        if created:
            self.lbl_status.setText(tr("scene.hud_scaffold_created", stem=stem))
        self.request_open_gui_layer.emit(stem)

    @staticmethod
    def _parallax_band_summary(d: dict[str, Any]) -> str:
        y0 = int(d.get("y0", 0))
        y1 = int(d.get("y1", 0))
        px = float(d.get("parallax_x", 1.0))
        extra = []
        if d.get("fixed"):
            extra.append(tr("scene.parallax_fixed_label"))
        if d.get("repeat_x"):
            extra.append(tr("scene.parallax_repeat_x_label"))
        suffix = f"  ({', '.join(extra)})" if extra else ""
        return f"Y {y0}-{y1}  x{px:.2f}{suffix}"

    def _set_parallax_controls_enabled(self, enabled: bool) -> None:
        for w in self._parallax_editor_widgets:
            w.setEnabled(enabled)
        if not enabled:
            self._load_parallax_band_editor(None)

    def _load_parallax_band_editor(self, d: dict[str, Any] | None) -> None:
        """Rellena el sub-panel de edicion con la banda `d` seleccionada, o lo limpia/
        deshabilita si `d` es None (nada seleccionado en la lista)."""
        widgets = (
            self.spin_parallax_y0,
            self.spin_parallax_y1,
            self.spin_parallax_x,
            self.chk_parallax_fixed,
            self.chk_parallax_repeat_x,
        )
        for w in widgets:
            w.blockSignals(True)
        vals = d or {}
        self.spin_parallax_y0.setValue(int(vals.get("y0", 0)))
        self.spin_parallax_y1.setValue(int(vals.get("y1", 0)))
        self.spin_parallax_x.setValue(float(vals.get("parallax_x", 1.0)))
        self.chk_parallax_fixed.setChecked(bool(vals.get("fixed", False)))
        self.chk_parallax_repeat_x.setChecked(bool(vals.get("repeat_x", False)))
        for w in widgets:
            w.blockSignals(False)
            w.setEnabled(d is not None and self.chk_parallax_enabled.isChecked())

    def _load_parallax_bands(self, row: dict[str, Any]) -> None:
        bands = row.get("parallax_bands")
        has_bands = isinstance(bands, list)
        self.chk_parallax_enabled.blockSignals(True)
        self.chk_parallax_enabled.setChecked(has_bands)
        self.chk_parallax_enabled.blockSignals(False)
        self.list_parallax_bands.blockSignals(True)
        self.list_parallax_bands.clear()
        if has_bands:
            for d in bands:
                if isinstance(d, dict):
                    self.list_parallax_bands.addItem(self._parallax_band_summary(d))
        self.list_parallax_bands.blockSignals(False)
        self._set_parallax_controls_enabled(has_bands)
        self._load_parallax_band_editor(None)

    def _refresh_tile_picker(self) -> None:
        row = self._current_row()
        if row is None or self._paint_layer is None:
            self.tile_picker.clear()
            return
        layers = row.get("tile_layers") or []
        if self._paint_layer >= len(layers):
            self.tile_picker.clear()
            return
        stem = str(layers[self._paint_layer].get("tileset", "")).strip()
        if not stem:
            self.tile_picker.clear()
            return
        try:
            data = read_tileset_file(self.project_root, stem)
        except ValueError:
            self.tile_picker.clear()
            return
        tiles = parse_tileset_all_tiles(data, fill_index=1)
        palette_rel = str(row.get("palette", ""))
        pal_path = (self.project_root / palette_rel).resolve() if palette_rel else None
        rgbs, _ = load_palette_rgb01_for_preview(pal_path if pal_path and pal_path.is_file() else None)
        self.tile_picker.set_tiles(tiles, rgbs)
        self.tile_picker.select_index(min(self._paint_tile_index, len(tiles) - 1) if tiles else 0)

    def _tile_cache_signature(self, row: dict[str, Any]) -> tuple[Any, ...]:
        """Firma barata de todo lo que invalida el cache de render de tiles por bloque
        entero (a diferencia de una sola celda pintada, que se invalida quirurgicamente
        en _on_canvas_cell_clicked): tamano de mundo, tile_px, y por capa enabled+tileset
        (el contenido de celdas NO entra aca a proposito -- eso es justo lo que el cache
        por bloque existe para no tener que invalidar entero)."""
        layers = row.get("tile_layers") or []
        layer_sig = tuple(
            (bool(ly.get("enabled")), str(ly.get("tileset", ""))) if isinstance(ly, dict) else (False, "")
            for ly in layers
        )
        return (
            int(row.get("world_steps_x", 1)),
            int(row.get("world_steps_y", 1)),
            self._tile_px,
            layer_sig,
        )

    def _refresh_canvas(self) -> None:
        row = self._current_row()
        if row is None:
            self.canvas.set_frame(QImage(), 0, 0)
            self.canvas.paintable = False
            self.canvas.object_mode = False
            return
        sig = self._tile_cache_signature(row)
        if sig != self._tile_cache_signature_value:
            self._tile_block_cache.clear()
            self._tile_cache_signature_value = sig
        selected_band = self.list_parallax_bands.currentRow()
        selected_object = self.list_objects.currentRow()
        selected_label = self.list_labels.currentRow()
        rgba, fw, fh = render_scene_rgba(
            self.project_root,
            row,
            self._tile_px,
            viewport_w=self._viewport_w,
            viewport_h=self._viewport_h,
            paint_layer_index=self._paint_layer,
            hover_cell=self._hover_cell,
            selected_parallax_band_index=selected_band if selected_band >= 0 else None,
            selected_object_index=selected_object if selected_object >= 0 else None,
            selected_text_label_index=selected_label if selected_label >= 0 else None,
            tile_block_cache=self._tile_block_cache,
        )
        img = _rgba_floats_to_qimage(rgba, fw, fh)
        self.canvas.set_frame(img, fw, fh)
        self.zoom.apply_fit()
        self.canvas.paintable = self._paint_layer is not None
        self.canvas.object_mode = self._paint_layer is None

    def _mark_dirty(self) -> None:
        self._dirty = True
        self.lbl_status.setText(tr("common.unsaved_changes"))
        # Un checkpoint por mark_dirty basta en toda la escena EXCEPTO el pincel de
        # tiles al arrastrar (_on_canvas_cell_clicked evita llamar a _mark_dirty por
        # celda y usa SceneCanvas.stroke_finished en su lugar -- ver mas abajo).
        self._commit_history()

    # ------------------------------------------------------------------
    # Undo/redo
    # ------------------------------------------------------------------

    def _snapshot(self) -> dict[str, Any] | None:
        return self._current_row()

    def _commit_history(self) -> None:
        if self._restoring:
            return
        row = self._current_row()
        if row is not None:
            self._history.commit(row)

    def _restore(self, state: dict[str, Any]) -> None:
        self._restoring = True
        try:
            self._scenes[self._current_index] = state
            self._load_current_into_form()
        finally:
            self._restoring = False
        self._dirty = True
        self.lbl_status.setText(tr("common.unsaved_changes"))

    def _flush_nudge(self) -> None:
        if self._nudge_timer.isActive():
            self._nudge_timer.stop()
            self._commit_history()

    def undo(self) -> None:
        self._flush_nudge()
        state = self._history.undo()
        if state is not None:
            self._restore(state)

    def redo(self) -> None:
        self._flush_nudge()
        state = self._history.redo()
        if state is not None:
            self._restore(state)

    # ------------------------------------------------------------------
    # Slots — scene management
    # ------------------------------------------------------------------

    def _on_scene_combo_changed(self, index: int) -> None:
        if self._suspend or index < 0:
            return
        self._current_index = index
        self._paint_layer = None
        self.combo_paint_layer.blockSignals(True)
        self.combo_paint_layer.setCurrentIndex(0)
        self.combo_paint_layer.blockSignals(False)
        self._load_current_into_form()
        self._history.reset(self._snapshot())

    def _action_new_scene(self) -> None:
        sid, ok = QInputDialog.getText(self, tr("scene.new_scene_title"), tr("scene.new_scene_id_label"))
        if not ok or not sid.strip():
            return
        sid = sid.strip()
        if any(s["id"] == sid for s in self._scenes):
            QMessageBox.warning(self, tr("scene.new_scene_title"), tr("scene.new_scene_exists", sid=repr(sid)))
            return
        rels = list_palette_relpaths(self.project_root)
        if not rels:
            QMessageBox.warning(self, tr("scene.new_scene_title"), tr("common.no_palettes"))
            return
        pal, ok = QInputDialog.getItem(self, tr("scene.new_scene_title"), tr("scene.palette_label"), rels, 0, False)
        if not ok:
            return
        self._scenes.append(_new_scene_row(sid, pal, self._tile_px))
        self._current_index = len(self._scenes) - 1
        self._mark_dirty()
        self._refresh_scene_combo()
        self._load_current_into_form()
        self._history.reset(self._snapshot())

    def _action_delete_scene(self) -> None:
        row = self._current_row()
        if row is None:
            return
        if len(self._scenes) <= 1:
            QMessageBox.warning(self, tr("scene.delete_confirm_title"), tr("scene.delete_min_scenes"))
            return
        if (
            QMessageBox.question(self, tr("scene.delete_confirm_title"), tr("scene.delete_confirm_msg", sid=repr(row["id"])))
            != QMessageBox.StandardButton.Yes
        ):
            return
        del self._scenes[self._current_index]
        if self._active_id == row["id"]:
            self._active_id = self._scenes[0]["id"]
        self._current_index = min(self._current_index, len(self._scenes) - 1)
        self._mark_dirty()
        self._refresh_scene_combo()
        self._load_current_into_form()
        self._history.reset(self._snapshot())

    def _action_set_active(self) -> None:
        row = self._current_row()
        if row is None:
            return
        self._active_id = row["id"]
        self._mark_dirty()
        self._refresh_scene_combo()

    # ------------------------------------------------------------------
    # Slots — properties
    # ------------------------------------------------------------------

    def _on_palette_changed(self, text: str) -> None:
        if self._suspend:
            return
        row = self._current_row()
        if row is None or not text:
            return
        row["palette"] = text
        self._mark_dirty()
        self._refresh_bg_layer_combos(text)
        self._refresh_tileset_combos(text)
        self._refresh_object_combo(text)
        self._refresh_label_color_grid(text)
        self._refresh_tile_picker()
        self._refresh_canvas()

    def _on_script_edited(self) -> None:
        row = self._current_row()
        if row is None:
            return
        row["script"] = self.edit_script.text().strip() or row["id"]
        self._mark_dirty()
        self._refresh_script_button_state()

    def _refresh_script_button_state(self) -> None:
        """spec/lua/object-script-v0.md: scripts/<stem>.lua es un archivo aparte del manifest
        (creado/editado fuera de TurtleStudio, o con este boton) -- el boton "Crear" solo se
        muestra cuando el archivo todavia no existe."""
        row = self._current_row()
        if row is None:
            self.btn_create_script.setVisible(False)
            return
        stem = self.edit_script.text().strip() or str(row.get("id", ""))
        exists = bool(stem) and (self.project_root / "scripts" / f"{stem}.lua").is_file()
        self.btn_create_script.setVisible(not exists)
        self.btn_create_script.setEnabled(bool(stem))

    def _action_create_scene_script(self) -> None:
        row = self._current_row()
        if row is None:
            return
        stem = self.edit_script.text().strip() or str(row.get("id", ""))
        try:
            ensure_scene_script_file(self.project_root, stem)
        except ValueError as e:
            QMessageBox.warning(self, tr("common.error"), str(e))
            return
        self._refresh_script_button_state()

    def _on_world_steps_changed(self, _value: int) -> None:
        if self._suspend:
            return
        row = self._current_row()
        if row is None:
            return
        row["world_steps_x"] = self.spin_world_x.value()
        row["world_steps_y"] = self.spin_world_y.value()
        ww, wh = scene_world_pixel_size(
            row["world_steps_x"], row["world_steps_y"], base_w=self._viewport_w, base_h=self._viewport_h
        )
        layers = parse_tile_layers(row.get("tile_layers"), tile_px=self._tile_px, world_w=ww, world_h=wh)
        row["tile_layers"] = tile_layers_to_json_list(layers)
        if isinstance(row.get("parallax_bands"), list):
            # Reacota y0/y1 al nuevo alto de mundo; no usar apply_scene_parallax_bands_to_row
            # aqui porque una lista vacia (bandas activas pero sin ninguna aun) borraria el
            # campo entero y desactivaria sin querer el checkbox del grupo.
            bands = parse_scene_parallax_bands_from_row(row, world_h=wh)
            row["parallax_bands"] = scene_parallax_bands_to_json(bands)
        self._load_parallax_bands(row)
        self._mark_dirty()
        self._refresh_canvas()

    # ------------------------------------------------------------------
    # Slots — background
    # ------------------------------------------------------------------

    def _on_bg_layer_changed(self, _index: int) -> None:
        if self._suspend:
            return
        row = self._current_row()
        if row is None:
            return
        # Este handler reconstruye las 4 entradas enteras a partir de los widgets uniformes
        # cada vez que cualquiera de ellos cambia -- "parallax_bands" (capas 2-4) no tiene
        # widget uniforme propio, asi que hay que preservarlo de la entrada existente o se
        # perderia con la primera edicion de color/opacidad/etc. de esa capa.
        existing = row.get("background_layers") or []
        layers = []
        for i, widgets in enumerate(self.bg_layer_rows):
            d: dict[str, Any] = {
                "enabled": widgets["enabled"].isChecked(),
                "color_index": widgets["color"].value(),
                "opacity": widgets["opacity"].value(),
                "background": widgets["background"].currentData() or "",
                "parallax_x": widgets["parallax_x"].value(),
                "fixed": widgets["fixed"].isChecked(),
                "repeat_x": widgets["repeat_x"].isChecked(),
            }
            if i < len(existing) and isinstance(existing[i], dict):
                prev_bands = existing[i].get("parallax_bands")
                if isinstance(prev_bands, list):
                    d["parallax_bands"] = prev_bands
            layers.append(d)
        row["background_layers"] = layers
        self._mark_dirty()
        self._refresh_canvas()

    def _layer_band_widgets(self, layer_idx: int) -> dict[str, Any]:
        return self.bg_layer_rows[layer_idx]["bands"]

    def _load_layer_bands(self, layer_idx: int, d: dict[str, Any]) -> None:
        w = self._layer_band_widgets(layer_idx)
        bands = d.get("parallax_bands")
        has_bands = isinstance(bands, list)
        w["enabled"].blockSignals(True)
        w["enabled"].setChecked(has_bands)
        w["enabled"].blockSignals(False)
        w["list"].blockSignals(True)
        w["list"].clear()
        if has_bands:
            for b in bands:
                if isinstance(b, dict):
                    w["list"].addItem(self._parallax_band_summary(b))
        w["list"].blockSignals(False)
        self._set_layer_band_controls_enabled(layer_idx, has_bands)
        self._load_layer_band_editor(layer_idx, None)

    def _set_layer_band_controls_enabled(self, layer_idx: int, enabled: bool) -> None:
        w = self._layer_band_widgets(layer_idx)
        for widget in w["editor_widgets"]:
            widget.setEnabled(enabled)
        if not enabled:
            self._load_layer_band_editor(layer_idx, None)

    def _load_layer_band_editor(self, layer_idx: int, d: dict[str, Any] | None) -> None:
        w = self._layer_band_widgets(layer_idx)
        fields = (w["y0"], w["y1"], w["x"], w["fixed"], w["repeat_x"])
        for widget in fields:
            widget.blockSignals(True)
        vals = d or {}
        w["y0"].setValue(int(vals.get("y0", 0)))
        w["y1"].setValue(int(vals.get("y1", 0)))
        w["x"].setValue(float(vals.get("parallax_x", 1.0)))
        w["fixed"].setChecked(bool(vals.get("fixed", False)))
        w["repeat_x"].setChecked(bool(vals.get("repeat_x", False)))
        for widget in fields:
            widget.blockSignals(False)
            widget.setEnabled(d is not None and w["enabled"].isChecked())

    def _bands_enabled_layer_count(self, row: dict[str, Any]) -> int:
        """Capas (0-4) con bandas de parallax activas -- capa 1 via row["parallax_bands"],
        capas 2-4 via su propio background_layers[i]["parallax_bands"] (spec/scene-v1.md)."""
        count = 1 if isinstance(row.get("parallax_bands"), list) else 0
        layers = row.get("background_layers")
        if isinstance(layers, list):
            for i, ly in enumerate(layers):
                if i == 0 or not isinstance(ly, dict):
                    continue
                if isinstance(ly.get("parallax_bands"), list):
                    count += 1
        return count

    def _warn_if_multiple_bands_layers(self) -> None:
        row = self._current_row()
        if row is None:
            return
        if self._bands_enabled_layer_count(row) > 1:
            QMessageBox.warning(
                self, tr("scene.parallax_group"), tr("scene.parallax_multi_layer_perf_warning")
            )

    def _on_layer_bands_enabled_toggled(self, layer_idx: int, checked: bool) -> None:
        if self._suspend:
            return
        row = self._current_row()
        if row is None:
            return
        layers = row.get("background_layers")
        if not isinstance(layers, list) or layer_idx >= len(layers):
            return
        d = layers[layer_idx]
        if not isinstance(d, dict):
            return
        if checked:
            if not isinstance(d.get("parallax_bands"), list):
                d["parallax_bands"] = []
        else:
            d.pop("parallax_bands", None)
        self._mark_dirty()
        self._load_layer_bands(layer_idx, d)
        self._refresh_canvas()
        if checked:
            self._warn_if_multiple_bands_layers()

    def _action_add_layer_band(self, layer_idx: int) -> None:
        row = self._current_row()
        if row is None:
            return
        layers = row.get("background_layers")
        if not isinstance(layers, list) or layer_idx >= len(layers):
            return
        d = layers[layer_idx]
        bands = d.get("parallax_bands") if isinstance(d, dict) else None
        if not isinstance(bands, list):
            return
        if len(bands) >= MAX_PARALLAX_BANDS:
            QMessageBox.warning(
                self, tr("scene.parallax_group"), tr("scene.parallax_max_bands", n=MAX_PARALLAX_BANDS)
            )
            return
        wh = self._parallax_world_h(row)
        bands.append(scene_parallax_band_to_json(clamp_parallax_band(SceneParallaxBand(), world_h=wh)))
        self._mark_dirty()
        self._load_layer_bands(layer_idx, d)
        self._layer_band_widgets(layer_idx)["list"].setCurrentRow(len(bands) - 1)
        self._refresh_canvas()

    def _action_remove_layer_band(self, layer_idx: int) -> None:
        row = self._current_row()
        if row is None:
            return
        layers = row.get("background_layers")
        if not isinstance(layers, list) or layer_idx >= len(layers):
            return
        d = layers[layer_idx]
        bands = d.get("parallax_bands") if isinstance(d, dict) else None
        if not isinstance(bands, list):
            return
        idx = self._layer_band_widgets(layer_idx)["list"].currentRow()
        if 0 <= idx < len(bands):
            del bands[idx]
            self._mark_dirty()
            self._load_layer_bands(layer_idx, d)
            self._refresh_canvas()

    def _on_layer_band_selected(self, layer_idx: int, index: int) -> None:
        row = self._current_row()
        if row is None:
            return
        layers = row.get("background_layers")
        d = layers[layer_idx] if isinstance(layers, list) and layer_idx < len(layers) else None
        bands = d.get("parallax_bands") if isinstance(d, dict) else None
        band = bands[index] if isinstance(bands, list) and 0 <= index < len(bands) else None
        self._load_layer_band_editor(layer_idx, band)

    def _on_layer_band_edited(self, layer_idx: int, *_args: Any) -> None:
        row = self._current_row()
        if row is None:
            return
        layers = row.get("background_layers")
        if not isinstance(layers, list) or layer_idx >= len(layers):
            return
        d = layers[layer_idx]
        bands = d.get("parallax_bands") if isinstance(d, dict) else None
        w = self._layer_band_widgets(layer_idx)
        idx = w["list"].currentRow()
        if not isinstance(bands, list) or not (0 <= idx < len(bands)):
            return
        wh = self._parallax_world_h(row)
        raw = SceneParallaxBand(
            y0=w["y0"].value(),
            y1=w["y1"].value(),
            parallax_x=w["x"].value(),
            fixed=w["fixed"].isChecked(),
            repeat_x=w["repeat_x"].isChecked(),
        )
        bands[idx] = scene_parallax_band_to_json(clamp_parallax_band(raw, world_h=wh))
        w["list"].blockSignals(True)
        w["list"].item(idx).setText(self._parallax_band_summary(bands[idx]))
        w["list"].blockSignals(False)
        self._mark_dirty()
        self._refresh_canvas()

    # ------------------------------------------------------------------
    # Slots — tile layers / painting
    # ------------------------------------------------------------------

    def _on_tile_layer_changed(self, _index: int) -> None:
        if self._suspend:
            return
        row = self._current_row()
        if row is None:
            return
        layers = row.get("tile_layers") or []
        for i, widgets in enumerate(self.tile_layer_rows):
            self._update_tile_layer_warning(i)
            if i >= len(layers):
                continue
            layers[i]["enabled"] = widgets["enabled"].isChecked()
            layers[i]["tileset"] = widgets["tileset"].currentText()
        self._mark_dirty()
        if self._paint_layer is not None:
            self._refresh_tile_picker()
        self._refresh_canvas()

    def _on_collision_tile_layer_changed(self, _index: int) -> None:
        if self._suspend:
            return
        row = self._current_row()
        if row is None:
            return
        row["collision_tile_layer"] = normalize_collision_tile_layer(
            self.combo_collision_layer.currentData()
        )
        self._mark_dirty()

    def _on_mode_toggled(self, draw_checked: bool) -> None:
        self.draw_tools_row.setVisible(draw_checked)
        self.tile_picker.setVisible(draw_checked)
        if draw_checked:
            if self.combo_paint_layer.currentData() is None:
                # Sin esto la combo se queda en "Ninguna (solo vista)" y ninguna
                # herramienta (pincel incluido) pinta hasta elegir capa a mano --
                # entrar en modo Dibujar debe dejar el pincel listo de inmediato.
                self.combo_paint_layer.setCurrentIndex(self._first_paintable_layer_combo_index())
            return
        # Volver a modo Editor: se sale de pintura de tiles, sin importar la capa elegida.
        self.combo_paint_layer.blockSignals(True)
        self.combo_paint_layer.setCurrentIndex(0)
        self.combo_paint_layer.blockSignals(False)
        self._paint_layer = None
        self._hover_cell = None
        self._refresh_tile_picker()
        self._refresh_canvas()

    def _first_paintable_layer_combo_index(self) -> int:
        """combo_paint_layer index for the first tile layer with a tileset assigned,
        falling back to Layer 1 (index 1) if none has one yet."""
        row = self._current_row()
        layers = row.get("tile_layers") if row else None
        if isinstance(layers, list):
            for i, ld in enumerate(layers):
                if isinstance(ld, dict) and str(ld.get("tileset", "")).strip():
                    return i + 1
        return 1 if self.combo_paint_layer.count() > 1 else 0

    def _on_paint_tool_changed(self, tool: str) -> None:
        self._paint_tool = tool
        # El borrador solo tiene sentido pintando (pincel/cubo); el cuentagotas solo lee.
        self.chk_erase.setEnabled(tool != "eyedropper")
        self._update_current_tool_icon()

    def _update_current_tool_icon(self) -> None:
        self.lbl_current_tool_icon.setPixmap(_tool_icon(self._paint_tool, size=24).pixmap(QSize(24, 24)))

    def _tool_menu_specs(self) -> tuple[tuple[str, str, QPushButton], ...]:
        return (
            ("brush", "scene.tool_brush", self.btn_tool_brush),
            ("eyedropper", "scene.tool_eyedropper", self.btn_tool_eyedropper),
            ("bucket", "scene.tool_bucket", self.btn_tool_bucket),
        )

    def _build_tool_menu(self) -> tuple[QMenu, dict[Any, QPushButton]]:
        menu = QMenu(self)
        action_to_button: dict[Any, QPushButton] = {}
        for tool, label_key, btn in self._tool_menu_specs():
            act = menu.addAction(_tool_icon(tool), tr(label_key))
            act.setCheckable(True)
            act.setChecked(self._paint_tool == tool)
            action_to_button[act] = btn
        return menu, action_to_button

    def _on_canvas_context_menu(self, global_pos: Any) -> None:
        # Solo tiene sentido en modo Dibujar pintando una capa -- coincide con
        # self.canvas.paintable, que ya filtra el evento antes de emitir la senal.
        menu, action_to_button = self._build_tool_menu()
        chosen = menu.exec(global_pos)
        if chosen is not None and chosen in action_to_button:
            action_to_button[chosen].setChecked(True)

    def _on_paint_layer_combo_changed(self, _index: int) -> None:
        self._paint_layer = self.combo_paint_layer.currentData()
        self._hover_cell = None
        self._refresh_tile_picker()
        self._refresh_canvas()

    def _on_tile_picker_selected(self, index: int) -> None:
        self._paint_tile_index = index

    def _on_canvas_cell_clicked(self, sx: int, sy: int) -> None:
        row = self._current_row()
        if row is None or self._paint_layer is None:
            return
        layers = row.get("tile_layers") or []
        if self._paint_layer >= len(layers):
            return
        layer = layers[self._paint_layer]
        ws_x = int(row.get("world_steps_x", 1))
        ws_y = int(row.get("world_steps_y", 1))
        ww, wh = scene_world_pixel_size(ws_x, ws_y, base_w=self._viewport_w, base_h=self._viewport_h)
        cell = scene_coords_to_cell(sx, sy, tile_px=self._tile_px, world_w=ww, world_h=wh)
        if cell is None:
            return
        gx, gy = cell
        cells = layer.get("cells")
        if not isinstance(cells, list):
            return

        if self._paint_tool == "eyedropper":
            picked = get_cell_index(cells, gx, gy)
            if picked is not None and not is_transparent_palette_index(picked):
                self._paint_tile_index = picked
                self.tile_picker.select_index(picked)
            return

        tile_index = TRANSPARENT_PALETTE_INDEX if self.chk_erase.isChecked() else self._paint_tile_index
        if self._paint_tool == "bucket":
            flood_fill_cell_index(cells, gx, gy, tile_index)
            # El balde puede tocar celdas repartidas por varios bloques del cache; no
            # vale la pena rastrear cuales -- es un solo click, no el arrastre repetido
            # que el cache por bloque esta pensado para acelerar.
            self._tile_block_cache.clear()
        else:
            set_cell_index(cells, gx, gy, tile_index)
            # Pincel/borrador: se dispara un cell_clicked por celda tocada al arrastrar
            # -- invalidar solo el bloque de esa celda (no todo el cache) es lo que hace
            # que un trazo largo en un mundo de 8x8 pasos no re-camine los otros ~63
            # bloques en cada evento.
            self._tile_block_cache.pop(tile_block_key(gx, gy), None)
        # No _mark_dirty() aqui a proposito: se emite un cell_clicked por celda
        # tocada al arrastrar, y un checkpoint de historial por celda haria falta un
        # Ctrl+Z por celda para deshacer un solo trazo. SceneCanvas.stroke_finished
        # (mouseReleaseEvent) hace el commit una sola vez al soltar el boton.
        self._dirty = True
        self.lbl_status.setText(tr("common.unsaved_changes"))
        self._refresh_canvas()

    # ------------------------------------------------------------------
    # Slots — objects
    # ------------------------------------------------------------------

    def _action_add_object(self) -> None:
        item = self.list_object_catalog.currentItem()
        oid = item.text().strip() if item is not None else ""
        if not oid:
            return
        self._add_object_at(oid, self._viewport_w // 2, self._viewport_h // 2)

    def _on_object_drag_enter(self, oid: str) -> None:
        preview = _object_drag_preview_pixmap(self.project_root, oid)
        if preview is None:
            self.canvas.set_drag_preview_sprite(None, 0, 0)
            return
        pixmap, ox, oy = preview
        self.canvas.set_drag_preview_sprite(pixmap, ox, oy)

    def _on_object_dropped(self, oid: str, x: int, y: int) -> None:
        row = self._current_row()
        if row is None or oid not in self._object_catalog_ids:
            return
        ws_x = int(row.get("world_steps_x", 1))
        ws_y = int(row.get("world_steps_y", 1))
        ww, wh = scene_world_pixel_size(ws_x, ws_y, base_w=self._viewport_w, base_h=self._viewport_h)
        self._add_object_at(oid, max(0, min(ww - 1, x)), max(0, min(wh - 1, y)))

    def _add_object_at(self, oid: str, x: int, y: int) -> None:
        row = self._current_row()
        if row is None:
            return
        objs = row.get("objects")
        if not isinstance(objs, list):
            objs = []
            row["objects"] = objs
        existing_ids = {str(o.get("id", "")) for o in objs if isinstance(o, dict)}
        iid = next_unique_placement_id(oid, existing_ids)
        objs.append({"object": oid, "id": iid, "x": x, "y": y, "tags": [], "visible": True, "z_index": 0})
        self._mark_dirty()
        self._load_objects(row)
        # select the new instance, so the inspector shows it (refreshes the canvas)
        self.list_objects.setCurrentRow(len(objs) - 1)

    def _action_remove_object(self) -> None:
        row = self._current_row()
        if row is None:
            return
        idx = self.list_objects.currentRow()
        objs = row.get("objects") or []
        if 0 <= idx < len(objs):
            del objs[idx]
            self._mark_dirty()
            self._load_objects(row)
            self._refresh_canvas()

    def _on_object_visibility_changed(self, item: QListWidgetItem) -> None:
        row = self._current_row()
        if row is None:
            return
        idx = self.list_objects.row(item)
        objs = row.get("objects") or []
        if not (0 <= idx < len(objs)):
            return
        visible = item.checkState() == Qt.CheckState.Checked
        if bool(objs[idx].get("visible", True)) == visible:
            return
        objs[idx]["visible"] = visible
        self._mark_dirty()
        self._refresh_canvas()

    def _on_object_selected(self, index: int) -> None:
        row = self._current_row()
        if row is None:
            return
        objs = row.get("objects") or []
        if 0 <= index < len(objs):
            self._show_inspector("object")
            p = objs[index]
            self.spin_obj_x.blockSignals(True)
            self.spin_obj_y.blockSignals(True)
            self.spin_obj_z.blockSignals(True)
            self.spin_obj_x.setValue(int(p.get("x", 0)))
            self.spin_obj_y.setValue(int(p.get("y", 0)))
            self.spin_obj_z.setValue(int(p.get("z_index", 0)))
            self.spin_obj_x.blockSignals(False)
            self.spin_obj_y.blockSignals(False)
            self.spin_obj_z.blockSignals(False)
            self.edit_object_id.blockSignals(True)
            self.edit_object_id.setText(str(p.get("id", "")))
            self.edit_object_id.blockSignals(False)
            tags = [str(t) for t in (p.get("tags") or []) if isinstance(t, str)]
            self.edit_object_tags.blockSignals(True)
            self.edit_object_tags.setText(", ".join(tags))
            self.edit_object_tags.blockSignals(False)
            self.props_widget.load(p.get("props") or {})
            self._load_links_widget(objs, index)
        self._refresh_canvas()

    def _on_object_xy_changed(self, _value: int) -> None:
        row = self._current_row()
        if row is None:
            return
        idx = self.list_objects.currentRow()
        objs = row.get("objects") or []
        if not (0 <= idx < len(objs)):
            return
        objs[idx]["x"] = self.spin_obj_x.value()
        objs[idx]["y"] = self.spin_obj_y.value()
        self.list_objects.blockSignals(True)
        self.list_objects.item(idx).setText(self._object_list_item_text(objs[idx]))
        self.list_objects.blockSignals(False)
        self._mark_dirty()
        self._refresh_canvas()

    def _on_object_z_changed(self, _value: int) -> None:
        row = self._current_row()
        if row is None:
            return
        idx = self.list_objects.currentRow()
        objs = row.get("objects") or []
        if not (0 <= idx < len(objs)):
            return
        objs[idx]["z_index"] = self.spin_obj_z.value()
        self._mark_dirty()
        self._refresh_canvas()

    def _on_object_id_edited(self) -> None:
        row = self._current_row()
        if row is None:
            return
        idx = self.list_objects.currentRow()
        objs = row.get("objects") or []
        if not (0 <= idx < len(objs)):
            return
        raw_id = self.edit_object_id.text().strip()
        other_ids = {str(o.get("id", "")) for i, o in enumerate(objs) if i != idx and isinstance(o, dict)}
        try:
            iid = validate_placement_instance_id(raw_id)
        except ValueError:
            iid = ""
        if not iid or iid in other_ids:
            # Invalido o duplicado: se ignora el cambio, vuelve a mostrar el id actual
            # (mismo criterio tolerante que _on_label_fields_changed con el id de etiqueta).
            self.edit_object_id.setText(str(objs[idx].get("id", "")))
            return
        old_id = str(objs[idx].get("id", ""))
        objs[idx]["id"] = iid
        # spec/scene-object-links-v0.md: renombrar arrastra los enlaces que apuntaban al id viejo.
        if old_id and old_id != iid:
            rename_link_targets(objs, old_id, iid)
            self._load_links_widget(objs, idx)
            self._refresh_link_problems(row)
        self.list_objects.blockSignals(True)
        self.list_objects.item(idx).setText(self._object_list_item_text(objs[idx]))
        self.list_objects.blockSignals(False)
        self._mark_dirty()
        self._refresh_canvas()

    def _on_object_tags_edited(self) -> None:
        row = self._current_row()
        if row is None:
            return
        idx = self.list_objects.currentRow()
        objs = row.get("objects") or []
        if not (0 <= idx < len(objs)):
            return
        raw_tags = [t.strip() for t in self.edit_object_tags.text().split(",")]
        tags = list(validate_object_tags([t for t in raw_tags if t]))
        objs[idx]["tags"] = tags
        self.edit_object_tags.setText(", ".join(tags))
        self.list_objects.blockSignals(True)
        self.list_objects.item(idx).setText(self._object_list_item_text(objs[idx]))
        self.list_objects.blockSignals(False)
        self._mark_dirty()
        self._refresh_canvas()

    def _load_links_widget(self, objs: list[Any], index: int) -> None:
        p = objs[index]
        self_id = str(p.get("id", ""))
        others = [str(o.get("id", "")) for i, o in enumerate(objs) if i != index and isinstance(o, dict)]
        self.links_widget.load(_extract_links(p), self_id, others)

    def _on_object_links_edited(self) -> None:
        row = self._current_row()
        if row is None:
            return
        idx = self.list_objects.currentRow()
        objs = row.get("objects") or []
        if not (0 <= idx < len(objs)):
            return
        links = self.links_widget.get_links()
        if links == _extract_links(objs[idx]):
            return
        if links:
            objs[idx]["links"] = links
        else:
            objs[idx].pop("links", None)
        self._mark_dirty()
        self._refresh_link_problems(row)
        self._refresh_canvas()

    def _on_object_props_edited(self) -> None:
        row = self._current_row()
        if row is None:
            return
        idx = self.list_objects.currentRow()
        objs = row.get("objects") or []
        if not (0 <= idx < len(objs)):
            return
        props = self.props_widget.get_props()
        if props:
            objs[idx]["props"] = props
        elif "props" in objs[idx]:
            del objs[idx]["props"]
        self._mark_dirty()

    # ------------------------------------------------------------------
    # Slots — text labels (spec/scene-text-labels-v0.md)
    # ------------------------------------------------------------------

    def _action_add_label(self) -> None:
        row = self._current_row()
        if row is None:
            return
        labels = row.get("text_labels")
        if not isinstance(labels, list):
            labels = []
            row["text_labels"] = labels
        existing_ids = {str(lbl.get("id", "")) for lbl in labels if isinstance(lbl, dict)}
        n = 1
        while f"label{n}" in existing_ids:
            n += 1
        font_id = self.combo_label_font.itemText(0) if self.combo_label_font.count() else ""
        labels.append(
            {
                "id": f"label{n}",
                "text": "TEXT",
                "x": 0,
                "y": 0,
                "font": font_id,
                "color_index": -1,
                "blink_ms": 0,
            }
        )
        self._mark_dirty()
        self._load_text_labels(row)
        self.list_labels.setCurrentRow(len(labels) - 1)
        self._refresh_canvas()

    def _action_remove_label(self) -> None:
        row = self._current_row()
        if row is None:
            return
        idx = self.list_labels.currentRow()
        labels = row.get("text_labels") or []
        if 0 <= idx < len(labels):
            del labels[idx]
            self._mark_dirty()
            self._load_text_labels(row)
            self._refresh_canvas()

    def _on_label_selected(self, index: int) -> None:
        row = self._current_row()
        if row is None:
            return
        labels = row.get("text_labels") or []
        widgets = (
            self.edit_label_id,
            self.edit_label_text,
            self.combo_label_font,
            self.chk_label_color_auto,
            self.grid_label_color,
            self.spin_label_x,
            self.spin_label_y,
            self.spin_label_blink_ms,
        )
        if 0 <= index < len(labels):
            self._show_inspector("label")
        for w in widgets:
            w.blockSignals(True)
        if 0 <= index < len(labels):
            lbl = labels[index]
            self.edit_label_id.setText(str(lbl.get("id", "")))
            self.edit_label_text.setText(str(lbl.get("text", "")))
            font_idx = self.combo_label_font.findText(str(lbl.get("font", "")))
            self.combo_label_font.setCurrentIndex(max(0, font_idx))
            ci = int(lbl.get("color_index", -1))
            self.chk_label_color_auto.setChecked(ci < 0)
            self.grid_label_color.set_selected(ci if ci >= 0 else 0)
            self.grid_label_color.setEnabled(ci >= 0)
            self.spin_label_x.setValue(int(lbl.get("x", 0)))
            self.spin_label_y.setValue(int(lbl.get("y", 0)))
            self.spin_label_blink_ms.setValue(int(lbl.get("blink_ms", 0) or 0))
        for w in widgets:
            w.blockSignals(False)
        self._refresh_canvas()

    def _on_label_color_auto_toggled(self, checked: bool) -> None:
        self.grid_label_color.setEnabled(not checked)
        self._on_label_fields_changed()

    def _on_label_fields_changed(self, *_args: Any) -> None:
        row = self._current_row()
        if row is None:
            return
        idx = self.list_labels.currentRow()
        labels = row.get("text_labels") or []
        if not (0 <= idx < len(labels)):
            return
        lbl = labels[idx]
        raw_id = self.edit_label_id.text().strip()
        if raw_id:
            try:
                lbl["id"] = validate_text_label_id(raw_id)
            except ValueError:
                pass  # id invalido: se ignora el cambio, el resto de los campos siguen editables
        lbl["text"] = self.edit_label_text.text()[:TEXT_LABEL_TEXT_MAX_LEN]
        lbl["font"] = self.combo_label_font.currentText()
        lbl["color_index"] = -1 if self.chk_label_color_auto.isChecked() else self.grid_label_color.selected()
        lbl["x"] = self.spin_label_x.value()
        lbl["y"] = self.spin_label_y.value()
        lbl["blink_ms"] = self.spin_label_blink_ms.value()
        self.list_labels.blockSignals(True)
        self.list_labels.item(idx).setText(self._label_list_item_text(lbl))
        self.list_labels.blockSignals(False)
        self._mark_dirty()
        self._refresh_canvas()

    def _object_at_scene_xy(self, row: dict[str, Any], sx: int, sy: int) -> int | None:
        """Topmost placed object whose sprite bbox contains (sx, sy), or None.
        Iterates back-to-front since later entries in "objects" draw on top
        (see _paint_scene_objects) -- a click should hit whatever is visible."""
        placements = row.get("objects") or []
        for idx in range(len(placements) - 1, -1, -1):
            p = placements[idx]
            if not isinstance(p, dict):
                continue
            oid = str(p.get("object", "")).strip()
            if not oid:
                continue
            try:
                ox = int(p.get("x", 0))
                oy = int(p.get("y", 0))
            except (TypeError, ValueError):
                continue
            info = _resolve_object_sprite_preview(self.project_root, oid)
            bx, by = sprite_blit_bottom_left(ox, oy, int(info["origin_x"]), int(info["origin_y"]))
            pw, ph = int(info["pw"]), int(info["ph"])
            if bx <= sx < bx + pw and by <= sy < by + ph:
                return idx
        return None

    def _on_object_drag_started(self, sx: int, sy: int) -> None:
        row = self._current_row()
        self._dragging_object_index = None
        self._drag_offset = None
        if row is None:
            return
        idx = self._object_at_scene_xy(row, sx, sy)
        if idx is None:
            return
        objs = row.get("objects") or []
        p = objs[idx]
        self._dragging_object_index = idx
        self._drag_offset = (sx - int(p.get("x", 0)), sy - int(p.get("y", 0)))
        self.list_objects.blockSignals(True)
        self.list_objects.setCurrentRow(idx)
        self.list_objects.blockSignals(False)
        self._on_object_selected(idx)

    def _on_object_drag_moved(self, sx: int, sy: int) -> None:
        if self._dragging_object_index is None or self._drag_offset is None:
            return
        row = self._current_row()
        if row is None:
            return
        objs = row.get("objects") or []
        idx = self._dragging_object_index
        if not (0 <= idx < len(objs)):
            return
        ws_x = int(row.get("world_steps_x", 1))
        ws_y = int(row.get("world_steps_y", 1))
        ww, wh = scene_world_pixel_size(ws_x, ws_y, base_w=self._viewport_w, base_h=self._viewport_h)
        dx, dy = self._drag_offset
        nx = max(0, min(ww - 1, sx - dx))
        ny = max(0, min(wh - 1, sy - dy))
        objs[idx]["x"] = nx
        objs[idx]["y"] = ny
        self.spin_obj_x.blockSignals(True)
        self.spin_obj_y.blockSignals(True)
        self.spin_obj_x.setValue(nx)
        self.spin_obj_y.setValue(ny)
        self.spin_obj_x.blockSignals(False)
        self.spin_obj_y.blockSignals(False)
        self.list_objects.blockSignals(True)
        self.list_objects.item(idx).setText(self._object_list_item_text(objs[idx]))
        self.list_objects.blockSignals(False)
        self._dirty = True
        self.lbl_status.setText(tr("common.unsaved_changes"))
        self._refresh_canvas()

    def _on_object_drag_finished(self) -> None:
        # Un solo checkpoint de historial por arrastre, igual que stroke_finished
        # para pintura de tiles -- commit() equality-dedupe evita un checkpoint
        # vacio si fue un clic sin movimiento.
        if self._dragging_object_index is not None:
            self._commit_history()
        self._dragging_object_index = None
        self._drag_offset = None

    # ------------------------------------------------------------------
    # Slots — camera
    # ------------------------------------------------------------------

    def _on_camera_changed(self, *_args: Any) -> None:
        if self._suspend:
            return
        row = self._current_row()
        if row is None:
            return
        # spec/hud-border-v0.md: hud_border va anidado bajo camera (misma familia que
        # margin_x/y). El clamp final (rangos + min. playfield 8 px) se aplica en
        # scene_camera.parse_scene_camera al serializar el manifest.
        row["camera"] = {
            "mode": self.combo_camera_mode.currentText(),
            "x": self.spin_cam_x.value(),
            "y": self.spin_cam_y.value(),
            "target": self.edit_cam_target.text().strip(),
            "margin_x": self.spin_cam_margin_x.value(),
            "margin_y": self.spin_cam_margin_y.value(),
            "hud_border": {
                "top": self.spin_hud_top.value(),
                "bottom": self.spin_hud_bottom.value(),
                "left": self.spin_hud_left.value(),
                "right": self.spin_hud_right.value(),
                "bg_color_index": self.spin_hud_bg.value(),
                "overlay": self.chk_hud_overlay.isChecked(),
            },
        }
        self._mark_dirty()
        self._refresh_canvas()

    def _parallax_world_h(self, row: dict[str, Any]) -> int:
        ws_x = int(row.get("world_steps_x", 1))
        ws_y = int(row.get("world_steps_y", 1))
        _ww, wh = scene_world_pixel_size(ws_x, ws_y, base_w=self._viewport_w, base_h=self._viewport_h)
        return wh

    def _on_parallax_enabled_toggled(self, checked: bool) -> None:
        if self._suspend:
            return
        row = self._current_row()
        if row is None:
            return
        if checked:
            if not isinstance(row.get("parallax_bands"), list):
                row["parallax_bands"] = []
        else:
            row.pop("parallax_bands", None)
        self._mark_dirty()
        self._load_parallax_bands(row)
        self._refresh_canvas()
        if checked:
            self._warn_if_multiple_bands_layers()

    def _action_add_parallax_band(self) -> None:
        row = self._current_row()
        if row is None:
            return
        bands = row.get("parallax_bands")
        if not isinstance(bands, list):
            return
        if len(bands) >= MAX_PARALLAX_BANDS:
            QMessageBox.warning(
                self, tr("scene.parallax_group"), tr("scene.parallax_max_bands", n=MAX_PARALLAX_BANDS)
            )
            return
        wh = self._parallax_world_h(row)
        bands.append(scene_parallax_band_to_json(clamp_parallax_band(SceneParallaxBand(), world_h=wh)))
        self._mark_dirty()
        self._load_parallax_bands(row)
        self.list_parallax_bands.setCurrentRow(len(bands) - 1)
        self._refresh_canvas()

    def _action_remove_parallax_band(self) -> None:
        row = self._current_row()
        if row is None:
            return
        bands = row.get("parallax_bands")
        if not isinstance(bands, list):
            return
        idx = self.list_parallax_bands.currentRow()
        if 0 <= idx < len(bands):
            del bands[idx]
            self._mark_dirty()
            self._load_parallax_bands(row)
            self._refresh_canvas()

    def _on_parallax_band_selected(self, index: int) -> None:
        row = self._current_row()
        if row is None:
            return
        bands = row.get("parallax_bands")
        d = bands[index] if isinstance(bands, list) and 0 <= index < len(bands) else None
        self._load_parallax_band_editor(d)
        self._refresh_canvas()

    def _on_parallax_band_edited(self, *_args: Any) -> None:
        row = self._current_row()
        if row is None:
            return
        bands = row.get("parallax_bands")
        idx = self.list_parallax_bands.currentRow()
        if not isinstance(bands, list) or not (0 <= idx < len(bands)):
            return
        wh = self._parallax_world_h(row)
        raw = SceneParallaxBand(
            y0=self.spin_parallax_y0.value(),
            y1=self.spin_parallax_y1.value(),
            parallax_x=self.spin_parallax_x.value(),
            fixed=self.chk_parallax_fixed.isChecked(),
            repeat_x=self.chk_parallax_repeat_x.isChecked(),
        )
        bands[idx] = scene_parallax_band_to_json(clamp_parallax_band(raw, world_h=wh))
        self.list_parallax_bands.blockSignals(True)
        self.list_parallax_bands.item(idx).setText(self._parallax_band_summary(bands[idx]))
        self.list_parallax_bands.blockSignals(False)
        self._mark_dirty()
        self._refresh_canvas()

    # ------------------------------------------------------------------
    # Save
    # ------------------------------------------------------------------

    def _action_save(self) -> None:
        if not self._scenes:
            return
        try:
            data = json.loads(manifest_path(self.project_root).read_text(encoding="utf-8"))
            entry_rel = str(data.get("entry", "scripts/global.lua"))
            entry_path = self.project_root / entry_rel
            entry_text = entry_path.read_text(encoding="utf-8") if entry_path.is_file() else ""
            save_project(
                self.project_root,
                lua_files={entry_rel: entry_text},
                scenes=copy.deepcopy(self._scenes),
                active_scene=self._active_id or self._scenes[0]["id"],
            )
        except (ValueError, OSError) as e:
            QMessageBox.warning(self, tr("scene.save_error_title"), str(e))
            return
        self._dirty = False
        self.lbl_status.setText(tr("common.saved"))
        self.saved.emit(self.project_root)
        self.refresh()
