import ctypes
import math
import os
from pathlib import Path
import tkinter as tk
from tkinter import ttk

from PIL import Image, ImageChops, ImageDraw, ImageFilter, ImageTk

import motion


FONT = "Microsoft YaHei UI"

# A Swiss-brutalist take on the photo manager: paper and ink neutrals, one accent
# for actions only, and text levels that are picked for contrast rather than by
# fading a single colour. Photos stay the only saturated thing on screen.
PALETTES = {
    "dark": dict(theme="dark", bg="#0e0f11", panel="#17191c", raised="#202327", field="#131518",
                 line="#26292e", line_hi="#383d45", text="#f2f4f6", body="#d6dae0",
                 muted="#8f959f", helper="#6b717a", soft="#22252a",
                 brand="#5a8dff", button="#1f2227", active="#1b2534", accent="#3d7bff",
                 accent_soft="#16233a", accent_on="#ffffff", accent_hot="#5a8dff",
                 ink="#ffffff", preview="#0a0b0d", grid="#3b414a", selection="#244697", selection_text="#ffffff",
                 tab="#26292f", mint="#32d74b", settings="#1b1e22", settings_line="#34383f",
                 gear="#20262b", gear_hot="#28343a", danger="#3a1f24", danger_hot="#502a31",
                 glass="#8fa7c2", title="#f4f6f9", warm="#ff6b63", lavender="#c3a6ff",
                 chrome="#101114", chrome_line="#25282d", shadow="#000000", shadow_strength=1.0),
    "light": dict(theme="light", bg="#f6f6f4", panel="#ffffff", raised="#fafaf8", field="#f1f1ee",
                  line="#e4e4df", line_hi="#c9c9c2", text="#0b0c0e", body="#2b2d31",
                  muted="#6d7076", helper="#8d9096", soft="#f0f0ec",
                  brand="#1f4fd8", button="#f0f0ec", active="#e6ebfa", accent="#1136b8",
                  accent_soft="#e8ecfa", accent_on="#ffffff", accent_hot="#1f4fd8",
                  ink="#ffffff", preview="#e8e8e4", grid="#b9bcb6", selection="#244697", selection_text="#ffffff",
                  tab="#eeece6", mint="#0f8a43", settings="#f4f1fb", settings_line="#c9c2de",
                  gear="#dcefe5", gear_hot="#c6e4d6", danger="#fbe9ea", danger_hot="#f6d4d6",
                  glass="#8fa8c0", title="#12141a", warm="#c2410c", lavender="#6b4aae",
                  chrome="#f1f1ed", chrome_line="#e2e2dc", shadow="#1b2431", shadow_strength=.45),
}

#: One type scale for the whole app; Tk has no font inheritance worth relying on.
TYPE = {
    "display": (FONT, 19, "bold"),
    "title": (FONT, 13, "bold"),
    "section": (FONT, 10, "bold"),
    "body": (FONT, 10),
    "caption": (FONT, 9),
    "micro": (FONT, 8, "bold"),
    "number": (FONT, 10, "bold"),
}


def blend(color, other, amount):
    """Mix two hex colours; the canvas has no alpha, so hover tints are computed."""
    amount = max(0.0, min(1.0, amount))
    first = tuple(int(color[index:index + 2], 16) for index in (1, 3, 5))
    second = tuple(int(other[index:index + 2], 16) for index in (1, 3, 5))
    return "#%02x%02x%02x" % tuple(round(a + (b - a) * amount) for a, b in zip(first, second))


def round_shape(canvas, x0, y0, x1, y1, radius, *, stroke=False, **options):
    r = max(0, min(radius, (x1 - x0) / 2, (y1 - y0) / 2))
    points = []
    for cx, cy, start in ((x1 - r, y0 + r, -90), (x1 - r, y1 - r, 0),
                          (x0 + r, y1 - r, 90), (x0 + r, y0 + r, 180)):
        for offset in range(0, 91, 15):
            angle = math.radians(start + offset)
            points.extend((cx + r * math.cos(angle), cy + r * math.sin(angle)))
    if stroke:
        return canvas.create_line(*points, *points[:2], joinstyle="round", **options)
    return canvas.create_polygon(points, **options)


