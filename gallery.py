import tkinter as tk
import tkinter.font as tkfont
from bisect import bisect_left, bisect_right
from collections import OrderedDict
from tkinter import ttk

from PIL import Image, ImageFilter, ImageOps, ImageTk

import motion
from library import load_preview, make_preview
from media import media_kind
from ui import FONT, Surfaces, blend, round_shape, rounded_image


CARD_RADIUS = 16
CARD_IMAGE_RADIUS = 12
THUMBNAIL_CACHE_BYTES = 32 * 1024 * 1024


def opaque(image, background):
    """Flatten a rounded RGBA bitmap onto the colour it will sit on."""
    if image.mode != "RGBA":
        return image.convert("RGB")
    if image.getchannel("A").getextrema()[0] == 255:
        return image.convert("RGB")
    flat = Image.new("RGB", image.size, background)
    flat.paste(image, (0, 0), image)
    return flat


def human_size(value):
    """A file size in the units a person would say out loud."""
    size = float(value or 0)
    for unit in ("B", "KB", "MB", "GB"):
        if size < 1024 or unit == "GB":
            return f"{size:.0f} {unit}" if unit == "B" else f"{size:.1f} {unit}"
        size /= 1024
    return ""


def caption_band(image, light=None, strip=None):
    """Darken (or lighten) the bottom edge of a card image so its name reads.

    The scrim follows the theme: a dark gradient under white text on the dark
    theme, a paper-coloured one under near-black text on the light theme, where a
    dark band would have looked like a separate box stuck to the photo.
    """
    height, width = image.height, image.width
    strip = min(height, strip or max(26, min(96, round(height * .42))))
    if strip < 4:
        return image
    ramp = Image.new("L", (1, strip))
    strength = 172 if light else 158
    ramp.putdata([round(strength * (n / (strip - 1)) ** 1.15) for n in range(strip)])
    shade = Image.new("RGB", (width, strip), "#f7f7f4" if light else "#050608")
    image.paste(shade, (0, height - strip), ramp.resize((width, strip)))
    return image


def folder_cover(path, width, height, light):
    if media_kind(path) in ("audio", "video"):
        pixels = load_preview(path, (width, height)).convert("RGBA")
        original_size = pixels.size
    else:
        with Image.open(path) as source:
            original_size = source.size
            if source.getexif().get(274, 1) in (5, 6, 7, 8):
                original_size = original_size[::-1]
            pixels = make_preview(source, (width * 2, height * 2)).convert("RGBA")
    base = Image.new("RGBA", pixels.size, "#23262d")
    base.alpha_composite(pixels)
    cover = ImageOps.fit(base.convert("RGB"), (width, height), Image.Resampling.LANCZOS)
    cover = caption_band(cover, light)
    base.thumbnail((440, 440), Image.Resampling.BILINEAR)
    return rounded_image(cover, CARD_IMAGE_RADIUS), (base.convert("RGB"), original_size)


