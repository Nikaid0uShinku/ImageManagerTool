"""Shared controls, virtualized image cards and the zoomable viewer."""

import json
import subprocess
from dataclasses import dataclass
from pathlib import Path

from PySide6.QtCore import (QAbstractListModel, QEasingCurve, QFile, QMimeData, QModelIndex, QPointF, QRectF,
                            QSize, QTimer, Qt, QUrl, QVariantAnimation, Signal)
from PySide6.QtGui import (QAction, QColor, QDesktopServices, QDrag, QMovie, QPainter, QPainterPath,
                           QPen, QPixmap)
from PySide6.QtMultimedia import QAudioOutput, QMediaPlayer, QVideoSink
from PySide6.QtWidgets import (QAbstractItemView, QButtonGroup, QComboBox,
                               QDoubleSpinBox, QFrame, QHBoxLayout, QLabel, QLineEdit,
                               QListView, QMessageBox, QPushButton, QScrollArea, QSpinBox,
                               QStyle, QStyledItemDelegate, QStyleOptionViewItem, QToolButton, QVBoxLayout, QWidget)

from library import normalized, within
from media import media_kind

from .icons import icon
from .dialogs import choose_save_file, message_box, prepare_dialog
from .theme import colors, mono, update_icon

ALIGN = Qt.AlignmentFlag
MIME = "application/x-image-manager-studio"


def layout(widget, vertical=True, margin=0, spacing=8):
    box = QVBoxLayout(widget) if vertical else QHBoxLayout(widget)
    box.setContentsMargins(margin, margin, margin, margin)
    box.setSpacing(spacing)
    return box


def row(*widgets, spacing=7):
    box = QHBoxLayout()
    box.setSpacing(spacing)
    for widget in widgets:
        if widget is None:
            box.addStretch()
        else:
            box.addWidget(widget)
    return box


def label(text="", role=""):
    widget = QLabel(text)
    widget.setTextFormat(Qt.TextFormat.PlainText)
    if role:
        widget.setProperty("role", role)
    return widget


def set_role(widget, role):
    widget.setProperty("role", role)
    repolish(widget)


def repolish(widget):
    widget.style().unpolish(widget)
    widget.style().polish(widget)
    widget.update()


def button(text="", action=None, *, glyph=None, role="", tool=False):
    widget = QToolButton() if tool else QPushButton()
    widget.setText(text)
    if text.replace("&", "").strip().casefold() in ("cancel", "取消"):
        role = "cancel"
    if role:
        widget.setProperty("role", role)
    if glyph:
        widget.setProperty("studioIcon", glyph)
        if role == "primary":
            widget.setProperty("studioIconTone", "on_accent")
        update_icon(widget)
    widget.setCursor(Qt.CursorShape.PointingHandCursor)
    if action:
        widget.clicked.connect(action)
    return widget


def field(placeholder="", value=""):
    widget = QLineEdit(value)
    widget.setPlaceholderText(placeholder)
    return widget


class SearchField(QLineEdit):
    def __init__(self, placeholder):
        super().__init__()
        self.setProperty("searchField", True)
        self.setPlaceholderText(placeholder)
        self.leading = QAction(self)
        self.clear_action = QAction(self)
        self.clear_action.setToolTip("清空搜索")
        self.addAction(self.leading, QLineEdit.ActionPosition.LeadingPosition)
        self.addAction(self.clear_action, QLineEdit.ActionPosition.TrailingPosition)
        self.clear_action.triggered.connect(self.clear)
        self.clear_action.setVisible(False)
        self.textChanged.connect(self.update_clear_action)
        self.recolor()

    def update_clear_action(self):
        self.clear_action.setVisible(bool(self.text()))

    def recolor(self):
        tone = colors(self).muted
        self.leading.setIcon(icon("search", tone, 16))
        self.clear_action.setIcon(icon("close", tone, 14))