def rounded_image(image, radius):
    result = image.convert("RGBA")
    r = min(radius, result.width // 2, result.height // 2)
    if r:
        unit = Image.new("L", (6 * r, 6 * r), 0)
        ImageDraw.Draw(unit).ellipse((0, 0, 6 * r - 1, 6 * r - 1), fill=255)
        corner = unit.resize((2 * r, 2 * r), Image.Resampling.LANCZOS).crop((0, 0, r, r))
        alpha = result.getchannel("A")
        for x, y, tile in ((0, 0, corner), (result.width-r, 0, corner.transpose(Image.Transpose.FLIP_LEFT_RIGHT)),
                           (0, result.height-r, corner.transpose(Image.Transpose.FLIP_TOP_BOTTOM)),
                           (result.width-r, result.height-r, corner.transpose(Image.Transpose.ROTATE_180))):
            alpha.paste(ImageChops.multiply(alpha.crop((x, y, x+r, y+r)), tile), (x, y))
        result.putalpha(alpha)
    return result


class Surface:
    """A rendered rounded surface plus the margin its shadow occupies."""

    __slots__ = ("photo", "pad")

    def __init__(self, photo, pad):
        self.photo = photo
        self.pad = pad


class Surfaces:
    """Antialiased rounded surfaces, rendered once per geometry and reused.

    Tk draws polygons without antialiasing, which is why plain ``create_polygon``
    corners look ragged. Rendering at 3x and downsampling costs a few
    milliseconds once, and then every repaint is a single ``create_image``.
    """

    def __init__(self, widget, limit=96):
        self.widget = widget
        self.cache = {}
        self.layers = {}
        self.limit = limit

    def image(self, size, radius, fill, outline="", *, border=1,
              shadow=None, shadow_alpha=.26, shadow_blur=7, shadow_offset=(0, 2), samples=2):
        """The rounded surface as an RGBA bitmap (shadow inclusive), plus its padding."""
        key = (size, radius, fill, outline, border, shadow, shadow_alpha,
               shadow_blur, shadow_offset, samples)
        cached = self.layers.get(key)
        if cached is not None:
            return cached
        width, height = max(1, int(size[0])), max(1, int(size[1]))
        pad = int(math.ceil(shadow_blur * 1.4)) + abs(shadow_offset[1]) if shadow else 0
        scale = samples
        edge = math.ceil(radius) + border + 3
        compact = not shadow and min(width, height) > 2 * edge + 1
        working_width, working_height = (2 * edge + 1,) * 2 if compact else (width, height)
        box = (pad * scale, pad * scale, (pad + working_width) * scale - 1,
               (pad + working_height) * scale - 1)
        canvas = Image.new("RGBA", ((working_width + pad * 2) * scale,
                                   (working_height + pad * 2) * scale))
        if shadow:
            # Blur the shadow at 1x and scale it up: a blur has no detail to lose,
            # and blurring at 3x costs nine times as much.
            mask = Image.new("L", (width + pad * 2, height + pad * 2), 0)
            offset_x, offset_y = shadow_offset
            ImageDraw.Draw(mask).rounded_rectangle(
                (pad + offset_x, pad + offset_y, pad + offset_x + width, pad + offset_y + height),
                radius=radius, fill=round(255 * shadow_alpha))
            mask = mask.filter(ImageFilter.GaussianBlur(shadow_blur * .55))
            canvas.paste(Image.new("RGBA", canvas.size, shadow), (0, 0),
                         mask.resize(canvas.size, Image.Resampling.BILINEAR))
        ImageDraw.Draw(canvas).rounded_rectangle(
            box, radius=radius * scale, fill=fill or None, outline=outline or None,
            width=max(1, border) * scale if outline else 0)
        canvas = canvas.resize((working_width + pad * 2, working_height + pad * 2), Image.Resampling.LANCZOS,
                               reducing_gap=scale)
        if compact:
            # Only the corners need supersampling. The middle row and column
            # of the compact surface can stretch over straight edges and fill.
            tile, canvas = canvas, Image.new("RGBA", (width, height))
            cuts = (0, edge, edge + 1, working_width)
            xs, ys = (0, edge, width - edge, width), (0, edge, height - edge, height)
            for row in range(3):
                for col in range(3):
                    part = tile.crop((cuts[col], cuts[row], cuts[col + 1], cuts[row + 1]))
                    size = xs[col + 1] - xs[col], ys[row + 1] - ys[row]
                    if part.size != size:
                        part = part.resize(size, Image.Resampling.NEAREST)
                    canvas.paste(part, (xs[col], ys[row]))
        if len(self.layers) >= self.limit:
            self.layers.pop(next(iter(self.layers)))
        self.layers[key] = (canvas, pad)
        return canvas, pad

    def photo(self, size, radius, fill, outline="", *, border=1, background="",
              shadow=None, shadow_alpha=.26, shadow_blur=7, shadow_offset=(0, 2), samples=2):
        key = (size, radius, fill, outline, border, background, shadow, shadow_alpha,
               shadow_blur, shadow_offset, samples)
        cached = self.cache.get(key)
        if cached is not None:
            return cached
        canvas, pad = self.image(size, radius, fill, outline, border=border, shadow=shadow,
                                 shadow_alpha=shadow_alpha, shadow_blur=shadow_blur,
                                 shadow_offset=shadow_offset, samples=samples)
        if background and canvas.getchannel("A").getextrema()[0] < 255:
            flat = Image.new("RGB", canvas.size, background)
            flat.paste(canvas, (0, 0), canvas)
            surface = ImageTk.PhotoImage(flat, master=self.widget)
        else:
            surface = ImageTk.PhotoImage(canvas, master=self.widget)
        result = Surface(surface, pad)
        if len(self.cache) >= self.limit:
            self.cache.pop(next(iter(self.cache)))
        self.cache[key] = result
        return result

    def circle(self, diameter, fill, *, background="", border=0, outline="", samples=3):
        diameter = max(2, int(round(diameter)))
        key = ("circle", diameter, fill, outline, background, border, samples)
        cached = self.cache.get(key)
        if cached is not None:
            return cached
        size = (diameter + 2) * samples
        image = Image.new("RGBA", (size, size), (0, 0, 0, 0))
        ImageDraw.Draw(image).ellipse((samples, samples, size - samples - 1, size - samples - 1),
                                      fill=fill, outline=outline or None, width=border * samples)
        image = image.resize((diameter + 2, diameter + 2), Image.Resampling.LANCZOS)
        if background:
            flat = Image.new("RGB", image.size, background)
            flat.paste(image, (0, 0), image)
            photo = ImageTk.PhotoImage(flat, master=self.widget)
        else:
            photo = ImageTk.PhotoImage(image, master=self.widget)
        if len(self.cache) >= self.limit:
            self.cache.pop(next(iter(self.cache)))
        self.cache[key] = photo
        return photo


def motion_enabled():
    return motion.system_motion_enabled()


class RoundedPanel(ttk.Frame):
    """A panel whose painted background is a rounded, antialiased surface."""

    def __init__(self, parent, palette, *, inset=12, margin=0, radius=15, shadow=False,
                 backdrop="bg", fill="panel", line="line", transparent=False, **kw):
        super().__init__(parent, style="Page.TFrame", **kw)
        self.palette = palette
        self.inset = inset
        self.margin = margin
        self.radius = radius
        self.shadow = shadow
        self.backdrop = backdrop
        self.fill_key = fill
        self.line_key = line
        self.transparent = transparent
        self.art = Surfaces(self, limit=6)
        self.outline = tk.Canvas(self, borderwidth=0, highlightthickness=0, takefocus=False)
        self.outline.place(x=0, y=0, relwidth=1, relheight=1)
        self.body = ttk.Frame(self)
        self.body.pack(fill="both", expand=True, padx=inset + margin, pady=inset + margin)
        self.outline.bind("<Configure>", lambda _: self.paint())
        self.paint()

    def set_palette(self, palette):
        self.palette = palette
        self.art.cache.clear()
        self.art.layers.clear()
        self.paint()

    def paint(self):
        c, p = self.outline, self.palette
        width, height = c.winfo_width(), c.winfo_height()
        c.configure(background=p[self.backdrop])
        c.delete("all")
        m = self.margin
        if width <= 2 * m + 4 or height <= 2 * m + 4:
            return
        art = self.art.photo((width - 2 * m, height - 2 * m), self.radius,
                             p[self.fill_key], p[self.line_key],
                             background="" if self.transparent else p[self.backdrop],
                             shadow=p["shadow"] if self.shadow else None,
                             shadow_alpha=.26 * p.get("shadow_strength", 1.0))
        c.create_image(m - art.pad, m - art.pad, image=art.photo, anchor="nw")


class FloatingPanel(RoundedPanel):
    """A translucent inspector that slides in over the canvas.

    The shadow band lives inside the widget so the panel can float over a
    different backdrop than the page behind it.
    """

    #: The surface covers the whole widget: the frosted capture already blends its
    #: rounded corners into the page, so no frame-like margin is left over.
    MARGIN = 0
    INSET = 12
    #: Class defaults so ``paint`` is safe during RoundedPanel construction.
    frost = None
    frost_key = None
    composed_photo = None
    composed_key = None
    animation = None

    def __init__(self, parent, p, width):
        super().__init__(parent, p, inset=self.INSET, margin=self.MARGIN, radius=13,
                         shadow=True, backdrop="preview", fill="panel", line="line_hi")
        self.body.configure(padding=5)
        self.preferred_width = width
        self.animation = None
        self.frost = None
        self.frost_key = None
        self.target_y = 8
        self.y = 8
        self.visible = False
        self.bind("<Destroy>", lambda e: self.stop() if e.widget == self else None)

    def chrome(self):
        return self.MARGIN + self.INSET

    def stop(self):
        if self.animation is not None:
            self.animation.cancel()
            self.animation = None

    @property
    def job(self):
        """Kept for callers that wait for the slide to finish."""
        return self.animation if self.animation is not None and self.animation.busy else None

    def hide(self):
        self.stop()
        self.visible = False
        self.place_forget()

    def show(self, y=8, *, animate=True):
        visible = self.winfo_manager() == "place"
        current = self.y if visible else y - 12
        target = y
        moving = self.animation is not None and self.animation.busy and self.target_y == target
        self.target_y = target
        if not moving:
            self.stop()
        parent = self.master
        self.update_idletasks()
        chrome = 2 * self.chrome()
        width = max(150, min(self.preferred_width, parent.winfo_width() - 20))
        height = max(56, min(self.body.winfo_reqheight() + chrome, parent.winfo_height() - y - 10))
        if not visible:
            self.snap_backdrop(width, height)
            self.place(relx=1, x=-10, y=current, anchor="ne", width=width, height=height)
            self.lift()
            self.visible = True
            self.y = current
            self.paint()
        else:
            self.place_configure(width=width, height=height)
        if moving:
            return
        animate = animate and motion.system_motion_enabled() and current != target

        def apply(value, _raw):
            self.y = round(motion.tween(current, target, value))
            self.place_configure(y=self.y)

        if animate:
            self.animation = motion.Animation(self, .26, apply, easing=motion.ease_out)
            self.animation.start()
        else:
            apply(1.0, 1.0)
            self.animation = None

    def snap_backdrop(self, width, height):
        """Blur what is behind the panel — captured *before* the panel covers it.

        Reading the window while the panel is already on screen would capture the
        panel itself, which is why this runs first and is keyed by size.
        """
        key = (width, height, self.palette["theme"])
        if self.frost_key == key and self.frost is not None:
            return
        parent, root = self.master, self.winfo_toplevel()
        try:
            left = parent.winfo_rootx() + parent.winfo_width() - 10 - width - root.winfo_rootx()
            top = parent.winfo_rooty() + self.target_y - root.winfo_rooty()
            shot = window_bitmap(root).crop((left, top, left + width, top + height))
            dark = self.palette["theme"] == "dark"
            # A light theme already sits on bright pixels; a strong tint there reads
            # as a blue glow instead of glass, so it gets a much lighter wash.
            self.frost = Image.blend(shot.filter(ImageFilter.GaussianBlur(9)),
                                     Image.new("RGB", shot.size, self.palette["glass"]),
                                     .20 if dark else .06)
            self.frost_key = key
            self.composed_key = None
        except (OSError, ValueError, tk.TclError):
            self.frost = None
            self.frost_key = key

    def compose(self, width, height):
        """One bitmap: frosted backdrop with a translucent surface on top.

        Deliberately no shadow and no outline: a baked frame around a floating
        panel read as a hard border over the photograph, and the frosted capture
        already blends the panel's edge into whatever is behind it.
        """
        p = self.palette
        m = self.MARGIN
        key = (width, height, p["theme"], self.frost_key if self.frost is not None else None)
        if key == self.composed_key:
            return self.composed_photo
        if self.frost is not None and self.frost.size == (width, height):
            base = self.frost.copy()
        else:
            base = Image.new("RGB", (width, height), p["preview"])
        surface, pad = self.art.image((width - 2 * m, height - 2 * m), 13, p["panel"], "",
                                      border=0, shadow=None)
        surface = surface.copy()
        if self.frost is not None:
            # Let the blurred backdrop show through the panel, like vibrancy.
            surface.putalpha(surface.getchannel("A").point(lambda value: round(value * .92)))
        base.paste(surface, (m - pad, m - pad), surface)
        self.composed_photo = ImageTk.PhotoImage(base, master=self)
        self.composed_key = key
        return self.composed_photo

    def paint(self):
        c, p = self.outline, self.palette
        width, height = c.winfo_width(), c.winfo_height()
        c.configure(background=p["preview"])
        c.delete("all")
        if width < 40 or height < 40:
            return
        c.create_image(0, 0, image=self.compose(width, height), anchor="nw")


CAPTION_COLOR = 0x2E1E11  # COLORREF for #111E2E, used by the DWM caption fallback

if os.name == "nt":
    from ctypes import wintypes

    _user32 = ctypes.windll.user32
    _gdi32 = ctypes.windll.gdi32
    _user32.GetParent.restype = ctypes.c_void_p
    _user32.GetParent.argtypes = [ctypes.c_void_p]
    _user32.GetWindowRect.argtypes = [ctypes.c_void_p, ctypes.POINTER(wintypes.RECT)]
    _user32.GetClientRect.argtypes = [ctypes.c_void_p, ctypes.POINTER(wintypes.RECT)]
    _user32.ClientToScreen.argtypes = [ctypes.c_void_p, ctypes.POINTER(wintypes.POINT)]
    _user32.PrintWindow.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint]
    _user32.CreateWindowExW.argtypes = [
        wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD,
        ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
        wintypes.HWND, wintypes.HMENU, wintypes.HINSTANCE, ctypes.c_void_p]
    _user32.CreateWindowExW.restype = wintypes.HWND
    _user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
    _user32.DestroyWindow.argtypes = [wintypes.HWND]
    _user32.SetWindowRgn.argtypes = [wintypes.HWND, wintypes.HRGN, wintypes.BOOL]
    _gdi32.CreateCompatibleDC.argtypes = [wintypes.HDC]
    _gdi32.CreateCompatibleDC.restype = wintypes.HDC
    _gdi32.SelectObject.argtypes = [wintypes.HDC, wintypes.HANDLE]
    _gdi32.SelectObject.restype = wintypes.HANDLE
    _gdi32.DeleteObject.argtypes = [wintypes.HANDLE]
    _gdi32.DeleteDC.argtypes = [wintypes.HDC]
    for create_region in (_gdi32.CreateRectRgn, _gdi32.CreateEllipticRgn):
        create_region.argtypes = [ctypes.c_int] * 4
        create_region.restype = wintypes.HRGN
    _gdi32.CombineRgn.argtypes = [wintypes.HRGN, wintypes.HRGN, wintypes.HRGN, ctypes.c_int]

    class _BitmapInfo(ctypes.Structure):
        _fields_ = [("biSize", wintypes.DWORD), ("biWidth", wintypes.LONG), ("biHeight", wintypes.LONG),
                    ("biPlanes", wintypes.WORD), ("biBitCount", wintypes.WORD),
                    ("biCompression", wintypes.DWORD), ("biSizeImage", wintypes.DWORD),
                    ("biXPelsPerMeter", wintypes.LONG), ("biYPelsPerMeter", wintypes.LONG),
                    ("biClrUsed", wintypes.DWORD), ("biClrImportant", wintypes.DWORD)]

    class _BlendFunction(ctypes.Structure):
        _fields_ = [(field, wintypes.BYTE) for field in
                    ("operation", "flags", "opacity", "alpha_format")]

    _user32.UpdateLayeredWindow.argtypes = [
        wintypes.HWND, wintypes.HDC, ctypes.POINTER(wintypes.POINT), ctypes.POINTER(wintypes.SIZE),
        wintypes.HDC, ctypes.POINTER(wintypes.POINT), wintypes.DWORD,
        ctypes.POINTER(_BlendFunction), wintypes.DWORD]
    _gdi32.CreateDIBSection.argtypes = [
        wintypes.HDC, ctypes.POINTER(_BitmapInfo), wintypes.UINT, ctypes.POINTER(ctypes.c_void_p),
        wintypes.HANDLE, wintypes.DWORD]
    _gdi32.CreateDIBSection.restype = wintypes.HANDLE


