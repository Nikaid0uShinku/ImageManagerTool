import ctypes
import os
import time


def _bezier(x1, y1, x2, y2):
    """Cubic-bezier easing as used by CSS and by Apple's UIKit curves."""
    def curve(t):
        if t <= 0.0:
            return 0.0
        if t >= 1.0:
            return 1.0
        low, high = 0.0, 1.0
        # Solve x(t) = t by bisection, then read y(t). 18 steps is well below
        # one microsecond and exact to display precision.
        for _ in range(18):
            middle = (low + high) * 0.5
            inverse = 1.0 - middle
            x = 3 * inverse * inverse * middle * x1 + 3 * inverse * middle * middle * x2 + middle ** 3
            if x < t:
                low = middle
            else:
                high = middle
        middle = (low + high) * 0.5
        inverse = 1.0 - middle
        return 3 * inverse * inverse * middle * y1 + 3 * inverse * middle * middle * y2 + middle ** 3
    return curve


def linear(t):
    return t


def ease_out(t):
    """Decelerating curve for anything that enters or grows (expo-out)."""
    return _bezier(.16, 1, .3, 1)(t)


def ease_in(t):
    """Accelerating curve for anything that leaves or shrinks."""
    return _bezier(.7, 0, .84, 0)(t)


def ease_in_out(t):
    return _bezier(.4, 0, .2, 1)(t)


def ease_soft(t):
    return _bezier(.25, .46, .45, .94)(t)


def ease_back_out(t, overshoot=1.56):
    """Slight overshoot, for controls that pop into place."""
    return _bezier(.34, overshoot, .64, 1)(t)


EASINGS = {
    "linear": linear,
    "out": ease_out,
    "in": ease_in,
    "in_out": ease_in_out,
    "soft": ease_soft,
    "back": ease_back_out,
}

_enabled = None
_timer_users = 0
_timer_open = False


def system_motion_enabled():
    """Respect the Windows "show animations" accessibility preference."""
    global _enabled
    if _enabled is None:
        value = ctypes.c_int(1)
        if os.name == "nt":
            try:
                ctypes.windll.user32.SystemParametersInfoW(0x1042, 0, ctypes.byref(value), 0)
            except (AttributeError, OSError):
                value.value = 1
        _enabled = bool(value.value)
    return _enabled


def _hold_precise_timer():
    """Ask Windows for a 1 ms scheduler tick while animations are running.

    Tk schedules ``after`` callbacks with a millisecond timeout, but the default
    Windows tick is 15.6 ms, which rounds every animation frame up and makes
    nominal 60 fps motion arrive in uneven ~31 ms bursts. Refcounted so nested
    animations never release the timer while another one is still running.
    """
    global _timer_users, _timer_open
    _timer_users += 1
    if _timer_open or os.name != "nt":
        return
    try:
        ctypes.WinDLL("winmm").timeBeginPeriod(1)
        _timer_open = True
    except (AttributeError, OSError):
        pass


def _release_precise_timer():
    global _timer_users, _timer_open
    _timer_users = max(0, _timer_users - 1)
    if _timer_users or not _timer_open:
        return
    try:
        ctypes.WinDLL("winmm").timeEndPeriod(1)
    except (AttributeError, OSError):
        pass
    _timer_open = False


class Animation:
    """A time-based tween driven by Tk's event loop."""

    #: Above this many live animations at once the app is doing something wrong.
    __slots__ = ("widget", "duration", "apply", "easing", "period", "finished", "job",
                 "running", "value", "raw", "started", "last", "held")

    def __init__(self, widget, duration, apply, *, easing=ease_out, fps=60, finished=None):
        self.widget = widget
        self.duration = max(0.001, duration)
        self.apply = apply
        self.easing = easing
        self.period = 1.0 / max(1, min(240, fps))
        self.finished = finished
        self.job = None
        self.running = False
        self.value = 0.0
        self.raw = 0.0
        self.started = self.last = 0.0
        self.held = False

    def start(self, *, instant=False):
        self.cancel()
        self.started = self.last = time.perf_counter()
        self.value = self.raw = 0.0
        if instant or not system_motion_enabled():
            self.value = self.raw = 1.0
            self.apply(1.0, 1.0)
            if self.finished:
                self.finished()
            return self
        self.running = True
        _hold_precise_timer()
        self.held = True
        self.apply(0.0, 0.0)  # first frame now: elements never flash at the old position
        if self.running:
            self._schedule()
        return self

    def _schedule(self):
        spent = time.perf_counter() - self.last
        delay = int(round((self.period - spent) * 1000))
        self.job = self.widget.after(max(1, delay), self._tick)

    def _release(self):
        if self.held:
            self.held = False
            _release_precise_timer()

    def _tick(self):
        self.job = None
        if not self.running:
            return
        if not self._alive():
            self.running = False
            self._release()
            return
        now = time.perf_counter()
        self.last = now
        raw = (now - self.started) / self.duration
        if raw >= 1.0:
            self.running = False
            self.value = self.raw = 1.0
            self.apply(1.0, 1.0)
            self._release()
            if self.finished:
                self.finished()
            return
        self.raw = raw
        self.value = self.easing(raw)
        self.apply(self.value, raw)
        if self.running:
            self._schedule()

    def _alive(self):
        try:
            return bool(self.widget.winfo_exists())
        except Exception:
            return False

    def cancel(self):
        """Stop mid-flight, leaving whatever the last frame drew."""
        if self.job is not None:
            try:
                self.widget.after_cancel(self.job)
            except Exception:
                pass
            self.job = None
        self.running = False
        self._release()

    @property
    def busy(self):
        return self.running


def animate(widget, duration, apply, *, easing=ease_out, fps=60, finished=None, instant=False):
    return Animation(widget, duration, apply, easing=easing, fps=fps, finished=finished).start(instant=instant)


def tween(start, end, value):
    """Interpolate a scalar pair; also accepts a tuple of stops."""
    if isinstance(start, (tuple, list)):
        return tuple(a + (b - a) * value for a, b in zip(start, end))
    return start + (end - start) * value


def fade_window(window, start, end, duration=.16, *, easing=ease_out, finished=None):
    """Animate a Toplevel's alpha; returns the Animation so callers can cancel it."""
    def apply(value, _raw):
        try:
            window.attributes("-alpha", start + (end - start) * value)
        except Exception:
            pass
    return animate(window, duration, apply, easing=easing, finished=finished)

