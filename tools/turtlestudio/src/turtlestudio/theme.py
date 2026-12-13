"""TurtleStudio's look: one dark, game-engine-style theme for the whole app.

Colours are named tokens (TOKENS) and every widget gets them from one application
stylesheet (apply_theme), so editors never hard-code colours. A widget that needs a
special look (a muted hint, an error, a monospace value, a framed preview) gets a
*role* with set_role(); the stylesheet styles each role through a `role` property
selector, e.g. QLabel[role="muted"].
"""

from __future__ import annotations

from PyQt6.QtGui import QColor, QPalette
from PyQt6.QtWidgets import QApplication, QWidget

# Dark workspace: panels a step above the window, inputs a step above panels, one
# accent (turtle green) for selection, focus and the active tab.
TOKENS: dict[str, str] = {
    "bg": "#1a1c21",  # window, behind every panel
    "surface": "#22252c",  # panels, docks, tab bodies
    "surface_alt": "#2a2e37",  # inputs, hover rows, buttons
    "surface_raised": "#323743",  # pressed / checked buttons
    "border": "#3a3f4b",
    "border_subtle": "#2d3139",
    "border_strong": "#525a69",
    "fg": "#dde1e8",
    "fg_muted": "#8a919e",
    "fg_disabled": "#5a606c",
    "primary": "#3dbb8a",
    "primary_strong": "#73dcb3",
    "primary_soft": "#1d3a30",
    "on_primary": "#0f1a15",
    "danger": "#e5534b",
    "warning": "#e0a030",
    "attention": "#e8793a",  # unknown / broken references (was #e8590c)
}

# Roles a widget can take with set_role(); each one is a selector in _QSS.
ROLES = ("muted", "hint", "danger", "warning", "attention", "mono", "title", "frame")


def color(name: str) -> QColor:
    return QColor(TOKENS[name])


def set_role(widget: QWidget, role: str) -> None:
    """Give `widget` one of ROLES (or "" for none); re-polishes so it shows at once."""
    if role and role not in ROLES:
        raise ValueError(f"unknown theme role: {role}")
    widget.setProperty("role", role or None)
    style = widget.style()
    if style is not None:
        style.unpolish(widget)
        style.polish(widget)
    widget.update()


def compact(button: QWidget) -> None:
    """A small fixed-size button (a "+", "×" or "−"): no padding, so its glyph fits."""
    button.setProperty("compact", True)


def _palette() -> QPalette:
    t = {k: QColor(v) for k, v in TOKENS.items()}
    p = QPalette()
    groups = (QPalette.ColorGroup.Active, QPalette.ColorGroup.Inactive)
    for g in groups:
        p.setColor(g, QPalette.ColorRole.Window, t["bg"])
        p.setColor(g, QPalette.ColorRole.WindowText, t["fg"])
        p.setColor(g, QPalette.ColorRole.Base, t["surface_alt"])
        p.setColor(g, QPalette.ColorRole.AlternateBase, t["surface"])
        p.setColor(g, QPalette.ColorRole.Text, t["fg"])
        p.setColor(g, QPalette.ColorRole.Button, t["surface_alt"])
        p.setColor(g, QPalette.ColorRole.ButtonText, t["fg"])
        p.setColor(g, QPalette.ColorRole.BrightText, t["danger"])
        p.setColor(g, QPalette.ColorRole.Highlight, t["primary"])
        p.setColor(g, QPalette.ColorRole.HighlightedText, t["on_primary"])
        p.setColor(g, QPalette.ColorRole.ToolTipBase, t["surface_raised"])
        p.setColor(g, QPalette.ColorRole.ToolTipText, t["fg"])
        p.setColor(g, QPalette.ColorRole.PlaceholderText, t["fg_muted"])
        p.setColor(g, QPalette.ColorRole.Link, t["primary_strong"])
        p.setColor(g, QPalette.ColorRole.Light, t["border_strong"])
        p.setColor(g, QPalette.ColorRole.Midlight, t["border"])
        p.setColor(g, QPalette.ColorRole.Mid, t["border_subtle"])
        p.setColor(g, QPalette.ColorRole.Dark, t["bg"])
        p.setColor(g, QPalette.ColorRole.Shadow, QColor("#000000"))
    d = QPalette.ColorGroup.Disabled
    for role in (QPalette.ColorRole.WindowText, QPalette.ColorRole.Text, QPalette.ColorRole.ButtonText):
        p.setColor(d, role, t["fg_disabled"])
    p.setColor(d, QPalette.ColorRole.Base, t["surface"])
    p.setColor(d, QPalette.ColorRole.Button, t["surface"])
    p.setColor(d, QPalette.ColorRole.Highlight, t["border_strong"])
    return p