def combo(items):
    widget = QComboBox()
    widget.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
    lengths = []
    for item in items:
        text, value = item if isinstance(item, tuple) else (item, item)
        widget.addItem(text, value)
        lengths.append(sum(2 if ord(letter) > 0x3000 else 1 for letter in text))
    if lengths:
        widget.setMinimumContentsLength(min(10, max(lengths)))
    return widget


def select(widget, value):
    index = widget.findData(str(value) if isinstance(value, Path) else value)
    widget.setCurrentIndex(max(0, index))


def number(low, high, value, decimals=0):
    widget = QDoubleSpinBox() if decimals else QSpinBox()
    if decimals:
        widget.setDecimals(decimals)
        widget.setSingleStep(.05)
    widget.setRange(low, high)
    widget.setValue(value)
    widget.setFont(mono())
    widget.setKeyboardTracking(False)
    return widget


class StudioScroll(QScrollArea):
    def __init__(self, widget, surface):
        super().__init__()
        self.surface = surface
        self.setWidgetResizable(True)
        self.viewport().setProperty("studioSurface", surface)
        self.viewport().setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        self.setWidget(widget)

    def setWidget(self, widget):
        widget.setProperty("studioSurface", self.surface)
        widget.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        super().setWidget(widget)


def scroll(widget, surface="panel"):
    return StudioScroll(widget, surface)


def panel():
    widget = QFrame()
    widget.setProperty("panel", True)
    return widget


def card():
    widget = QFrame()
    widget.setProperty("card", True)
    return widget


def labelled(box, title, widget):
    heading = label(title, "muted")
    heading.setBuddy(widget)
    box.addWidget(heading)
    box.addWidget(widget)
    return widget


def rule():
    widget = QFrame()
    widget.setFixedHeight(1)
    widget.setProperty("rule", True)
    return widget


class Disclosure(QWidget):
    def __init__(self, title, content, opened=False):
        super().__init__()
        box = layout(self, spacing=5)
        self.toggle = button(title, glyph="chevron")
        self.toggle.setCheckable(True)
        self.toggle.setChecked(opened)
        self.toggle.toggled.connect(content.setVisible)
        box.addWidget(self.toggle)
        box.addWidget(content)
        content.setVisible(opened)


class Segments(QWidget):
    changed = Signal(object)

    def __init__(self, items):
        super().__init__()
        self.group = QButtonGroup(self)
        self.buttons = {}
        box = layout(self, False, spacing=3)
        for title, value in items:
            item = button(title)
            item.setCheckable(True)
            self.group.addButton(item)
            self.buttons[value] = item
            item.clicked.connect(lambda checked, value=value: self.changed.emit(value))
            box.addWidget(item, 1)
        next(iter(self.buttons.values())).setChecked(True)

    def value(self):
        return next(key for key, item in self.buttons.items() if item.isChecked())

    def set_value(self, value):
        if value in self.buttons and self.value() != value:
            self.buttons[value].setChecked(True)
            self.changed.emit(value)


def error_dialog(parent, title, message):
    dialog = message_box(parent, QMessageBox.Icon.Warning, title, str(message), QMessageBox.StandardButton.Ok)
    dialog.setWindowModality(Qt.WindowModality.WindowModal)
    dialog.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
    prepare_dialog(dialog).open()
    return dialog


def reveal(path):
    path = Path(path)
    if path.is_dir():
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(path)))
    else:
        subprocess.Popen(["explorer.exe", "/select,", str(path)])


def recycle_file(path, roots):
    path = Path(path).absolute()
    resolved = path.resolve(strict=True)
    if not path.is_file() or not any(within(path, root) and within(resolved, Path(root).resolve()) for root in roots):
        raise ValueError(f"文件已移出图库根目录：{path}")
    if not QFile.moveToTrash(str(path)):
        raise OSError(f"无法移入回收站：{path}")


def choose_export(parent, title, initial, formats):
    return choose_save_file(parent, title, initial, formats)