class _BitmapSurface:
    """Top-down 32-bit DIB selected into a private memory DC."""

    def __init__(self, width, height):
        self.dc = _gdi32.CreateCompatibleDC(None)
        self.bitmap = self.previous = None
        self.bits = ctypes.c_void_p()
        header = _BitmapInfo(biSize=ctypes.sizeof(_BitmapInfo), biWidth=width, biHeight=-height,
                             biPlanes=1, biBitCount=32)
        if self.dc:
            self.bitmap = _gdi32.CreateDIBSection(self.dc, ctypes.byref(header), 0,
                                                  ctypes.byref(self.bits), None, 0)
        if self.bitmap:
            self.previous = _gdi32.SelectObject(self.dc, self.bitmap)
        if not self.previous:
            self.close()
            raise OSError("Unable to allocate a window bitmap")

    def close(self):
        if self.previous:
            _gdi32.SelectObject(self.dc, self.previous)
        if self.bitmap:
            _gdi32.DeleteObject(self.bitmap)
        if self.dc:
            _gdi32.DeleteDC(self.dc)
        self.dc = self.bitmap = self.previous = None


class MotionLayer:
    """An owned, click-through Windows surface, composed independently of Tk."""

    def __init__(self, owner, width, height):
        if os.name != "nt":
            raise OSError("Window animation requires Windows")
        self.width, self.height = width, height
        self.shown = False
        self.opacity = round(255 * float(owner.attributes("-alpha")))
        owner_handle = window_handle(owner)
        self.surface = _BitmapSurface(width, height)
        # Layered, nonactivating, click-through tool window, owned by the app.
        self.handle = _user32.CreateWindowExW(0x080800A0, "STATIC", None, 0x80000000,
                                               0, 0, 0, 0, owner_handle, None, None, None)
        if not self.handle:
            self.close()
            raise OSError("Unable to create the animation layer")

    def show(self, picture, x, y):
        width, height = picture.size
        if width > self.width or height > self.height:
            raise ValueError("The frame is larger than the animation surface")
        pixels = picture.tobytes("raw", "BGRX", self.width * 4)
        ctypes.memmove(self.surface.bits, pixels, len(pixels))
        position = wintypes.POINT(x, y)
        size = wintypes.SIZE(width, height)
        origin = wintypes.POINT()
        blend = _BlendFunction(0, 0, self.opacity, 0)
        if not _user32.UpdateLayeredWindow(self.handle, None, ctypes.byref(position), ctypes.byref(size),
                                           self.surface.dc, ctypes.byref(origin), 0, ctypes.byref(blend), 2):
            raise OSError("Unable to draw the animation layer")
        if not self.shown:
            _user32.ShowWindow(self.handle, 4)  # SW_SHOWNOACTIVATE
            self.shown = True

    def reveal_circle(self, x, y, radius):
        remaining = _gdi32.CreateRectRgn(0, 0, self.width, self.height)
        opening = _gdi32.CreateEllipticRgn(x - radius, y - radius, x + radius + 1, y + radius + 1)
        try:
            if (remaining and opening and _gdi32.CombineRgn(remaining, remaining, opening, 4)
                    and _user32.SetWindowRgn(self.handle, remaining, True)):
                remaining = None  # Windows owns an installed region.
                return
            raise OSError("Unable to reveal the new theme")
        finally:
            if opening:
                _gdi32.DeleteObject(opening)
            if remaining:
                _gdi32.DeleteObject(remaining)

    def close(self):
        if self.handle:
            _user32.DestroyWindow(self.handle)
            self.handle = None
        self.surface.close()


