"""Canvas interaction for editable text boxes in source-image coordinates."""

import math
from dataclasses import dataclass, replace
from functools import lru_cache

from PIL import Image
from PySide6.QtCore import QEvent, QObject, QPointF, QRectF, Qt, QTimer
from PySide6.QtGui import (QColor, QCursor, QFontDatabase, QPainter, QPainterPath,
                           QPen, QPixmap, QPolygonF, QTextCursor, QTransform)
from PySide6.QtWidgets import QTextEdit

import editor
from typefaces import text_box, text_ink_box

from .theme import colors
from .thumb_loader import pixels


HANDLES = ((-1, -1), (0, -1), (1, -1), (-1, 0), (1, 0), (-1, 1), (0, 1), (1, 1))
ALIGNMENTS = {"left": Qt.AlignmentFlag.AlignLeft, "center": Qt.AlignmentFlag.AlignHCenter,
              "right": Qt.AlignmentFlag.AlignRight}


@dataclass
class TextGesture:
    layer: editor.Layer
    index: int
    original: editor.TextMark
    mode: str | tuple
    start: QPointF
    mark: editor.TextMark


def mark_geometry(mark):
    left, top, right, bottom = text_box(mark)
    width, height = right - left, bottom - top
    transform = QTransform()
    transform.translate(left + width / 2, top + height / 2)
    transform.rotate(mark.angle)
    transform.translate(-width / 2, -height / 2)
    return QRectF(0, 0, width, height), transform


def layer_transform(layer):
    left, top, right, bottom = layer.crop
    transform = QTransform()
    transform.translate(layer.x, layer.y)
    transform.scale(layer.width / (right - left), layer.height / (bottom - top))
    transform.translate(-left, -top)
    return transform


@lru_cache(maxsize=1)
def rotation_cursor():
    pixmap = QPixmap(25, 25)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    arrow = QPainterPath()
    arrow.moveTo(16, 4)
    arrow.lineTo(20, 9)
    arrow.lineTo(23, 4)
    for color, width in (("#FFFFFF", 4), ("#171D28", 2)):
        pen = QPen(QColor(color), width)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        painter.setPen(pen)
        painter.drawArc(QRectF(4, 4, 16, 16), 38 * 16, 290 * 16)
        painter.drawPath(arrow)
    painter.end()
    return QCursor(pixmap, 12, 12)


@lru_cache(maxsize=64)
def font_family(path):
    if not path:
        return ""
    families = QFontDatabase.applicationFontFamilies(QFontDatabase.addApplicationFont(path))
    return families[0] if families else ""