class Gallery(ttk.Frame):
    """A grid of cards drawn on one canvas.

    Card chrome is a cached antialiased bitmap (with a soft shadow) instead of a
    polygon, so a hover only swaps two images rather than rebuilding the grid.
    """

    def __init__(self, parent, palette, submit, on_selection, on_open, on_menu, on_add=None,
                 *, folders=False, on_drag=None):
        super().__init__(parent)
        self.p = palette
        self.submit = submit
        self.on_selection, self.on_open, self.on_menu = on_selection, on_open, on_menu
        self.on_add = on_add
        self.folders = folders
        self.on_drag = on_drag
        self.on_hover = None
        self.select_mode = False
        self.resizing = False
        self.resize_job = None
        self.viewport_width = None
        self.text_cache = {}
        self.photos = []
        self.groups = ()
        self.rows = []
        self.row_tops = []
        self.card_rows = []
        self.group_headers = []
        self.group_tops = []
        self.geometry_key = None
        self.extent = 1
        self.selected = set()
        self.anchor = self.current = None
        self.cache = OrderedDict()
        self.cache_bytes = 0
        self.cover_sources = OrderedDict()
        self.pending = set()
        self.draw_job = None
        self.card_zoom = 0
        self.card = 208 if folders else 168
        self.min_card_width = 230 if folders else 200
        self.max_columns = 6 if folders else 3
        self.max_card_width = 320
        self.maximized_layout = False
        # The editor's material column uses a single column.
        self.fit_width = False
        self.gap = 16 if folders else 12
        self.inset = 3 if folders else 5
        self.padding = self.inset
        self.columns = 1
        self.width = self.card
        self.message = ""
        self.hovered = None
        self.press = None
        self.dragged = False
        self.cards = {}
        self.draw_layout = None
        self.glide = None
        self.glide_target = None
        self.name_font = tkfont.Font(root=parent, family=FONT, size=10, weight="bold")
        self.small_font = tkfont.Font(root=parent, family=FONT, size=8)
        self.canvas = tk.Canvas(self, background=palette["bg"], highlightthickness=0, borderwidth=0,
                                takefocus=True, yscrollincrement=22)
        self.art = Surfaces(self.canvas, limit=8)
        bar = ttk.Scrollbar(self, orient="vertical", command=self.scroll)
        self.canvas.configure(yscrollcommand=bar.set)
        bar.pack(side="right", fill="y")
        self.canvas.pack(side="left", fill="both", expand=True)
        self.canvas.bind("<Configure>", self.resize_area)
        self.canvas.bind("<Map>", lambda _: self.schedule())
        self.canvas.bind("<MouseWheel>", self.wheel)
        self.canvas.bind("<Control-MouseWheel>", self.zoom_cards)
        self.canvas.bind("<Button-1>", self.click)
        self.canvas.bind("<B1-Motion>", self.drag)
        self.canvas.bind("<ButtonRelease-1>", self.release)
        self.canvas.bind("<Motion>", self.hover)
        self.canvas.bind("<Leave>", self.leave)
        self.canvas.bind("<Double-Button-1>", self.double_click)
        self.canvas.bind("<Button-3>", self.right_click)
        self.canvas.bind("<Key>", self.key)
        self.canvas.bind("<Control-a>", self.select_all)
        self.empty_button = (ttk.Button(self.canvas, text="添加根目录", style="PageAccent.TButton", command=on_add)
                             if on_add else None)
        self.bind("<Destroy>", self.dispose)
        self.schedule()

    def dispose(self, _event):
        self.stop_glide()
        for job in (self.draw_job, self.resize_job):
            if job is not None:
                self.after_cancel(job)
        self.draw_job = self.resize_job = None

    def set_palette(self, palette):
        self.p = palette
        self.canvas.configure(background=palette["bg"])
        self.art.cache.clear()
        self.text_cache.clear()
        self.schedule()

    def set_items(self, photos, message, keep=True, stay=False, choose_first=False, groups=()):
        self.cancel_drag()
        selected_paths = {self.photos[i].path for i in self.selected} if keep else set()
        current_path = self.photos[self.current].path if keep and self.current is not None else None
        if self.groups and groups and keep:
            selected_cards = {(self.photos[i].path, self.rows[self.card_rows[i]][3]) for i in self.selected}
            current_card = ((current_path, self.rows[self.card_rows[self.current]][3])
                            if self.current is not None else None)
        else:
            selected_cards, current_card = set(), None
        self.photos = photos
        self.groups = tuple(groups)
        self.message = message
        self.configure_area()
        self.selected = set()
        self.current = None
        if selected_paths:
            fallback = {}
            matched = set()
            for i, photo in enumerate(photos):
                if photo.path not in selected_paths:
                    continue
                card = photo.path, self.rows[self.card_rows[i]][3]
                fallback.setdefault(photo.path, i)
                if not selected_cards or card in selected_cards:
                    self.selected.add(i)
                    matched.add(photo.path)
                    if card == current_card:
                        self.current = i
            self.selected.update(fallback[path] for path in fallback.keys() - matched)
            if self.current is None:
                self.current = next((i for i in sorted(self.selected) if photos[i].path == current_path),
                                    min(self.selected, default=None))
        if not self.folders and self.current is None and photos and choose_first:
            self.current = 0
            self.selected = {0}
        self.anchor = self.current
        self.hovered = None
        if not stay:
            self.stop_glide()
            self.canvas.yview_moveto(0)
            if self.current:
                self.see(self.current)
        self.changed()

    def configure_area(self, _=None):
        w, h = self.canvas.winfo_width(), self.canvas.winfo_height()
        span = max(1, w - 2 * self.inset)
        if self.fit_width:
            self.columns = 1
            self.width = span
            self.card = max(80, round(span * .62))
            self.padding = self.inset
        else:
            columns = max(1, min(self.max_columns,
                                 (span + self.gap) // (self.min_card_width + self.gap)))
            if self.maximized_layout and self.card_zoom == 0:
                columns = self.max_columns
            if not self.folders and columns == 3:
                third_column_width = round(275 * 1.16 ** self.card_zoom)
                if span < 3 * third_column_width + 2 * self.gap:
                    columns = 2
            width = max(1, (span - (columns - 1) * self.gap) // columns)
            if self.maximized_layout:
                self.card = max(105, round(width * .72))
            elif self.folders:
                width = min(self.max_card_width, width)
            else:
                self.card = max(80, round(width * (168 / 220) * 1.16 ** (self.card_zoom / 2)))
            used = columns * width + (columns - 1) * self.gap
            self.columns, self.width = columns, width
            self.padding = self.inset + max(0, (span - used) // 2)
        self.layout_rows()
        self.canvas.configure(scrollregion=(0, 0, w, max(h, self.extent)))
        self.schedule()

    def set_maximized(self, enabled):
        self.maximized_layout = enabled
        if not enabled:
            self.card = round(208 * 1.16 ** self.card_zoom)
        self.configure_area()

    def layout_rows(self):
        key = self.columns, self.card, self.padding, len(self.photos), self.groups, self.fit_width
        if key == self.geometry_key:
            return
        self.geometry_key = key
        self.rows, self.row_tops, self.card_rows = [], [], []
        self.group_headers, self.group_tops = [], []
        top, first = self.inset, 0
        stride = self.card + self.gap
        for title, count in self.groups or ((None, len(self.photos)),):
            if title is not None:
                self.group_headers.append((top, title, count))
                self.group_tops.append(top)
                top += 42
            end = first + count
            for index in range(first, end, self.columns):
                size = min(self.columns, end - index)
                self.card_rows.extend([len(self.rows)] * size)
                self.rows.append((top, index, size, title))
                self.row_tops.append(top)
                top += stride
            first = end
        if self.fit_width and not self.rows:
            top += stride
        self.extent = top + self.inset

    def card_position(self, index):
        top, first, _, _ = self.rows[self.card_rows[index]]
        return self.padding + (index - first) * (self.width + self.gap), top

    def resize_area(self, event):
        if event.width != self.viewport_width:
            self.viewport_width = event.width
            if self.resize_job is not None:
                self.after_cancel(self.resize_job)
            self.resize_job = self.after(110, self.finish_resize)
        self.configure_area()

    def finish_resize(self):
        self.resize_job = None
        self.schedule()

    def schedule(self):
        if self.draw_job is None:
            self.draw_job = self.after(16, self.draw)

    def scroll(self, *args):
        self.stop_glide()
        self.canvas.yview(*args)
        self.schedule()

    # -- wheel ------------------------------------------------------------
    def scroll_height(self):
        region = self.canvas.cget("scrollregion")
        try:
            return float(str(region).split()[3])
        except (IndexError, ValueError):
            return float(self.canvas.winfo_height())

    def stop_glide(self):
        if self.glide is not None:
            self.glide.cancel()
            self.glide = None
        self.glide_target = None

    def glide_by(self, distance):
        """Eased scrolling: one wheel notch animates instead of jumping."""
        total = self.scroll_height()
        height = self.canvas.winfo_height()
        if total <= height or height < 40:
            return
        top = self.canvas.canvasy(0)
        base = self.glide_target if self.glide is not None and self.glide.busy else top
        target = min(max(0.0, total - height), max(0.0, base + distance))
        if self.glide is not None:
            self.glide.cancel()
        self.glide_target = target

        def apply(value, _raw):
            self.canvas.yview_moveto(max(0.0, motion.tween(top, target, value)) / total)
            if self.draw_job is not None:
                self.after_cancel(self.draw_job)
                self.draw_job = None
            self.draw()

        self.glide = motion.Animation(self, .24, apply, easing=motion.ease_out)
        self.glide.start()

    def zoom_cards(self, event):
        if not event.delta:
            return "break"
        step = max(1, round(abs(event.delta)/120)) * (1 if event.delta > 0 else -1)
        level = min(6, max(-4, self.card_zoom + step))
        if level == self.card_zoom:
            return "break"
        x = event.x_root - self.canvas.winfo_rootx()
        y = event.y_root - self.canvas.winfo_rooty()
        idx = self.hit(x,y)
        if idx is None:
            idx = self.current
        self.stop_glide()
        self.card_zoom = level
        scale = 1.16 ** level
        self.card = round((208 if self.folders else 176)*scale)
        self.min_card_width = round((230 if self.folders else 180)*scale)
        self.max_card_width = round(320 * scale)
        self.configure_area()
        if idx is not None:
            _, top = self.card_position(idx)
            self.canvas.yview_moveto(max(0, top + self.card / 2 - y) / max(1, self.extent))
        self.schedule()
        return "break"

    def wheel(self, event):
        if not event.delta:
            return "break"
        self.glide_by(-round(event.delta / 120) * 4 * 22)
        return "break"

    # -- geometry ---------------------------------------------------------
    def hit(self, x, y):
        px = x - self.padding
        py = self.canvas.canvasy(y)
        col, dx = divmod(px, self.width + self.gap)
        row = bisect_right(self.row_tops, py) - 1
        if row >= 0:
            top, first, count, _ = self.rows[row]
            if 0 <= col < count and dx < self.width and py < top + self.card:
                return first + int(col)
        return None

    def set_selection(self, index, state=0):
        if index is None:
            self.current = self.anchor = None
            self.selected.clear()
        elif state & 1 and self.anchor is not None:
            a, b = sorted((index, self.anchor))
            self.selected = set(range(a, b + 1))
            self.current = index
        elif state & 4:
            if index in self.selected:
                self.selected.remove(index)
                self.current = min(self.selected, default=None)
            else:
                self.selected.add(index)
                self.current = index
            self.anchor = index
        else:
            self.selected = {index}
            self.current = self.anchor = index
        self.changed()

    def ensure_visible(self, index):
        """Scroll the grid so the card at this index sits on screen."""
        if index is None or not self.columns:
            return
        _, top = self.card_position(index)
        height = max(1, self.canvas.winfo_height())
        view_top = self.canvas.canvasy(0)
        if view_top <= top and top + self.card <= view_top + height:
            return
        target = max(0, top + self.card / 2 - height / 2)
        self.canvas.yview_moveto(min(1, target / max(height, self.extent)))
        self.schedule()

    def changed(self):
        current = self.photos[self.current] if self.current is not None else None
        if self.on_selection:
            self.on_selection(current, len(self.paths()) if self.groups else len(self.selected))
        self.schedule()

    def paths(self):
        return list(dict.fromkeys(self.photos[i].path for i in sorted(self.selected)))

    def click(self, event):
        self.canvas.focus_set()
        index = self.hit(event.x, event.y)
        self.dragged = False
        if index not in self.selected or event.state & 5:
            self.set_selection(index, event.state)
        paths = tuple(self.paths()) if index in self.selected else ()
        self.press = (index, event.x_root, event.y_root, event.state, paths)

    def drag(self, event):
        if not self.on_drag or self.press is None:
            return
        _, x, y, _, paths = self.press
        if paths and (self.dragged or (event.x_root - x) ** 2 + (event.y_root - y) ** 2 >= 64):
            if not self.dragged and self.canvas.grab_current() is None:
                self.canvas.grab_set()
            self.dragged = True
            self.canvas.configure(cursor="fleur")
            self.on_drag(paths, event.x_root, event.y_root, False)

    def release(self, event):
        if self.press is None:
            return
        index, _, _, state, paths = self.press
        self.press = None
        if self.dragged:
            self.finish_drag()
            self.on_drag(paths, event.x_root, event.y_root, True)
        elif index is not None and index == self.hit(event.x, event.y):
            if self.folders and not self.select_mode and not (state & 5):
                self.on_open(self.photos[index].path)
            elif not (state & 5):
                self.set_selection(index)

    def finish_drag(self):
        self.dragged = False
        if self.canvas.grab_current() == self.canvas:
            self.canvas.grab_release()
        self.canvas.configure(cursor="")

    def cancel_drag(self):
        self.press = None
        if self.dragged:
            self.finish_drag()
            self.on_drag((), -32768, -32768, False)

    def hover(self, event):
        hovered = self.hit(event.x, event.y)
        if hovered != self.hovered:
            previous, self.hovered = self.hovered, hovered
            if self.on_hover:
                self.on_hover(self.photos[hovered].path if hovered is not None else None)
            self.canvas.configure(cursor="hand2" if hovered is not None else "")
            if not self.repaint_cards(previous, hovered):
                self.schedule()

    def leave(self, _):
        previous = self.hovered
        self.hovered = None
        if self.on_hover:
            self.on_hover(None)
        if not self.repaint_cards(previous):
            self.schedule()

    def double_click(self, event):
        if self.folders and (not self.select_mode or event.state & 5):
            self.click(event)
            return
        index = self.hit(event.x, event.y)
        if index is not None and self.on_open:
            self.on_open(self.photos[index].path)

    def right_click(self, event):
        index = self.hit(event.x, event.y)
        if index is not None:
            if index not in self.selected:
                self.set_selection(index)
            self.on_menu(event, self.photos[index].path)

    def select_all(self, _=None):
        if self.photos:
            self.selected = set(range(len(self.photos)))
            if self.current is None:
                self.current = self.anchor = 0
            self.changed()
        return "break"

    def key(self, event):
        steps = {"Left": -1, "Right": 1, "Up": -self.columns, "Down": self.columns,
                 "Prior": -self.columns * 4, "Next": self.columns * 4}
        if event.keysym == "Escape":
            self.cancel_drag()
            self.set_selection(None)
        elif event.keysym == "Return" and self.current is not None and self.on_open:
            self.on_open(self.photos[self.current].path)
        elif self.photos and event.keysym in steps:
            index = 0 if self.current is None else min(max(self.current + steps[event.keysym], 0), len(self.photos) - 1)
            if self.current is not None and self.groups and event.keysym in ("Up", "Down", "Prior", "Next"):
                row = self.card_rows[self.current]
                column = self.current - self.rows[row][1]
                offset = {"Up": -1, "Down": 1, "Prior": -4, "Next": 4}[event.keysym]
                _, first, count, _ = self.rows[min(max(0, row + offset), len(self.rows) - 1)]
                index = first + min(column, count - 1)
            self.set_selection(index, event.state & 1)
            self.see(index)
            return "break"

    def see(self, index):
        c = self.canvas
        h = c.winfo_height()
        if h < 50:
            return
        total = max(h, self.extent)
        _, y = self.card_position(index)
        top = c.canvasy(0)
        if y < top:
            self.stop_glide()
            c.yview_moveto(max(0, y - self.inset) / total)
        elif y + self.card > top + h:
            self.stop_glide()
            c.yview_moveto((y + self.card + self.inset - h) / total)
        self.schedule()

    # -- thumbnails -------------------------------------------------------
    def load(self, key):
        self.pending.add(key)
        photo, width, height, variant = key
        # Tk uploads a mixed-alpha bitmap at roughly 45 ns/px versus 3 ns/px for an
        # opaque one, so the rounded mask is flattened onto the card backdrop here,
        # in the worker thread, instead of costing ~2 ms on the UI thread per card.
        backdrop = self.p["panel"] if self.folders else self.p["raised"]

        def decode():
            if self.folders:
                cover, source = folder_cover(photo.path, width, height, variant == "light")
                return opaque(cover, backdrop), source
            banded = caption_band(load_preview(photo.path, (width, height)).convert("RGB"),
                                  variant == "light")
            return opaque(rounded_image(banded, CARD_IMAGE_RADIUS), backdrop)
        self.submit(decode,
                    lambda pixels, error: self.loaded(key, pixels, error), thumbnails=True)

    def loaded(self, key, pixels, _):
        self.pending.discard(key)
        if not self.winfo_exists():
            return
        if self.folders and pixels:
            pixels, source = pixels
            self.cover_sources[key[0]] = source
            self.cover_sources.move_to_end(key[0])
            if len(self.cover_sources) > 32:
                self.cover_sources.popitem(last=False)
        self.cache[key] = ImageTk.PhotoImage(pixels, master=self.canvas) if pixels else None
        if pixels:
            self.cache_bytes += pixels.width * pixels.height * 4
        while len(self.cache) > 180 or (len(self.cache) > 1 and self.cache_bytes > THUMBNAIL_CACHE_BYTES):
            _, previous = self.cache.popitem(last=False)
            if previous is not None:
                self.cache_bytes -= previous.width() * previous.height() * 4
        self.schedule()

    def thumbnail_key(self, photo):
        width, height = self.width - 6, self.card - 6
        return photo, max(1, width), max(1, height), self.p["theme"]

    def cover_origin(self, path, parent, *, reveal=False):
        candidates = [i for i, folder in enumerate(self.photos) if folder.path == path]
        preferred = self.hovered if not reveal else self.current
        if preferred in candidates:
            candidates.remove(preferred)
            candidates.insert(0, preferred)
        for index in candidates:
            folder = self.photos[index]
            if reveal:
                self.ensure_visible(index)
            x, top = self.card_position(index)
            x += 3
            y = round(top + 3 - self.canvas.canvasy(0))
            if y >= self.canvas.winfo_height() or y+self.card <= 0:
                continue
            x += self.canvas.winfo_rootx() - parent.winfo_rootx()
            y += self.canvas.winfo_rooty() - parent.winfo_rooty()
            key = self.thumbnail_key(folder.cover)
            fallback = None
            if folder.cover and folder.cover not in self.cover_sources and not reveal:
                cached = self.cache.get(key)
                if cached:
                    bitmap = ImageTk.getimage(cached).convert("RGB")
                    fallback = bitmap, bitmap.size
                if key not in self.pending and key not in self.cache and len(self.pending) < 16:
                    self.load(key)
            return folder.cover, (x, y, self.width-6, self.card-6), fallback
        return None

    # -- painting ---------------------------------------------------------
    def card_image(self, width, state):
        p = self.p
        # Tiles are frameless: the picture is the card. Only selection draws a
        # border, so a grid of photos reads as images rather than as boxes.
        fill = {"normal": p["panel"], "hover": p["panel"], "selected": p["panel"]}[state]
        line = {"normal": "", "hover": p["line_hi"], "selected": ""}[state]
        # A light theme gets a lighter shadow: the same alpha over bright surfaces
        # reads as a blue halo rather than depth.
        alpha = {"normal": .22, "hover": .34, "selected": .30}[state] * p.get("shadow_strength", 1.0)
        offset = (0, 5) if state == "hover" else (0, 3)
        return self.art.photo((width, self.card), CARD_RADIUS, fill, line,
                              border=1, background=p["bg"],
                              shadow=p["shadow"], shadow_alpha=alpha, shadow_blur=12,
                              shadow_offset=offset)

    def card_state(self, index):
        if index in self.selected:
            return "selected"
        return "hover" if self.hovered == index else "normal"

    def repaint_cards(self, *indexes):
        """Swap only the chrome of the cards that changed state."""
        changed = False
        for index in indexes:
            entry = self.cards.get(index) if index is not None else None
            if not entry:
                continue
            state = self.card_state(index)
            art = self.card_image(self.width, state)
            offset = entry["art"].pad - art.pad
            if offset:
                self.canvas.move(entry["chrome"], offset, offset)
            self.canvas.itemconfigure(entry["chrome"], image=art.photo)
            entry["art"] = art
            entry["state"] = state
            changed = True
        return changed

    def thumbnail_for_card(self, photo, can_load):
        key = self.thumbnail_key(photo)
        variant = key[3]
        if key in self.cache:
            self.cache.move_to_end(key)
            picture = self.cache[key]
            return picture, variant, picture is None

        opposite = "light" if variant == "dark" else "dark"
        picture = self.cache.get((*key[:3], opposite))
        if picture:
            variant = opposite
        else:
            for oldkey in reversed(self.cache):
                if oldkey[0] != photo or oldkey[3] != variant:
                    continue
                cached = self.cache[oldkey]
                if cached and cached.width() <= key[1] and cached.height() <= key[2]:
                    picture = cached
                    break
        if can_load and key not in self.pending and len(self.pending) < 16:
            self.load(key)
        return picture, variant, False

    def draw(self):
        self.draw_job = None
        c = self.canvas
        if not c.winfo_ismapped():
            return
        height = c.winfo_height()
        if self.photos or self.groups:
            layout = self.geometry_key, self.width, self.p["theme"]
        else:
            layout = self.message, c.winfo_width(), height, self.p["theme"]
        layout_changed = layout != self.draw_layout
        if layout_changed:
            c.delete("all")
            self.cards.clear()
            self.draw_layout = layout
        if not self.photos and not self.groups:
            if layout_changed:
                self.draw_empty(layout[1], height)
            return

        view_top, view_end = c.canvasy(0), c.canvasy(height)
        if self.groups:
            c.delete("group-heading")
            group_start = bisect_left(self.group_tops, view_top - 42)
            group_end = bisect_right(self.group_tops, view_end)
            for top, title, count in self.group_headers[group_start:group_end]:
                c.create_text(self.padding + 5, top + 14, text=f"{title}   ·   {count:,} 个文件夹",
                              fill=self.p["text"], font=(FONT, 12, "bold"), anchor="w", tags="group-heading")
        row_start = bisect_left(self.row_tops, view_top - self.card)
        row_end = bisect_right(self.row_tops, view_end + self.card + self.gap)
        first = self.rows[row_start][1] if row_start < len(self.rows) else len(self.photos)
        last = self.rows[row_end][1] if row_end < len(self.rows) else len(self.photos)
        for index in tuple(self.cards):
            if index < first or index >= last:
                c.delete(self.cards.pop(index)["tag"])

        can_load = not self.resizing and self.resize_job is None
        added = False
        for index in range(first, last):
            item = self.photos[index]
            photo = item.cover if self.folders else item
            thumbnail = self.thumbnail_for_card(photo, can_load) if photo else None
            state = self.card_state(index)
            signature = item, thumbnail
            entry = self.cards.get(index)
            if entry and entry["signature"] == signature and entry["state"] == state:
                continue
            if entry:
                c.delete(entry["tag"])
            self.cards[index] = self.paint_card(index, item, thumbnail, state, signature)
            added = True

        if added:
            # Keep shadow stacking in row order even when scrolling upwards.
            chromes = (self.cards[i]["chrome"] for i in range(first, last))
            previous = next(chromes)
            c.tag_lower(previous)
            for chrome in chromes:
                c.tag_raise(chrome, previous)
                previous = chrome
            c.tag_raise("selection-ring")

    def draw_empty(self, width, height):
        c, p = self.canvas, self.p
        y = height / 2 - 26
        title, _, detail = self.message.partition("\n")
        c.create_text(width / 2, y, text=title, fill=p["text"], font=(FONT, 15, "bold"), anchor="s")
        c.create_text(width / 2, y + 14, text=detail, fill=p["muted"], font=(FONT, 10), anchor="n")
        if self.empty_button and title == "添加图片目录":
            c.create_window(width / 2, y + 58, window=self.empty_button)

    def paint_card(self, index, item, thumbnail, state, signature):
        c, p = self.canvas, self.p
        x, y = self.card_position(index)
        tag = f"photo-card-{index}"
        art = self.card_image(self.width, state)
        chrome = c.create_image(x - art.pad, y - art.pad, image=art.photo, anchor="nw", tags=tag)
        pad = 3
        cx, cy = x + self.width / 2, y + self.card / 2
        variant = thumbnail[1] if thumbnail else p["theme"]
        caption_color = "#1b1d21" if variant == "light" else "#f4f6f8"
        caption_soft = "#5f636a" if variant == "light" else "#c6cad1"

        if thumbnail is None:
            round_shape(c, x + pad, y + pad, x + self.width - pad, y + self.card - pad,
                        CARD_IMAGE_RADIUS, fill=p["field"], outline="", tags=tag)
            self.folder_glyph(cx, cy - 12, tag)
        else:
            pixels, _, failed = thumbnail
            if pixels is not None:
                c.create_image(cx, cy, image=pixels, tags=tag)
            elif failed:
                c.create_text(cx, cy, text="无法预览", fill=p["muted"], font=(FONT, 9), tags=tag)

        if state == "selected":
            radius = 9
            cx_badge, cy_badge = x + 16, y + 16
            c.create_oval(cx_badge - radius, cy_badge - radius, cx_badge + radius, cy_badge + radius,
                          fill=p["accent"], outline="", tags=tag)
            c.create_text(cx_badge, cy_badge - 1, text="✓", fill=p["accent_on"],
                          font=("Segoe UI Symbol", 9, "bold"), tags=tag)

        name = self.fit_text(item.path.name or str(item.path), self.name_font, self.width - 26)
        c.create_text(x + 13, y + self.card - 44, text=name, anchor="nw",
                      fill=caption_color, font=self.name_font, tags=tag)
        if self.folders:
            detail = f"{item.count:,} 项"
            edge = self.fit_text(item.path.parent.name or str(item.path.parent), self.small_font,
                                 self.width - 40 - self.small_font.measure(detail), tail=True)
        else:
            detail = human_size(item.size)
            edge = item.path.suffix.lstrip(".").upper()
        c.create_text(x + 13, y + self.card - 23, text=detail, anchor="nw",
                      fill=caption_color, font=self.small_font, tags=tag)
        if edge or self.folders:
            c.create_text(x + self.width - 13, y + self.card - 23, text=edge, anchor="ne",
                          fill=caption_soft, font=self.small_font, tags=tag)
        if state == "selected":
            round_shape(c, x + 2, y + 2, x + self.width - 2, y + self.card - 2,
                        CARD_RADIUS - 2, stroke=True, fill=p["accent"], width=3,
                        tags=(tag, "selection-ring"))
        return {"tag": tag, "chrome": chrome, "art": art, "signature": signature, "state": state}

    def folder_glyph(self, x, y, tag):
        p = self.p
        round_shape(self.canvas, x - 20, y - 13, x - 1, y - 2, 4,
                    fill=p["grid"], outline="", tags=tag)
        round_shape(self.canvas, x - 20, y - 8, x + 20, y + 15, 5,
                    fill=p["active"], outline=p["grid"], tags=tag)

    def fit_text(self, text, font, width, tail=False):
        width = width // 8 * 8 if self.resizing else width
        key = text, str(font), width, tail
        if key in self.text_cache:
            return self.text_cache[key]
        if len(self.text_cache) > 2400:
            self.text_cache.clear()
        self.text_cache[key] = self._fit_text(text, font, width, tail)
        return self.text_cache[key]

    @staticmethod
    def _fit_text(text, font, width, tail):
        if font.measure(text) <= width:
            return text
        def shortened(n):
            return (text[:3] + "…" + (text[-n:] if n else "")) if tail else (text[:n] + "…")
        left, right = 0, len(text)
        while left < right:
            middle = (left + right + 1) // 2
            if font.measure(shortened(middle)) <= width:
                left = middle
            else:
                right = middle - 1
        return shortened(left)