def window_bitmap(window):
    """Render a window's client area to a PIL image.

    ``PrintWindow`` asks the window to draw itself, so this also works for a
    window that has not been repainted on screen yet (an OSError is raised when
    the platform does not support it).
    """
    if os.name != "nt":
        raise OSError("window_bitmap is only available on Windows")
    hwnd = window_handle(window)
    rect = wintypes.RECT()
    client = wintypes.RECT()
    origin = wintypes.POINT()
    if not (_user32.GetWindowRect(hwnd, ctypes.byref(rect))
            and _user32.GetClientRect(hwnd, ctypes.byref(client))
            and _user32.ClientToScreen(hwnd, ctypes.byref(origin))):
        raise OSError("Unable to locate the window to capture")
    width, height = rect.right - rect.left, rect.bottom - rect.top
    if width < 8 or height < 8:
        raise OSError("window has no surface yet")
    surface = _BitmapSurface(width, height)
    try:
        if not _user32.PrintWindow(hwnd, surface.dc, 2):  # PW_RENDERFULLCONTENT
            raise OSError("Unable to capture the window")
        _gdi32.GdiFlush()
        pixels = ctypes.string_at(surface.bits, width * height * 4)
        picture = Image.frombytes("RGB", (width, height), pixels, "raw", "BGRX")
    finally:
        surface.close()
    left, top = origin.x - rect.left, origin.y - rect.top
    return picture.crop((left, top, left + client.right, top + client.bottom))


