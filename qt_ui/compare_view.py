"""Two-image comparison with a draggable wipe, synchronized zoom/pan, and a side-by-side view."""

from PySide6.QtCore import QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QPainter, QPen
from PySide6.QtWidgets import QDialog, QSlider, QWidget

from .dialogs import exec_dialog
from .theme import color_title_bar, colors, tag_widget
from .widgets import ALIGN, Segments, button, label, layout, row


class CompareCanvas(QWidget):
    position_changed = Signal(int)
    zoom_changed = Signal(float)

    def __init__(self, loader, paths):
        super().__init__()
        self.loader = loader
        self.keys = [loader.request(path, (2200, 2200), priority=4) for path in paths]
        self.mode = "wipe"
        self.position = 50
        self.zoom = 1.0
        # Pan offset expressed as normalized fractions of the fitted base image size,
        # so panning feels identical in wipe and side-by-side modes.
        self.pan = QPointF(0.0, 0.0)
        self.pan_start = None
        self.pan_origin = QPointF(0.0, 0.0)
        self.wiping = False
        self.setMinimumHeight(240)
        self.setCursor(Qt.CursorShape.SplitHCursor)
        loader.ready.connect(self.loaded)

    def loaded(self, key):
        if key in self.keys:
            self.update()

    def set_position(self, value):
        value = max(0, min(100, int(value)))
        if value != self.position:
            self.position = value
            self.update()

    def set_mode(self, mode):
        self.mode = mode
        self.wiping = False
        self.pan_start = None
        self.setCursor(Qt.CursorShape.SplitHCursor if mode == "wipe" else Qt.CursorShape.ArrowCursor)
        self.update()

    def reset_view(self):
        self.zoom = 1.0
        self.pan = QPointF(0.0, 0.0)
        self.zoom_changed.emit(self.zoom)
        self.update()

    def _side_rects(self):
        area = QRectF(self.rect())
        split = round(area.width() * (self.position if self.mode == "wipe" else 50) / 100)
        left = QRectF(0, 0, split, area.height())
        right = QRectF(split, 0, area.width() - split, area.height())
        return area, split, left, right

    def _viewport_for(self, position):
        area, split, left, right = self._side_rects()
        if self.mode == "wipe":
            return area
        side = left if position.x() < split else right
        return side.adjusted(7, 7, -7, -7)

    @staticmethod
    def _base_box(target, pixmap):
        if pixmap is None or pixmap.isNull() or target.width() <= 0 or target.height() <= 0:
            return QRectF()
        scale = min(target.width() / max(1, pixmap.width()),
                    target.height() / max(1, pixmap.height()))
        w, h = pixmap.width() * scale, pixmap.height() * scale
        return QRectF(target.center().x() - w / 2, target.center().y() - h / 2, w, h)

    def _reference_size(self, target):
        for key in self.keys:
            pixmap = self.loader.pixmap(key)
            if pixmap is not None and not pixmap.isNull():
                box = self._base_box(target, pixmap)
                return max(1.0, box.width()), max(1.0, box.height())
        return max(1.0, target.width()), max(1.0, target.height())

    def wheelEvent(self, event):
        delta = event.angleDelta().y()
        if not delta:
            return
        old_zoom = self.zoom
        new_zoom = max(1.0, min(16.0, old_zoom * (1.18 ** (delta / 120.0))))
        if abs(new_zoom - old_zoom) < 1e-6:
            event.accept()
            return
        viewport = self._viewport_for(event.position())
        ref_w, ref_h = self._reference_size(viewport)
        rel_x = (event.position().x() - viewport.center().x()) / ref_w
        rel_y = (event.position().y() - viewport.center().y()) / ref_h
        ratio = new_zoom / old_zoom
        if new_zoom <= 1.0001:
            self.zoom = 1.0
            self.pan = QPointF(0.0, 0.0)
        else:
            self.zoom = new_zoom
            self.pan = QPointF(
                rel_x + (self.pan.x() - rel_x) * ratio,
                rel_y + (self.pan.y() - rel_y) * ratio,
            )
        self.zoom_changed.emit(self.zoom)
        self.update()
        event.accept()

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.MiddleButton:
            self.pan_start = event.position()
            self.pan_origin = QPointF(self.pan)
            self.setCursor(Qt.CursorShape.ClosedHandCursor)
            event.accept()
            return
        if self.mode == "wipe" and event.button() == Qt.MouseButton.LeftButton:
            self.wiping = True
            self.position_changed.emit(max(0, min(100, round(100 * event.position().x() / max(1, self.width())))))
            event.accept()
            return
        if self.mode == "side" and event.button() == Qt.MouseButton.LeftButton and self.zoom > 1.0:
            self.pan_start = event.position()
            self.pan_origin = QPointF(self.pan)
            self.setCursor(Qt.CursorShape.ClosedHandCursor)
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        if self.pan_start is not None:
            viewport = self._viewport_for(self.pan_start)
            ref_w, ref_h = self._reference_size(viewport)
            delta = event.position() - self.pan_start
            self.pan = QPointF(self.pan_origin.x() + delta.x() / ref_w,
                               self.pan_origin.y() + delta.y() / ref_h)
            self.update()
            event.accept()
            return
        if self.wiping and self.mode == "wipe" and event.buttons() & Qt.MouseButton.LeftButton:
            self.position_changed.emit(max(0, min(100, round(100 * event.position().x() / max(1, self.width())))))
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        if self.pan_start is not None and event.button() in (Qt.MouseButton.MiddleButton, Qt.MouseButton.LeftButton):
            self.pan_start = None
            self.setCursor(Qt.CursorShape.SplitHCursor if self.mode == "wipe" else Qt.CursorShape.ArrowCursor)
            event.accept()
            return
        if self.wiping and event.button() == Qt.MouseButton.LeftButton:
            self.wiping = False
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def mouseDoubleClickEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self.reset_view()
            event.accept()
            return
        super().mouseDoubleClickEvent(event)

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        palette = colors(self)
        area, split, left, right = self._side_rects()
        for key, side in zip(self.keys, (left, right)):
            painter.save()
            painter.setClipRect(side)
            painter.fillRect(side, QColor(palette.well))
            pixmap = self.loader.pixmap(key)
            target = area if self.mode == "wipe" else side.adjusted(7, 7, -7, -7)
            if pixmap is not None and not pixmap.isNull():
                base = self._base_box(target, pixmap)
                w = base.width() * self.zoom
                h = base.height() * self.zoom
                cx = target.center().x() + self.pan.x() * base.width()
                cy = target.center().y() + self.pan.y() * base.height()
                draw_rect = QRectF(cx - w / 2, cy - h / 2, w, h)
                painter.drawPixmap(draw_rect, pixmap, QRectF(pixmap.rect()))
            else:
                painter.setPen(QColor(palette.muted))
                painter.drawText(target, ALIGN.AlignCenter, "正在载入…" if pixmap is None else "无法预览")
            painter.restore()
        painter.setPen(QPen(QColor(palette.accent if self.mode == "wipe" else palette.border), 2))
        painter.drawLine(split, 0, split, self.height())


