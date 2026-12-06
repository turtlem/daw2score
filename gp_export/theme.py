"""Look of the app: Fusion style + a palette + one stylesheet for every window, dark by default.

Modes (QSettings "theme"): "dark" (default), "light", "system" (follows the OS colour scheme). apply()
can be called again at any time (the Home combo): the palette and stylesheet are app-wide, the Windows
title bars are switched too, and the player's tab view re-reads its colours (player.set_colors).
Widgets keep using palette roles: palette(mid) = secondary text, palette(dark) = card descriptions.
"""
import os, sys

DARK = {
    "window": "#1c1d21", "base": "#141518", "alt": "#191a1e", "panel": "#25272c", "button": "#2a2c32",
    "hover": "#33363d", "pressed": "#3b3e46", "border": "#34363d", "border_hi": "#4a4d56",
    "text": "#e7e7ea", "muted": "#8d919b", "desc": "#a5a8b0", "disabled": "#5c5f67",
    "accent": "#f97316", "accent_hi": "#fb8a3c", "accent_text": "#ffffff", "link": "#fb923c", "check_border": "#6a6e78",
    "sel": "#3a2a1d", "scroll": "#3d4048", "err": "#f87171", "ok": "#4ade80",
    "bar_bg": "#3a2e12", "bar_border": "#6b5418", "bar_text": "#f5d98b",
    # tab view (player): a score stays white like paper, in both themes
    "tab_bg": "#ffffff", "tab_ink": "#1d1f23", "tab_mute": "#8a8f98", "tab_line": "#b9bec7",
    "tab_accent": "#c2410c", "tab_accent2": "#2563eb", "tab_cursor": (37, 99, 235, 150), "tab_playbar": (37, 99, 235, 22),
}
LIGHT = {
    "window": "#f4f4f6", "base": "#ffffff", "alt": "#f8f8fa", "panel": "#ffffff", "button": "#ffffff",
    "hover": "#ececf0", "pressed": "#e2e2e8", "border": "#d9d9df", "border_hi": "#b9bcc5",
    "text": "#1d1f23", "muted": "#7a7f89", "desc": "#555a63", "disabled": "#a9acb4",
    "accent": "#ea580c", "accent_hi": "#f97316", "accent_text": "#ffffff", "link": "#c2410c", "check_border": "#a3a7b0",
    "sel": "#fde7d6", "scroll": "#c9ccd3", "err": "#c0392b", "ok": "#15803d",
    "bar_bg": "#fff4d6", "bar_border": "#e6c56a", "bar_text": "#333333",
    "tab_bg": "#ffffff", "tab_ink": "#1d1f23", "tab_mute": "#8a8f98", "tab_line": "#b9bec7",
    "tab_accent": "#c2410c", "tab_accent2": "#2563eb", "tab_cursor": (37, 99, 235, 150), "tab_playbar": (37, 99, 235, 22),
}
MODES = ("dark", "light", "system")
C = dict(DARK)  # current colours
STATE = {"mode": "dark", "dark": True}

