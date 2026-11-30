"""Layer-based Qt canvas for image editing and subject masks."""

import math
from dataclasses import dataclass, replace
from pathlib import Path

from PIL import Image
from PySide6.QtCore import QEvent, QPoint, QPointF, QRect, QRectF, QSignalBlocker, QTimer, Qt
from PySide6.QtGui import QColor, QDrag, QPainter, QPainterPath, QPen, QPixmap, QTransform
from PySide6.QtWidgets import (QApplication, QButtonGroup, QCheckBox,
                               QGraphicsRectItem, QGraphicsScene, QGraphicsView,
                               QListWidget, QListWidgetItem, QPlainTextEdit, QSplitter, QWidget)

import editor
from library import IMAGE_EXTENSIONS, normalized
from person_crop import person_mask
from typefaces import font_choices

from .dialogs import choose_color
from .gallery_picker import pick_gallery_images
from .theme import colors, mono, update_icon
from .text_boxes import TextBoxes, layer_transform
from .thumb_loader import pixels
from .widgets import (button, card, choose_export, combo, error_dialog, label, labelled,
                      layout, make_mime, number, panel, read_mime, row, rule, scroll, select)
from .xy_studio import EXPORTS

TOOLS = (
    ("移动", "move", "move"), ("裁剪", "crop", "crop"), ("画笔", "brush", "edit"),
    ("马赛克", "mosaic", "mosaic"), ("文字", "text", "text"), ("人物", "person", "person"),
    ("保留笔", "keep", "check"), ("擦除笔", "erase", "trash"),
    ("橡皮擦", "rubber", "eraser"),
)
CROP_SHAPES = ("矩形", "正方形", "圆形", "椭圆", "三角形", "圆角矩形")
STROKE_MODES = ("brush", "mosaic", "keep", "erase", "rubber")


@dataclass
class StrokeGesture:
    layer: editor.Layer
    mode: str
    points: list
    width: int
    color: str
    block: int
    draft: editor.Layer | None = None
    restore_source: Image.Image | None = None


def stroke_draft(layer):
    left, top, right, bottom = layer.crop
    limit = 1440
    if max(layer.source.size) <= limit:
        return layer
    image = editor.layer_image(replace(layer, masks=(), subject=None))
    image.thumbnail((limit, limit), Image.Resampling.BILINEAR)
    sx, sy = image.width / (right - left), image.height / (bottom - top)
    crop = (0, 0, *image.size)
    masks = []
    for shape, (l, t, r, b) in layer.masks:
        x0, y0 = round((l - left) * sx), round((t - top) * sy)
        x1, y1 = round((r - left) * sx), round((b - top) * sy)
        masks.append((shape, (x0, y0, max(x0 + 1, x1), max(y0 + 1, y1))))
    subject = None
    if layer.subject is not None:
        alpha = editor.subject_alpha(layer.subject, layer.crop).resize(image.size, Image.Resampling.BILINEAR)
        subject = editor.SubjectMask(crop, alpha)
    return replace(layer, source=image, crop=crop, strokes=(), masks=tuple(masks), subject=subject)


def raster_key(layer):
    return (id(layer.source), layer.crop, id(layer.strokes), id(layer.masks), id(layer.subject))