def make_mime(kind, values):
    data = QMimeData()
    data.setData(MIME, json.dumps([kind, values], ensure_ascii=False).encode())
    return data


def read_mime(data):
    if data.hasFormat(MIME):
        try:
            kind, paths = json.loads(bytes(data.data(MIME)))
            if isinstance(kind, str) and isinstance(paths, list):
                return kind, paths
        except (ValueError, TypeError):
            pass
    return "", []


def start_drag(widget, kind, values):
    drag = QDrag(widget)
    drag.setMimeData(make_mime(kind, values))
    drag.exec(Qt.DropAction.CopyAction | Qt.DropAction.MoveAction)


@dataclass
class Entry:
    path: Path
    name: str
    subtitle: str = ""
    cover: Path | None = None
    stamp: int | None = None
    badges: tuple[str, ...] = ()
    dot: str = ""
    kind: str = "image"


class CardModel(QAbstractListModel):
    def __init__(self, parent):
        super().__init__(parent)
        self.entries = []

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.entries)

    def data(self, index, role=Qt.ItemDataRole.DisplayRole):
        if not index.isValid():
            return None
        item = self.entries[index.row()]
        if role == Qt.ItemDataRole.UserRole:
            return item
        if role == Qt.ItemDataRole.DisplayRole:
            return item.name
        if role == Qt.ItemDataRole.ToolTipRole:
            return str(item.path) + ("\n" + " · ".join(item.badges) if item.badges else "")
        return None

    def flags(self, index):
        flags = super().flags(index)
        if index.isValid() and self.parent().drag_kind:
            flags |= Qt.ItemFlag.ItemIsDragEnabled
        return flags

    def replace(self, entries):
        self.beginResetModel()
        self.entries = list(entries)
        self.endResetModel()


def crop_pixmap(painter, rect, pixmap, mode="cover"):
    if pixmap is None or pixmap.isNull() or rect.isEmpty():
        return
    sw, sh = pixmap.width(), pixmap.height()
    ratio = min(rect.width() / sw, rect.height() / sh) if mode == "contain" else max(rect.width() / sw, rect.height() / sh)
    target = QRectF(0, 0, sw * ratio, sh * ratio)
    target.moveCenter(rect.center())
    painter.drawPixmap(target, pixmap, QRectF(0, 0, sw, sh))


def pill(painter, point, text, tone="#F1F5FF", bg="#DD151B29", radius=9):
    rect = QRectF(point.x(), point.y(), painter.fontMetrics().horizontalAdvance(text) + 13, 19)
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(QColor(bg))
    painter.drawRoundedRect(rect, radius, radius)
    painter.setPen(QColor(tone))
    painter.drawText(rect, ALIGN.AlignCenter, text)
    return rect


DEFAULT_TONE = "#F1F5FF"


def coord_color(text):
    tones = ("#B7D1FF", "#99E9CB", "#FFD1A9", "#D8CBFF", "#F3C3DF")
    if text.startswith("R") and text[1:2].isdigit():
        return tones[(int(text[1:].split("·", 1)[0]) - 1) % len(tones)]
    return DEFAULT_TONE


def paint_thumbnail_hint(painter, rect, style, font, frame=None):
    waiting = frame is not None
    show_label = rect.width() >= 92 and rect.height() >= 70
    size = 32 if show_label else 21
    center = rect.center()
    glyph = QRectF(0, 0, size, size)
    glyph.moveCenter(center - QPointF(0, 9 if show_label else 5 if waiting else 0))
    name, color = ("library", style.muted) if waiting else ("image_error", style.danger)
    icon(name, color, size).paint(painter, glyph.toRect(), ALIGN.AlignCenter)

    bottom = glyph.bottom()
    if show_label:
        font.setPixelSize(11)
        painter.setFont(font)
        painter.setPen(QColor(style.muted))
        label = QRectF(rect.left(), bottom + 2, rect.width(), 16)
        painter.drawText(label, ALIGN.AlignCenter, "加载中" if waiting else "预览不可用")
        bottom = label.bottom()

    if waiting:
        alphas = (255, 218, 166, 116, 80, 80, 90, 130, 185)
        dot = QColor(style.accent_text)
        painter.setPen(Qt.PenStyle.NoPen)
        for i in range(3):
            dot.setAlpha(alphas[(frame - i * 3) % len(alphas)])
            painter.setBrush(dot)
            painter.drawEllipse(QPointF(center.x() + (i - 1) * 7, bottom + 5), 1.6, 1.6)


