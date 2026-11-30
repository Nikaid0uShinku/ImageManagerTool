"""Opaque presentation frames that cover a live widget before its layout changes."""

from PySide6.QtCore import QEvent, Qt
from PySide6.QtGui import QColor, QPainter, QPixmap
from PySide6.QtWidgets import QWidget


def snapshot(widget, background):
    image = widget.grab()
    if image.isNull():
        return image
    frame = QPixmap(image.size())
    frame.setDevicePixelRatio(image.devicePixelRatio())
    frame.fill(QColor(background))
    painter = QPainter(frame)
    painter.drawPixmap(0, 0, image)
    painter.end()
    return frame


class FrameCover(QWidget):
    def __init__(self, anchor, previous):
        # A sibling stays on top while a stacked layout raises its new page.
        super().__init__(anchor.parentWidget())
        self.anchor = anchor
        self.previous = previous
        self.closed = False
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.setAttribute(Qt.WidgetAttribute.WA_OpaquePaintEvent)
        self.setGeometry(anchor.geometry())
        anchor.installEventFilter(self)

    def freeze(self):
        self.show()
        self.raise_()
        self.repaint()

    def eventFilter(self, target, event):
        if target is self.anchor:
            if event.type() in (QEvent.Type.Move, QEvent.Type.Resize):
                self.setGeometry(self.anchor.geometry())
            elif event.type() == QEvent.Type.Hide:
                self.finish()
        return super().eventFilter(target, event)

    def finish(self):
        if not self.closed:
            self.closed = True
            self.anchor.removeEventFilter(self)
            self.hide()
            self.deleteLater()


def capture_cover(anchor, cover_class, background, *args, enabled=True, **kwargs):
    parent = anchor.parentWidget()
    covers = [item for item in parent.findChildren(FrameCover, options=Qt.FindChildOption.FindDirectChildrenOnly)
              if item.anchor is anchor and not item.closed]
    frame = snapshot(covers[-1] if covers else anchor, background) if enabled and anchor.isVisible() else None
    for item in covers:
        item.finish()
    if frame is not None and not frame.isNull():
        return cover_class(anchor, frame, *args, **kwargs)
    return None