def window_handle(window):
    ancestor = ctypes.windll.user32.GetAncestor
    ancestor.argtypes = [ctypes.c_void_p, ctypes.c_uint]
    ancestor.restype = ctypes.c_void_p
    return ancestor(window.winfo_id(), 2)


def window_style(window, palette):
    if os.name != "nt" or not window.winfo_exists() or not window.winfo_ismapped():
        return
    try:
        if getattr(window, "_custom_blue_frame", False):
            # The native compositor must not repaint the former caption over the extended client.
            return
        hwnd = window_handle(window)
        dwm = ctypes.windll.dwmapi.DwmSetWindowAttribute
        dwm.argtypes = [ctypes.c_void_p, ctypes.c_uint, ctypes.c_void_p, ctypes.c_uint]

        def colorref(value):
            """DWM wants 0x00BBGGRR, not the #rrggbb the palette speaks."""
            red, green, blue = (int(value[index:index + 2], 16) for index in (1, 3, 5))
            return (blue << 16) | (green << 8) | red

        # 34 is the window border: leaving it at one constant is the coloured strip
        # that never followed the theme. 35/36 are the caption and its text, which
        # only matter if the compositor ever draws the native caption again.
        for attribute, value in ((20, int(palette is PALETTES["dark"])), (33, 2),
                                 (34, colorref(palette["chrome_line"])),
                                 (35, colorref(palette["chrome"])),
                                 (36, colorref(palette["text"]))):
            data = ctypes.c_uint(value)
            dwm(hwnd, attribute, ctypes.byref(data), ctypes.sizeof(data))
        redraw = ctypes.windll.user32.RedrawWindow
        redraw.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint]
        redraw(hwnd, None, None, 0x501)  # RDW_INVALIDATE | RDW_UPDATENOW | RDW_FRAME
    except (AttributeError, OSError):
        pass