class CardDelegate(QStyledItemDelegate):
    def __init__(self, view):
        super().__init__(view)
        self.view = view

    def sizeHint(self, option, index):
        return self.view.card_size()

    def paint(self, painter, option, index):
        view = self.view
        style = colors(view)
        item = index.data(Qt.ItemDataRole.UserRole)
        chosen = bool(option.state & QStyle.StateFlag.State_Selected)
        hover = bool(option.state & QStyle.StateFlag.State_MouseOver)
        rect = QRectF(option.rect).adjusted(4, 4, -4, -4)
        painter.save()
        if item.path in view.lifted_paths:
            painter.setOpacity(.38)
        painter.setRenderHints(QPainter.RenderHint.Antialiasing | QPainter.RenderHint.SmoothPixmapTransform)
        painter.setPen(QPen(QColor(style.accent if chosen else style.border)))
        painter.setBrush(QColor(style.selected if chosen else style.hover if hover else style.card))
        painter.drawRoundedRect(rect, style.card_radius, style.card_radius)
        if view.mode == "list":
            image = QRectF(rect.x() + 7, rect.y() + 7, 49, rect.height() - 14)
            name = QRectF(image.right() + 9, rect.y() + 7, max(0, rect.width() - 92), 22)
        else:
            info = 42 if view.mode != "film" else 24
            image = QRectF(rect.x() + 1, rect.y() + 1, rect.width() - 2, rect.height() - info - 1)
            name = QRectF(rect.x() + 10, image.bottom() + 2, rect.width() - 20, 21)
        painter.save()
        clip = QPainterPath()
        radius = style.image_radius
        clip.addRoundedRect(image, radius, radius)
        painter.setClipPath(clip)
        painter.fillRect(image, QColor(style.well))
        path = item.cover or (item.path if item.kind != "folder" else None)
        if path:
            density = min(3, view.devicePixelRatioF())
            step = 64
            size = tuple(max(step, int((edge * density + step - 1) // step) * step)
                         for edge in (image.width(), image.height()))
            key = view.loader.request(path, size, item.stamp)
            pixmap = view.loader.pixmap(key)
            if pixmap is None:
                paint_thumbnail_hint(painter, image, style, view.font(), view.loading_frame)
                view.animate_thumbnail(index)
            elif pixmap.isNull():
                paint_thumbnail_hint(painter, image, style, view.font())
            else:
                crop_pixmap(painter, image, pixmap, "cover")
        else:
            icon("folder", style.muted, 34).paint(painter, image.toRect(), ALIGN.AlignCenter)
        painter.restore()
        font = view.font()
        font.setPixelSize(12 if view.mode != "film" else 11)
        font.setBold(True)
        painter.setFont(font)
        painter.setPen(QColor(style.text))
        painter.drawText(name, ALIGN.AlignVCenter, painter.fontMetrics().elidedText(
            item.name, view.name_elide, int(name.width())))
        if view.mode != "film":
            font.setBold(False)
            font.setPixelSize(11)
            painter.setFont(font)
            painter.setPen(QColor(style.muted))
            sub = name.translated(0, 18)
            painter.drawText(sub, ALIGN.AlignVCenter, painter.fontMetrics().elidedText(
                item.subtitle, Qt.TextElideMode.ElideRight, int(sub.width())))
        if item.dot:
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(getattr(style, item.dot)))
            painter.drawEllipse(QPointF(rect.right() - 12, rect.center().y()), 3.5, 3.5)
        if item.badges and view.mode not in ("list", "film"):
            painter.setFont(mono(10))
            for position, badge in enumerate(item.badges[:2]):
                wide = painter.fontMetrics().horizontalAdvance(badge) + 13
                tone = coord_color(badge)
                pill(painter, QPointF(image.right() - wide - 7, image.top() + 7 + position * 22), badge,
                     style.badge_tone if tone == DEFAULT_TONE else tone, style.badge_bg,
                     radius=style.badge_radius)
        order_tag = view.order_badges.get(normalized(item.path)) if view.order_badges else None
        if order_tag and view.mode not in ("list", "film"):
            badge_font = mono(11)
            badge_font.setBold(True)
            painter.setFont(badge_font)
            side = 20
            tag_rect = QRectF(image.left() + 6, image.top() + 6, side, side)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(style.accent if order_tag == "1" else style.badge_bg))
            painter.drawRoundedRect(tag_rect, style.badge_radius, style.badge_radius)
            if order_tag != "1":
                painter.setPen(QPen(QColor(style.accent), 1.2))
                painter.setBrush(Qt.BrushStyle.NoBrush)
                painter.drawRoundedRect(tag_rect.adjusted(0.6, 0.6, -0.6, -0.6),
                                        style.badge_radius, style.badge_radius)
            painter.setPen(QColor(style.on_accent if order_tag == "1" else style.badge_tone))
            painter.drawText(tag_rect, ALIGN.AlignCenter, order_tag)
        painter.restore()


