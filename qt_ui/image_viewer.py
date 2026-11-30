"""A resizable media viewer with optional, session-only annotations."""

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QColor, QKeySequence, QPainter, QPainterPath, QPen, QShortcut
from PySide6.QtWidgets import QDialog, QWidget

from library import normalized

from .dialogs import choose_color
from .theme import color_title_bar, tag_widget
from .widgets import Preview, button, label, layout, number, row


class AnnotatedPreview(Preview):
    def __init__(self, loader):
        super().__init__(loader)
        self.drawing = False
        self.ink = QColor("#ff4d59")
        self.diameter = 5
        self.marks = {}
        self.stroke = None

    def set_path(self, path, *, fade=False):
        if path != self.path:
            self.stroke = None
        super().set_path(path, fade=fade)

    def set_drawing(self, enabled):
        self.drawing = enabled
        if enabled:
            self.setCursor(Qt.CursorShape.CrossCursor)
        else:
            self.unsetCursor()

    def undo(self):
        marks = self.marks.get(self.path)
        if marks:
            marks.pop()
            self.stroke = None
            self.update()

    def point_on_image(self, position):
        scale = self.fit_scale() if self.fit else self.scale
        return (position - self.image_box().topLeft()) / scale

    def mousePressEvent(self, event):
        if not self.drawing or event.button() != Qt.MouseButton.LeftButton:
            return super().mousePressEvent(event)
        if self.pixmap.isNull() or not self.image_box().contains(event.position()):
            return
        self.stroke = QPainterPath(self.point_on_image(event.position()))
        scale = self.fit_scale() if self.fit else self.scale
        self.marks.setdefault(self.path, []).append((self.stroke, self.ink, self.diameter / scale))
        self.update()

    def mouseMoveEvent(self, event):
        if self.stroke is None:
            return super().mouseMoveEvent(event)
        self.stroke.lineTo(self.point_on_image(event.position()))
        self.update()

    def mouseReleaseEvent(self, event):
        if self.stroke is not None and event.button() == Qt.MouseButton.LeftButton:
            self.mouseMoveEvent(event)
            self.stroke = None
        else:
            super().mouseReleaseEvent(event)
        if self.drawing:
            self.setCursor(Qt.CursorShape.CrossCursor)

    def mouseDoubleClickEvent(self, event):
        if self.drawing and event.button() == Qt.MouseButton.LeftButton:
            self.mousePressEvent(event)
        else:
            super().mouseDoubleClickEvent(event)

    def paintEvent(self, event):
        super().paintEvent(event)
        marks = self.marks.get(self.path)
        if not marks or self.pixmap.isNull():
            return
        box = self.image_box()
        scale = self.fit_scale() if self.fit else self.scale
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setClipRect(box)
        painter.translate(box.topLeft())
        painter.scale(scale, scale)
        for path, color, width in marks:
            if path.isEmpty():
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(color)
                painter.drawEllipse(path.currentPosition(), width / 2, width / 2)
            else:
                painter.setBrush(Qt.BrushStyle.NoBrush)
                painter.setPen(QPen(color, width, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap,
                                    Qt.PenJoinStyle.RoundJoin))
                painter.drawPath(path)


class ImageViewer(QDialog):
    image_changed = Signal(object)

    def __init__(self, studio, *, annotate=False):
        flags = (Qt.WindowType.Window | Qt.WindowType.WindowMinimizeButtonHint |
                 Qt.WindowType.WindowMaximizeButtonHint | Qt.WindowType.WindowCloseButtonHint)
        super().__init__(studio, flags)
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self.resize(min(1100, studio.width()), min(780, studio.height()))
        self.studio = studio
        self.paths = ()
        self.index = 0
        self.preview = AnnotatedPreview(studio.thumbs) if annotate else Preview(studio.thumbs)
        self.preview.image_only = True
        box = layout(self, spacing=0)
        if annotate:
            box.addWidget(self.annotation_bar())
        box.addWidget(self.preview, 1)
        self.previous, self.next = self.preview.add_navigation(self.step)
        QShortcut(QKeySequence(Qt.Key.Key_Left), self, activated=lambda: self.step(-1))
        QShortcut(QKeySequence(Qt.Key.Key_Right), self, activated=lambda: self.step(1))
        QShortcut(QKeySequence(Qt.Key.Key_Space), self, activated=self.preview.toggle_playback)
        QShortcut(QKeySequence(Qt.Key.Key_F11), self, activated=self.toggle_maximized)
        studio.theme_changed.connect(self.apply_theme)
        self.apply_theme()

    def annotation_bar(self):
        widget = QWidget()
        widget.setProperty("panel", True)
        pen = button("临时画笔", glyph="edit")
        pen.setCheckable(True)
        pen.toggled.connect(self.preview.set_drawing)
        pen.setToolTip("左键画线，滚轮缩放，中键拖动。退出大图后清除笔迹。")
        width = number(1, 96, self.preview.diameter)
        width.setAccessibleName("画笔直径")
        width.valueChanged.connect(lambda size: setattr(self.preview, "diameter", size))
        color = button("颜色", self.annotation_color)
        undo = button("撤销笔迹", self.preview.undo, glyph="undo")
        QShortcut(QKeySequence.StandardKey.Undo, self, activated=self.preview.undo)
        layout(widget, margin=7).addLayout(row(pen, color, label("直径", "muted"), width, undo, None))
        return widget

    def annotation_color(self):
        color = choose_color(self, "画笔颜色", self.preview.ink)
        if color.isValid():
            self.preview.ink = color

    def apply_theme(self):
        mode = self.studio.settings.theme
        skin = getattr(self.studio.settings, "skin", "studio")
        tag_widget(self, self.studio)
        color_title_bar(self, mode, skin)

    def set_images(self, paths, current, *, force=False):
        paths = tuple(paths)
        index = paths.index(current)
        if not force and paths == self.paths and index == self.index:
            return
        self.paths, self.index = paths, index
        self.show_image(force=force)

    def show_image(self, *, force=False):
        path = self.paths[self.index]
        self.setWindowTitle(path.name)
        if force:
            self.preview.set_path(None)
        self.preview.set_path(path)
        self.preview.set_navigation(self.index, len(self.paths))
        self.image_changed.emit(path)

    def remap_paths(self, moves):
        if not moves or not self.paths:
            return
        mapping = {normalized(source): target for source, target in moves.items()}
        new_paths = tuple(mapping.get(normalized(item), item) for item in self.paths)
        if new_paths != self.paths:
            self.paths = new_paths
            if isinstance(self.preview, AnnotatedPreview) and self.preview.marks:
                self.preview.marks = {mapping.get(normalized(k), k): v for k, v in self.preview.marks.items()}
            self.show_image(force=True)

    def reload_paths(self, paths):
        keys = {normalized(path) for path in paths}
        if self.paths and normalized(self.paths[self.index]) in keys:
            self.show_image(force=True)

    def step(self, direction):
        target = self.index + direction
        if 0 <= target < len(self.paths):
            self.index = target
            self.show_image()

    def toggle_maximized(self):
        if self.isMaximized():
            self.showNormal()
        else:
            self.showMaximized()