class TitleBar(tk.Frame):
    """macOS style caption: traffic lights on the left, quiet centred title.

    Everything the custom frame needs stays native: dragging uses SC_MOVE, the
    system menu is a real WM_SYSCOMMAND, and WS_THICKFRAME keeps resize borders.
    """

    #: Windows convention: minimise / maximise / close sit at the top right.
    BUTTONS = ("minimize", "maximize", "close")

    def __init__(self, root, title, on_close, color=None, *, palette=None):
        self.scale = max(1.0, root.winfo_fpixels("1i") / 96)
        self.height = round(44 * self.scale)
        self.button_width = round(46 * self.scale)
        p = palette or root.gallery_palette
        self.palette = p
        self.chrome = color or p["chrome"]
        super().__init__(root, bg=self.chrome, height=self.height)
        self.root = root
        self.on_close = on_close
        self.title = title
        self.hover = None
        self.pressing = None
        self.start_point = None
        self.art = Surfaces(self, limit=40)
        root._custom_blue_frame = True
        self.pack(side="top", fill="x")
        self.pack_propagate(False)
        self.canvas = tk.Canvas(self, bg=self.chrome, highlightthickness=0, borderwidth=0,
                                height=self.height, takefocus=False)
        self.canvas.pack(fill="both", expand=True)
        self.canvas.bind("<Configure>", lambda _: self.paint())
        self.canvas.bind("<Motion>", self.motion)
        self.canvas.bind("<Leave>", self.leave)
        self.canvas.bind("<ButtonPress-1>", self.press)
        self.canvas.bind("<B1-Motion>", self.drag_window)
        self.canvas.bind("<ButtonRelease-1>", self.release)
        self.canvas.bind("<Double-Button-1>", self.double_click)
        self.canvas.bind("<Button-3>", self.system_menu)
        native = Path(__file__).with_name("FrameChrome.dll")
        if not native.exists():
            native = Path(__file__).parent / ".build/FrameChrome.dll"
        self.native = ctypes.WinDLL(str(native))
        self.native.attach_frame.argtypes = [ctypes.c_void_p]
        self.attached = None
        grip = tk.Frame(self, bg=self.chrome, height=4, cursor="sb_v_double_arrow")
        grip.place(x=0, y=0, relwidth=1, height=4)
        grip.bind("<ButtonPress-1>", self.resize_top)
        title.trace_add("write", lambda *_: self.paint_title())
        root.bind("<Map>", self.sync_frame, add="+")
        root.bind("<Configure>", self.sync_frame, add="+")
    # -- painting ---------------------------------------------------------
    def set_palette(self, palette):
        self.palette = palette
        self.chrome = palette["chrome"]
        self.configure(bg=self.chrome)
        self.canvas.configure(bg=self.chrome)
        self.art.cache.clear()
        self.paint()

    def paint(self):
        c = self.canvas
        c.delete("all")
        width, height = c.winfo_width(), c.winfo_height()
        if width < 2 or height < 2:
            return
        p = self.palette
        c.create_line(0, height - 1, width, height - 1, fill=p["chrome_line"])
        for index in range(len(self.BUTTONS)):
            self.paint_button(index)
        self.paint_title()

    def button_box(self, index):
        """Screen-space box of one caption button, right aligned."""
        width = self.canvas.winfo_width()
        height = self.canvas.winfo_height()
        right = width - (len(self.BUTTONS) - 1 - index) * self.button_width
        return right - self.button_width, 0, right, height

    def paint_button(self, index):
        c, p = self.canvas, self.palette
        left, top, right, bottom = self.button_box(index)
        kind = self.BUTTONS[index]
        closing = kind == "close"
        if self.hover == index:
            if closing:
                fill = "#c42b1c" if p["theme"] == "dark" else "#e81123"
            else:
                fill = blend(p["chrome"], "#ffffff" if p["theme"] == "dark" else "#000000",
                             .10 if p["theme"] == "dark" else .07)
            c.create_rectangle(left + 1, top + 1, right - 1, bottom - 1, fill=fill, outline="")
        glyph = "#ffffff" if (closing and self.hover == index) else (
            p["text"] if self.hover == index else p["muted"])
        middle = (top + bottom) / 2
        center = (left + right) / 2
        size = round(6 * self.scale)
        width = max(1, round(self.scale))
        if kind == "close":
            c.create_line(center - size, middle - size, center + size, middle + size, fill=glyph, width=width)
            c.create_line(center - size, middle + size, center + size, middle - size, fill=glyph, width=width)
        elif kind == "minimize":
            c.create_line(center - size, middle, center + size, middle, fill=glyph, width=width)
        elif self.root.state() == "zoomed":
            # Restore: two offset squares, like the native button.
            c.create_rectangle(center - size, middle - size + 2, center + size - 2, middle + size,
                               outline=glyph, width=width)
            c.create_line(center - size + 2, middle - size, center + size - 2, middle - size,
                          center + size - 2, middle + size - 2, fill=glyph, width=width)
        else:
            c.create_rectangle(center - size, middle - size, center + size, middle + size,
                               outline=glyph, width=width)

    def paint_title(self):
        c = self.canvas
        if not c.winfo_exists():
            return
        c.delete("title")
        width, height = c.winfo_width(), c.winfo_height()
        if width < 40:
            return
        c.create_text(round(16 * self.scale), height / 2 - 1, text=self.title.get(), anchor="w",
                      fill=self.palette["muted"], font=(FONT, 9, "bold"), tags="title")

    # -- hit testing and actions -----------------------------------------
    def hit(self, x, y):
        for index in range(len(self.BUTTONS)):
            left, top, right, bottom = self.button_box(index)
            if left <= x < right and top <= y < bottom:
                return index
        return None

    def motion(self, event):
        hover = self.hit(event.x, event.y)
        if hover != self.hover:
            self.hover = hover
            self.canvas.configure(cursor="arrow")
            self.paint()

    def leave(self, _):
        if self.hover is not None:
            self.hover = None
            self.paint()

    def press(self, event):
        self.start_point = (event.x_root, event.y_root)
        self.pressing = self.hit(event.x, event.y)

    def release(self, event):
        kind = self.pressing
        self.pressing = None
        if kind is None or self.hit(event.x, event.y) != kind or not self.start_point:
            self.start_point = None
            self.paint()
            return
        moved = max(abs(event.x_root - self.start_point[0]), abs(event.y_root - self.start_point[1]))
        self.start_point = None
        if moved > 3:
            self.paint()
            return
        action = self.BUTTONS[kind]
        if action == "close":
            self.on_close()
        elif action == "minimize":
            self.root.iconify()
        else:
            self.maximize()
        self.paint()

    def double_click(self, event):
        if self.hit(event.x, event.y) is None:
            self.maximize()

    def maximize(self):
        self.start_point = None
        self.root.state("normal" if self.root.state() == "zoomed" else "zoomed")

    def resize_top(self, event):
        if self.root.state() != "zoomed":
            hit = 13 if event.x < 8 else 14 if event.x > self.winfo_width()-8 else 12
            ctypes.windll.user32.ReleaseCapture()
            ctypes.windll.user32.PostMessageW(ctypes.c_void_p(window_handle(self.root)), 0x00A1, hit,
                                              (event.x_root & 65535) | ((event.y_root & 65535) << 16))

    def drag_window(self, event):
        if self.start_point and max(abs(event.x_root - self.start_point[0]), abs(event.y_root - self.start_point[1])) > 3:
            self.start_point = None
            hwnd = ctypes.c_void_p(window_handle(self.root))
            point = (event.x_root & 0xffff) | ((event.y_root & 0xffff) << 16)
            ctypes.windll.user32.ReleaseCapture()
            ctypes.windll.user32.PostMessageW(hwnd, 0x00A1, 2, point)

    def system_menu(self, event):
        hwnd = ctypes.c_void_p(window_handle(self.root))
        point = (event.x_root & 0xffff) | ((event.y_root & 0xffff) << 16)
        ctypes.windll.user32.PostMessageW(hwnd, 0x0112, 0xF090, point)

    def sync_frame(self, event=None):
        if event and event.widget != self.root:
            return
        user = ctypes.windll.user32
        hwnd = ctypes.c_void_p(window_handle(self.root))
        if self.attached != hwnd.value and self.native.attach_frame(hwnd):
            self.attached = hwnd.value
        style = user.GetWindowLongW(hwnd, -16)
        if style & 0x00C00000:
            # Remove WS_CAPTION alone. The sizing frame, system menu and taskbar identity stay native.
            user.SetWindowLongW(hwnd, -16, style & ~0x00C00000)
            user.SetWindowPos(hwnd, None, 0, 0, 0, 0, 0x37)
        self.paint()


