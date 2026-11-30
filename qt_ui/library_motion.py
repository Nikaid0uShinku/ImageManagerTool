"""Short, input-transparent animations for workspace navigation and drag feedback."""

from dataclasses import dataclass

from PySide6.QtCore import QEasingCurve, QElapsedTimer, QPoint, QPointF, QRect, QSize, QTimer, Qt, QVariantAnimation
from PySide6.QtGui import QColor, QPainter, QPixmap, QRegion
from PySide6.QtWidgets import QGraphicsEffect, QWidget

from .theme import colors
from .presentation import FrameCover, capture_cover, snapshot


@dataclass(frozen=True)
class DragCard:
    image: QPixmap
    origin: QPoint
    size: QSize


class DragLift(QWidget):
    pickup_ms = 220

    def __init__(self, surface, cards, pointer):
        super().__init__(surface)
        self.cards = tuple(cards)
        self.positions = tuple(card.origin for card in self.cards)
        self._floats = [QPointF(card.origin) for card in self.cards]
        self._pointer = QPointF(pointer)
        followers = max(1, len(self.cards) - 1)
        self.offset = min(14.0, 140.0 / followers)
        self.clock = QElapsedTimer()
        self.clock.start()
        self._last_tick = 0
        self.easing = QEasingCurve(QEasingCurve.Type.OutCubic)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.setGeometry(surface.rect())
        self.timer = QTimer(self, interval=16, timerType=Qt.TimerType.PreciseTimer)
        self.timer.timeout.connect(self.advance)
        self.animation = None
        self.show()
        self.raise_()
        self.timer.start()

    def track(self, pointer):
        next_pointer = QPointF(pointer)
        if next_pointer == self._pointer:
            return
        self._pointer = next_pointer
        now = self.clock.elapsed()
        # Snap leader card immediately to pointer once initial pickup finishes,
        # while followers smoothly chase on the 60fps tick (no jittery history snaps).
        if now >= self.pickup_ms and self._floats:
            self._floats[0] = QPointF(next_pointer)
            next_positions = list(self.positions)
            next_positions[0] = next_pointer.toPoint()
            self.place(next_positions)
        if not self.timer.isActive():
            self._last_tick = now
            self.timer.start()

    def advance(self):
        now = self.clock.elapsed()
        dt = max(1.0, min(40.0, float(now - self._last_tick)))
        self._last_tick = now
        raw_progress = min(1.0, now / self.pickup_ms)
        progress = self.easing.valueForProgress(raw_progress)
        settled = now >= self.pickup_ms
        next_positions = []
        for i, card in enumerate(self.cards):
            offset = round(i * self.offset)
            goal = self._pointer + QPointF(offset, offset)
            if i == 0:
                if raw_progress >= 1.0:
                    pos = QPointF(goal)
                else:
                    origin = QPointF(card.origin)
                    pos = origin + (goal - origin) * progress
            else:
                if raw_progress < 1.0:
                    origin = QPointF(card.origin)
                    pos = origin + (goal - origin) * progress
                else:
                    # Smooth exponential spring chasing the previous card's live position
                    leader = self._floats[i - 1]
                    target = leader + QPointF(self.offset, self.offset)
                    alpha = 1.0 - (0.001 ** (dt / 220.0))
                    prev = self._floats[i]
                    delta = target - prev
                    if abs(delta.x()) < 0.35 and abs(delta.y()) < 0.35:
                        pos = QPointF(target)
                    else:
                        pos = prev + delta * alpha
                        settled = False
            self._floats[i] = pos
            next_positions.append(QPoint(round(pos.x()), round(pos.y())))
        self.place(next_positions)
        if settled:
            self.timer.stop()

    def place(self, positions):
        damage = QRegion()
        for card, old, new in zip(self.cards, self.positions, positions):
            if old != new:
                damage = damage.united(QRect(old, card.size).adjusted(-1, -1, 1, 1))
                damage = damage.united(QRect(new, card.size).adjusted(-1, -1, 1, 1))
        self.positions = tuple(positions)
        if not damage.isEmpty():
            self.update(damage)

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        painter.setOpacity(.96)
        clip = event.region()
        for i in range(len(self.cards) - 1, -1, -1):
            card = self.cards[i]
            target = QRect(self.positions[i], card.size)
            if clip.intersects(target):
                painter.drawPixmap(target, card.image)

    def fly_back(self, done):
        self.timer.stop()
        start = self.positions
        self.animation = QVariantAnimation(self, duration=220)
        self.animation.setStartValue(0.)
        self.animation.setEndValue(1.)
        self.animation.setEasingCurve(QEasingCurve.Type.InOutCubic)
        self.animation.valueChanged.connect(
            lambda progress: self.place(tuple(point + (card.origin - point) * progress
                                              for card, point in zip(self.cards, start))))
        self.animation.finished.connect(done)
        self.animation.start()

    def finish(self):
        self.timer.stop()
        if self.animation is not None:
            self.animation.stop()
        self.hide()
        self.deleteLater()


class CategoryBounce(QGraphicsEffect):
    def __init__(self, parent):
        super().__init__(parent)
        self.offset = 0

    def boundingRectFor(self, rect):
        return rect.adjusted(0, -6, 0, 6)

    def set_offset(self, offset):
        self.offset = offset
        self.update()

    def draw(self, painter):
        painter.save()
        painter.translate(0, self.offset)
        self.drawSource(painter)
        painter.restore()


class SlideTransition(FrameCover):
    def __init__(self, anchor, previous):
        super().__init__(anchor, previous)
        self.incoming = None
        self.direction = None
        self.background = QColor(colors(anchor).bg)
        self.animation = QVariantAnimation(self, duration=180)
        self.animation.setStartValue(0.)
        self.animation.setEndValue(1.)
        self.animation.setEasingCurve(QEasingCurve.Type.InOutCubic)
        self.animation.valueChanged.connect(lambda _: self.update())
        self.animation.finished.connect(self.finish)
        self.freeze()

    def start(self, direction):
        self.direction = direction
        QTimer.singleShot(0, self.capture_incoming)

    def capture_incoming(self):
        if self.closed:
            return
        self.anchor.layout().activate()
        self.incoming = snapshot(self.anchor, self.background)
        self.animation.start()

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.fillRect(self.rect(), self.background)
        if self.incoming is None:
            painter.drawPixmap(self.rect(), self.previous)
            return
        progress = float(self.animation.currentValue())
        painter.drawPixmap(self.rect().translated(self.direction * round(-30 * progress)), self.previous)
        painter.setOpacity(progress)
        painter.drawPixmap(self.rect().translated(self.direction * round(30 * (1. - progress))), self.incoming)

    def finish(self):
        self.animation.stop()
        super().finish()


def capture_slide(stack, enabled):
    return capture_cover(stack, SlideTransition, colors(stack).bg, enabled=enabled)


def play_slide(transition, direction):
    if transition is not None:
        transition.start(direction)
