"""Dark Studio and Light Paper tokens and Qt widget styling."""

import ctypes
import math
import sys
from dataclasses import dataclass
from pathlib import Path
from tempfile import gettempdir

from PySide6.QtCore import QEasingCurve, QPointF, QRectF, QSize, QTimer, Qt, QVariantAnimation
from PySide6.QtGui import (QColor, QFont, QFontDatabase, QGuiApplication, QLinearGradient,
                           QPainter, QPainterPath, QPalette, QPen)
from PySide6.QtWidgets import QWidget

from .icons import icon, svg
from .presentation import FrameCover, snapshot


@dataclass(frozen=True)
class Palette:
    bg: str
    panel: str
    card: str
    hover: str
    border: str
    text: str
    muted: str
    accent: str
    accent_text: str
    selected: str
    well: str
    success: str
    danger: str
    warning: str
    # skin geometry: the studio skin keeps the original rounded cards, the
    # darkroom skin is square by design
    card_radius: int = 9
    image_radius: int = 8
    badge_radius: int = 9
    # text drawn on top of an accent fill + the accent's hover shade
    on_accent: str = "#FFFFFF"
    accent_hover: str = "#6B9FFF"
    check_mark: str = "#FFFFFF"
    # badges painted on top of thumbnails
    badge_bg: str = "#DD151B29"
    badge_tone: str = "#F1F5FF"
    checker: tuple[str, str] = ("#252B37", "#333A48")
    scroll_thumb: str = "#434E63"
    cancel_fill: str = "#285EA8"
    cancel_line: str = "#548DDE"
    cancel_text: str = "#FFFFFF"
    cancel_hover: str = "#3472C3"
    cancel_pressed: str = "#214B86"
    caption_bg: str = ""
    caption_text: str = ""


DARK = Palette("#0F1117", "#161922", "#1C202B", "#232836", "#2A3040", "#EAF0FA", "#A0ADC2",
               "#4F8CFF", "#8CB5FF", "#1C2D4A", "#10131B", "#65D7A6", "#FB8296", "#F2B973")
LIGHT = Palette("#F4F5F8", "#F9FAFC", "#FFFFFF", "#EDF1F8", "#E2E6EE", "#151923", "#546279",
                "#4F8CFF", "#214FAE", "#E2EBFD", "#EBEEF4", "#16794D", "#B32347", "#94590A",
                checker=("#D1D8E3", "#E8ECF2"), scroll_thumb="#C3CCD9",
                caption_bg="#DDE8FC", caption_text="#213658")

# --- darkroom skin: warm near-black, brass safelight, square frames -------
DARKROOM_DARK = Palette(
    "#0B0B0A", "#0E0E0D", "#151514", "#1E1D1B", "#24221F", "#EFE9DE", "#8C8577",
    "#C8A063", "#E4C288", "#2A2318", "#131110", "#8AA58F", "#C27D6B", "#D9A05B",
    card_radius=0, image_radius=0, badge_radius=2,
    on_accent="#17130C", accent_hover="#D8B574", check_mark="#141109",
    badge_bg="#D90B0B0A", badge_tone="#EFE9DE",
    checker=("#29251F", "#373128"), scroll_thumb="#4C4436",
    cancel_fill="transparent", cancel_line="#C8A063", cancel_text="#E4C288",
    cancel_hover="#2A2318", cancel_pressed="#2A2318")
DARKROOM_PAPER = Palette(
    "#ECE7DD", "#F1ECE3", "#F7F3EB", "#E4DED1", "#D8D1C2", "#1B1915", "#6F6A5E",
    "#8A6526", "#6D4D17", "#E6DDC9", "#F0EBE0", "#4F6B57", "#9C4A39", "#8A5A1E",
    card_radius=0, image_radius=0, badge_radius=2,
    on_accent="#FFFDF6", accent_hover="#6E4F1B", check_mark="#FFFDF6",
    badge_bg="#D91B1915", badge_tone="#FFFDF6",
    checker=("#D8D1C2", "#EEE8DD"), scroll_thumb="#B1A690",
    cancel_fill="transparent", cancel_line="#8A6526", cancel_text="#6D4D17",
    cancel_hover="#E6DDC9", cancel_pressed="#E6DDC9")

# --- atelier skin: neutral achromatic dark / archival matte paper, vermilion focal ---
ATELIER_DARK = Palette(
    "#111113", "#161619", "#1C1C20", "#242429", "#2B2B31", "#F0F0F2", "#9898A3",
    "#E05A3A", "#F58E72", "#2D1C18", "#0D0D0F", "#58B88A", "#D9626B", "#DFA255",
    card_radius=3, image_radius=2, badge_radius=2,
    on_accent="#FFFFFF", accent_hover="#EC6D4E", check_mark="#FFFFFF",
    badge_bg="#D9111113", badge_tone="#F0F0F2",
    checker=("#242428", "#313137"), scroll_thumb="#45454E",
    cancel_fill="transparent", cancel_line="#3E3E47", cancel_text="#C4C4CC",
    cancel_hover="#242429", cancel_pressed="#2D1C18",
    caption_bg="#161619", caption_text="#F0F0F2")