QSS = """
QMainWindow, QDialog {{ background: {window}; }}
QWidget {{ color: {text}; }}
QToolTip {{ background: {panel}; color: {text}; border: 1px solid {border}; padding: 4px 6px; border-radius: 4px; }}

QPushButton {{ background: {button}; border: 1px solid {border}; border-radius: 6px; padding: 5px 10px; }}
QPushButton:hover {{ background: {hover}; border-color: {border_hi}; }}
QPushButton:pressed, QPushButton:checked {{ background: {pressed}; }}
QPushButton:disabled {{ color: {disabled}; background: {window}; border-color: {border}; }}
QPushButton:default {{ background: {accent}; color: {accent_text}; border: 1px solid {accent}; }}
QPushButton:default:hover {{ background: {accent_hi}; }}
QPushButton#card {{ background: {panel}; border: 1px solid {border}; border-radius: 12px; text-align: left; }}
QPushButton#card:hover {{ border: 1px solid {accent}; background: {hover}; }}

QToolButton {{ background: transparent; border: none; border-radius: 6px; padding: 4px 8px; }}
QToolButton:hover {{ background: {hover}; }}
QToolButton:pressed, QToolButton:checked {{ background: {pressed}; }}
QToolButton:disabled {{ color: {disabled}; }}
QToolBar {{ background: {window}; border: none; border-bottom: 1px solid {border}; spacing: 2px; padding: 3px 6px; }}
QToolBar::separator {{ background: {border}; width: 1px; margin: 4px 6px; }}
QStatusBar {{ background: {window}; color: {muted}; border-top: 1px solid {border}; }}
QMenuBar {{ background: {window}; }}
QMenu {{ background: {panel}; border: 1px solid {border}; border-radius: 8px; padding: 4px; }}
QMenu::item {{ padding: 5px 20px; border-radius: 4px; }}
QMenu::item:selected {{ background: {sel}; }}
QMenu::separator {{ height: 1px; background: {border}; margin: 4px 8px; }}

QLineEdit, QPlainTextEdit, QTextEdit, QTextBrowser, QSpinBox, QDoubleSpinBox, QComboBox {{
    background: {base}; border: 1px solid {border}; border-radius: 6px; padding: 4px 6px;
    selection-background-color: {accent}; selection-color: {accent_text}; }}
QLineEdit:focus, QPlainTextEdit:focus, QTextEdit:focus, QSpinBox:focus, QDoubleSpinBox:focus, QComboBox:focus {{
    border-color: {accent}; }}
QLineEdit:disabled, QSpinBox:disabled, QDoubleSpinBox:disabled, QComboBox:disabled {{ color: {disabled}; }}
QComboBox {{ padding-right: 22px; }}
QComboBox::drop-down {{ border: none; width: 20px; }}
QComboBox::down-arrow {{ image: url({img}/down.png); width: 10px; height: 6px; margin-right: 6px; }}
QSpinBox, QDoubleSpinBox {{ padding-right: 18px; }}
QSpinBox::up-button, QDoubleSpinBox::up-button, QSpinBox::down-button, QDoubleSpinBox::down-button {{
    border: none; background: transparent; width: 16px; }}
QSpinBox::up-button:hover, QDoubleSpinBox::up-button:hover, QSpinBox::down-button:hover,
QDoubleSpinBox::down-button:hover {{ background: {hover}; border-radius: 4px; }}
QSpinBox::up-arrow, QDoubleSpinBox::up-arrow {{ image: url({img}/up.png); width: 8px; height: 5px; }}
QSpinBox::down-arrow, QDoubleSpinBox::down-arrow {{ image: url({img}/down.png); width: 8px; height: 5px; }}

QCheckBox::indicator, QTreeView::indicator, QTableView::indicator, QListView::indicator, QGroupBox::indicator {{
    width: 14px; height: 14px; border: 1px solid {check_border}; border-radius: 4px; background: {base}; }}
QCheckBox::indicator:hover, QTreeView::indicator:hover, QTableView::indicator:hover {{ border-color: {accent}; }}
QCheckBox::indicator:checked, QTreeView::indicator:checked, QTableView::indicator:checked,
QListView::indicator:checked, QGroupBox::indicator:checked {{
    background: {accent}; border-color: {accent}; image: url({img}/check.png); }}
QCheckBox::indicator:indeterminate, QTreeView::indicator:indeterminate {{
    background: {accent}; border-color: {accent}; image: url({img}/dash.png); }}
QCheckBox::indicator:disabled, QTreeView::indicator:disabled, QTableView::indicator:disabled {{
    border-color: {border}; background: {window}; }}
QCheckBox::indicator:checked:disabled, QTreeView::indicator:checked:disabled {{ background: {disabled};
    border-color: {disabled}; }}
QRadioButton::indicator {{ width: 14px; height: 14px; border: 1px solid {check_border}; border-radius: 8px;
    background: {base}; }}
QRadioButton::indicator:checked {{ border: 4px solid {accent}; background: {accent_text}; width: 8px; height: 8px; }}
QComboBox QAbstractItemView {{ background: {panel}; border: 1px solid {border}; selection-background-color: {sel};
    selection-color: {text}; outline: 0; }}

QTabWidget::pane {{ border: 1px solid {border}; border-radius: 8px; top: -1px; background: {window}; }}
QTabBar::tab {{ background: transparent; color: {muted}; padding: 7px 16px; border: none;
    border-bottom: 2px solid transparent; }}
QTabBar::tab:hover {{ color: {text}; }}
QTabBar::tab:selected {{ color: {text}; border-bottom: 2px solid {accent}; }}
QTabBar::tab:disabled {{ color: {disabled}; }}

QTableView, QTreeView, QListView {{ background: {base}; alternate-background-color: {alt}; border: 1px solid {border};
    border-radius: 8px; gridline-color: {border}; outline: 0; selection-background-color: {sel};
    selection-color: {text}; }}
QTableView::item, QTreeView::item, QListView::item {{ padding: 3px 4px; }}
QTableView::item:hover, QTreeView::item:hover, QListView::item:hover {{ background: {hover}; }}
QTableView::item:selected, QTreeView::item:selected, QListView::item:selected {{ background: {sel}; color: {text}; }}
QHeaderView {{ background: transparent; }}
QHeaderView::section {{ background: {panel}; color: {muted}; border: none; border-bottom: 1px solid {border};
    border-right: 1px solid {border}; padding: 4px 6px; }}
QTableCornerButton::section {{ background: {panel}; border: none; }}

QGroupBox {{ border: 1px solid {border}; border-radius: 8px; margin-top: 14px; padding: 8px 6px 6px 6px; }}
QGroupBox::title {{ subcontrol-origin: margin; left: 10px; padding: 0 4px; color: {muted}; }}

QScrollArea {{ border: none; background: transparent; }}
QScrollBar:vertical {{ background: transparent; width: 10px; margin: 2px; }}
QScrollBar:horizontal {{ background: transparent; height: 10px; margin: 2px; }}
QScrollBar::handle {{ background: {scroll}; border-radius: 3px; }}
QScrollBar::handle:vertical {{ min-height: 28px; }}
QScrollBar::handle:horizontal {{ min-width: 28px; }}
QScrollBar::handle:hover {{ background: {border_hi}; }}
QScrollBar::add-line, QScrollBar::sub-line {{ width: 0; height: 0; }}
QScrollBar::add-page, QScrollBar::sub-page {{ background: none; }}

QProgressBar {{ background: {panel}; border: none; border-radius: 4px; max-height: 8px; text-align: center;
    color: transparent; }}
QProgressBar::chunk {{ background: {accent}; border-radius: 4px; }}
QSlider::groove:horizontal {{ height: 4px; background: {border}; border-radius: 2px; }}
QSlider::sub-page:horizontal {{ background: {accent}; border-radius: 2px; }}
QSlider::handle:horizontal {{ background: {text}; width: 14px; height: 14px; margin: -5px 0; border-radius: 7px; }}
QSlider::groove:vertical {{ width: 4px; background: {border}; border-radius: 2px; }}
QSlider::add-page:vertical {{ background: {accent}; border-radius: 2px; }}
QSlider::handle:vertical {{ background: {text}; width: 14px; height: 14px; margin: 0 -5px; border-radius: 7px; }}
QSplitter::handle {{ background: {border}; }}
QSplitter::handle:horizontal {{ width: 1px; }}
QSplitter::handle:vertical {{ height: 1px; }}
"""