#: Legacy alias so existing call sites keep working.
BlueTitleBar = TitleBar


def install_elements(root, style, theme, p):
    if not hasattr(root, "_tile_theme_images"):
        root._tile_theme_images = {}
    prefix = "Jitu." + theme
    if theme not in root._tile_theme_images:
        photos = []

        def surface(fill, stroke, background=None):
            image = Image.new("RGBA", (87, 87), background)
            ImageDraw.Draw(image).rounded_rectangle((0, 0, 86, 86), radius=26, fill=p[fill],
                                                    outline=p[stroke], width=3)
            photo = ImageTk.PhotoImage(image.resize((29, 29), Image.Resampling.LANCZOS), master=root)
            photos.append(photo)
            return photo

        for name, variants, background in (
            ("Button", (("button", "line_hi"), ("raised", "line_hi"), ("active", "accent"), ("panel", "line")), "panel"),
            ("Accent", (("accent", "accent"), ("accent_hot", "accent_hot"), ("accent", "ink"), ("button", "line")), "panel"),
            ("Gear", (("button", "line_hi"), ("raised", "line_hi"), ("active", "accent"), ("panel", "line")), "panel"),
            ("Delete", (("danger", "danger_hot"), ("danger_hot", "danger_hot"), ("danger", "muted"), ("settings", "settings_line")), "settings"),
            ("Quiet", (("bg", "bg"), ("raised", "line"), ("active", "accent"), ("bg", "bg")), "bg"),
            ("Ghost", (("bg", "bg"), ("soft", "bg"), ("active", "accent"), ("bg", "bg")), "bg"),
            ("Category", (("panel", "panel"), ("raised", "line_hi"), ("active", "accent"), ("panel", "panel")), "panel"),
            ("Current", (("active", "active"), ("active", "accent"), ("active", "accent"), ("active", "active")), "panel"),
        ):
            def button_element(element, background, variants=variants):
                normal, hover, focus, disabled = [surface(fill, border, p[background]) for fill, border in variants]
                style.element_create(f"{prefix}.{element}", "image", normal, ("disabled", disabled),
                                     ("pressed", focus), ("active", hover), ("focus", focus),
                                     border=9, padding=0, sticky="nswe")
            button_element(name, background)
            if name in ("Button", "Accent"):
                button_element("Page" + name, "bg")
        style.element_create(f"{prefix}.Entry", "image", surface("field", "line"),
                             ("focus", surface("field", "accent")), border=9, padding=0, sticky="nswe")
        chevron = Image.new("RGBA", (66, 42))
        ImageDraw.Draw(chevron).line([(19, 15), (30, 26), (41, 15)], fill=p["muted"], width=4)
        arrow = ImageTk.PhotoImage(chevron.resize((22, 14), Image.Resampling.LANCZOS), master=root)
        photos.append(arrow)
        style.element_create(f"{prefix}.downarrow", "image", arrow, padding=0)
        style.element_create(f"{prefix}.Tab", "image", surface("panel", "panel"),
                             ("selected", surface("tab", "line_hi")),
                             ("active", surface("raised", "line")), border=9, padding=0, sticky="nswe")
        root._tile_theme_images[theme] = photos
    for name, element in (("TButton", "Button"), ("Accent.TButton", "Accent"), ("PageAccent.TButton", "PageAccent"),
                          ("Page.TButton", "Ghost"), ("Quiet.TButton", "Quiet"),
                          ("Category.TButton", "Category"), ("Current.TButton", "Current"), ("Gear.TButton", "Gear"),
                          ("GearDone.TButton", "Gear"), ("Delete.TButton", "Delete")):
        style.layout(name, [(f"{prefix}.{element}", {"sticky": "nswe", "children": [
            ("Button.padding", {"sticky": "nswe", "children": [("Button.label", {"sticky": "nswe"})]})
        ]})])
    style.layout("TEntry", [(f"{prefix}.Entry", {"sticky": "nswe", "children": [
        ("Entry.padding", {"sticky": "nswe", "children": [("Entry.textarea", {"sticky": "nswe"})]})
    ]})])
    for name in ("TCombobox", "Page.TCombobox"):
        style.layout(name, [(f"{prefix}.Entry", {"sticky": "nswe", "children": [
            (f"{prefix}.downarrow", {"side": "right", "sticky": ""}),
            ("Combobox.padding", {"sticky": "nswe", "children": [("Combobox.textarea", {"sticky": "nswe"})]})
        ]})])
    style.layout("TNotebook.Tab", [(f"{prefix}.Tab", {"sticky": "nswe", "children": [
        ("Notebook.padding", {"side": "top", "sticky": "nswe", "children": [
            ("Notebook.label", {"side": "top", "sticky": ""})
        ]})
    ]})])