ATELIER_LIGHT = Palette(
    "#F4F3EF", "#FAF9F6", "#FFFFFF", "#ECEAE4", "#D9D6CE", "#171719", "#5C5C66",
    "#C94122", "#B8381B", "#F6E4DF", "#EAE8E2", "#1F7D53", "#B93845", "#A16514",
    card_radius=3, image_radius=2, badge_radius=2,
    on_accent="#FFFFFF", accent_hover="#B1361A", check_mark="#FFFFFF",
    badge_bg="#D9171719", badge_tone="#FAF9F6",
    checker=("#DDDAD2", "#EFECE5"), scroll_thumb="#BDB9AE",
    cancel_fill="transparent", cancel_line="#BDB9AE", cancel_text="#3D3D44",
    cancel_hover="#ECEAE4", cancel_pressed="#F6E4DF",
    caption_bg="#FAF9F6", caption_text="#171719")

SKINS = {
    "studio": {"dark": DARK, "light": LIGHT},
    "darkroom": {"dark": DARKROOM_DARK, "light": DARKROOM_PAPER},
    "atelier": {"dark": ATELIER_DARK, "light": ATELIER_LIGHT},
}
SKIN_ORDER = ("studio", "darkroom", "atelier")
SKIN_LABELS = {"studio": "工作台", "darkroom": "暗房", "atelier": "印样"}
SKIN_ICONS = {"studio": "library", "darkroom": "aperture", "atelier": "proof"}

_current = {"skin": "studio", "mode": "dark"}


def palette_for(skin, mode):
    return SKINS.get(skin, SKINS["studio"])["light" if mode == "light" else "dark"]


def current():
    """Skin and light/dark currently rendered by the application."""
    return _current["skin"], _current["mode"]


def tag_widget(widget, source=None):
    """Pin the active skin/theme onto a popup or dialog that lives outside the shell."""
    skin = source.property("studioSkin") if source is not None else None
    mode = source.property("studioTheme") if source is not None else None
    widget.setProperty("studioSkin", skin or _current["skin"])
    widget.setProperty("studioTheme", mode or _current["mode"])
    return widget


def colors(widget):
    window = widget.window()
    skin = window.property("studioSkin") or _current["skin"]
    mode = window.property("studioTheme") or _current["mode"]
    return palette_for(skin, mode)


def mono(size=12):
    font = QFont()
    font.setFamilies(["Cascadia Mono", "Consolas", "Microsoft YaHei UI"])
    font.setPixelSize(size)
    return font


def color_title_bar(window, mode, skin=None):
    if sys.platform != "win32" or QGuiApplication.platformName() != "windows":
        return
    from ctypes import wintypes

    set_attribute = ctypes.windll.dwmapi.DwmSetWindowAttribute
    set_attribute.argtypes = (wintypes.HWND, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD)
    handle = int(window.winId())
    dark = mode == "dark"
    immersive = wintypes.BOOL(dark)
    if set_attribute(handle, 20, ctypes.byref(immersive), ctypes.sizeof(immersive)):
        set_attribute(handle, 19, ctypes.byref(immersive), ctypes.sizeof(immersive))
    caption_status = 0
    p = palette_for(skin, mode)
    caption, caption_text = p.caption_bg or p.panel, p.caption_text or p.text
    for attribute, color in ((35, caption), (36, caption_text)):
        pixel = QColor(color)
        value = wintypes.DWORD(pixel.red() | pixel.green() << 8 | pixel.blue() << 16)
        status = set_attribute(handle, attribute, ctypes.byref(value), ctypes.sizeof(value))
        if attribute == 35:
            caption_status = status
    is_visible = ctypes.windll.user32.IsWindowVisible
    is_visible.argtypes = (wintypes.HWND,)
    if window.isVisible() and is_visible(handle):
        redraw_title_bar(handle, legacy=bool(caption_status))


def redraw_title_bar(handle, *, legacy):
    from ctypes import wintypes

    api = ctypes.windll.user32
    set_position = api.SetWindowPos
    set_position.argtypes = (wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int,
                             ctypes.c_int, ctypes.c_int, wintypes.UINT)
    frame_changed = 0x0020
    keep_position_size_order_focus = 0x0001 | 0x0002 | 0x0004 | 0x0010
    set_position(handle, None, 0, 0, 0, 0, frame_changed | keep_position_size_order_focus)
    if legacy:
        # Windows 10 caches the active caption until the non-client activation is repainted.
        api.GetActiveWindow.restype = wintypes.HWND
        active = api.GetActiveWindow() == handle
        notify = api.SendMessageW
        notify.argtypes = (wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)
        notify.restype = ctypes.c_ssize_t
        wm_ncactivate = 0x0086
        notify(handle, wm_ncactivate, not active, -1)
        notify(handle, wm_ncactivate, active, 0)
    redraw = api.RedrawWindow
    redraw.argtypes = (wintypes.HWND, ctypes.c_void_p, ctypes.c_void_p, wintypes.UINT)
    invalidate_frame_now = 0x0001 | 0x0400 | 0x0100 | 0x0040
    redraw(handle, None, None, invalidate_frame_now)