class TextBoxes(QObject):
    def __init__(self, canvas):
        super().__init__(canvas)
        self.canvas = canvas
        self.view = canvas.view
        self.index = None
        self.drag = None
        self.inline = None
        self.pending = False
        self.timer = QTimer(self, interval=14, singleShot=True)
        self.timer.timeout.connect(self.preview_drag)

    @property
    def editing(self):
        return self.inline is not None

    def selected(self):
        layer = self.view.current_layer()
        if layer is not None and self.index is not None and self.index < len(layer.strokes):
            mark = layer.strokes[self.index]
            if isinstance(mark, editor.TextMark):
                return mark
        return None

    def select(self, index):
        self.index = index
        mark = self.selected()
        if mark is not None:
            self.view.sync_text_controls(mark)
        self.canvas.viewport().update()

    def reset(self):
        self.finish_edit()
        self.drag = None
        self.select(None)
        self.canvas.viewport().unsetCursor()

    def document_changed(self):
        self.drag = None
        if self.view.mode == "text":
            self.select(self.index if self.selected() is not None else None)

    def replace_mark(self, index, mark):
        layer = self.view.current_layer()
        if layer is None:
            return
        if index is None:
            index = len(layer.strokes)
        marks = layer.strokes[:index] + ((mark,) if mark is not None else ()) + layer.strokes[index + 1:]
        self.index = index if mark is not None else None
        self.view.replace_layer(replace(layer, strokes=marks))
        self.select(self.index)

    def change_style(self, **fields):
        if self.drag is None:
            self.finish_edit()
            mark = self.selected()
            if mark is not None:
                self.replace_mark(self.index, replace(mark, **fields))

    def remove_selected(self):
        if self.selected() is None or self.editing:
            return False
        self.replace_mark(self.index, None)
        return True

    def screen_handles(self, layer, mark):
        box, transform = mark_geometry(mark)
        project = transform * layer_transform(layer) * self.canvas.viewportTransform()
        points = {key: project.map(QPointF((key[0] + 1) * box.width() / 2, (key[1] + 1) * box.height() / 2))
                  for key in HANDLES}
        # Use the screen normal to the top edge so the rotation stem stays the same length.
        edge = points[(1, -1)] - points[(-1, -1)]
        length = max(.001, math.hypot(edge.x(), edge.y()))
        points["rotate"] = points[(0, -1)] + QPointF(edge.y(), -edge.x()) * (27 / length)
        return points, project

    def paint(self, painter):
        layer = self.view.current_layer()
        mark = self.drag.mark if self.drag else self.inline[1] if self.inline else self.selected()
        if layer is None or mark is None:
            return
        points, _ = self.screen_handles(layer, mark)
        painter.save()
        painter.resetTransform()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        color = QColor(colors(self.canvas).accent)
        painter.setPen(QPen(color, 1.5))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        corners = ((-1, -1), (1, -1), (1, 1), (-1, 1))
        painter.drawPolygon(QPolygonF([points[key] for key in corners]))
        painter.drawLine(points[(0, -1)], points["rotate"])
        painter.setBrush(QColor("#FFFFFF"))
        for key in HANDLES:
            point = points[key]
            painter.drawRect(QRectF(point.x() - 3.5, point.y() - 3.5, 7, 7))
        painter.drawEllipse(points["rotate"], 4.5, 4.5)
        painter.restore()

    def target(self, layer, scene, screen):
        selected = self.selected()
        if selected is not None:
            points, project = self.screen_handles(layer, selected)
            key = min(points, key=lambda h: (points[h] - screen).manhattanLength())
            delta = points[key] - screen
            if math.hypot(delta.x(), delta.y()) <= 8:
                return self.index, selected, key, project
        source = layer_transform(layer).inverted()[0].map(scene)
        for index in range(len(layer.strokes) - 1, -1, -1):
            mark = layer.strokes[index]
            if not isinstance(mark, editor.TextMark):
                continue
            box, transform = mark_geometry(mark)
            local = transform.inverted()[0].map(source)
            if box.contains(local):
                x0, y0, x1, y1 = text_ink_box(mark)
                ink = QRectF(x0 - 2, y0 - 2, x1 - x0 + 4, y1 - y0 + 4)
                return index, mark, "edit" if ink.contains(local) else "move", None
        return None

    def hover(self, scene, screen):
        layer = self.view.current_layer()
        if layer is None or self.inline:
            return
        target = self.target(layer, scene, screen)
        cursor = Qt.CursorShape.CrossCursor
        if target:
            _, _, mode, project = target
            if mode == "rotate":
                cursor = rotation_cursor()
            elif mode == "move":
                cursor = Qt.CursorShape.SizeAllCursor
            elif mode == "edit":
                cursor = Qt.CursorShape.IBeamCursor
            else:
                vector = project.map(QPointF(*mode)) - project.map(QPointF())
                direction = round(math.degrees(math.atan2(vector.y(), vector.x())) / 45) % 4
                cursor = (Qt.CursorShape.SizeHorCursor, Qt.CursorShape.SizeFDiagCursor,
                          Qt.CursorShape.SizeVerCursor, Qt.CursorShape.SizeBDiagCursor)[direction]
        self.canvas.viewport().setCursor(cursor)

    def press(self, scene, screen):
        layer = self.view.current_layer()
        if self.inline:
            _, mark, _, proxy = self.inline
            if proxy.contains(proxy.mapFromScene(scene)):
                return False
            self.finish_edit()
            layer = self.view.current_layer()
        if layer is None:
            return True
        target = self.target(layer, scene, screen)
        if target is not None:
            index, mark, mode, _ = target
            self.select(index)
            if mode == "edit":
                self.begin_edit(index, mark, scene)
            else:
                point = layer_transform(layer).inverted()[0].map(scene)
                self.drag = TextGesture(layer, index, mark, mode, point, mark)
        elif self.selected() is not None and not self.view.text_mark.toPlainText().strip():
            self.select(None)
        else:
            draft = self.view.new_text_mark(scene)
            if draft.text:
                self.replace_mark(None, draft)
                self.view.text_mark.clear()
            else:
                self.begin_edit(None, replace(draft, box=(max(150, draft.size * 5), max(48, draft.size * 2))))
        return True

    def update_drag(self, world, modifiers):
        gesture = self.drag
        layer, before = gesture.layer, gesture.original
        point = layer_transform(layer).inverted()[0].map(world)
        dx, dy = point.x() - gesture.start.x(), point.y() - gesture.start.y()
        box, transform = mark_geometry(before)
        if gesture.mode == "move":
            updated = replace(before, point=(round(before.point[0] + dx), round(before.point[1] + dy)))
        elif gesture.mode == "rotate":
            middle = transform.map(box.center())
            start, now = gesture.start - middle, point - middle
            angle = before.angle + math.degrees(math.atan2(now.y(), now.x()) - math.atan2(start.y(), start.x()))
            if modifiers & Qt.KeyboardModifier.ShiftModifier:
                angle = round(angle / 15) * 15
            updated = replace(before, angle=round((angle + 180) % 360 - 180, 1))
        else:
            horizontal, vertical = gesture.mode
            inverse = transform.inverted()[0]
            delta = inverse.map(point) - inverse.map(gesture.start)
            width, height = box.width(), box.height()
            min_x, max_x = width - max(8192, layer.source.width * 2), max(8192, layer.source.width * 2)
            min_y, max_y = height - max(8192, layer.source.height * 2), max(8192, layer.source.height * 2)
            l = min(width - 12, max(min_x, round(delta.x()))) if horizontal < 0 else 0
            t = min(height - 12, max(min_y, round(delta.y()))) if vertical < 0 else 0
            r = max(12, min(max_x, width + round(delta.x()))) if horizontal > 0 else width
            b = max(12, min(max_y, height + round(delta.y()))) if vertical > 0 else height
            middle = transform.map(QPointF((l + r) / 2, (t + b) / 2))
            size = (round(r - l), round(b - t))
            updated = replace(before, point=(round(middle.x() - size[0] / 2), round(middle.y() - size[1] / 2)), box=size)
        if gesture.mark != updated:
            gesture.mark = updated
            self.canvas.viewport().update()
            if not self.pending and not self.timer.isActive():
                self.timer.start()

    def preview_drag(self):
        gesture = self.drag
        if gesture is None:
            return
        self.pending = True
        mark = gesture.mark
        layer, index = gesture.layer, gesture.index
        changed = replace(layer, strokes=layer.strokes[:index] + (mark,) + layer.strokes[index + 1:])

        def work(progress):
            image = editor.layer_image(changed)
            image.thumbnail((1440, 1440), Image.Resampling.BILINEAR)
            return pixels(image)

        def done(image, error):
            self.pending = False
            if gesture is self.drag and layer is self.view.current_layer() and not error:
                self.canvas.set_live_pixmap(layer, QPixmap.fromImage(image))
            if self.drag is not None and (gesture is not self.drag or mark != self.drag.mark):
                self.timer.start()

        self.view.studio.jobs.run(work, done, priority=3)

    def release(self, world, modifiers):
        gesture = self.drag
        if gesture is None:
            return
        self.update_drag(world, modifiers)
        self.drag = None
        if gesture.layer is self.view.current_layer():
            if gesture.mark != gesture.original:
                self.replace_mark(gesture.index, gesture.mark)
            else:
                self.view.refresh()
        self.canvas.viewport().update()

    def begin_edit(self, index, mark, scene=None):
        layer = self.view.current_layer()
        box, transform = mark_geometry(mark)
        edit = QTextEdit()
        edit.setObjectName("canvasTextEdit")
        edit.setAcceptRichText(False)
        edit.setStyleSheet(f"QTextEdit#canvasTextEdit {{background:{colors(self.canvas).card};"
                           "min-height:0;padding:0;border:0;border-radius:0;}")
        font = self.canvas.font()
        if family := font_family(mark.face):
            font.setFamily(family)
        font.setPixelSize(mark.size)
        edit.setFont(font)
        edit.document().setDocumentMargin(3)
        edit.setPlainText(mark.text)
        cursor = edit.textCursor()
        cursor.select(QTextCursor.SelectionType.Document)
        edit.setTextCursor(cursor)
        edit.setAlignment(ALIGNMENTS[mark.align])
        cursor.clearSelection()
        edit.setTextCursor(cursor)
        edit.setFixedSize(max(12, round(box.width())), max(12, round(box.height())))
        edit.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        proxy = self.canvas.scene().addWidget(edit)
        proxy.setZValue(10003)
        proxy.setTransform(transform * layer_transform(layer))
        self.inline = (index, mark, edit, proxy)
        self.canvas.viewport().unsetCursor()
        edit.installEventFilter(self)
        if scene is not None:
            edit.setTextCursor(edit.cursorForPosition(proxy.mapFromScene(scene).toPoint()))
        proxy.setFocus(Qt.FocusReason.MouseFocusReason)
        edit.setFocus(Qt.FocusReason.MouseFocusReason)
        self.canvas.viewport().update()

    def finish_edit(self, cancel=False):
        if self.inline is None:
            return
        index, mark, edit, proxy = self.inline
        self.inline = None
        text = edit.toPlainText().strip()
        proxy.hide()
        self.canvas.scene().removeItem(proxy)
        proxy.deleteLater()
        if not cancel and text != mark.text:
            self.replace_mark(index, replace(mark, text=text) if text else None)
        self.canvas.viewport().update()

    def eventFilter(self, target, event):
        if self.inline and target is self.inline[2]:
            if event.type() == QEvent.Type.KeyPress:
                key = event.key()
                if key == Qt.Key.Key_Escape or (
                        key in (Qt.Key.Key_Enter, Qt.Key.Key_Return)
                        and event.modifiers() & Qt.KeyboardModifier.ControlModifier):
                    self.finish_edit(cancel=key == Qt.Key.Key_Escape)
                    self.canvas.setFocus()
                    return True
            elif event.type() == QEvent.Type.FocusOut and event.reason() != Qt.FocusReason.PopupFocusReason:
                QTimer.singleShot(0, lambda: self.finish_edit() if self.inline and self.inline[2] is target else None)
        return super().eventFilter(target, event)