_QSS = """
QWidget {{ color: {fg}; font-size: 13px; }}
QMainWindow, QDialog {{ background: {bg}; }}
QToolTip {{ background: {surface_raised}; color: {fg}; border: 1px solid {border_strong}; padding: 4px 6px; }}

/* -- menus -- */
QMenuBar {{ background: {bg}; border-bottom: 1px solid {border_subtle}; padding: 2px 4px; }}
QMenuBar::item {{ padding: 4px 10px; border-radius: 4px; background: transparent; }}
QMenuBar::item:selected {{ background: {surface_alt}; }}
QMenu {{ background: {surface}; border: 1px solid {border}; padding: 4px; }}
QMenu::item {{ padding: 5px 24px 5px 14px; border-radius: 4px; }}
QMenu::item:selected {{ background: {primary_soft}; color: {primary_strong}; }}
QMenu::item:disabled {{ color: {fg_disabled}; }}
QMenu::separator {{ height: 1px; background: {border_subtle}; margin: 4px 6px; }}

/* -- main toolbar: the engine's command strip -- */
QToolBar#MainToolbar {{ background: {surface}; border: none; border-bottom: 1px solid {border}; padding: 4px 8px; spacing: 4px; }}
QToolBar#MainToolbar::separator {{ width: 1px; background: {border}; margin: 4px 6px; }}
QToolBar#MainToolbar QToolButton {{ background: transparent; border: 1px solid transparent; border-radius: 5px; padding: 4px 10px; }}
QToolBar#MainToolbar QToolButton:hover {{ background: {surface_alt}; border-color: {border}; }}
QToolBar#MainToolbar QToolButton:pressed {{ background: {surface_raised}; }}
QToolBar#MainToolbar QToolButton:checked {{ background: {primary_soft}; border-color: {primary}; color: {primary_strong}; }}
QToolBar#MainToolbar QToolButton:disabled {{ color: {fg_disabled}; }}
QToolBar#MainToolbar QToolButton#PlayButton {{ background: {primary}; color: {on_primary}; font-weight: bold; padding: 4px 14px; }}
QToolBar#MainToolbar QToolButton#PlayButton:hover {{ background: {primary_strong}; }}
QToolBar#MainToolbar QToolButton#PlayButton:disabled {{ background: {surface_alt}; color: {fg_disabled}; }}
QLabel#ProjectName {{ font-weight: bold; padding: 0 6px; }}
QLabel#BoardChip {{ background: {primary_soft}; color: {primary_strong}; border: 1px solid {primary}; border-radius: 9px; padding: 1px 9px; font-size: 11px; }}

/* -- workspace tabs: one per editor, like an engine's workspaces -- */
WorkspaceTabs {{ background: {bg}; border-bottom: 1px solid {border}; }}
QTabBar {{ background: transparent; }}
QTabBar::tab {{ background: transparent; color: {fg_muted}; padding: 7px 14px; border: none; border-bottom: 2px solid transparent; }}
QTabBar::tab:hover {{ color: {fg}; background: {surface}; }}
QTabBar::tab:selected {{ color: {fg}; background: {surface}; border-bottom: 2px solid {primary}; }}
QTabWidget::pane {{ border: 1px solid {border}; background: {surface}; top: -1px; }}

/* -- panels -- */
QSplitter::handle {{ background: {bg}; }}
QSplitter::handle:horizontal {{ width: 4px; }}
QSplitter::handle:vertical {{ height: 4px; }}
QSplitter::handle:hover {{ background: {primary_soft}; }}
QScrollArea {{ background: transparent; border: none; }}
QScrollArea > QWidget > QWidget {{ background: transparent; }}
QGroupBox {{ border: 1px solid {border}; border-radius: 6px; margin-top: 14px; padding: 8px 6px 6px 6px; background: {surface}; }}
QGroupBox::title {{ subcontrol-origin: margin; left: 10px; padding: 0 4px; color: {fg_muted}; font-weight: bold; }}
QDockWidget {{ titlebar-close-icon: none; }}
QDockWidget::title {{ background: {surface_alt}; padding: 5px 8px; border-bottom: 1px solid {border}; }}

/* -- engine-style editor panels (scene_editor.py: Hierarchy | Viewport | Inspector) -- */
QFrame#SubBar, QFrame#ViewportBar, QFrame#ViewportFooter {{ background: {surface}; border: 1px solid {border}; border-radius: 6px; }}
QFrame#ViewportBar {{ border: none; border-bottom: 1px solid {border}; border-radius: 0; }}
QFrame#ViewportFooter {{ border: none; border-top: 1px solid {border}; border-radius: 0; }}
QFrame#ViewportBar QPushButton, QFrame#ViewportFooter QPushButton {{ padding: 3px 10px; }}
QFrame#HierarchyPanel, QFrame#InspectorPanel, QFrame#ViewportPanel {{ background: {surface}; border: 1px solid {border}; border-radius: 6px; }}
QLabel#PanelTitle {{ background: {surface_alt}; color: {fg_muted}; font-size: 11px; font-weight: bold; letter-spacing: 1px; padding: 6px 10px; border-bottom: 1px solid {border}; border-top-left-radius: 6px; border-top-right-radius: 6px; }}
QLabel#SectionTitle {{ color: {fg_muted}; font-size: 11px; font-weight: bold; padding: 8px 2px 2px 2px; }}
QLabel#InspectorHeader {{ color: {primary_strong}; font-weight: bold; font-size: 14px; padding: 8px 10px; border-bottom: 1px solid {border_subtle}; }}
QListWidget#HierarchyList {{ background: {bg}; border: 1px solid {border_subtle}; }}
QFrame#ViewportBar QToolButton {{ padding: 3px 9px; border: 1px solid transparent; }}
QFrame#ViewportBar QToolButton:hover {{ background: {surface_alt}; border-color: {border}; }}
QFrame#ViewportBar QToolButton:checked {{ background: {primary_soft}; border-color: {primary}; color: {primary_strong}; }}
QScrollArea#SceneViewport {{ border: none; }}
QPushButton#PlayAction {{ background: {primary}; color: {on_primary}; border-color: {primary}; font-weight: bold; }}
QPushButton#PlayAction:hover {{ background: {primary_strong}; }}
QPushButton#PlayAction:disabled {{ background: {surface}; color: {fg_disabled}; border-color: {border_subtle}; }}
QPlainTextEdit#Console {{ background: {bg}; border: none; font-family: monospace; font-size: 12px; }}
QListWidget#ScriptList {{ background: {bg}; border: none; border-radius: 0; }}
QListWidget#ScriptList::item {{ padding: 6px 8px; border-bottom: 1px solid {border_subtle}; border-radius: 0; }}
QLabel#ViewportHint {{ color: {fg_muted}; font-size: 11px; padding: 4px 8px; border-top: 1px solid {border}; }}

/* -- lists and trees: hierarchy-style rows -- */
QTreeView, QListView, QTableView {{ background: {surface}; alternate-background-color: {surface_alt}; border: 1px solid {border}; border-radius: 4px; outline: 0; }}
QTreeView::item, QListView::item {{ padding: 3px 4px; border-radius: 3px; }}
QTreeView::item:hover, QListView::item:hover {{ background: {surface_alt}; }}
QTreeView::item:selected, QListView::item:selected {{ background: {primary_soft}; color: {primary_strong}; }}
QTableView {{ gridline-color: {border_subtle}; selection-background-color: {primary_soft}; selection-color: {primary_strong}; }}
QHeaderView::section {{ background: {surface_alt}; color: {fg_muted}; border: none; border-right: 1px solid {border_subtle}; border-bottom: 1px solid {border}; padding: 4px 6px; }}
QTableCornerButton::section {{ background: {surface_alt}; border: none; }}

/* -- inputs -- */
QLineEdit, QPlainTextEdit, QTextEdit, QSpinBox, QDoubleSpinBox, QComboBox {{
    background: {surface_alt}; border: 1px solid {border}; border-radius: 4px; padding: 3px 6px;
    selection-background-color: {primary}; selection-color: {on_primary};
}}
QLineEdit:focus, QPlainTextEdit:focus, QTextEdit:focus, QSpinBox:focus, QDoubleSpinBox:focus, QComboBox:focus {{ border-color: {primary}; }}
QLineEdit:disabled, QSpinBox:disabled, QDoubleSpinBox:disabled, QComboBox:disabled {{ color: {fg_disabled}; background: {surface}; }}
QComboBox::drop-down {{ border: none; width: 18px; }}
QComboBox QAbstractItemView {{ background: {surface}; border: 1px solid {border}; selection-background-color: {primary_soft}; selection-color: {primary_strong}; }}

/* -- buttons -- */
QPushButton {{ background: {surface_alt}; border: 1px solid {border}; border-radius: 5px; padding: 4px 12px; }}
QPushButton:hover {{ background: {surface_raised}; border-color: {border_strong}; }}
QPushButton:pressed {{ background: {bg}; }}
QPushButton:checked {{ background: {primary_soft}; border-color: {primary}; color: {primary_strong}; }}
QPushButton:default {{ border-color: {primary}; }}
QPushButton:disabled {{ color: {fg_disabled}; background: {surface}; border-color: {border_subtle}; }}
QPushButton[compact="true"] {{ padding: 0; }}
QToolButton {{ border-radius: 4px; }}
QCheckBox, QRadioButton {{ spacing: 6px; }}

/* -- scrollbars: thin, engine-like -- */
QScrollBar:vertical {{ background: transparent; width: 10px; margin: 0; }}
QScrollBar:horizontal {{ background: transparent; height: 10px; margin: 0; }}
QScrollBar::handle {{ background: {border}; border-radius: 4px; min-height: 24px; min-width: 24px; margin: 2px; }}
QScrollBar::handle:hover {{ background: {border_strong}; }}
QScrollBar::add-line, QScrollBar::sub-line {{ width: 0; height: 0; }}
QScrollBar::add-page, QScrollBar::sub-page {{ background: transparent; }}

QStatusBar {{ background: {surface}; border-top: 1px solid {border}; color: {fg_muted}; }}
QProgressBar {{ background: {surface_alt}; border: 1px solid {border}; border-radius: 4px; text-align: center; }}
QProgressBar::chunk {{ background: {primary}; border-radius: 3px; }}

/* -- roles (set_role) -- */
*[role="muted"] {{ color: {fg_muted}; }}
*[role="hint"] {{ color: {fg_muted}; font-size: 11px; }}
*[role="danger"] {{ color: {danger}; }}
*[role="warning"] {{ color: {warning}; }}
*[role="attention"] {{ color: {attention}; }}
*[role="mono"] {{ font-family: monospace; }}
*[role="title"] {{ font-size: 20px; font-weight: bold; }}
*[role="frame"] {{ border: 1px solid {border_strong}; background: {bg}; }}
"""


def stylesheet() -> str:
    return _QSS.format(**TOKENS)


def apply_theme(app: QApplication) -> None:
    """Fusion (the same on every OS) with the theme's palette and stylesheet."""
    app.setStyle("Fusion")
    app.setPalette(_palette())
    app.setStyleSheet(stylesheet())