class ThemeReveal(FrameCover):
    def __init__(self, anchor, previous, center):
        super().__init__(anchor, previous)
        self.incoming = None
        self.center = QPointF(center)
        self.animation = QVariantAnimation(self, duration=420)
        self.animation.setStartValue(0.)
        self.animation.setEasingCurve(QEasingCurve.Type.InOutCubic)
        self.animation.valueChanged.connect(lambda _: self.update())
        self.animation.finished.connect(self.finish)
        self.freeze()

    def start(self):
        QTimer.singleShot(0, self.capture_incoming)

    def capture_incoming(self):
        if self.closed:
            return
        self.incoming = snapshot(self.anchor, colors(self.anchor).bg)
        end = max(math.hypot(x - self.center.x(), y - self.center.y())
                  for x in (0, self.width()) for y in (0, self.height()))
        self.animation.setEndValue(end + 2)
        self.animation.start()

    def finish(self):
        self.animation.stop()
        super().finish()

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.drawPixmap(self.rect(), self.previous)
        if self.incoming is not None:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            radius = float(self.animation.currentValue())
            region = QPainterPath()
            region.addEllipse(self.center, radius, radius)
            painter.setClipPath(region)
            painter.drawPixmap(self.rect(), self.incoming)


class SkinReveal(FrameCover):
    """Venetian-louver / split-flap wave transition for switching UI skins."""

    def __init__(self, anchor, previous, *, reverse=False):
        super().__init__(anchor, previous)
        self.incoming = None
        self.reverse = bool(reverse)
        self.accent = QColor(colors(anchor).accent)
        self.backdrop = QColor(colors(anchor).bg)
        self.slat_count = 10
        self.animation = QVariantAnimation(self, duration=520)
        self.animation.setStartValue(0.0)
        self.animation.setEndValue(1.0)
        self.animation.setEasingCurve(QEasingCurve.Type.Linear)
        self.animation.valueChanged.connect(lambda _: self.update())
        self.animation.finished.connect(self.finish)
        self.freeze()

    def start(self):
        QTimer.singleShot(0, self.capture_incoming)

    def capture_incoming(self):
        if self.closed:
            return
        palette = colors(self.anchor)
        self.accent = QColor(palette.accent)
        self.backdrop = QColor(palette.bg)
        self.incoming = snapshot(self.anchor, palette.bg)
        self.animation.start()

    def finish(self):
        self.animation.stop()
        super().finish()

    @staticmethod
    def _ease_in_out_cubic(t):
        if t <= 0.0:
            return 0.0
        if t >= 1.0:
            return 1.0
        return 4.0 * t * t * t if t < 0.5 else 1.0 - ((-2.0 * t + 2.0) ** 3) / 2.0

    def paintEvent(self, event):
        painter = QPainter(self)
        if self.incoming is None:
            painter.drawPixmap(self.rect(), self.previous)
            return

        progress = max(0.0, min(1.0, float(self.animation.currentValue())))
        w, h = float(self.width()), float(self.height())
        if w <= 0.0 or h <= 0.0:
            return

        painter.fillRect(self.rect(), self.backdrop)
        painter.setRenderHints(QPainter.RenderHint.Antialiasing | QPainter.RenderHint.SmoothPixmapTransform)

        n = self.slat_count
        stagger_span = 0.42
        slat_window = 1.0 - stagger_span
        slat_w = w / n

        prev_dpr = self.previous.devicePixelRatio() or 1.0
        next_dpr = self.incoming.devicePixelRatio() or 1.0

        for idx in range(n):
            order = (n - 1 - idx) if self.reverse else idx
            delay = stagger_span * (order / max(1, n - 1))
            local = max(0.0, min(1.0, (progress - delay) / slat_window))
            eased = self._ease_in_out_cubic(local)

            x0 = idx * slat_w
            x1 = w if idx == n - 1 else (idx + 1) * slat_w
            sw = x1 - x0
            cx = x0 + sw * 0.5

            # Flip 0..pi: first half shows outgoing skin compressing toward 90 deg,
            # second half flips open showing incoming skin.
            angle = math.pi * eased
            scale_x = abs(math.cos(angle))
            showing_new = eased >= 0.5
            source_pix = self.incoming if showing_new else self.previous
            dpr = next_dpr if showing_new else prev_dpr
            src_rect = QRectF(x0 * dpr, 0.0, sw * dpr, h * dpr)

            draw_w = max(1.0, sw * scale_x)
            # Subtle vertical foreshortening + diagonal wave feel at the 90-deg midpoint.
            turn = math.sin(angle)  # 0 at ends, 1 at 90 deg flip
            inset_y = 7.0 * turn
            target_rect = QRectF(cx - draw_w * 0.5, inset_y, draw_w, max(1.0, h - 2.0 * inset_y))

            # Recess gap shadow behind rotating slat
            if turn > 0.02:
                painter.fillRect(QRectF(x0, 0.0, sw, h), QColor(0, 0, 0, round(68 * turn)))

            # Draw flipped slat slice
            painter.drawPixmap(target_rect, source_pix, src_rect)

            # Directional lighting / shading across the slat face as it tilts
            if turn > 0.01:
                shade_alpha = round(105 * turn)
                if showing_new:
                    grad = QLinearGradient(target_rect.left(), 0.0, target_rect.right(), 0.0)
                    grad.setColorAt(0.0, QColor(0, 0, 0, shade_alpha))
                    grad.setColorAt(0.7, QColor(0, 0, 0, round(shade_alpha * 0.25)))
                    accent_rim = QColor(self.accent)
                    accent_rim.setAlpha(round(56 * turn))
                    grad.setColorAt(1.0, accent_rim)
                else:
                    grad = QLinearGradient(target_rect.left(), 0.0, target_rect.right(), 0.0)
                    grad.setColorAt(0.0, QColor(0, 0, 0, round(shade_alpha * 0.25)))
                    grad.setColorAt(1.0, QColor(0, 0, 0, shade_alpha))
                painter.fillRect(target_rect, grad)

                # Thin luminous specular edge along the leading slat rim
                rim_x = target_rect.right() if showing_new else target_rect.left()
                rim = QColor(self.accent if showing_new else "#ffffff")
                rim.setAlpha(round((170 if showing_new else 70) * turn))
                painter.setPen(QPen(rim, 1.25))
                painter.drawLine(QPointF(rim_x, target_rect.top()), QPointF(rim_x, target_rect.bottom()))