class CompareDialog(QDialog):
    def __init__(self, parent, studio, paths):
        flags = (Qt.WindowType.Window | Qt.WindowType.WindowMinMaxButtonsHint |
                 Qt.WindowType.WindowCloseButtonHint)
        super().__init__(parent, flags)
        self.studio = studio
        self.setWindowTitle("双图对比")
        self.resize(1040, 720)
        box = layout(self, margin=12)
        self.modes = Segments([("卷帘", "wipe"), ("并排", "side")])
        self.reset_button = button("100%", glyph="expand")
        self.reset_button.setToolTip("重置缩放与平移（双击画布也可复位）")
        names = [label(path.name, "muted") for path in paths]
        for name, path in zip(names, paths):
            name.setToolTip(str(path))
        box.addLayout(row(names[0], None, self.modes, self.reset_button, None, names[1]))
        self.canvas = CompareCanvas(studio.thumbs, paths)
        self.reset_button.clicked.connect(self.canvas.reset_view)
        self.canvas.zoom_changed.connect(self.update_zoom_label)
        box.addWidget(self.canvas, 1)
        self.slider = QSlider(Qt.Orientation.Horizontal)
        self.slider.setRange(0, 100)
        self.slider.setValue(50)
        self.slider.setAccessibleName("卷帘位置")
        self.slider.valueChanged.connect(self.canvas.set_position)
        self.canvas.position_changed.connect(self.slider.setValue)
        self.modes.changed.connect(self.canvas.set_mode)
        self.modes.changed.connect(lambda mode: self.slider.setVisible(mode == "wipe"))
        box.addWidget(self.slider)
        self.hint = label("滚轮同步缩放  ·  中键拖动  ·  双击复位", "muted")
        box.addWidget(self.hint)
        self.update_zoom_label(self.canvas.zoom)
        studio.theme_changed.connect(self.apply_theme)
        self.apply_theme()

    def update_zoom_label(self, zoom):
        self.reset_button.setText(f"{round(zoom * 100)}%")

    def apply_theme(self):
        mode = self.studio.settings.theme
        skin = getattr(self.studio.settings, "skin", "studio")
        tag_widget(self, self.studio)
        if skin == "studio":
            self.setStyleSheet(self.studio.styleSheet())
        else:
            self.setStyleSheet("")
        color_title_bar(self, mode, skin)
        self.canvas.update()
        self.update()

    def closeEvent(self, event):
        try:
            self.studio.theme_changed.disconnect(self.apply_theme)
        except (RuntimeError, TypeError):
            pass
        super().closeEvent(event)


def compare_images(parent, studio, paths):
    dialog = CompareDialog(parent, studio, paths)
    exec_dialog(dialog)
    dialog.deleteLater()
