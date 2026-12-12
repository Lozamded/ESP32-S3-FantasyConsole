"""Shared pieces of TurtleStudio's game-engine-style editors (Scene, Object, GUI layer):
panel titles, inspector pages, the checkerboard viewport and its zoom controls.
Everything here is styled by theme.py through object names (#PanelTitle, ...)."""

from __future__ import annotations

from typing import Callable

from PyQt6.QtCore import QEvent, QObject, QPointF, QSize, Qt, QTimer, pyqtSignal
from PyQt6.QtGui import QBrush, QColor, QIcon, QPainter, QPen, QPixmap
from PyQt6.QtWidgets import (
    QApplication,
    QComboBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QScrollArea,
    QSplitter,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from turtlestudio.i18n import tr
from turtlestudio.theme import color


def panel_title(text: str) -> QLabel:
    """A side panel's title strip (Hierarchy, Inspector)."""
    label = QLabel(text)
    label.setObjectName("PanelTitle")
    return label


def section_title(text: str) -> QLabel:
    """A small heading inside a panel (e.g. "Objects (3)" in a hierarchy)."""
    label = QLabel(text)
    label.setObjectName("SectionTitle")
    return label


def bar_frame(name: str = "SubBar") -> tuple[QFrame, QHBoxLayout]:
    """A framed horizontal strip: an editor's top bar ("SubBar") or a viewport's
    tool bar ("ViewportBar")."""
    frame = QFrame()
    frame.setObjectName(name)
    row = QHBoxLayout(frame)
    row.setContentsMargins(8 if name == "SubBar" else 6, 4, 8 if name == "SubBar" else 6, 4)
    return frame, row


def side_panel(name: str, title: str, min_width: int) -> tuple[QFrame, QVBoxLayout]:
    """A Hierarchy / Inspector panel: a titled frame; returns it and its body layout."""
    panel = QFrame()
    panel.setObjectName(name)
    panel.setMinimumWidth(min_width)
    v = QVBoxLayout(panel)
    v.setContentsMargins(0, 0, 0, 0)
    v.setSpacing(0)
    v.addWidget(panel_title(title))
    body = QVBoxLayout()
    body.setContentsMargins(6, 6, 6, 6)
    body.setSpacing(4)
    v.addLayout(body, stretch=1)
    return panel, body


def hierarchy_list() -> QListWidget:
    lst = QListWidget()
    lst.setObjectName("HierarchyList")
    return lst


def filter_box(lst: QListWidget, placeholder: str) -> QLineEdit:
    """A filter field that hides `lst`'s rows not containing its text."""
    edit = QLineEdit()
    edit.setPlaceholderText(placeholder)
    edit.setClearButtonEnabled(True)

    def apply(text: str) -> None:
        needle = text.strip().lower()
        for i in range(lst.count()):
            item = lst.item(i)
            item.setHidden(bool(needle) and needle not in item.text().lower())

    edit.textChanged.connect(apply)
    return edit


def fit_list_height(lst: QListWidget) -> None:
    """Size `lst` to show all its rows (a short, fixed list such as a hierarchy's
    settings nodes)."""
    lst.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
    rows_h = sum(lst.sizeHintForRow(i) for i in range(lst.count()))
    lst.setFixedHeight(rows_h + 2 * lst.frameWidth() + 4)


class InspectorPage(QWidget):
    """One inspector page: a header naming what is selected, then its fields
    (add them to content_layout())."""

    def __init__(self, title: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        self.header = QLabel(title)
        self.header.setObjectName("InspectorHeader")
        outer.addWidget(self.header)
        content = QWidget()
        self._content_layout = QVBoxLayout(content)
        self._content_layout.setContentsMargins(10, 8, 10, 10)
        self._content_layout.setSpacing(6)
        outer.addWidget(content)
        outer.addStretch(1)

    def content_layout(self) -> QVBoxLayout:
        return self._content_layout


def inspector_scroll(page: QWidget) -> QScrollArea:
    """`page` in a vertical-only scroll area (it fits the inspector's width)."""
    scroll = QScrollArea()
    scroll.setWidgetResizable(True)
    scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
    scroll.setWidget(page)
    return scroll


class EngineViewport(QScrollArea):
    """A canvas's scroll area drawn like an engine viewport: a checkerboard behind
    the content and a shadow + frame around it, the content centred while it fits.
    The content widget must have a fixed size (setFixedSize) for centring to work.
    Ctrl + wheel emits wheel_zoom(+1 / -1, the point under the mouse in viewport
    coordinates) instead of scrolling; `resized` lets a "Fit" zoom follow the size."""

    _CELL = 8
    wheel_zoom = pyqtSignal(int, QPointF)
    resized = pyqtSignal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("SceneViewport")
        self.setWidgetResizable(True)
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        c = self._CELL
        tile = QPixmap(2 * c, 2 * c)
        tile.fill(color("surface"))
        p = QPainter(tile)
        p.fillRect(0, 0, c, c, color("surface_alt"))
        p.fillRect(c, c, c, c, color("surface_alt"))
        p.end()
        self._checker = QBrush(tile)

    def paintEvent(self, event) -> None:  # noqa: N802
        p = QPainter(self.viewport())
        p.fillRect(self.viewport().rect(), self._checker)
        w = self.widget()
        if w is not None and w.width() > 1:
            r = w.geometry()
            p.fillRect(r.translated(4, 5), QColor(0, 0, 0, 110))
            p.setPen(QPen(color("border_strong"), 1))
            p.drawRect(r.adjusted(-1, -1, 0, 0))
        p.end()

    def wheelEvent(self, event) -> None:  # noqa: N802
        if event.modifiers() & Qt.KeyboardModifier.ControlModifier:
            dy = event.angleDelta().y()
            if dy:
                self.wheel_zoom.emit(1 if dy > 0 else -1, event.position())
            event.accept()
            return
        super().wheelEvent(event)

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        self.resized.emit()

    def pan_by(self, dx: int, dy: int) -> None:
        self.horizontalScrollBar().setValue(self.horizontalScrollBar().value() - dx)
        self.verticalScrollBar().setValue(self.verticalScrollBar().value() - dy)


class ZoomController(QObject):
    """A viewport's zoom: the − [Fit · N×] + buttons, Ctrl+wheel, and "Fit" (the
    largest whole step that shows all the content, following the viewport's size).
    Steps are whole numbers, so pixel art stays sharp.

    `content_size()` gives the content's size in its own pixels (zoom 1); `apply(z)`
    makes the canvas draw at zoom z and resize itself (a fixed size)."""

    changed = pyqtSignal(int)

    def __init__(
        self,
        viewport: EngineViewport,
        *,
        zoom_min: int,
        zoom_max: int,
        initial: int,
        content_size: Callable[[], tuple[int, int]],
        apply: Callable[[int], None],
        fit: bool = True,
    ) -> None:
        super().__init__(viewport)
        self.viewport = viewport
        self.zoom_min = zoom_min
        self.zoom_max = zoom_max
        self.zoom = initial
        self.fit_mode = fit
        self._content_size = content_size
        self._apply = apply

        self.btn_out = QToolButton()
        self.btn_out.setText("−")
        self.btn_out.setToolTip(tr("viewport.zoom_out_tip"))
        self.btn_out.clicked.connect(lambda: self.step(-1))
        self.btn_fit = QToolButton()
        self.btn_fit.setCheckable(True)
        self.btn_fit.setMinimumWidth(78)
        self.btn_fit.setToolTip(tr("viewport.zoom_fit_tip"))
        self.btn_fit.clicked.connect(lambda: self.set_fit())
        self.btn_in = QToolButton()
        self.btn_in.setText("+")
        self.btn_in.setToolTip(tr("viewport.zoom_in_tip"))
        self.btn_in.clicked.connect(lambda: self.step(1))

        viewport.wheel_zoom.connect(lambda d, pos: self.step(d, pos))
        viewport.resized.connect(self.apply_fit)
        # the content changed size (another sprite, a resize): re-fit, after the event
        content = viewport.widget()
        if content is not None:
            content.installEventFilter(self)
        self._update_label()

    def eventFilter(self, obj, event) -> bool:  # noqa: N802
        if event.type() == QEvent.Type.Resize and self.fit_mode:
            QTimer.singleShot(0, self.apply_fit)
        return False

    def add_to(self, row: QHBoxLayout) -> None:
        row.addWidget(self.btn_out)
        row.addWidget(self.btn_fit)
        row.addWidget(self.btn_in)

    def _set(self, z: int) -> None:
        z = max(self.zoom_min, min(self.zoom_max, z))
        if z != self.zoom:
            self.zoom = z
            self._apply(z)
            self.changed.emit(z)

    def fit_value(self) -> int:
        w, h = self._content_size()
        vp = self.viewport.viewport()
        if w <= 0 or h <= 0 or vp.width() <= 1:
            return self.zoom
        # a little margin, so the frame and shadow show around the content
        z = min((vp.width() - 16) // w, (vp.height() - 16) // h)
        return max(self.zoom_min, min(self.zoom_max, z))

    def apply_fit(self) -> None:
        """Re-fit when in Fit mode (call it after the content's size changes too)."""
        if self.fit_mode:
            self._set(self.fit_value())
            self._update_label()

    def set_fit(self) -> None:
        self.fit_mode = True
        self.apply_fit()

    def zoom_to(self, z: int, anchor: QPointF | None = None) -> None:
        """A fixed zoom (leaves Fit), keeping the content point under `anchor`
        (viewport coordinates; the viewport's centre otherwise) in place."""
        z = max(self.zoom_min, min(self.zoom_max, z))
        self.fit_mode = False
        old = self.zoom
        content = self.viewport.widget()
        if z != old and content is not None:
            vp = self.viewport.viewport()
            if anchor is None:
                anchor = QPointF(vp.width() / 2, vp.height() / 2)
            cx = anchor.x() - content.x()
            cy = anchor.y() - content.y()
            self._set(z)
            # let the scroll area take the new size before scrolling to the anchor
            QApplication.processEvents()
            self.viewport.horizontalScrollBar().setValue(int(cx * z / old - anchor.x()))
            self.viewport.verticalScrollBar().setValue(int(cy * z / old - anchor.y()))
        self._update_label()

    def step(self, direction: int, anchor: QPointF | None = None) -> None:
        self.zoom_to(self.zoom + direction, anchor)

    def _update_label(self) -> None:
        z = self.zoom
        self.btn_fit.setText(tr("viewport.zoom_fit_label", z=z) if self.fit_mode else f"{z}×")
        self.btn_fit.setChecked(self.fit_mode)
        self.btn_out.setEnabled(z > self.zoom_min)
        self.btn_in.setEnabled(z < self.zoom_max)


class AssetHierarchy(QFrame):
    """A Hierarchy panel listing an editor's assets (sprites, tilesets, fonts, ...),
    mirroring the editor's asset combo box: the combo stays the model of what is
    open (the editor's refresh/open code keeps using it) and is hidden; this list
    rebuilds itself whenever the combo's items change and follows its selection,
    and clicking a row selects that item in the combo.

    `icon_for(name)` gives an optional icon per row. `extra` widgets go below the
    list (e.g. the open asset's own parts, like a tileset's tiles)."""

    def __init__(
        self,
        combo: QComboBox,
        title_key: str,
        *,
        icon_for: Callable[[str], QIcon | None] | None = None,
        min_width: int = 200,
    ) -> None:
        super().__init__()
        self.setObjectName("HierarchyPanel")
        self.setMinimumWidth(min_width)
        self.combo = combo
        self._title_key = title_key
        self._icon_for = icon_for
        combo.setVisible(False)

        v = QVBoxLayout(self)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(0)
        v.addWidget(panel_title(tr("scene.panel_hierarchy")))
        self.body = QVBoxLayout()
        self.body.setContentsMargins(6, 6, 6, 6)
        self.body.setSpacing(4)
        v.addLayout(self.body, stretch=1)

        self.title = section_title("")
        self.body.addWidget(self.title)
        self.list = hierarchy_list()
        self.list.setIconSize(QSize(20, 20))
        self.body.addWidget(filter_box(self.list, tr("scene.object_filter_placeholder")))
        self.body.addWidget(self.list, stretch=1)

        self.list.currentRowChanged.connect(self._on_row_changed)
        combo.currentIndexChanged.connect(self.sync_selection)
        model = combo.model()
        for sig in (model.rowsInserted, model.rowsRemoved, model.modelReset, model.dataChanged):
            sig.connect(self.rebuild)
        self.rebuild()

    def rebuild(self, *_args: object) -> None:
        self.list.blockSignals(True)
        self.list.clear()
        for i in range(self.combo.count()):
            name = self.combo.itemText(i)
            item = QListWidgetItem(name)
            if self._icon_for is not None:
                icon = self._icon_for(name)
                if icon is not None:
                    item.setIcon(icon)
            self.list.addItem(item)
        self.list.blockSignals(False)
        self.title.setText(tr(self._title_key, n=self.combo.count()))
        self.sync_selection()

    def sync_selection(self, *_args: object) -> None:
        if self.list.count() != self.combo.count():
            return  # mid-rebuild
        self.list.blockSignals(True)
        self.list.setCurrentRow(self.combo.currentIndex())
        self.list.blockSignals(False)

    def _on_row_changed(self, row: int) -> None:
        if 0 <= row < self.combo.count() and row != self.combo.currentIndex():
            self.combo.setCurrentIndex(row)
        else:
            self.sync_selection()


def viewport_panel(canvas: QWidget, *, hint: str | None = None) -> tuple[QFrame, QVBoxLayout, QHBoxLayout, EngineViewport]:
    """The centre panel: a ViewportBar (returned row: tools, zoom), the canvas in an
    EngineViewport, and an optional hint line. Returns (panel, its column, the bar's
    row, the viewport); rows added to the column later go below the viewport."""
    panel = QFrame()
    panel.setObjectName("ViewportPanel")
    col = QVBoxLayout(panel)
    col.setContentsMargins(0, 0, 0, 0)
    col.setSpacing(0)
    bar, row = bar_frame("ViewportBar")
    col.addWidget(bar)
    viewport = EngineViewport()
    viewport.setWidget(canvas)
    col.addWidget(viewport, stretch=1)
    if hint:
        label = QLabel(hint)
        label.setObjectName("ViewportHint")
        label.setWordWrap(True)
        col.addWidget(label)
    return panel, col, row, viewport


def below_viewport_row(col: QVBoxLayout) -> QHBoxLayout:
    """A strip under the viewport (e.g. a sprite's frame controls), styled like the
    viewport's bar."""
    frame, row = bar_frame("ViewportFooter")
    col.addWidget(frame)
    return row


def inspector_panel(min_width: int = 340) -> tuple[QFrame, QVBoxLayout]:
    """An Inspector panel whose pages are stacked one under another in a single
    vertical scroll; returns the panel and the column to add InspectorPages to
    (end it with addStretch)."""
    panel, body = side_panel("InspectorPanel", tr("scene.panel_inspector"), min_width)
    body.setContentsMargins(0, 0, 0, 0)
    pages = QWidget()
    pages_col = QVBoxLayout(pages)
    pages_col.setContentsMargins(0, 0, 0, 0)
    pages_col.setSpacing(0)
    body.addWidget(inspector_scroll(pages), stretch=1)
    return panel, pages_col


def engine_splitter(*panels: QWidget, sizes: list[int]) -> QSplitter:
    """Side panels keep their width, the centre (stretch) panel takes the rest."""
    splitter = QSplitter(Qt.Orientation.Horizontal)
    splitter.setChildrenCollapsible(False)
    for i, p in enumerate(panels):
        splitter.addWidget(p)
        splitter.setStretchFactor(i, 1 if p.objectName() == "ViewportPanel" else 0)
    splitter.setSizes(sizes)
    return splitter