class EditorCanvas(QGraphicsView):
    def __init__(self, view):
        super().__init__()
        self.view = view
        self.setScene(QGraphicsScene(self))
        self.text_boxes = TextBoxes(self)
        self.setRenderHints(QPainter.RenderHint.Antialiasing | QPainter.RenderHint.SmoothPixmapTransform)
        self.setViewportUpdateMode(QGraphicsView.ViewportUpdateMode.MinimalViewportUpdate)
        self.setTransformationAnchor(QGraphicsView.ViewportAnchor.NoAnchor)
        self.setResizeAnchor(QGraphicsView.ViewportAnchor.AnchorViewCenter)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setFrameShape(QGraphicsView.Shape.NoFrame)
        self.setMouseTracking(True)
        self.setAcceptDrops(True)
        self.pan_start = None
        self.drag = None
        self.active_rect = QGraphicsRectItem()
        self.active_rect.setZValue(10001)
        self.scene().addItem(self.active_rect)
        self.active_rect.hide()
        self.pixmaps = []
        self.displayed_layers = ()
        self.fitted = True

    def drawBackground(self, painter, rect):
        p = colors(self)
        painter.fillRect(rect, QColor(p.well))
        layers = self.view.layers
        if not layers:
            return
        left, top, right, bottom = editor.bounds(layers)
        region = QRectF(left, top, right - left, bottom - top).intersected(rect)
        if region.isEmpty():
            return
        if self.view.bg.currentData() != "transparent":
            painter.fillRect(region, QColor(self.view.bg.currentData()))
            return
        # Keep the checker pitch readable even when several very large layers are fitted.
        size = 18 / max(.001, self.transform().m11())
        first, second = p.checker
        painter.save()
        painter.setClipRect(region)
        painter.fillRect(region, QColor(first))
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(second))
        for row_index in range(math.floor((region.top() - top) / size), math.ceil((region.bottom() - top) / size)):
            start = math.floor((region.left() - left) / size)
            for col in range(start + (start + row_index) % 2, math.ceil((region.right() - left) / size), 2):
                painter.drawRect(QRectF(left + col * size, top + row_index * size, size, size))
        painter.restore()

    def rectangles(self):
        p = colors(self)
        pen = QPen(QColor(p.accent))
        pen.setCosmetic(True)
        self.active_rect.setPen(pen)
        selected = self.view.current_layer()
        self.active_rect.setVisible(selected is not None)
        if selected:
            self.active_rect.setRect(*selected.box[:2], selected.width, selected.height)
        self.viewport().update()

    def update_layers(self, pixmaps, refit=False):
        previous = len(self.pixmaps)
        center = self.mapToScene(self.viewport().rect().center())
        for item in self.pixmaps:
            self.scene().removeItem(item)
        self.pixmaps.clear()
        self.displayed_layers = self.view.layers
        for i, (layer, pixmap) in enumerate(zip(self.view.layers, pixmaps)):
            item = self.scene().addPixmap(pixmap)
            item.setTransformationMode(Qt.TransformationMode.SmoothTransformation)
            item.setPos(layer.x, layer.y)
            item.setTransform(QTransform.fromScale(layer.width / max(1, pixmap.width()),
                                                   layer.height / max(1, pixmap.height())))
            item.setZValue(i)
            self.pixmaps.append(item)
        self.update_scene_bounds(center)
        self.rectangles()
        if refit or not previous:
            self.fit_layers()
        else:
            self.centerOn(center)

    def update_scene_bounds(self, center, scale=None):
        visible = self.viewport().size()
        padding = 2 * max(visible.width(), visible.height()) / max(.003, scale or self.transform().m11())
        area = QRectF(center.x() - padding, center.y() - padding, 2 * padding, 2 * padding)
        if self.view.layers:
            left, top, right, bottom = editor.bounds(self.view.layers)
            area = area.united(QRectF(left, top, right - left, bottom - top).adjusted(-padding, -padding, padding, padding))
        self.setSceneRect(area)

    def set_live_pixmap(self, layer, pixmap):
        index = self.view.active
        if 0 <= index < len(self.displayed_layers) and self.displayed_layers[index] is layer:
            item = self.pixmaps[index]
            item.setPixmap(pixmap)
            item.setTransform(QTransform.fromScale(layer.width / pixmap.width(), layer.height / pixmap.height()))

    def fit_layers(self):
        if self.view.layers:
            left, top, right, bottom = editor.bounds(self.view.layers)
            target = QRectF(left, top, right - left, bottom - top)
            self.update_scene_bounds(target.center())
            self.fitInView(target.adjusted(-35, -35, 35, 35),
                           Qt.AspectRatioMode.KeepAspectRatio)
            max_scale = 4
            if self.transform().m11() > max_scale:
                scale = max_scale / self.transform().m11()
                self.scale(scale, scale)
            self.centerOn(target.center())
        self.fitted = True
        self.show_scale()

    def show_scale(self):
        self.view.zoom.setText(f"{self.transform().m11():.0%}")

    def drawForeground(self, painter, rect):
        if not self.view.layers:
            painter.resetTransform()
            painter.setPen(QColor(colors(self).muted))
            painter.drawText(self.viewport().rect(), Qt.AlignmentFlag.AlignCenter, "从图库添加图片开始编辑")
            return
        if self.view.grid_visible.isChecked():
            self.draw_grid(painter, rect)
        box = self.view.crop_box
        if box and not box.isEmpty():
            path = self.crop_path(box)
            shade = QPainterPath()
            shade.addRect(rect.united(box))
            shade.addPath(path)
            painter.fillPath(shade, QColor(0, 0, 0, 120))
            pen = QPen(QColor(colors(self).accent), 2, Qt.PenStyle.DashLine)
            pen.setCosmetic(True)
            painter.setPen(pen)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawPath(path)
            half = 3.5 / max(.001, self.transform().m11())
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(colors(self).accent_text))
            for point in self.crop_handles(box).values():
                painter.drawRect(QRectF(point.x() - half, point.y() - half, 2 * half, 2 * half))
        if self.view.mode == "text":
            self.text_boxes.paint(painter)

    def draw_grid(self, painter, rect):
        palette = colors(self)
        pitch = self.view.grid_size.value()
        scale = max(.001, self.transform().m11())
        pitch *= max(1, math.ceil(12 / (pitch * scale)))
        ink = QColor(palette.accent_text)
        ink.setAlpha(80)
        pen = QPen(ink, 1)
        pen.setCosmetic(True)
        painter.setPen(pen)
        for x in range(math.floor(rect.left() / pitch) * pitch, math.ceil(rect.right()), pitch):
            painter.drawLine(QPointF(x, rect.top()), QPointF(x, rect.bottom()))
        for y in range(math.floor(rect.top() / pitch) * pitch, math.ceil(rect.bottom()), pitch):
            painter.drawLine(QPointF(rect.left(), y), QPointF(rect.right(), y))
        active = self.active_rect.rect()
        pen = QPen(QColor(palette.accent), 1, Qt.PenStyle.DashLine)
        pen.setCosmetic(True)
        painter.setPen(pen)
        center = active.center()
        painter.drawLine(QPointF(center.x(), active.top()), QPointF(center.x(), active.bottom()))
        painter.drawLine(QPointF(active.left(), center.y()), QPointF(active.right(), center.y()))

    def crop_path(self, box):
        path = QPainterPath()
        shape = self.view.crop_shape.currentData()
        if shape in ("圆形", "椭圆"):
            path.addEllipse(box)
        elif shape == "三角形":
            path.moveTo(box.center().x(), box.top())
            path.lineTo(box.bottomRight())
            path.lineTo(box.bottomLeft())
            path.closeSubpath()
        elif shape == "圆角矩形":
            radius = min(box.width(), box.height()) / 6
            path.addRoundedRect(box, radius, radius)
        else:
            path.addRect(box)
        return path

    @staticmethod
    def crop_handles(box):
        return {"nw": box.topLeft(), "ne": box.topRight(), "sw": box.bottomLeft(), "se": box.bottomRight()}

    def wheelEvent(self, event):
        if not self.view.layers:
            return
        scale = self.transform().m11()
        new = min(16., max(.003, scale * 1.17 ** (event.angleDelta().y() / 120)))
        mouse = event.position().toPoint()
        anchor = self.mapToScene(mouse)
        center = self.mapToScene(self.viewport().rect().center())
        self.update_scene_bounds(center, min(scale, new))
        self.scale(new / scale, new / scale)
        self.centerOn(self.mapToScene(self.viewport().rect().center()) + anchor - self.mapToScene(mouse))
        self.fitted = False
        self.show_scale()
        event.accept()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if self.fitted:
            self.fit_layers()

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.MiddleButton:
            self.pan_start = event.position().toPoint()
            self.setCursor(Qt.CursorShape.ClosedHandCursor)
            return
        if event.button() != Qt.MouseButton.LeftButton or not self.view.layers:
            return
        world = self.mapToScene(event.position().toPoint())
        mode = self.view.mode
        if mode == "move":
            for i in range(len(self.view.layers) - 1, -1, -1):
                layer = self.view.layers[i]
                if QRectF(layer.x, layer.y, layer.width, layer.height).contains(world):
                    self.view.select_layer(i)
                    self.drag = (mode, world, layer)
                    self.setCursor(Qt.CursorShape.ClosedHandCursor)
                    break
            else:
                self.pan_start = event.position().toPoint()
            return
        if mode == "crop":
            box = self.view.crop_box
            if box is not None:
                distance = 10 / max(.001, self.transform().m11())
                for handle, point in self.crop_handles(box).items():
                    if (world - point).manhattanLength() < distance:
                        opposite = {"nw": "se", "ne": "sw", "sw": "ne", "se": "nw"}[handle]
                        self.drag = (mode, self.crop_handles(box)[opposite])
                        return
                if self.crop_path(box).contains(world) and not event.modifiers() & Qt.KeyboardModifier.ShiftModifier:
                    self.drag = ("crop_move", world, QRectF(box))
                    return
            start = self.view.snapped(world)
            self.view.set_crop(QRectF(start, start))
            self.drag = (mode, start)
        elif mode == "text":
            if not self.text_boxes.press(world, event.position()):
                super().mousePressEvent(event)
        elif mode in STROKE_MODES:
            self.drag = (mode, [world])
            self.view.begin_stroke(mode, self.drag[1])

    def mouseMoveEvent(self, event):
        point = event.position().toPoint()
        if self.pan_start is not None:
            delta = point - self.pan_start
            self.horizontalScrollBar().setValue(self.horizontalScrollBar().value() - delta.x())
            self.verticalScrollBar().setValue(self.verticalScrollBar().value() - delta.y())
            self.pan_start = point
            self.fitted = False
            return
        world = self.mapToScene(point)
        if self.view.mode == "text":
            if self.text_boxes.drag is not None:
                self.text_boxes.update_drag(world, event.modifiers())
            elif self.text_boxes.editing:
                super().mouseMoveEvent(event)
            else:
                self.text_boxes.hover(world, event.position())
            return
        if not self.drag:
            return
        mode, start, *rest = self.drag
        if mode == "move":
            layer = rest[0]
            pos = self.view.snapped(QPointF(layer.x, layer.y) + world - start)
            if self.view.active < len(self.pixmaps):
                self.pixmaps[self.view.active].setPos(pos)
            self.active_rect.setRect(pos.x(), pos.y(), layer.width, layer.height)
            self.viewport().update()
        elif mode == "crop":
            self.view.set_crop(self.view.drag_crop(start, self.view.snapped(world)))
        elif mode == "crop_move":
            layer = self.view.current_layer()
            before = rest[0]
            rect = before.translated(world - start)
            rect.moveTopLeft(self.view.snapped(rect.topLeft()))
            rect.moveLeft(max(layer.x, min(rect.left(), layer.x + layer.width - rect.width())))
            rect.moveTop(max(layer.y, min(rect.top(), layer.y + layer.height - rect.height())))
            self.view.set_crop(rect)
        else:
            if world != start[-1]:
                start.append(world)
                self.view.queue_stroke_preview()

    def mouseReleaseEvent(self, event):
        self.pan_start = None
        self.unsetCursor()
        if self.view.mode == "text":
            if event.button() == Qt.MouseButton.LeftButton:
                self.text_boxes.release(self.mapToScene(event.position().toPoint()), event.modifiers())
            if self.text_boxes.editing:
                super().mouseReleaseEvent(event)
            return
        if not self.drag or event.button() != Qt.MouseButton.LeftButton:
            return
        mode, start, *rest = self.drag
        self.drag = None
        world = self.mapToScene(event.position().toPoint())
        if mode == "crop":
            self.view.set_crop(self.view.drag_crop(start, self.view.snapped(world)))
        elif mode == "move":
            layer = rest[0]
            pos = QPointF(layer.x, layer.y)
            if world != start:
                pos = self.view.snapped(pos + world - start)
                self.fitted = False
            if self.view.active < len(self.pixmaps):
                self.pixmaps[self.view.active].setPos(pos)
            self.view.replace_layer(replace(layer, x=round(pos.x()), y=round(pos.y())))
        elif mode in STROKE_MODES:
            self.view.end_stroke(world)

    def dragEnterEvent(self, event):
        kind, _ = read_mime(event.mimeData())
        if kind in ("images", "editor_layer"):
            event.acceptProposedAction()
            return
        if event.mimeData().hasUrls():
            for url in event.mimeData().urls():
                if url.isLocalFile() and Path(url.toLocalFile()).suffix.lower() in IMAGE_EXTENSIONS:
                    event.acceptProposedAction()
                    return

    def dragMoveEvent(self, event):
        self.dragEnterEvent(event)

    def dropEvent(self, event):
        world = self.mapToScene(event.position().toPoint())
        kind, values = read_mime(event.mimeData())
        if kind == "editor_layer" and values and isinstance(values[0], int):
            self.view.place_layer_at(values[0], world)
            event.acceptProposedAction()
            return
        if kind == "images":
            photos = {normalized(photo.path): photo.path for photo in self.view.studio.library.images if photo.is_image}
            paths = [photos[key] for value in values if isinstance(value, str) and (key := normalized(value)) in photos]
            if paths:
                self.view.load_paths(paths, append=True, drop_at=world)
                event.acceptProposedAction()
                return
        if event.mimeData().hasUrls():
            paths = [
                Path(url.toLocalFile()) for url in event.mimeData().urls()
                if url.isLocalFile() and Path(url.toLocalFile()).is_file()
                and Path(url.toLocalFile()).suffix.lower() in IMAGE_EXTENSIONS
            ]
            if paths:
                self.view.load_paths(paths, append=True, drop_at=world)
                event.acceptProposedAction()