def _settings():
    import appinfo
    return appinfo.settings()


def saved_mode():
    m = _settings().value("theme", "dark")
    return m if m in MODES else "dark"


def _system_dark():
    from PySide6.QtCore import Qt
    from PySide6.QtGui import QGuiApplication
    try:
        return QGuiApplication.styleHints().colorScheme() != Qt.ColorScheme.Light
    except AttributeError:
        return True


def color(name):
    return C[name]


def apply(app=None, mode=None, save=False):
    """Applies `mode` (default: the saved one) to the whole app."""
    from PySide6.QtGui import QColor, QPalette
    from PySide6.QtWidgets import QApplication
    app = app or QApplication.instance()
    mode = mode if mode in MODES else saved_mode()
    if save:
        _settings().setValue("theme", mode)
    dark = _system_dark() if mode == "system" else mode == "dark"
    STATE.update(mode=mode, dark=dark)
    C.clear()
    C.update(DARK if dark else LIGHT)
    app.setStyle("Fusion")
    p = QPalette()
    q = lambda k: QColor(C[k])  # noqa: E731
    for role, k in ((QPalette.Window, "window"), (QPalette.WindowText, "text"), (QPalette.Base, "base"),
                    (QPalette.AlternateBase, "alt"), (QPalette.Text, "text"), (QPalette.Button, "button"),
                    (QPalette.ButtonText, "text"), (QPalette.ToolTipBase, "panel"), (QPalette.ToolTipText, "text"),
                    (QPalette.Highlight, "accent"), (QPalette.HighlightedText, "accent_text"), (QPalette.Link, "link"),
                    (QPalette.LinkVisited, "link"), (QPalette.PlaceholderText, "muted"), (QPalette.Mid, "muted"),
                    (QPalette.Dark, "desc"), (QPalette.Light, "hover"), (QPalette.Midlight, "border"),
                    (QPalette.Shadow, "base"), (QPalette.BrightText, "err")):
        p.setColor(role, q(k))
    for role in (QPalette.WindowText, QPalette.Text, QPalette.ButtonText):
        p.setColor(QPalette.Disabled, role, q("disabled"))
    app.setPalette(p)
    app.setStyleSheet(QSS.format(img=_images(), **{k: v for k, v in C.items() if isinstance(v, str)}))
    if "player" in sys.modules:
        sys.modules["player"].set_colors()
    for w in app.topLevelWidgets():
        if w.isWindow() and w.isVisible():
            title_bar(w)
            w.update()
    if not getattr(app, "_theme_watch", None):
        _watch(app)
    return dark