class Cards(QListView):
    def __init__(self, loader, mode="grid", width=185, multi=False, *, fill_width=False,
                 name_elide=Qt.TextElideMode.ElideMiddle):
        super().__init__()
        self.loader = loader
        self.mode = mode
        self.width_hint = width
        self.fill_width = fill_width
        self.name_elide = name_elide
        self.drag_kind = ""
        self.lifted_paths = set()
        self.order_badges = {}
        self.data_model = CardModel(self)
        self.setModel(self.data_model)
        self.setItemDelegate(CardDelegate(self))
        self.setMouseTracking(True)
        self.setUniformItemSizes(True)
        self.setResizeMode(QListView.ResizeMode.Adjust)
        self.setLayoutMode(QListView.LayoutMode.Batched)
        self.setBatchSize(150)
        self.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection if multi else
                              QAbstractItemView.SelectionMode.SingleSelection)
        self.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.setHorizontalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.paint_timer = QTimer(self, singleShot=True, interval=16)
        self.paint_timer.timeout.connect(self.viewport().update)
        self.loading_rows = set()
        self.loading_frame = 0
        self.loading_timer = QTimer(self, singleShot=True, interval=90)
        self.loading_timer.timeout.connect(self.advance_loading)
        if mode in ("grid", "film"):
            self.setViewMode(QListView.ViewMode.IconMode)
            self.setMovement(QListView.Movement.Static)
            self.setWrapping(mode == "grid")
            self.setFlow(QListView.Flow.LeftToRight)
        else:
            self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        if mode == "film":
            self.setFixedHeight(106)
            self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        loader.ready.connect(self.thumbnail_ready)
        self.update_geometry()

    def thumbnail_ready(self, key):
        if self.isVisible() and not self.paint_timer.isActive():
            self.paint_timer.start()

    def animate_thumbnail(self, index):
        if self.isVisible():
            self.loading_rows.add(index.row())
            if not self.loading_timer.isActive():
                self.loading_timer.start()

    def advance_loading(self):
        rows, self.loading_rows = self.loading_rows, set()
        if self.isVisible():
            # Repaint only the rows that drew an indicator. Cards still waiting
            # schedule the next frame when the delegate paints them again.
            self.loading_frame += 1
            for row in rows:
                self.update(self.data_model.index(row))

    def card_size(self):
        if self.mode == "list":
            return QSize(max(140, self.viewport().width()), 62)
        if self.mode == "film":
            return QSize(self.width_hint, 95)
        bar = self.verticalScrollBar()
        if self.fill_width:
            # QListView reserves the styled scrollbar extent when wrapping icons.
            gutter = bar.style().pixelMetric(QStyle.PixelMetric.PM_ScrollBarExtent, None, bar) + 1
        else:
            gutter = bar.sizeHint().width() + 8
        available = self.width() - gutter
        viewport = max(90, available)
        columns = max(1, viewport // self.width_hint)
        width = min(self.width_hint * 2, viewport // columns)
        return QSize(width, round(width * .66) + 48)

    def update_geometry(self):
        if self.mode != "list":
            self.setGridSize(self.card_size())
        self.doItemsLayout()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.update_geometry()

    def wheelEvent(self, event):
        if self.mode == "grid" and event.modifiers() & Qt.KeyboardModifier.ControlModifier:
            self.width_hint = min(365, max(106, self.width_hint + (18 if event.angleDelta().y() > 0 else -18)))
            self.update_geometry()
        elif self.mode == "film" and event.angleDelta().y():
            bar = self.horizontalScrollBar()
            bar.setValue(bar.value() - event.angleDelta().y())
        else:
            super().wheelEvent(event)

    def set_order_badges(self, paths):
        updated = {normalized(path): str(i) for i, path in enumerate(paths, 1)}
        if updated != self.order_badges:
            self.order_badges = updated
            self.viewport().update()

    def set_entries(self, entries, preserve=False):
        previous = self.current_entry() if preserve else None
        paths = set(self.selected_paths()) if preserve else set()
        self.loading_rows.clear()
        self.data_model.replace(entries)
        self.update_geometry()
        if previous:
            self.focus_path(previous.path)
        if paths and self.selectionMode() == QAbstractItemView.SelectionMode.ExtendedSelection:
            from PySide6.QtCore import QItemSelectionModel
            for i, entry in enumerate(self.data_model.entries):
                if entry.path in paths:
                    self.selectionModel().select(self.data_model.index(i), QItemSelectionModel.SelectionFlag.Select)

    def current_entry(self):
        return self.currentIndex().data(Qt.ItemDataRole.UserRole)

    def selected_paths(self):
        return [index.data(Qt.ItemDataRole.UserRole).path for index in self.selectedIndexes()]

    def paint_drag_card(self, painter, index, rect):
        option = QStyleOptionViewItem()
        option.rect = rect
        option.state = QStyle.StateFlag.State_Selected
        self.itemDelegate().paint(painter, option, index)

    def focus_path(self, path):
        if path is None:
            return False
        key = normalized(path)
        for i, entry in enumerate(self.data_model.entries):
            if normalized(entry.path) == key:
                index = self.data_model.index(i)
                if self.currentIndex() != index:
                    self.setCurrentIndex(index)
                self.scrollTo(index)
                return True
        return False

    def enable_drag(self, kind):
        self.drag_kind = kind
        self.setDragEnabled(True)

    def startDrag(self, actions):
        if self.drag_kind and self.selected_paths():
            start_drag(self, self.drag_kind, [str(path) for path in self.selected_paths()])


class Preview(QWidget):
    fit_changed = Signal(bool)
    playback_changed = Signal(bool)
    seek_changed = Signal(int, int)
    playback_error = Signal(str)

    def __init__(self, loader, *, double_click_fit=True):
        super().__init__()
        self.loader = loader
        self.double_click_fit = double_click_fit
        self.image_only = False
        self.path = None
        self.key = None
        self.movie = None
        self.player = None
        self.pixmap = QPixmap()
        self.fit = True
        self.scale = 1.
        self.center = QPointF()
        self.start = None
        self.fade_pending = False
        self.fade = QVariantAnimation(self, duration=145)
        self.fade.setStartValue(0.)
        self.fade.setEndValue(1.)
        self.fade.setEasingCurve(QEasingCurve.Type.OutCubic)
        self.fade.valueChanged.connect(lambda _: self.update())
        self.setMinimumSize(80, 90)
        self.setSizePolicy(self.sizePolicy().horizontalPolicy(), self.sizePolicy().Policy.Expanding)
        loader.ready.connect(self.loaded)

    def add_navigation(self, step):
        previous = button(glyph="left", action=lambda: step(-1), tool=True)
        following = button(glyph="right", action=lambda: step(1), tool=True)
        navigation = layout(self, False, margin=12)
        for control, title in ((previous, "上一张 (←)"), (following, "下一张 (→)")):
            control.setToolTip(title)
            control.setAccessibleName(title)
            control.setFixedSize(36, 42)
        navigation.addWidget(previous, 0, Qt.AlignmentFlag.AlignVCenter)
        navigation.addStretch()
        navigation.addWidget(following, 0, Qt.AlignmentFlag.AlignVCenter)
        self.navigation = previous, following
        self.set_navigation(-1, 0)
        return previous, following

    def set_navigation(self, index, count):
        previous, following = self.navigation
        previous.setVisible(0 < index < count)
        following.setVisible(0 <= index < count - 1)

    def set_path(self, path, *, fade=False):
        if self.path == path:
            if fade and path:
                self.fade_pending = True
                self.start_fade()
            return
        self.fade.stop()
        self.fade_pending = bool(path and fade)
        if self.movie is not None:
            self.movie.stop()
            self.movie.deleteLater()
            self.movie = None
        if self.player is not None:
            self.player.stop()
            self.player.setSource(QUrl())
        self.path = path
        self.pixmap = QPixmap()
        kind = media_kind(path) if path else ""
        size = (960, 540) if kind in ("video", "audio") else (8192, 8192)
        self.key = self.loader.request(path, size, priority=4) if path else None
        self.fit = True
        self.fit_changed.emit(True)
        self.loaded(self.key)
        if kind == "gif":
            self.movie = QMovie(str(path), parent=self)
            self.movie.frameChanged.connect(self.movie_frame)
            if self.movie.isValid():
                self.movie.stateChanged.connect(
                    lambda state: self.playback_changed.emit(state == QMovie.MovieState.Running))
        self.playback_changed.emit(False)
        self.update()

    def loaded(self, key):
        if key is not None and key == self.key:
            pixmap = self.loader.pixmap(key)
            if pixmap is not None and self.pixmap.isNull():
                self.pixmap = pixmap
                self.start_fade()
                self.update()

    def start_fade(self):
        if self.fade_pending and not self.pixmap.isNull():
            self.fade_pending = False
            self.fade.start()

    def movie_frame(self):
        self.pixmap = self.movie.currentPixmap()
        self.start_fade()
        self.update()

    def toggle_playback(self):
        if self.movie is not None:
            if not self.movie.isValid():
                self.playback_error.emit(self.movie.lastErrorString())
                return
            if self.movie.state() == QMovie.MovieState.Running:
                self.movie.setPaused(True)
            elif self.movie.state() == QMovie.MovieState.Paused:
                self.movie.setPaused(False)
            else:
                self.movie.start()
        elif self.path and media_kind(self.path) in ("video", "audio"):
            if self.player is None:
                self.player = QMediaPlayer(self)
                self.audio = QAudioOutput(self.player)
                self.sink = QVideoSink(self.player)
                self.player.setAudioOutput(self.audio)
                self.player.setVideoSink(self.sink)
                self.sink.videoFrameChanged.connect(self.video_frame)
                self.player.playbackStateChanged.connect(
                    lambda state: self.playback_changed.emit(state == QMediaPlayer.PlaybackState.PlayingState))
                self.player.errorOccurred.connect(lambda _, message: self.playback_error.emit(message))
                self.player.durationChanged.connect(self.report_seek)
                self.player.positionChanged.connect(self.report_seek)
            source = QUrl.fromLocalFile(str(self.path))
            if self.player.source() != source or self.player.mediaStatus() == QMediaPlayer.MediaStatus.InvalidMedia:
                self.player.setSource(QUrl())
                self.player.setSource(source)
            if self.player.isPlaying():
                self.player.pause()
            else:
                self.player.play()

    def video_frame(self, frame):
        if not frame.isValid() or not self.path or self.player.source() != QUrl.fromLocalFile(str(self.path)):
            return
        image = frame.toImage()
        if not image.isNull():
            self.pixmap = QPixmap.fromImage(image)
            self.start_fade()
            self.update()

    def report_seek(self, *_):
        self.seek_changed.emit(self.player.position(), self.player.duration())

    def seek(self, position):
        if self.player and self.player.isSeekable():
            self.player.setPosition(position)

    def pause_playback(self):
        if self.movie and self.movie.state() == QMovie.MovieState.Running:
            self.movie.setPaused(True)
        if self.player and self.player.isPlaying():
            self.player.pause()

    def fit_scale(self):
        margin = 0 if self.image_only else 24
        return min(8., max(.001, min((self.width() - margin) / max(1, self.pixmap.width()),
                                     (self.height() - margin) / max(1, self.pixmap.height()))))

    def fit_view(self, value=True):
        self.fit = value
        self.scale = self.fit_scale() if value else 1.
        self.center = QPointF(self.rect().center())
        self.fit_changed.emit(value)
        self.update()

    def image_box(self):
        scale = self.fit_scale() if self.fit else self.scale
        box = QRectF(0, 0, self.pixmap.width() * scale, self.pixmap.height() * scale)
        box.moveCenter(QPointF(self.rect().center()) if self.fit else self.center)
        return box

    def paintEvent(self, event):
        painter = QPainter(self)
        p = colors(self)
        painter.fillRect(self.rect(), QColor("black" if self.image_only else p.well))
        if self.pixmap.isNull():
            text = "选择一张图片查看" if self.path is None else "正在载入预览…" if self.loader.pixmap(self.key) is None else "无法预览"
            painter.setPen(QColor(p.muted))
            painter.drawText(self.rect(), ALIGN.AlignCenter, text)
            return
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        if self.fade.state() == QVariantAnimation.State.Running:
            painter.setOpacity(float(self.fade.currentValue()))
        painter.drawPixmap(self.image_box(), self.pixmap, QRectF(self.pixmap.rect()))

    def wheelEvent(self, event):
        if self.pixmap.isNull():
            return
        old = self.fit_scale() if self.fit else self.scale
        center = QPointF(self.rect().center()) if self.fit else self.center
        self.scale = max(.025, min(16., old * (1.18 ** (event.angleDelta().y() / 120))))
        self.center = event.position() + (center - event.position()) * (self.scale / old)
        self.fit = False
        self.fit_changed.emit(False)
        self.update()
        event.accept()

    def mousePressEvent(self, event):
        if event.button() in (Qt.MouseButton.LeftButton, Qt.MouseButton.MiddleButton):
            self.start = event.position()
            self.setCursor(Qt.CursorShape.ClosedHandCursor)

    def mouseMoveEvent(self, event):
        if self.start is not None:
            if self.fit:
                self.scale = self.fit_scale()
                self.center = QPointF(self.rect().center())
                self.fit = False
                self.fit_changed.emit(False)
            self.center += event.position() - self.start
            self.start = event.position()
            self.update()

    def mouseReleaseEvent(self, event):
        self.start = None
        self.unsetCursor()

    def mouseDoubleClickEvent(self, event):
        if self.double_click_fit:
            self.fit_view(not self.fit)

    def hideEvent(self, event):
        self.fade.stop()
        self.fade_pending = False
        self.pause_playback()
        super().hideEvent(event)