def apply(window, mode, skin=None):
    skin = skin if skin in SKINS else _current["skin"]
    p = palette_for(skin, mode)
    window.setProperty("studioTheme", mode)
    window.setProperty("studioSkin", skin)
    _current.update(skin=skin, mode=mode)
    if not QFontDatabase.families():
        import os
        fonts = Path(os.environ.get("WINDIR", "C:/Windows")) / "Fonts"
        for name in ("msyh.ttc", "msyhbd.ttc", "CascadiaMono.ttf", "consola.ttf"):
            if (fonts / name).is_file():
                QFontDatabase.addApplicationFont(str(fonts / name))
    font = QFont("Microsoft YaHei UI")
    font.setPixelSize(13)
    window.setFont(font)
    palette = QPalette()
    for role, value in ((QPalette.ColorRole.Window, p.bg), (QPalette.ColorRole.Base, p.well),
                        (QPalette.ColorRole.WindowText, p.text), (QPalette.ColorRole.Text, p.text),
                        (QPalette.ColorRole.Button, p.card), (QPalette.ColorRole.ButtonText, p.text),
                        (QPalette.ColorRole.Highlight, p.selected), (QPalette.ColorRole.HighlightedText, p.text)):
        palette.setColor(role, QColor(value))
    window.setPalette(palette)
    # Qt's stylesheet image provider supports embedded data through resource registration poorly.
    # Keep the check and chevron in a small generated theme asset directory.
    directory = Path(gettempdir()) / "image-manager-studio-icons"
    directory.mkdir(exist_ok=True)
    asset_paths = {}
    for name, color in (("check", p.check_mark), ("chevron", p.muted)):
        path = directory / f"{skin}-{mode}-{name}.svg"
        path.write_text(svg(name, color), encoding="utf-8")
        asset_paths[name] = path.as_posix()
    window.setStyleSheet(f"""
    QWidget {{color:{p.text}; selection-background-color:{p.selected}; selection-color:{p.text};}}
    QMainWindow, QDialog, QWidget#workspace {{background:{p.bg};}}
    QFrame[panel="true"], QWidget[panel="true"] {{background:{p.panel};}}
    QFrame[card="true"] {{background:{p.card}; border:1px solid {p.border}; border-radius:10px;}}
    QFrame[well="true"] {{background:{p.well}; border:1px solid {p.border}; border-radius:9px;}}
    QFrame[rule="true"] {{background:{p.border};}}
    QWidget#rail {{border-right:1px solid {p.border}; background:{p.panel};}}
    QWidget#topbar {{border-bottom:1px solid {p.border}; background:{p.panel};}}
    QLabel {{background:transparent;}}
    QLabel[role="title"] {{font-size:22px; font-weight:700;}}
    QLabel[role="heading"] {{font-size:15px; font-weight:700;}}
    QLabel[role="muted"] {{color:{p.muted}; font-size:12px;}}
    QLabel[role="accent"] {{color:{p.accent_text}; font-weight:600;}}
    QLabel[role="success"] {{color:{p.success};}}
    QLabel[role="danger"] {{color:{p.danger};}}
    QLabel[role="badge"] {{color:{p.muted}; background:{p.hover}; border-radius:8px; padding:2px 7px; font-size:11px;}}
    QLabel[role="loraWeight"] {{color:{p.text}; background:{p.well}; border:1px solid {p.border};
                              border-radius:5px; padding:1px 5px;}}
    QPushButton, QToolButton {{background:{p.card}; border:1px solid {p.border}; border-radius:7px; padding:5px 9px; min-height:20px;}}
    QPushButton:hover, QToolButton:hover {{background:{p.hover}; border-color:{p.muted};}}
    QPushButton:pressed, QToolButton:pressed, QPushButton:checked, QToolButton:checked {{background:{p.selected}; color:{p.accent_text}; border-color:{p.accent};}}
    QPushButton[role="primary"] {{background:{p.accent}; color:{p.on_accent}; border-color:{p.accent}; font-weight:700;}}
    QPushButton[role="primary"]:hover {{background:{p.accent_hover}; border-color:{p.accent_hover};}}
    QPushButton:disabled, QToolButton:disabled {{color:{p.muted}; border-color:{p.border}; background:{p.panel};}}
    QPushButton[role="cancel"], QToolButton[role="cancel"] {{
        color:{p.cancel_text}; background:{p.cancel_fill}; border-color:{p.cancel_line};
    }}
    QPushButton[role="cancel"]:hover, QToolButton[role="cancel"]:hover {{background:{p.cancel_hover};}}
    QPushButton[role="cancel"]:pressed, QToolButton[role="cancel"]:pressed {{background:{p.cancel_pressed};}}
    QPushButton[role="cancel"]:disabled, QToolButton[role="cancel"]:disabled {{
        color:{p.muted}; background:{p.selected}; border-color:{p.border};
    }}
    QPushButton[role="quiet"], QToolButton[role="quiet"] {{background:transparent; border-color:transparent;}}
    QPushButton[role="quiet"]:hover, QToolButton[role="quiet"]:hover {{background:{p.hover};}}
    QPushButton[noMenuIndicator="true"]::menu-indicator {{image:none; width:0;}}
    QPushButton[indexWarning="true"] {{color:{p.warning};}}
    QToolButton[role="slotClose"] {{background:{p.card}; border:1px solid {p.scroll_thumb}; padding:0;}}
    QToolButton[role="slotClose"]:hover {{border-color:{p.accent}; background:{p.card};}}
    QToolButton[role="nav"] {{color:{p.muted}; background:transparent; border-color:transparent; padding:5px; font-size:11px;}}
    QToolButton[role="nav"]:hover {{background:{p.hover}; color:{p.text};}}
    QToolButton[role="nav"]:checked {{background:{p.selected}; color:{p.accent_text}; border-color:{p.border};}}
    QWidget[currentCategory="true"] {{background:{p.selected}; border-radius:7px;}}
    QPushButton[role="category"] {{text-align:left; background:transparent; border-color:transparent;}}
    QPushButton[role="category"]:hover {{background:{p.hover};}}
    QPushButton[role="category"]:checked {{color:{p.accent_text};}}
    QPushButton[role="loraChip"], QFrame[tagChip="true"] {{background:{p.selected}; border:1px solid {p.border};
                                                       border-radius:10px;}}
    QPushButton[role="loraChip"] {{padding:0; min-height:26px;}}
    QPushButton[role="loraChip"]:hover, QPushButton[role="loraChip"]:focus {{border-color:{p.accent};}}
    QLabel[role="loraName"] {{color:{p.accent_text}; font-size:12px;}}
    QPushButton[role="tagText"], QToolButton[role="tagRemove"] {{background:transparent; border:0;
                                                              border-radius:6px; min-height:0;}}
    QPushButton[role="tagText"] {{color:{p.accent_text}; font-size:11px; padding:3px 4px;}}
    QToolButton[role="tagRemove"] {{padding:0;}}
    QPushButton[role="tagText"]:hover, QPushButton[role="tagText"]:focus,
    QToolButton[role="tagRemove"]:hover, QToolButton[role="tagRemove"]:focus {{background:{p.hover};}}
    QPushButton[role="tagText"][filterSelected="true"] {{background:{p.accent}; color:{p.on_accent};}}
    QFrame[comfyCard="true"] QPushButton, QFrame[inspectorParameters="true"] QPushButton {{
        padding:3px 7px; min-height:18px;
    }}
    QLineEdit, QComboBox, QSpinBox, QDoubleSpinBox, QPlainTextEdit, QTextEdit {{background:{p.well}; border:1px solid {p.border}; border-radius:7px; padding:5px 8px; min-height:18px;}}
    QLineEdit:focus, QComboBox:focus, QSpinBox:focus, QDoubleSpinBox:focus, QPlainTextEdit:focus {{border:1px solid {p.accent};}}
    QLineEdit[searchField="true"] QToolButton {{background:transparent; border:0; padding:0; min-height:0;}}
    QComboBox {{padding-right:23px;}}
    QComboBox::drop-down {{border:none; width:23px;}}
    QComboBox::down-arrow {{image:url("{asset_paths['chevron']}"); width:13px; height:13px;}}
    QComboBox QAbstractItemView, QMenu {{background:{p.card}; border:1px solid {p.border}; padding:4px; outline:none;}}
    QMenu::item {{padding:6px 16px; border-radius:4px;}}
    QMenu::item:selected, QListWidget::item:selected {{background:{p.selected}; color:{p.accent_text};}}
    QListView {{background:transparent; border:none; outline:none;}}
    QListWidget::item {{min-height:25px; border-radius:5px; padding:3px;}}
    QListWidget#tagFrequencies::item {{
        color:{p.text}; min-height:0; padding:2px 7px; border:1px solid {p.border};
        background:{p.card}; border-radius:{p.card_radius}px;
    }}
    QListWidget#tagFrequencies::item:hover {{background:{p.hover};}}
    QListWidget#tagFrequencies::item:selected {{background:{p.selected}; border-color:{p.accent};}}
    QFileDialog QSplitter {{background:{p.bg};}}
    QFileDialog QListView, QFileDialog QTreeView {{
        background:{p.well}; alternate-background-color:{p.panel}; border:1px solid {p.border};
    }}
    QFileDialog QListView::item:selected, QFileDialog QTreeView::item:selected {{
        background:{p.selected}; color:{p.text};
    }}
    QFileDialog QHeaderView {{background:{p.panel};}}
    QFileDialog QHeaderView::section {{
        background:{p.panel}; color:{p.text}; border:0;
        border-right:1px solid {p.border}; border-bottom:1px solid {p.border}; padding:3px 5px;
    }}
    QScrollArea {{background:transparent; border:none;}}
    QWidget[studioSurface="panel"] {{background:{p.panel};}}
    QWidget[studioSurface="bg"] {{background:{p.bg};}}
    QWidget[studioSurface="card"] {{background:{p.card};}}
    QScrollBar:vertical {{background:transparent; width:9px; margin:2px;}}
    QScrollBar:horizontal {{background:transparent; height:9px; margin:2px;}}
    QScrollBar::handle {{background:{p.scroll_thumb}; border-radius:3px; min-height:24px; min-width:24px;}}
    QScrollBar::handle:hover {{background:{p.muted};}}
    QScrollBar::add-line, QScrollBar::sub-line {{width:0; height:0;}}
    QScrollBar::add-page, QScrollBar::sub-page {{background:transparent;}}
    QSplitter::handle {{background:{p.border};}}
    QSplitter::handle:hover {{background:{p.accent};}}
    QCheckBox {{spacing:7px; min-height:21px;}}
    QCheckBox::indicator {{width:15px; height:15px; border:1px solid {p.muted}; border-radius:4px; background:{p.well};}}
    QCheckBox::indicator:checked {{image:url("{asset_paths['check']}"); background:{p.accent}; border-color:{p.accent};}}
    QSlider::groove:horizontal {{height:4px; background:{p.border}; border-radius:2px;}}
    QSlider::sub-page:horizontal {{background:{p.accent}; border-radius:2px;}}
    QSlider::handle:horizontal {{background:{p.accent}; border:2px solid {p.panel}; width:12px; margin:-6px 0; border-radius:7px;}}
    QProgressBar {{border:0; background:{p.well}; border-radius:3px; min-height:6px; max-height:6px;}}
    QProgressBar::chunk {{background:{p.accent}; border-radius:3px;}}
    QTabBar::tab {{padding:8px 12px; color:{p.muted}; border-bottom:2px solid transparent;}}
    QTabBar::tab:selected {{color:{p.accent_text}; border-color:{p.accent};}}
    QTabWidget::pane {{border:0;}}
    QToolTip {{background:{p.card}; color:{p.text}; border:1px solid {p.border}; padding:4px;}}
    QFrame[slot="true"] {{background:{p.well}; border:1px solid {p.border}; border-radius:8px;}}
    QFrame[slot="true"][active="true"] {{border:2px solid {p.accent}; background:{p.selected};}}
    QFrame[slot="true"]:hover {{border-color:{p.accent};}}
    """ + (SKIN_STYLES[skin].format(p=p) if skin in SKIN_STYLES else ""))
    # The studio skin keeps its sheet window-local: that is exactly how 4.4 renders it.
    # A skin that recolours popups (tooltips, detached menus, the viewer window) has to
    # publish the sheet application-wide, otherwise those surfaces keep the default style.
    application = QGuiApplication.instance()
    if application is not None:
        application.setStyleSheet(window.styleSheet() if skin != "studio" else "")
    for widget in window.findChildren(QWidget):
        update_icon(widget)
    window.update()