class LayerList(QListWidget):
    """Layer manager list supporting drag-to-reorder (with insertion line) and drag-to-canvas placement."""

    def __init__(self, view):
        super().__init__()
        self.view = view
        self.drag_origin = None
        self.drag_row = -1
        self.drop_row = None
        self.setAcceptDrops(True)
        self.viewport().setAcceptDrops(True)
        self.setSelectionMode(QListWidget.SelectionMode.SingleSelection)

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            pos = event.position().toPoint()
            item = self.itemAt(pos)
            self.drag_origin = pos if item is not None else None
            self.drag_row = self.row(item) if item is not None else -1
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        if (self.drag_origin is not None and self.drag_row >= 0
                and event.buttons() & Qt.MouseButton.LeftButton):
            if (event.position().toPoint() - self.drag_origin).manhattanLength() >= QApplication.startDragDistance():
                row_index = self.drag_row
                self.drag_origin = None
                self.drag_row = -1
                item = self.item(row_index)
                if item is not None:
                    layer_index = item.data(Qt.ItemDataRole.UserRole)
                    if isinstance(layer_index, int) and 0 <= layer_index < len(self.view.layers):
                        self._start_layer_drag(layer_index)
                        return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        self.drag_origin = None
        self.drag_row = -1
        super().mouseReleaseEvent(event)

    def _start_layer_drag(self, layer_index):
        layer = self.view.layers[layer_index]
        drag = QDrag(self)
        drag.setMimeData(make_mime("editor_layer", [layer_index]))
        thumb = self._drag_thumbnail(layer)
        drag.setPixmap(thumb)
        # Anchor top-left corner of the dragged thumbnail right at the pointer
        drag.setHotSpot(QPoint(0, 0))
        drag.exec(Qt.DropAction.MoveAction)
        self.drop_row = None
        self.viewport().update()

    def _drag_thumbnail(self, layer):
        cached = self.view.cache.get(raster_key(layer))
        source = cached[1] if cached else QPixmap.fromImage(pixels(editor.layer_image(layer)))
        scaled = source.scaled(124, 124, Qt.AspectRatioMode.KeepAspectRatio,
                               Qt.TransformationMode.SmoothTransformation)
        p = colors(self)
        pad = 3
        canvas = QPixmap(scaled.width() + pad * 2, scaled.height() + pad * 2)
        canvas.fill(Qt.GlobalColor.transparent)
        painter = QPainter(canvas)
        painter.setRenderHints(QPainter.RenderHint.Antialiasing | QPainter.RenderHint.SmoothPixmapTransform)
        rect = QRectF(0.5, 0.5, canvas.width() - 1, canvas.height() - 1)
        painter.setBrush(QColor(p.card))
        painter.setPen(QPen(QColor(p.accent), 1.5))
        painter.drawRoundedRect(rect, 4, 4)
        painter.setOpacity(0.95)
        painter.drawPixmap(pad, pad, scaled)
        painter.end()
        return canvas

    def _drop_slot_for(self, y):
        count = self.count()
        if count == 0:
            return 0
        for row_index in range(count):
            rect = self.visualItemRect(self.item(row_index))
            if y < rect.center().y():
                return row_index
        return count

    def dragEnterEvent(self, event):
        kind, values = read_mime(event.mimeData())
        if kind == "editor_layer" and values and isinstance(values[0], int):
            self.drop_row = self._drop_slot_for(event.position().y())
            self.viewport().update()
            event.acceptProposedAction()
            return
        event.ignore()

    def dragMoveEvent(self, event):
        kind, values = read_mime(event.mimeData())
        if kind == "editor_layer" and values and isinstance(values[0], int):
            slot = self._drop_slot_for(event.position().y())
            if slot != self.drop_row:
                self.drop_row = slot
                self.viewport().update()
            event.acceptProposedAction()
            return
        event.ignore()

    def dragLeaveEvent(self, event):
        self.drop_row = None
        self.viewport().update()
        event.accept()

    def dropEvent(self, event):
        kind, values = read_mime(event.mimeData())
        slot = self._drop_slot_for(event.position().y())
        self.drop_row = None
        self.viewport().update()
        if kind == "editor_layer" and values and isinstance(values[0], int):
            self.view.reorder_layer(values[0], slot)
            event.acceptProposedAction()
            return
        event.ignore()

    def paintEvent(self, event):
        super().paintEvent(event)
        if self.drop_row is None or self.count() == 0:
            return
        if self.drop_row < self.count():
            y = self.visualItemRect(self.item(self.drop_row)).top()
        else:
            y = self.visualItemRect(self.item(self.count() - 1)).bottom()
        y = max(3, min(self.viewport().height() - 3, y))
        painter = QPainter(self.viewport())
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        accent = QColor(colors(self).accent)
        pen = QPen(accent, 2.5)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        painter.setPen(pen)
        w = self.viewport().width()
        painter.drawLine(7, y, w - 7, y)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(accent)
        painter.drawEllipse(QPoint(5, y), 3, 3)
        painter.drawEllipse(QPoint(w - 5, y), 3, 3)
        painter.end()