def setup_style(root, theme):
    p = root.gallery_palette = PALETTES[theme]
    s = ttk.Style(root)
    s.theme_use("clam")
    root.option_add("*Font", (FONT, 10))
    root.configure(background=p["bg"])
    s.configure(".", font=(FONT, 10), background=p["panel"], foreground=p["text"],
                fieldbackground=p["field"], bordercolor=p["line"], lightcolor=p["line"],
                darkcolor=p["line"], troughcolor=p["raised"], arrowcolor=p["muted"])
    install_elements(root, s, theme, p)
    s.configure("Page.TFrame", background=p["bg"])
    s.configure("Page.TLabel", background=p["bg"])
    s.configure("PageMuted.TLabel", background=p["bg"], foreground=p["muted"])
    s.configure("Muted.TLabel", foreground=p["muted"])
    s.configure("TButton", borderwidth=0, padding=(15, 8), width=0)
    s.map("TButton", foreground=[("disabled", p["muted"])])
    for name, background in (("Accent.TButton", "panel"), ("PageAccent.TButton", "bg")):
        s.configure(name, background=p[background], foreground=p["ink"])
        s.map(name, foreground=[("disabled", p["muted"])])
    for name in ("Quiet.TButton", "Page.TButton"):
        s.configure(name, background=p["bg"], foreground=p["body"])
    for category in ("Category.TButton", "Current.TButton"):
        s.configure(category, anchor="w", padding=(13, 8))
    # The selected row is a tinted pill, not a brighter button: only one thing
    # in the sidebar may carry the accent.
    s.configure("Category.TButton", foreground=p["muted"])
    s.configure("Current.TButton", foreground=p["accent"], font=(FONT, 10, "bold"))
    s.configure("Lifted.Category.TButton", foreground=p["line_hi"])
    s.configure("Gear.TButton", font=("Segoe UI Symbol", 16), padding=(9, 4), anchor="center")
    for name in ("TButton", "Accent.TButton", "Category.TButton", "Current.TButton", "Gear.TButton",
                 "PageAccent.TButton", "Page.TButton", "Quiet.TButton", "TCombobox", "Page.TCombobox", "TEntry"):
        color = p["bg"] if name.startswith(("Page", "Quiet")) or name == "TEntry" else p["panel"]
        s.map(name, background=[("disabled", color), ("!disabled", color)])
    s.configure("Tool.TButton", padding=(11, 6))
    s.configure("TEntry", padding=(12, 8), insertcolor=p["text"],
                selectbackground=p["selection"], selectforeground=p["selection_text"])
    s.configure("TCombobox", padding=(7, 5), selectbackground=p["selection"], selectforeground=p["selection_text"])
    s.configure("TSpinbox", selectbackground=p["selection"], selectforeground=p["selection_text"])
    s.configure("Page.TCombobox", background=p["bg"])
    s.map("TCombobox", fieldbackground=[("readonly", p["field"])], foreground=[("readonly", p["text"])])
    s.configure("TCheckbutton", indicatorbackground=p["field"], padding=(4, 3))
    s.map("TCheckbutton", indicatorbackground=[("selected", p["accent"])], background=[("active", p["panel"])])
    s.configure("Settings.TFrame", background=p["settings"])
    s.configure("Settings.TLabel", background=p["settings"], foreground=p["text"])
    s.configure("Gear.TButton", foreground=p["mint"])
    s.configure("GearDone.TButton", foreground=p["mint"])
    s.configure("Delete.TButton", padding=(8, 5), foreground="#ffffff")
    s.map("Delete.TButton", foreground=[("disabled", p["muted"]), ("!disabled", "#ffffff")],
          background=[("!disabled", p["settings"])])
    s.configure("Positive.TLabel", foreground=p["mint"], font=(FONT, 9, "bold"))
    s.configure("Negative.TLabel", foreground=p["warm"], font=(FONT, 9, "bold"))
    s.configure("Inspector.TLabel", foreground=p["lavender"], font=(FONT, 11, "bold"))
    s.configure("Section.TLabel", foreground=p["helper"], font=TYPE["micro"])
    s.configure("Treeview", background=p["panel"], fieldbackground=p["panel"], foreground=p["text"],
                borderwidth=0, rowheight=33)
    s.configure("Header.TLabel", foreground=p["helper"], font=TYPE["micro"])
    s.configure("Title.TLabel", foreground=p["text"], font=TYPE["title"])
    s.configure("Layer.Treeview", rowheight=50)
    s.map("Treeview", background=[("selected", p["active"])], foreground=[("selected", p["text"])])
    s.configure("TNotebook", borderwidth=0, background=p["panel"])
    s.configure("TNotebook.Tab", padding=(12, 7), background=p["panel"], foreground=p["muted"])
    s.map("TNotebook.Tab", background=[("selected", p["panel"]), ("!selected", p["panel"])],
          foreground=[("selected", p["text"])])
    s.configure("Vertical.TScrollbar", background=p["button"], gripcount=0, arrowsize=0, borderwidth=0,
                arrowcolor=p["muted"], relief="flat")
    s.map("Vertical.TScrollbar", background=[("active", p["line_hi"])])
    s.configure("Horizontal.TScrollbar", background=p["button"], arrowsize=0, borderwidth=0)
    s.configure("Sash", sashthickness=7, gripcount=0, background=p["panel"], bordercolor=p["bg"],
                lightcolor=p["bg"], darkcolor=p["bg"])
    s.configure("TPanedwindow", background=p["panel"])
    root.option_add("*TCombobox*Listbox.background", p["field"])
    root.option_add("*TCombobox*Listbox.foreground", p["text"])
    root.option_add("*TCombobox*Listbox.selectBackground", p["active"])
    return p


def label(parent, text, p, *, bg="panel", fg="text", size=10, bold=False, **options):
    return tk.Label(parent, text=text, background=p[bg], foreground=p[fg],
                    font=(FONT, size, "bold" if bold else "normal"), **options)


def text_box(parent, p, height=4):
    widget = tk.Text(parent, height=height, width=12, wrap="word", borderwidth=0, highlightthickness=0,
                     highlightbackground=p["line"], highlightcolor=p["accent"], padx=10, pady=7,
                     background=p["field"], foreground=p["text"], selectbackground=p["selection"],
                     selectforeground=p["selection_text"], insertbackground=p["text"], font=(FONT, 10))
    widget.configure(state="disabled")
    return widget


def replace_text(widget, value):
    widget.configure(state="normal")
    widget.delete("1.0", "end")
    widget.insert("1.0", value)
    widget.configure(state="disabled")