def _images():
    """Arrow / check mark PNGs (1x and @2x) for the stylesheet, drawn with the current colours."""
    import appinfo
    from PySide6.QtCore import QPointF, Qt
    from PySide6.QtGui import QColor, QImage, QPainter, QPainterPath, QPen
    d = os.path.join(appinfo.APP_DIR, "theme", "dark" if STATE["dark"] else "light")
    os.makedirs(d, exist_ok=True)
    shapes = {  # name: (size, points in that size, colour)
        "down": ((10, 6), [(1, 1), (5, 5), (9, 1)], C["muted"]),
        "up": ((10, 6), [(1, 5), (5, 1), (9, 5)], C["muted"]),
        "check": ((14, 14), [(3.5, 7.2), (6, 9.8), (10.8, 4.4)], C["accent_text"]),
        "dash": ((14, 14), [(4, 7), (10, 7)], C["accent_text"]),
    }
    for name, ((w, h), pts, col) in shapes.items():
        for scale, suffix in ((1, ""), (2, "@2x")):
            img = QImage(w * scale, h * scale, QImage.Format_ARGB32)
            img.fill(Qt.transparent)
            p = QPainter(img)
            p.setRenderHint(QPainter.Antialiasing)
            p.setPen(QPen(QColor(col), 1.7 * scale, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
            path = QPainterPath(QPointF(pts[0][0] * scale, pts[0][1] * scale))
            for x, y in pts[1:]:
                path.lineTo(x * scale, y * scale)
            p.drawPath(path)
            p.end()
            img.save(os.path.join(d, f"{name}{suffix}.png"))
    return d.replace("\\", "/")


def _compact(b):
    """Narrow buttons (icons, "…", "×", M/S) lose the side padding so their text is not clipped."""
    if b.property("_compact_done") or b.maximumWidth() > 48:
        return
    b.setProperty("_compact_done", True)
    b.setStyleSheet(b.styleSheet() + "QPushButton{padding:3px 0px}")


def title_bar(w):
    """Dark/light native title bar (Windows 10 2004+ / 11)."""
    if os.name != "nt":
        return
    try:
        import ctypes
        v = ctypes.c_int(1 if STATE["dark"] else 0)
        ctypes.windll.dwmapi.DwmSetWindowAttribute(ctypes.c_void_p(int(w.winId())), 20, ctypes.byref(v), 4)
    except (OSError, AttributeError, ValueError):
        pass


def _watch(app):
    from PySide6.QtCore import QEvent, QObject
    from PySide6.QtWidgets import QPushButton

    class Watch(QObject):
        def eventFilter(self, obj, ev):
            if ev.type() == QEvent.Show and obj.isWidgetType():
                if obj.isWindow():
                    title_bar(obj)
                elif isinstance(obj, QPushButton):
                    _compact(obj)
            elif ev.type() == QEvent.ApplicationPaletteChange and STATE["mode"] == "system" \
                    and obj is app and _system_dark() != STATE["dark"]:
                apply(app, "system")
            return False
    app._theme_watch = Watch(app)
    app.installEventFilter(app._theme_watch)
    try:  # OS switched between light and dark while running
        app.styleHints().colorSchemeChanged.connect(lambda *_: STATE["mode"] == "system" and apply(app, "system"))
    except AttributeError:
        pass