class EditorView(QWidget):
    def __init__(self, studio):
        super().__init__()
        self.studio = studio
        self.layers = ()
        self.active = -1
        self.mode = "move"
        self.crop_box = None
        self.paint_color = "#4F8CFF"
        self.undo_stack, self.redo_stack = [], []
        self.cache = {}
        self.render_revision = 0
        self.load_revision = 0
        self.live_stroke = None
        self.stroke_pending = False
        self.stroke_timer = QTimer(self, singleShot=True, interval=12)
        self.stroke_timer.timeout.connect(self.render_live_stroke)
        self.loading = self.exporting = self.detecting = False
        self.status = label("就绪", "muted")
        self.zoom = label("100%", "badge")
        self.zoom.setFont(mono())
        shell = layout(self, spacing=0)
        self.toolbar = QWidget()
        tool_box = layout(self.toolbar, False, spacing=6)
        self.undo_button = button("撤销", self.undo, glyph="undo")
        self.redo_button = button("重做", self.redo, glyph="redo")
        self.fit_button = button("适应窗口", lambda: self.canvas.fit_layers(), glyph="expand")
        self.export_button = button("导出图片", self.export, glyph="download", role="primary")
        self.keep_metadata = QCheckBox("保留元数据")
        self.keep_metadata.setChecked(True)
        self.keep_metadata.setToolTip("单图导出 PNG 时保留生成元数据")
        self.copy_caption = QCheckBox("复制同名 TXT")
        self.copy_caption.setToolTip("导出单张图片时一并复制源文件的同名 TXT")
        tool_box.addLayout(row(self.undo_button, self.redo_button, self.fit_button,
                               self.zoom, None, self.keep_metadata, self.copy_caption, self.export_button))
        columns = QSplitter()
        shell.addWidget(columns, 1)
        columns.addWidget(self.build_tools())
        content = QWidget()
        middle = layout(content, margin=10, spacing=7)
        middle.addLayout(row(label("编辑画布", "heading"), None, self.status))
        self.canvas = EditorCanvas(self)
        middle.addWidget(self.canvas, 1)
        middle.addWidget(label("滚轮缩放     ·     中键平移", "muted"))
        columns.addWidget(content)
        columns.addWidget(self.build_properties())
        columns.setStretchFactor(1, 1)
        columns.setSizes([101, 945, 286])
        studio.theme_changed.connect(self.canvas.rectangles)
        self.refresh()
        self.set_mode("move")

    def build_tools(self):
        widget = panel()
        widget.setFixedWidth(92)
        box = layout(widget, margin=8, spacing=6)
        box.addWidget(label("工具", "heading"))
        group = QButtonGroup(widget)
        self.tool_buttons = {}
        for text, key, glyph in TOOLS:
            item = button(text, lambda checked=False, key=key: self.choose_tool(key), glyph=glyph)
            item.setCheckable(True)
            if key == "rubber":
                item.setToolTip("擦除本图层添加的画笔、马赛克和文字")
            group.addButton(item)
            self.tool_buttons[key] = item
            box.addWidget(item)
        box.addStretch()
        return widget

    def build_properties(self):
        widget = panel()
        widget.setMinimumWidth(257)
        widget.setMaximumWidth(390)
        box = layout(widget, margin=10, spacing=8)
        self.properties_title = label("图层属性", "heading")
        box.addWidget(self.properties_title)
        properties = QWidget()
        options = layout(properties, spacing=8)
        position = self.position_panel = card()
        pos = layout(position, margin=8, spacing=5)
        self.x, self.y = number(-100000, 100000, 0), number(-100000, 100000, 0)
        self.scale_x, self.scale_y = number(.01, 20, 1, 2), number(.01, 20, 1, 2)
        pos.addWidget(label("位置 X / Y", "muted"))
        pos.addLayout(row(self.x, self.y))
        pos.addWidget(label("宽度 / 高度倍率", "muted"))
        pos.addLayout(row(self.scale_x, self.scale_y))
        for item in (self.x, self.y, self.scale_x, self.scale_y):
            item.valueChanged.connect(self.apply_position)
        self.bg = labelled(pos, "画布背景", combo([("透明", "transparent"), ("纯白", "#ffffff"), ("深炭", "#111318")]))
        self.bg.currentIndexChanged.connect(lambda _: self.canvas.viewport().update())
        self.grid_visible = QCheckBox("显示网格")
        self.grid_snap = QCheckBox("网格吸附")
        self.grid_size = number(2, 1024, self.studio.settings.editor_grid_size)
        self.grid_visible.setChecked(self.studio.settings.editor_grid)
        self.grid_snap.setChecked(self.studio.settings.editor_snap)
        pos.addLayout(row(self.grid_visible, self.grid_snap))
        pos.addLayout(row(label("网格间距 (px)", "muted"), None, self.grid_size))
        self.grid_visible.toggled.connect(self.save_grid)
        self.grid_snap.toggled.connect(self.save_grid)
        self.grid_size.valueChanged.connect(self.save_grid)
        self.grid_gap = number(0, 1024, 16)
        self.grid_gap.setAccessibleName("拼图间隔（像素）")
        self.grid_columns = number(1, 64, 2)
        self.grid_columns.setAccessibleName("拼图列数")
        pos.addLayout(row(label("列数 / 间隔 (px)", "muted"), None, self.grid_columns, self.grid_gap))
        self.arrange_button = button("按网格排列图层", self.arrange_grid, glyph="grid")
        pos.addWidget(self.arrange_button)
        options.addWidget(position)
        crop = self.crop_panel = card()
        crop_box = layout(crop, margin=8, spacing=5)
        self.crop_shape = labelled(crop_box, "裁剪形状", combo(CROP_SHAPES))
        self.ratio = labelled(crop_box, "裁剪比例", combo(list(editor.CROP_RATIOS)))
        self.ratio.currentIndexChanged.connect(self.center_crop)
        self.crop_shape.currentIndexChanged.connect(self.crop_shape_changed)
        self.crop_size = label("拖动画出裁剪范围", "muted")
        self.crop_size.setFont(mono(11))
        crop_box.addWidget(self.crop_size)
        self.apply_crop_button = button("应用裁剪", self.apply_crop, glyph="crop")
        crop_box.addLayout(row(button("清除范围", lambda: self.set_crop(None)), self.apply_crop_button))
        crop_box.addWidget(label("Shift + 拖动可新建范围", "muted"))
        options.addWidget(crop)
        brush = self.brush_panel = card()
        art = layout(brush, margin=8, spacing=5)
        self.brush = labelled(art, "笔刷直径", number(1, 1500, 36))
        self.mosaic = labelled(art, "马赛克块尺寸", number(2, 160, 12))
        self.mosaic_label = art.itemAt(2).widget()
        self.color = button("颜色  " + self.paint_color, self.choose_color)
        art.addWidget(self.color)
        options.addWidget(brush)
        lettering = self.text_panel = card()
        text_box = layout(lettering, margin=8, spacing=5)
        self.text_mark = QPlainTextEdit()
        self.text_mark.setPlaceholderText("输入新文字后点击画布放置")
        self.text_mark.setFixedHeight(63)
        text_box.addWidget(self.text_mark)
        fonts = font_choices()
        self.face = labelled(text_box, "字体", combo(list(fonts.items())))
        select(self.face, fonts.get("微软雅黑"))
        self.text_size = labelled(text_box, "字号", number(6, 1000, 48))
        self.text_align = labelled(text_box, "文字对齐", combo([("左对齐", "left"), ("居中", "center"), ("右对齐", "right")]))
        self.text_size.valueChanged.connect(lambda size: self.canvas.text_boxes.change_style(size=size))
        self.face.currentIndexChanged.connect(lambda _: self.canvas.text_boxes.change_style(face=self.face.currentData() or ""))
        self.text_align.currentIndexChanged.connect(lambda _: self.canvas.text_boxes.change_style(align=self.text_align.currentData()))
        text_box.addWidget(label("点击框内文字编辑，拖动边框或空白处移动", "muted"))
        options.addWidget(lettering)
        self.mask_panel = card()
        mask = layout(self.mask_panel, margin=8, spacing=5)
        self.detect = button("一键识别人物", self.detect_person, glyph="person")
        self.mask_info = label("在本地识别人物轮廓", "muted")
        self.mask_info.setWordWrap(True)
        mask.addWidget(self.detect)
        mask.addWidget(self.mask_info)
        options.addWidget(self.mask_panel)
        options.addStretch()
        scroller = scroll(properties)
        scroller.setMinimumHeight(157)
        box.addWidget(scroller, 2)
        box.addWidget(rule())
        self.load_button = add_layer = button(glyph="plus", tool=True)
        add_layer.setToolTip("从图库添加图层")
        add_layer.clicked.connect(lambda: self.choose_files(add_layer))
        box.addLayout(row(label("图层", "heading"), None, add_layer))
        self.layer_list = LayerList(self)
        self.layer_list.setToolTip("上下拖动调整图层顺序 · 拖到画布移动到指针位置")
        self.layer_list.currentItemChanged.connect(lambda item, _: self.select_layer(item.data(Qt.ItemDataRole.UserRole)) if item else None)
        box.addWidget(self.layer_list, 3)
        box.addLayout(row(button("上移", lambda: self.shift(1)), button("下移", lambda: self.shift(-1)),
                          None, button("移除", self.remove_layer, glyph="trash")))
        return widget

    def choose_tool(self, mode):
        self.set_mode(mode)
        if mode == "person":
            self.detect_person()

    def set_mode(self, mode):
        self.cancel_stroke()
        self.canvas.text_boxes.reset()
        self.canvas.drag = None
        self.mode = mode
        self.tool_buttons[mode].setChecked(True)
        for item in self.tool_buttons.values():
            update_icon(item)
        self.properties_title.setText({"move": "位置与缩放", "crop": "裁剪属性", "brush": "画笔属性",
                                       "mosaic": "马赛克属性", "text": "文字属性", "person": "人物抠图",
                                       "keep": "保留人物区域", "erase": "擦除人物区域", "rubber": "橡皮擦"}[mode])
        self.position_panel.setVisible(mode == "move")
        self.crop_panel.setVisible(mode == "crop")
        self.brush_panel.setVisible(mode in (*STROKE_MODES, "text"))
        self.mosaic.setVisible(mode == "mosaic")
        self.mosaic_label.setVisible(mode == "mosaic")
        self.color.setVisible(mode in ("brush", "text"))
        self.brush.setVisible(mode != "text")
        self.text_panel.setVisible(mode == "text")
        self.mask_panel.setVisible(mode in ("person", "keep", "erase"))
        if mode == "crop":
            self.center_crop()
        else:
            self.set_crop(None)

    def current_layer(self):
        return self.layers[self.active] if 0 <= self.active < len(self.layers) else None

    def select_layer(self, index):
        if index != self.active and 0 <= index < len(self.layers):
            self.cancel_stroke()
            self.canvas.text_boxes.reset()
            self.active = index
            self.sync_properties()
            with QSignalBlocker(self.layer_list):
                self.layer_list.setCurrentRow(len(self.layers) - 1 - index)
            if self.mode == "crop":
                self.center_crop()
            else:
                self.canvas.rectangles()

    def choose_files(self, anchor):
        if self.loading:
            return
        paths = pick_gallery_images(anchor, self.studio)
        if paths:
            self.load_paths(paths, append=True)

    def load_paths(self, paths, append=False, *, drop_at=None):
        self.canvas.text_boxes.reset()
        paths = [Path(path) for path in paths]
        self.load_revision += 1
        revision = self.load_revision
        self.loading = True
        self.status.setText("正在载入图层…")
        self.refresh_controls()

        def work(progress):
            layers, errors = [], []
            for path in paths:
                try:
                    layers.append(editor.load_layer(path))
                except (OSError, ValueError, Image.DecompressionBombError) as error:
                    errors.append(f"{path.name} · {error}")
            return tuple(layers), errors

        def done(result, error):
            if revision != self.load_revision:
                return
            self.loading = False
            if error:
                self.status.setText("加载失败")
                self.refresh_controls()
                return error_dialog(self, "无法加载图层", error)
            loaded, errors = result
            if loaded:
                gap = int(self.grid_gap.value())
                if drop_at is not None:
                    # Deduplicate existing layers with the same file path when dropping onto canvas
                    incoming_keys = {normalized(layer.path) for layer in loaded}
                    base = tuple(layer for layer in self.layers if normalized(layer.path) not in incoming_keys) if append else ()
                    cols = 1 if len(loaded) == 1 else (2 if len(loaded) <= 4 else math.ceil(math.sqrt(len(loaded))))
                    arranged = editor.grid_layers(loaded, cols, gap)
                    target = self.snapped(drop_at)
                    placed = tuple(replace(layer, x=layer.x + round(target.x()), y=layer.y + round(target.y()))
                                   for layer in arranged)
                    layers = base + placed
                    self.commit(layers, len(layers) - 1, refit=not base)
                else:
                    existing = self.layers if append else ()
                    layers = editor.arrange_added_layers(existing, loaded, gap)
                    self.commit(layers, len(layers) - 1, refit=True)
                self.status.setText("图层已载入")
            if errors:
                if not loaded:
                    self.status.setText("加载失败")
                error_dialog(self, "部分图层无法加载", "\n".join(errors))
            self.refresh_controls()

        self.studio.jobs.run(work, done, priority=2)

    def commit(self, layers, active, refit=False):
        if layers == self.layers:
            self.canvas.rectangles()
            return
        self.undo_stack.append((self.layers, self.active))
        self.undo_stack = self.undo_stack[-32:]
        self.redo_stack.clear()
        self.apply_document(layers, active, refit)

    def apply_document(self, layers, active, refit=False):
        self.cancel_stroke()
        self.canvas.drag = None
        self.layers, self.active = layers, active
        self.canvas.text_boxes.document_changed()
        if self.mode == "crop":
            self.center_crop()
        else:
            self.crop_box = None
        self.refresh(refit)
        self.studio.refresh_header()

    def replace_layer(self, layer):
        if self.current_layer() is not None:
            layers = self.layers[:self.active] + (layer,) + self.layers[self.active + 1:]
            self.commit(layers, self.active)

    def undo(self):
        self.canvas.text_boxes.finish_edit()
        if self.undo_stack:
            self.redo_stack.append((self.layers, self.active))
            self.apply_document(*self.undo_stack.pop())

    def redo(self):
        self.canvas.text_boxes.finish_edit()
        if self.redo_stack:
            self.undo_stack.append((self.layers, self.active))
            self.apply_document(*self.redo_stack.pop())

    def remap_paths(self, moves):
        if not moves:
            return
        mapping = {normalized(source): target for source, target in moves.items()}
        changed = False

        def remap_layers(layers):
            nonlocal changed
            updated = []
            for layer in layers:
                target = mapping.get(normalized(layer.path))
                if target is not None and target != layer.path:
                    changed = True
                    updated.append(replace(layer, path=target))
                else:
                    updated.append(layer)
            return tuple(updated)

        self.layers = remap_layers(self.layers)
        self.undo_stack = [(remap_layers(items), index) for items, index in self.undo_stack]
        self.redo_stack = [(remap_layers(items), index) for items, index in self.redo_stack]
        if changed:
            self.refresh()
            self.studio.refresh_header()

    def reload_modified_paths(self, paths):
        keys = {normalized(path) for path in paths}
        if not keys or not any(normalized(layer.path) in keys for layer in self.layers):
            return
        reloaded = []
        changed = False
        for layer in self.layers:
            if normalized(layer.path) in keys and layer.path.is_file():
                try:
                    fresh = editor.load_layer(layer.path)
                except (OSError, ValueError, Image.DecompressionBombError):
                    reloaded.append(layer)
                    continue
                if fresh.source.size == layer.source.size:
                    reloaded.append(replace(layer, source=fresh.source))
                else:
                    reloaded.append(replace(layer, source=fresh.source, crop=fresh.crop))
                changed = True
            else:
                reloaded.append(layer)
        if changed:
            self.cache.clear()
            self.apply_document(tuple(reloaded), self.active)

    def remove_layer(self):
        if self.current_layer() is not None:
            layers = self.layers[:self.active] + self.layers[self.active + 1:]
            self.commit(layers, min(self.active, len(layers) - 1))

    def shift(self, step):
        current, target = self.active, self.active + step
        if self.layers and 0 <= target < len(self.layers):
            layers = list(self.layers)
            layers[current], layers[target] = layers[target], layers[current]
            self.commit(tuple(layers), target)

    def reorder_layer(self, layer_index, drop_row):
        """Reorder layers based on a drop slot in the reversed top-to-bottom layer list."""
        count = len(self.layers)
        if not (0 <= layer_index < count):
            return
        # layer_list displays layers in reversed order (row 0 == top-most == layers[-1]).
        display = list(reversed(self.layers))
        old_row = count - 1 - layer_index
        moved = display.pop(old_row)
        target_row = max(0, min(len(display), drop_row - (1 if drop_row > old_row else 0)))
        if target_row == old_row:
            return
        display.insert(target_row, moved)
        new_layers = tuple(reversed(display))
        new_active = len(new_layers) - 1 - target_row
        self.commit(new_layers, new_active)

    def place_layer_at(self, layer_index, world):
        """Move an existing layer's top-left corner to the dropped canvas position, removing duplicate paths."""
        layers: list[editor.Layer] = list(self.layers)
        if not (0 <= layer_index < len(layers)):
            return
        target_layer = layers[layer_index]
        target_key = normalized(target_layer.path)
        snapped = self.snapped(world)
        moved = replace(target_layer, x=round(snapped.x()), y=round(snapped.y()))
        # Remove any other layers sharing the same image path to prevent duplicates on canvas.
        new_layers = []
        new_active = 0
        for idx, layer in enumerate(layers):
            if idx == layer_index:
                new_active = len(new_layers)
                new_layers.append(moved)
            elif normalized(layer.path) != target_key:
                new_layers.append(layer)
        self.canvas.fitted = False
        self.commit(tuple(new_layers), new_active)

    def refresh_controls(self):
        selected = bool(self.layers)
        self.undo_button.setEnabled(bool(self.undo_stack))
        self.redo_button.setEnabled(bool(self.redo_stack))
        self.load_button.setEnabled(not self.loading)
        self.export_button.setEnabled(selected and not self.loading and not self.exporting)
        self.fit_button.setEnabled(selected)
        self.arrange_button.setEnabled(len(self.layers) > 1)
        self.detect.setEnabled(selected and not self.detecting)
        self.copy_caption.setEnabled(len(self.layers) == 1)
        self.keep_metadata.setEnabled(len(self.layers) == 1)

    def sync_properties(self):
        layer = self.current_layer()
        values = (layer.x, layer.y, layer.scale, layer.height_scale) if layer else (0, 0, 1., 1.)
        for control, value in zip((self.x, self.y, self.scale_x, self.scale_y), values):
            with QSignalBlocker(control):
                control.setValue(value)

    def refresh(self, refit=False):
        with QSignalBlocker(self.layer_list):
            self.layer_list.clear()
            for i, layer in reversed(list(enumerate(self.layers))):
                item = QListWidgetItem(f"{layer.path.name}   ·   {layer.width} × {layer.height}")
                item.setToolTip(str(layer.path))
                item.setData(Qt.ItemDataRole.UserRole, i)
                self.layer_list.addItem(item)
            if self.active >= 0:
                self.layer_list.setCurrentRow(len(self.layers) - 1 - self.active)
        self.sync_properties()
        self.refresh_controls()
        self.render_revision += 1
        revision = self.render_revision
        layers = self.layers
        old = self.cache

        keys = [raster_key(layer) for layer in layers]
        cached = {key: old[key] for key in keys if key in old}
        if all(key in cached for key in keys):
            self.cache = cached
            self.canvas.update_layers([cached[key][1] for key in keys], refit)
            return

        def work(progress):
            result = {}
            for key, layer in zip(keys, layers):
                if key not in cached and key not in result:
                    image = editor.layer_image(layer)
                    image.thumbnail((2200, 2200), Image.Resampling.LANCZOS)
                    result[key] = layer, pixels(image)
            return result

        def done(result, error):
            if revision != self.render_revision:
                return
            if error:
                return error_dialog(self, "无法渲染图层", error)
            self.cache = {**cached, **{key: (layer, QPixmap.fromImage(image)) for key, (layer, image) in result.items()}}
            self.canvas.update_layers([self.cache[key][1] for key in keys], refit)

        self.studio.jobs.run(work, done, priority=2)

    def apply_position(self, *_):
        layer = self.current_layer()
        if layer:
            sx, sy = self.scale_x.value(), self.scale_y.value()
            x, y = self.x.value(), self.y.value()
            if (x, y) != (layer.x, layer.y):
                self.canvas.fitted = False
            self.replace_layer(replace(layer, x=x, y=y, scale=sx,
                                       scale_y=None if sx == sy else sy))

    def save_grid(self, *_):
        settings = self.studio.settings
        settings.editor_grid = self.grid_visible.isChecked()
        settings.editor_snap = self.grid_snap.isChecked()
        settings.editor_grid_size = self.grid_size.value()
        self.studio.settings_dirty.start()
        self.canvas.viewport().update()

    def snapped(self, point):
        if not self.grid_snap.isChecked():
            return point
        pitch = self.grid_size.value()
        return QPointF(round(point.x() / pitch) * pitch, round(point.y() / pitch) * pitch)

    def arrange_grid(self):
        if len(self.layers) > 1:
            self.commit(editor.grid_layers(self.layers, self.grid_columns.value(), self.grid_gap.value()),
                        self.active, refit=True)

    def crop_shape_changed(self, *_):
        self.ratio.setEnabled(self.crop_shape.currentData() not in ("圆形", "正方形"))
        self.center_crop()

    def crop_ratio(self, layer):
        ratio = (1 if self.crop_shape.currentData() in ("圆形", "正方形")
                 else editor.CROP_RATIOS[self.ratio.currentData()])
        return ratio * layer.scale / layer.height_scale if ratio else None

    def set_crop(self, box):
        self.crop_box = box
        layer = self.current_layer()
        self.apply_crop_button.setEnabled(bool(box and box.width() >= 1 and box.height() >= 1))
        if layer and box:
            l, t, r, b = editor.crop_in_source(layer, (box.left(), box.top(), box.right(), box.bottom()))
            self.crop_size.setText(f"{r - l} × {b - t} px")
        else:
            self.crop_size.setText("拖动画出裁剪范围")
        self.canvas.rectangles()

    def center_crop(self, *_):
        layer = self.current_layer()
        if not layer or self.mode != "crop":
            return
        ratio = self.crop_ratio(layer)
        width, height = layer.width, layer.height
        if ratio:
            width = min(width, height * ratio)
            height = width / ratio
        rect = QRectF(0, 0, width, height)
        rect.moveCenter(QPointF(layer.x + layer.width / 2, layer.y + layer.height / 2))
        self.set_crop(rect)

    def drag_crop(self, start, end):
        layer = self.current_layer()
        left, top, right, bottom = layer.box
        start = QPointF(min(right, max(left, start.x())), min(bottom, max(top, start.y())))
        end = QPointF(min(right, max(left, end.x())), min(bottom, max(top, end.y())))
        ratio = self.crop_ratio(layer)
        if ratio:
            dx, dy = end.x() - start.x(), end.y() - start.y()
            width = min(abs(dx), abs(dy) * ratio)
            end = QPointF(start.x() + math.copysign(width, dx), start.y() + math.copysign(width / ratio, dy))
        return QRectF(start, end).normalized()

    def apply_crop(self):
        layer, box = self.current_layer(), self.crop_box
        if layer and box:
            l, t, r, b = editor.crop_in_source(layer, (box.left(), box.top(), box.right(), box.bottom()))
            if r > l and b > t:
                shape = self.crop_shape.currentData()
                if shape in ("圆形", "正方形"):
                    side = min(r - l, b - t)
                    r, b = l + side, t + side
                bounds = l, t, r, b
                masks = layer.masks if shape in ("矩形", "正方形") else (*layer.masks, (shape, bounds))
                x, y, *_ = editor.crop_on_canvas(layer, (l, t, r, b))
                self.replace_layer(replace(layer, crop=bounds, x=round(x), y=round(y), masks=masks))
                self.set_crop(None)

    def choose_color(self):
        mark = self.canvas.text_boxes.selected() if self.mode == "text" else None
        color = choose_color(self, "绘制颜色", mark.color if mark else self.paint_color)
        if color.isValid():
            self.paint_color = color.name()
            self.color.setText("颜色  " + self.paint_color)
            if self.mode == "text":
                self.canvas.text_boxes.change_style(color=self.paint_color)

    @staticmethod
    def source_point(layer, point):
        return (round(layer.crop[0] + (point.x() - layer.x) / layer.scale),
                round(layer.crop[1] + (point.y() - layer.y) / layer.height_scale))

    def begin_stroke(self, mode, points):
        layer = self.current_layer()
        if mode == "rubber" and not layer.strokes:
            return
        width = max(1, round(self.brush.value() / layer.scale))
        self.live_stroke = StrokeGesture(layer, mode, points, width, self.paint_color, self.mosaic.value())
        self.queue_stroke_preview()

    def queue_stroke_preview(self):
        if not self.stroke_pending and not self.stroke_timer.isActive():
            self.stroke_timer.start()

    @staticmethod
    def stroke_layer(stroke, points, draft=None):
        layer = stroke.layer
        width, block = stroke.width, stroke.block
        local = tuple(EditorView.source_point(layer, point) for point in points)
        if draft is not None and draft is not layer:
            left, top, right, bottom = layer.crop
            sx, sy = draft.source.width / (right - left), draft.source.height / (bottom - top)
            local = tuple((round((x - left) * sx), round((y - top) * sy)) for x, y in local)
            width, block = max(1, round(width * sx)), max(1, round(block * sx))
            layer = draft
        if stroke.mode == "brush":
            mark = editor.Stroke(local, stroke.color, width)
        elif stroke.mode == "mosaic":
            mark = editor.Mosaic(local, width, block)
        elif stroke.mode == "rubber":
            mark = editor.Eraser(local, width)
        else:
            mask = layer.subject or editor.SubjectMask(layer.crop, Image.new("L", (1, 1), 255))
            mark = editor.MaskStroke(local, width, 255 if stroke.mode == "keep" else 0)
            return replace(layer, subject=replace(mask, strokes=(*mask.strokes, mark)))
        return replace(layer, strokes=(*layer.strokes, mark))

    def render_live_stroke(self):
        stroke = self.live_stroke
        if stroke is None:
            return
        snapshot = tuple(stroke.points)
        source = stroke.draft
        restore_source = stroke.restore_source
        self.stroke_pending = True

        def work(progress):
            draft = source if source is not None else stroke_draft(stroke.layer)
            original = restore_source
            if stroke.mode == "rubber" and draft is not stroke.layer and original is None:
                original = stroke.layer.source.crop(stroke.layer.crop).resize(draft.source.size, Image.Resampling.BILINEAR,
                                                                               reducing_gap=2)
            image = editor.layer_image(self.stroke_layer(stroke, snapshot, draft), restore_source=original)
            return draft, original, pixels(image)

        def done(result, error):
            self.stroke_pending = False
            current = self.live_stroke
            if current is stroke and stroke.layer is self.current_layer() and not error:
                stroke.draft, stroke.restore_source, image = result
                self.canvas.set_live_pixmap(stroke.layer, QPixmap.fromImage(image))
            if current is not None and (current is not stroke or len(stroke.points) != len(snapshot)):
                self.queue_stroke_preview()

        self.studio.jobs.run(work, done, priority=3)

    def end_stroke(self, point):
        stroke, self.live_stroke = self.live_stroke, None
        if stroke is not None and stroke.layer is self.current_layer():
            points = stroke.points
            if point != points[-1]:
                points.append(point)
            self.replace_layer(self.stroke_layer(stroke, points))

    def cancel_stroke(self):
        stroke, self.live_stroke = self.live_stroke, None
        if stroke is not None:
            cached = self.cache.get(raster_key(stroke.layer))
            if cached:
                self.canvas.set_live_pixmap(stroke.layer, cached[1])

    def new_text_mark(self, point):
        layer = self.current_layer()
        source = layer_transform(layer).inverted()[0].map(point)
        return editor.TextMark((round(source.x()), round(source.y())), self.text_mark.toPlainText().strip(),
                               self.text_size.value(), self.paint_color, self.face.currentData() or "",
                               align=self.text_align.currentData())

    def sync_text_controls(self, mark):
        self.paint_color = mark.color
        self.color.setText("颜色  " + mark.color)
        with QSignalBlocker(self.face), QSignalBlocker(self.text_size), QSignalBlocker(self.text_align):
            select(self.face, mark.face)
            self.text_size.setValue(mark.size)
            select(self.text_align, mark.align)

    def detect_person(self):
        layer = self.current_layer()
        if not layer or self.detecting:
            return
        self.detecting = True
        self.mask_info.setText("正在识别人物轮廓…")
        self.refresh_controls()

        def done(alpha, error):
            self.detecting = False
            self.refresh_controls()
            if error:
                self.mask_info.setText("检测失败")
                return error_dialog(self, "人物抠图失败", error)
            if alpha is None:
                self.mask_info.setText("未识别到人物，可使用保留笔或擦除笔调整")
            elif self.current_layer() is layer:
                self.mask_info.setText("人物轮廓已应用，可使用笔刷修补")
                select(self.bg, "transparent")
                self.replace_layer(replace(layer, subject=editor.SubjectMask(layer.crop, alpha)))
            else:
                self.mask_info.setText("图层已发生变化，请重新识别")

        self.studio.jobs.run(lambda progress: person_mask(editor.layer_image(replace(layer, subject=None))), done)

    def export(self, target=None):
        self.canvas.text_boxes.finish_edit()
        if not self.layers or self.exporting:
            return
        if not isinstance(target, (Path, str)):
            layer = self.current_layer()
            target = choose_export(self, "导出编辑图片", layer.path.with_name(layer.path.stem + " - 编辑.png"), EXPORTS)
        if not target:
            return
        layers = self.layers
        color = self.bg.currentData()
        background = (0, 0, 0, 0) if color == "transparent" else QColor(color).getRgb()
        keep = self.keep_metadata.isChecked() and len(layers) == 1
        caption = self.copy_caption.isChecked() and len(layers) == 1
        self.exporting = True
        self.status.setText("正在导出图像…")
        self.refresh_controls()

        def done(result, error):
            self.exporting = False
            self.refresh_controls()
            self.status.setText("导出失败" if error else "导出完成")
            if error:
                error_dialog(self, "无法导出图像", error)
            else:
                self.studio.notify(f"已导出 {Path(target).name}", "success")
                self.studio.rescan_if_inside(target)

        self.studio.jobs.run(lambda progress: editor.export_image(layers, target, background, keep, caption), done)