SKIN_STYLES = {
    "studio": "",
    # --- darkroom: no nested boxes, one brass accent, evidence-sheet typography
    "darkroom": """
    QMainWindow, QDialog, QWidget#workspace {{background:{p.bg};}}
    QWidget#topbar {{background:{p.bg}; border-bottom:1px solid {p.border};}}
    QFrame[card="true"] {{background:transparent; border:0; border-radius:0;}}
    QFrame[well="true"] {{background:transparent; border:0; border-radius:0;}}
    QFrame[rule="true"] {{background:{p.border};}}
    QLabel[role="title"] {{font-family:Georgia,"Songti SC","SimSun",serif; font-size:21px; font-weight:500;
                          letter-spacing:.02em;}}
    QLabel[role="heading"] {{font-family:Georgia,"Songti SC","SimSun",serif; font-size:14px; font-weight:600;
                            letter-spacing:.01em;}}
    QLabel[role="badge"] {{background:transparent; color:{p.muted}; border:1px solid {p.border};
                          border-radius:2px; padding:1px 6px; font-size:10px;}}
    QLabel[role="loraWeight"] {{background:transparent; border:1px solid {p.border}; border-radius:2px;}}
    QPushButton, QToolButton {{background:transparent; border:1px solid transparent; border-radius:2px;
                              padding:5px 8px; color:{p.text};}}
    QPushButton:hover, QToolButton:hover {{background:{p.hover}; border-color:transparent;}}
    QPushButton:pressed, QToolButton:pressed {{background:{p.selected}; color:{p.accent_text}; border-color:transparent;}}
    QPushButton:checked, QToolButton:checked {{background:{p.selected}; color:{p.accent_text}; border-color:transparent;}}
    QPushButton[role="primary"] {{background:{p.accent}; color:{p.on_accent}; border-color:{p.accent};
                                 border-radius:2px; font-weight:600;}}
    QPushButton[role="primary"]:hover {{background:{p.accent_hover}; border-color:{p.accent_hover};}}
    QPushButton[role="cancel"]:disabled, QToolButton[role="cancel"]:disabled {{
        background:transparent; border-color:{p.border}; color:{p.muted};}}
    QPushButton[role="quiet"]:hover, QToolButton[role="quiet"]:hover {{background:{p.hover};}}
    QToolButton[role="slotClose"] {{border-radius:2px;}}
    QToolButton[role="slotClose"]:hover {{background:{p.hover}; border-color:{p.accent};}}
    QToolButton[role="nav"] {{border-radius:0;}}
    QToolButton[role="nav"]:checked {{background:transparent; color:{p.accent_text}; border-color:transparent;}}
    QWidget[currentCategory="true"] {{background:transparent; border-left:2px solid {p.accent}; border-radius:0;}}
    QPushButton[role="category"] {{border-radius:0; padding-left:10px;}}
    QPushButton[role="category"]:checked {{color:{p.accent_text};}}
    QPushButton[role="loraChip"], QFrame[tagChip="true"] {{background:transparent; border:1px solid {p.border};
                                                         border-radius:2px;}}
    QPushButton[role="loraChip"]:hover, QPushButton[role="loraChip"]:focus {{border-color:{p.accent};}}
    QLineEdit, QComboBox, QSpinBox, QDoubleSpinBox, QPlainTextEdit, QTextEdit {{
        background:transparent; border:0; border-bottom:1px solid {p.border}; border-radius:0; padding:4px 2px;}}
    QLineEdit:focus, QComboBox:focus, QSpinBox:focus, QDoubleSpinBox:focus,
    QPlainTextEdit:focus, QTextEdit:focus {{border-bottom:1px solid {p.accent};}}
    QComboBox {{padding-right:20px;}}
    QComboBox QAbstractItemView, QMenu {{background:{p.card}; border:1px solid {p.border}; border-radius:2px;
                                         padding:3px;}}
    QMenu::item {{border-radius:0; padding:5px 15px;}}
    QListWidget::item {{border-radius:0;}}
    QListView::item {{border-radius:0;}}
    QScrollBar::handle {{border-radius:2px;}}
    QSplitter::handle {{background:{p.border};}}
    QCheckBox::indicator {{border-radius:1px; background:transparent;}}
    QCheckBox::indicator:checked {{background:{p.accent}; border-color:{p.accent};}}
    QSlider::groove:horizontal {{height:1px; border-radius:0; background:{p.border};}}
    QSlider::sub-page:horizontal {{border-radius:0;}}
    QSlider::handle:horizontal {{border:0; width:9px; height:9px; margin:-5px 0; border-radius:1px;}}
    QProgressBar {{border-radius:0; min-height:2px; max-height:2px; background:{p.border};}}
    QProgressBar::chunk {{border-radius:0;}}
    QTabBar::tab {{border-bottom:1px solid transparent;}}
    QTabBar::tab:selected {{border-color:{p.accent};}}
    QToolTip {{background:{p.card}; color:{p.text}; border:1px solid {p.border}; border-radius:2px; padding:5px 7px;}}
    QFrame[slot="true"] {{background:transparent; border:1px solid {p.border}; border-radius:0;}}
    QFrame[slot="true"][active="true"] {{border:1px solid {p.accent}; background:{p.selected};}}
    QFrame[slot="true"]:hover {{border-color:{p.accent};}}
    """,
    # --- atelier: true-neutral gallery backdrop, single vermilion focal, hairline structure
    "atelier": """
    QMainWindow, QDialog, QWidget#workspace {{background:{p.bg};}}
    QWidget#topbar {{background:{p.bg}; border-bottom:1px solid {p.border};}}
    QWidget#rail {{background:{p.panel}; border-right:1px solid {p.border};}}
    QFrame[card="true"] {{background:transparent; border:0; border-bottom:1px solid {p.border}; border-radius:0;}}
    QFrame[well="true"] {{background:{p.well}; border:1px solid {p.border}; border-radius:3px;}}
    QFrame[rule="true"] {{background:{p.border};}}
    QLabel[role="title"] {{font-size:19px; font-weight:600;}}
    QLabel[role="heading"] {{font-size:13px; font-weight:600;}}
    QLabel[role="badge"] {{background:transparent; color:{p.muted}; border:1px solid {p.border};
                          border-radius:2px; padding:1px 6px; font-size:10px;}}
    QLabel[role="loraWeight"] {{background:{p.panel}; color:{p.text}; border:1px solid {p.border};
                               border-radius:2px; padding:1px 5px;}}
    QPushButton, QToolButton {{background:transparent; border:1px solid {p.border}; border-radius:4px;
                              padding:4px 9px; color:{p.text};}}
    QPushButton:hover, QToolButton:hover {{background:{p.hover}; border-color:{p.muted};}}
    QPushButton:pressed, QToolButton:pressed,
    QPushButton:checked, QToolButton:checked {{background:{p.selected}; color:{p.accent_text}; border-color:{p.accent};}}
    QPushButton[role="primary"] {{background:{p.accent}; color:{p.on_accent}; border-color:{p.accent};
                                 border-radius:4px; font-weight:600;}}
    QPushButton[role="primary"]:hover {{background:{p.accent_hover}; border-color:{p.accent_hover};}}
    QPushButton[role="cancel"]:disabled, QToolButton[role="cancel"]:disabled {{
        background:transparent; border-color:{p.border}; color:{p.muted};}}
    QPushButton[role="quiet"], QToolButton[role="quiet"] {{background:transparent; border-color:transparent;}}
    QPushButton[role="quiet"]:hover, QToolButton[role="quiet"]:hover {{background:{p.hover}; border-color:transparent;}}
    QToolButton[role="slotClose"] {{border-radius:3px;}}
    QToolButton[role="slotClose"]:hover {{background:{p.hover}; border-color:{p.accent};}}
    QToolButton[role="nav"] {{border-radius:3px; border:0; border-left:2px solid transparent; padding:5px 4px;}}
    QToolButton[role="nav"]:hover {{background:{p.hover}; color:{p.text};}}
    QToolButton[role="nav"]:checked {{background:transparent; color:{p.text}; border-left:2px solid {p.accent};}}
    QWidget[currentCategory="true"] {{background:{p.hover}; border-radius:4px;}}
    QPushButton[role="category"] {{background:transparent; border:0; border-radius:4px; padding-left:9px;}}
    QPushButton[role="category"]:hover {{background:{p.hover}; border:0;}}
    QPushButton[role="category"]:checked {{background:transparent; border:0; color:{p.accent_text}; font-weight:600;}}
    QPushButton[role="loraChip"], QFrame[tagChip="true"] {{background:transparent; border:1px solid {p.border};
                                                         border-radius:3px;}}
    QPushButton[role="loraChip"]:hover, QPushButton[role="loraChip"]:focus {{border-color:{p.accent};}}
    QLineEdit, QComboBox, QSpinBox, QDoubleSpinBox, QPlainTextEdit, QTextEdit {{
        background:{p.well}; border:1px solid {p.border}; border-radius:4px; padding:4px 8px;}}
    QLineEdit:focus, QComboBox:focus, QSpinBox:focus, QDoubleSpinBox:focus,
    QPlainTextEdit:focus, QTextEdit:focus {{border:1px solid {p.accent};}}
    QComboBox QAbstractItemView, QMenu {{background:{p.panel}; border:1px solid {p.border}; border-radius:4px; padding:3px;}}
    QMenu::item {{border-radius:3px; padding:5px 14px;}}
    QListWidget::item {{border-radius:3px;}}
    QListView::item {{border-radius:3px;}}
    QScrollBar::handle {{border-radius:3px;}}
    QSplitter::handle {{background:{p.border};}}
    QCheckBox::indicator {{border-radius:2px; background:{p.well}; border:1px solid {p.muted};}}
    QCheckBox::indicator:checked {{background:{p.accent}; border-color:{p.accent};}}
    QSlider::groove:horizontal {{height:2px; border-radius:1px; background:{p.border};}}
    QSlider::sub-page:horizontal {{border-radius:1px; background:{p.accent};}}
    QSlider::handle:horizontal {{border:0; width:10px; height:10px; margin:-4px 0; border-radius:2px; background:{p.accent};}}
    QProgressBar {{border-radius:1px; min-height:2px; max-height:2px; background:{p.border};}}
    QProgressBar::chunk {{border-radius:1px; background:{p.accent};}}
    QTabBar::tab {{border-bottom:2px solid transparent; padding:7px 12px;}}
    QTabBar::tab:selected {{color:{p.text}; border-color:{p.accent};}}
    QToolTip {{background:{p.card}; color:{p.text}; border:1px solid {p.border}; border-radius:3px; padding:5px 7px;}}
    QFrame[slot="true"] {{background:{p.well}; border:1px solid {p.border}; border-radius:3px;}}
    QFrame[slot="true"][active="true"] {{border:1px solid {p.accent}; background:{p.selected};}}
    QFrame[slot="true"]:hover {{border-color:{p.accent};}}
    """,
}



def update_icon(widget):
    name = widget.property("studioIcon")
    if name:
        p = colors(widget)
        size = widget.property("studioIconSize") or 18
        tone = widget.property("studioIconTone") or ("accent_text" if widget.isCheckable() and widget.isChecked() else "muted")
        widget.setIcon(icon(name, getattr(p, tone), size))
        widget.setIconSize(QSize(size, size))
