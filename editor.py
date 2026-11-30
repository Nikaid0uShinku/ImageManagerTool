import math
import os
import tempfile
import tkinter as tk
from dataclasses import dataclass, replace
from pathlib import Path
from tkinter import colorchooser, filedialog, ttk

from PIL import Image, ImageChops, ImageDraw, ImageOps, ImageTk, PngImagePlugin

import dialogs as messagebox
import motion
from typefaces import default_face, draw_text, text_box, text_font
from library import normalized
from metadata import raw_tags
from person_crop import person_mask
from ui import FONT, FloatingPanel, RoundedPanel, blend, label, round_shape, window_style


#: Canvas cursors that tell the truth about what a press will do.
CURSOR_MOVE = "fleur"
CURSOR_TEXT = "xterm"
CURSOR_DRAW = "crosshair"
HANDLE_CURSORS = {"n": "size_ns", "s": "size_ns", "e": "size_we", "w": "size_we",
                  "nw": "size_nw_se", "se": "size_nw_se", "ne": "size_ne_sw", "sw": "size_ne_sw"}
CROP_RATIOS = {"自由": None, "1:1": 1, "2:3": 2 / 3, "3:2": 3 / 2, "3:4": 3 / 4,
               "4:3": 4 / 3, "4:5": 4 / 5, "5:4": 5 / 4, "9:16": 9 / 16, "16:9": 16 / 9}


@dataclass(frozen=True)
class Stroke:
    points: tuple
    color: str
    width: int


@dataclass(frozen=True)
class Eraser:
    points: tuple
    width: int


@dataclass(frozen=True)
class Mosaic:
    points: tuple
    width: int
    block: int


@dataclass(frozen=True)
class TextMark:
    point: tuple
    text: str
    size: int
    color: str
    face: str = ""
    box: tuple = ()
    angle: float = 0.
    align: str = "left"


@dataclass(frozen=True)
class MaskStroke:
    points: tuple
    width: int
    opacity: int


@dataclass(frozen=True, eq=False)
class SubjectMask:
    box: tuple
    alpha: Image.Image
    strokes: tuple = ()


@dataclass(frozen=True)
class Layer:
    path: Path
    source: Image.Image
    crop: tuple
    x: int = 0
    y: int = 0
    strokes: tuple = ()
    masks: tuple = ()
    #: Display size as a factor of the cropped pixels. Strokes, masks and text keep
    #: their own source coordinates, so resizing never rewrites the artwork.
    #: ``scale`` drives the width, ``scale_y`` the height; leaving ``scale_y`` unset
    #: means the layer keeps its proportions.
    scale: float = 1.0
    scale_y: float = None
    subject: SubjectMask | None = None

    @property
    def height_scale(self):
        return self.scale if self.scale_y is None else self.scale_y

    @property
    def width(self):
        return max(1, round((self.crop[2] - self.crop[0]) * self.scale))

    @property
    def height(self):
        return max(1, round((self.crop[3] - self.crop[1]) * self.height_scale))

    @property
    def stretched(self):
        return self.scale_y is not None and abs(self.scale_y - self.scale) > 1e-6

    @property
    def box(self):
        return self.x, self.y, self.x + self.width, self.y + self.height


def load_layer(path):
    with Image.open(path) as source:
        image = ImageOps.exif_transpose(source).convert("RGBA")
    return Layer(Path(path), image, (0, 0, image.width, image.height))


def draw_stroke(draw, points, width, color):
    if len(points) > 1:
        draw.line(points, fill=color, width=width, joint="curve")
    radius = (width - 1) / 2
    for x, y in (points[0], points[-1]):
        draw.ellipse((x - radius, y - radius, x + radius, y + radius), fill=color)


def stroke_region(points,width,size):
    xs,ys = zip(*points)
    pad = math.ceil(width/2)+2
    return (max(0,math.floor(min(xs))-pad),max(0,math.floor(min(ys))-pad),
            min(size[0],math.ceil(max(xs))+pad),min(size[1],math.ceil(max(ys))+pad))


def apply_mosaic(image,mark):
    box = stroke_region(mark.points,mark.width,image.size)
    l,t,r,b = box
    if l >= r or t >= b:
        return
    block = mark.block
    grid = (l//block*block,t//block*block,min(image.width,math.ceil(r/block)*block),
            min(image.height,math.ceil(b/block)*block))
    cells = image.crop(grid).reduce(block)
    patch = cells.resize((cells.width*block,cells.height*block), Image.Resampling.NEAREST)
    patch = patch.crop((l-grid[0],t-grid[1],r-grid[0],b-grid[1]))
    patch.putalpha(image.crop(box).getchannel("A"))
    mask = Image.new("L",patch.size)
    draw_stroke(ImageDraw.Draw(mask),[(x-l,y-t) for x,y in mark.points],mark.width,255)
    image.paste(patch,(l,t),mask)


def subject_alpha(subject, crop):
    left, top, right, bottom = crop
    x0, y0, x1, y1 = subject.box
    size = right - left, bottom - top
    result = Image.new("L", size)
    l, t, r, b = max(left, x0), max(top, y0), min(right, x1), min(bottom, y1)
    if l < r and t < b:
        sx, sy = subject.alpha.width / (x1 - x0), subject.alpha.height / (y1 - y0)
        region = ((l - x0) * sx, (t - y0) * sy, (r - x0) * sx, (b - y0) * sy)
        region = (*region[:2], min(subject.alpha.width, region[2]), min(subject.alpha.height, region[3]))
        tile = subject.alpha.resize((r - l, b - t), Image.Resampling.BILINEAR, box=region)
        result.paste(tile, (l - left, t - top))
    for mark in subject.strokes:
        points = [(x - left, y - top) for x, y in mark.points]
        l, t, r, b = stroke_region(points, mark.width, size)
        if l < r and t < b:
            result.paste(mark.opacity, (l, t, r, b), stroke_coverage(points, mark.width, (l, t, r, b)))
    return result


def stroke_coverage(points, width, box):
    l, t, r, b = box
    tile = Image.new("L", ((r - l) * 2, (b - t) * 2))
    points = [(2 * (x - l) + 1, 2 * (y - t) + 1) for x, y in points]
    draw_stroke(ImageDraw.Draw(tile), points, width * 2, 255)
    return tile.resize((r - l, b - t), Image.Resampling.BOX)


def apply_subject_alpha(image, mask, show_removed):
    alpha = image.getchannel("A")
    if show_removed:
        tinted = mask.point([round((255 - value) * .56) for value in range(256)])
        image.paste((229, 62, 85, 255), (0, 0, *image.size), tinted)
        image.putalpha(alpha)
    else:
        image.putalpha(ImageChops.multiply(alpha, mask))


def layer_image(layer, crop=None, composite=None, show_removed=False, *, restore_source=None):
    crop = crop or layer.crop
    replay = layer.strokes if composite is None else ()
    region = (0,0,*layer.source.size) if any(isinstance(s,Mosaic) for s in replay) else crop
    left,top = region[:2]
    image = (layer.source if composite is None else composite).crop(region)
    original = restore_source if restore_source is not None else layer.source
    for mark in replay:
        if isinstance(mark, TextMark):
            draw_text(image, mark, (left,top))
        elif isinstance(mark,Mosaic):
            apply_mosaic(image,mark)
        else:
            points = [(x-left,y-top) for x,y in mark.points]
            if isinstance(mark, Eraser):
                l, t, r, b = area = stroke_region(points, mark.width, image.size)
                if l < r and t < b:
                    clear = stroke_coverage(points, mark.width, area)
                    patch = original.crop((left + l, top + t, left + r, top + b))
                    image.paste(patch, area, clear)
            else:
                draw_stroke(ImageDraw.Draw(image),points,mark.width,mark.color)
    if region != crop:
        image = image.crop(crop)
    for shape, (x0,y0,x1,y1) in layer.masks:
        factor = 2 if image.width * image.height <= 4_000_000 else 1
        mask = Image.new("L", (image.width * factor, image.height * factor))
        box = ((x0-crop[0])*factor,(y0-crop[1])*factor,(x1-crop[0])*factor-1,(y1-crop[1])*factor-1)
        draw = ImageDraw.Draw(mask)
        if shape == "圆角矩形":
            draw.rounded_rectangle(box, radius=max(1, min(x1-x0, y1-y0) * factor // 6), fill=255)
        elif shape == "三角形":
            l, t, r, b = box
            draw.polygon((((l + r) / 2, t), (r, b), (l, b)), fill=255)
        else:
            draw.ellipse(box, fill=255)
        if factor > 1:
            mask = mask.resize(image.size, Image.Resampling.LANCZOS)
        image.putalpha(ImageChops.multiply(image.getchannel("A"), mask))
    if layer.subject is not None:
        apply_subject_alpha(image, subject_alpha(layer.subject, crop), show_removed)
    return image


def bounds(layers):
    return (min(layer.x for layer in layers), min(layer.y for layer in layers),
            max(layer.x + layer.width for layer in layers), max(layer.y + layer.height for layer in layers))


def grid_layers(layers, columns, gap):
    rows = math.ceil(len(layers) / columns)
    columns = min(columns, len(layers))
    widths = [max(layer.width for layer in layers[col::columns]) for col in range(columns)]
    heights = [max(layer.height for layer in layers[row * columns:(row + 1) * columns])
               for row in range(rows)]
    return tuple(replace(layer, x=sum(widths[:i % columns]) + (i % columns) * gap,
                         y=sum(heights[:i // columns]) + (i // columns) * gap)
                 for i, layer in enumerate(layers))


def arrange_added_layers(existing, added, gap=16):
    """Arrange newly added layers cleanly without overlapping each other or existing layers.

    1 image: single slot
    2 images: side-by-side (2 columns x 1 row)
    3 images: 2 on top + 1 left-aligned below (2 columns x 2 rows)
    4 images: 2 x 2 grid
    5+ images: compact ceil(sqrt(n)) grid
    """
    added = tuple(added)
    if not added:
        return tuple(existing)
    count = len(added)
    columns = 1 if count == 1 else (2 if count <= 4 else math.ceil(math.sqrt(count)))
    arranged = grid_layers(added, columns, gap)
    if existing:
        _, ey0, ex1, _ = bounds(existing)
        offset_x, offset_y = ex1 + gap, ey0
        arranged = tuple(replace(layer, x=layer.x + offset_x, y=layer.y + offset_y) for layer in arranged)
    return tuple(existing) + arranged


def crop_on_canvas(layer, box):
    left, top = layer.crop[:2]
    l, t, r, b = box
    return (layer.x + (l - left) * layer.scale, layer.y + (t - top) * layer.height_scale,
            layer.x + (r - left) * layer.scale, layer.y + (b - top) * layer.height_scale)


def crop_in_source(layer, box):
    left, top, right, bottom = layer.crop
    l, t, r, b = box

    def coordinate(value, origin, scale, low, high):
        return min(high, max(low, low + round((value - origin) / scale)))

    return (coordinate(l, layer.x, layer.scale, left, right),
            coordinate(t, layer.y, layer.height_scale, top, bottom),
            coordinate(r, layer.x, layer.scale, left, right),
            coordinate(b, layer.y, layer.height_scale, top, bottom))


def export_image(layers, target, background, keep_metadata, copy_caption=False):
    target = Path(target)
    if any(normalized(target) == normalized(layer.path) for layer in layers):
        raise ValueError("请选择新文件名，避免覆盖正在编辑的原图。")
    suffix = target.suffix.lower()
    fmt = {".png": "PNG", ".jpg": "JPEG", ".jpeg": "JPEG", ".webp": "WEBP"}.get(suffix)
    if not fmt:
        raise ValueError("请选择 PNG、JPEG 或 WebP 格式。")
    if fmt == "JPEG" and background == (0, 0, 0, 0) and any(layer.subject is not None or layer.masks for layer in layers):
        raise ValueError("有透明区域的裁剪或抠图结果请选择 PNG 或 WebP 格式。")
    caption = None
    if copy_caption:
        if len(layers) != 1:
            raise ValueError("复制同名 TXT 需要编辑单张图片。")
        source_caption = layers[0].path.with_suffix(".txt")
        target_caption = target.with_suffix(".txt")
        if normalized(source_caption) != normalized(target_caption):
            if target_caption.exists():
                raise FileExistsError(f"{target_caption.name} 已存在，请选择新的导出文件名。")
            caption = source_caption.read_bytes()
    x0, y0, x1, y1 = bounds(layers)
    width, height = x1 - x0, y1 - y0
    if width * height > 80_000_000:
        raise ValueError(f"画布尺寸 {width} × {height} 超过 8000 万像素。请缩小图层间距或分批导出。")
    result = Image.new("RGBA", (width, height), background)
    for layer in layers:
        image = layer_image(layer)
        if layer.scale != 1 or layer.height_scale != 1:
            image = image.resize((layer.width, layer.height), Image.Resampling.LANCZOS)
        result.alpha_composite(image, (layer.x - x0, layer.y - y0))
    options = {}
    if fmt == "PNG" and keep_metadata and len(layers) == 1:
        with Image.open(layers[0].path) as source:
            tags = raw_tags(source)
        pnginfo = PngImagePlugin.PngInfo()
        for key, value in tags.items():
            pnginfo.add_itxt(key, value)
        options["pnginfo"] = pnginfo
    if fmt == "JPEG":
        rgb = Image.new("RGB", result.size, "white")
        rgb.paste(result, mask=result.getchannel("A"))
        result = rgb
        options.update(quality=95, subsampling=0)
    if fmt == "WEBP":
        options["lossless"] = True
    with tempfile.NamedTemporaryFile(dir=target.parent, suffix=".tmp", delete=False) as file:
        temporary = Path(file.name)
    try:
        result.save(temporary, fmt, **options)
        if caption is not None:
            with tempfile.NamedTemporaryFile(dir=target.parent, suffix=".tmp", delete=False) as file:
                pending_caption = Path(file.name)
            try:
                pending_caption.write_bytes(caption)
                if os.name == "nt":
                    pending_caption.rename(target_caption)
                else:
                    os.link(pending_caption, target_caption)
                try:
                    os.replace(temporary, target)
                except OSError:
                    if target_caption.read_bytes() == caption:
                        target_caption.unlink()
                    raise
            finally:
                pending_caption.unlink(missing_ok=True)
        else:
            os.replace(temporary, target)
    finally:
        temporary.unlink(missing_ok=True)


class Editor:
    def __init__(self, parent, p, layers, on_export, submit):
        self.p, self.on_export, self.submit = p, on_export, submit
        self.composite = None
        self.layers = grid_layers(layers, min(3, math.ceil(math.sqrt(len(layers)))), 0)
        self.sources = tuple(layer.path for layer in layers)
        self.undo_stack, self.redo_stack = [], []
        self.active = 0
        self.mode = "move"
        self.drag = None
        self.zoom = 1.0
        self.origin = (0, 0)
        self.color = "#111111"
        self.brush = tk.IntVar(parent, 24)
        self.block_size = tk.IntVar(parent, 12)
        self.text_size = tk.IntVar(parent, 40)
        self.text_selected = None
        self.text_face = default_face()
        self.crop_shape = tk.StringVar(parent, "矩形")
        self.crop_ratio = tk.StringVar(parent, "自由")
        # An interactive crop: the rectangle is drawn first and only committed
        # when the user confirms it, so the rest of the layer is dimmed meanwhile.
        self.crop_rect = None
        self.crop_drag = None
        self.crop_apply = None
        self.crop_cancel = None
        self.crop_hint = None
        self.person_request = None
        self.mask_brush = tk.IntVar(parent, 24)
        self.mask_action = "erase"
        self.mask_buttons = {}
        self.mask_overlay = tk.BooleanVar(parent, False)
        self.mask_status = tk.StringVar(parent)
        self.mask_pointer = None
        self.checker = None
        self.zoom_percent = tk.StringVar(parent, "100")
        self.zoom_step = tk.IntVar(parent, 16)
        self.spacing = tk.IntVar(parent, 32)
        self.columns = tk.IntVar(parent, min(3, math.ceil(math.sqrt(len(layers)))))
        self.gap = tk.IntVar(parent, 0)
        self.grid = tk.BooleanVar(parent, True)
        self.snap_grid = tk.BooleanVar(parent, False)
        self.snap_edges = tk.BooleanVar(parent, True)
        self.keep_metadata = tk.BooleanVar(parent, True)
        self.copy_caption = tk.BooleanVar(parent, False)
        self.backdrop = tk.StringVar(parent, "透明")
        self.images, self.cache = [], {}
        self.render_job = None
        self.fit_job = None
        self.auto_fit = True
        self.drop_count = 0
        self.exporting = False
        self.hover_box = None
        self.hint = None
        self.text_tiles = {}
        self.frame = ttk.Frame(parent, style="Page.TFrame")
        self.window = self.frame.winfo_toplevel()
        self.saved_layers = self.layers
        self.layer_thumbs = {}
        self.build()

    def build(self):
        p = self.p
        top = ttk.Frame(self.frame, padding=(7, 4))
        top.pack(fill="x")
        self.tools = {}
        for kind, text in (("move", "移动"), ("crop", "裁剪"), ("paint", "涂改"), ("mosaic", "马赛克"), ("text", "文字")):
            button = ttk.Button(top, text=text, style="Tool.TButton", command=lambda k=kind: self.set_mode(k))
            button.pack(side="left", padx=(0, 3))
            self.tools[kind] = button
        self.export_button = ttk.Button(top, text="导出图片", style="Accent.TButton", command=self.export)
        self.export_button.pack(side="right")
        strip = ttk.Frame(self.frame, padding=(7, 2, 7, 4))
        strip.pack(fill="x")
        for name, command in (("撤销", self.undo), ("重做", self.redo), ("适合窗口", self.fit),
                              ("像素尺寸…", self.resize_pixels)):
            ttk.Button(strip, text=name, style="Tool.TButton", command=command).pack(side="left", padx=(0, 3))
        self.layer_toggle = ttk.Button(strip, text="▣", width=3, style="Tool.TButton", command=self.toggle_layers)
        self.layer_toggle.pack(side="right")
        self.layer_toggle.bind("<Enter>",lambda _:self.position.configure(text="图层管理"))
        self.layer_toggle.bind("<Leave>",lambda _:self.schedule_render())
        self.settings_toggle = ttk.Button(strip, text="设置 ▾", style="Tool.TButton", command=self.toggle_settings)
        self.settings_toggle.pack(side="right", padx=4)
        self.context = ttk.Frame(self.frame, padding=(8, 3))
        self.body = body = ttk.Frame(self.frame, style="Page.TFrame", padding=(4, 4))
        body.pack(fill="both", expand=True)
        # 画布设置 needs room for three checkboxes plus a numeric field on one row,
        # and the layer panel is deliberately the same width so the two read as one
        # family of floating panels.
        self.options = FloatingPanel(body, p, 380)
        self.controls = FloatingPanel(body, p, 380)
        self.layers_open = self.settings_open = False
        body.bind("<Configure>", lambda _: self.layout_panels(False))
        grip = tk.Frame(self.controls, width=4, bg=p["glass"], cursor="sb_h_double_arrow")
        grip.place(x=1,rely=.5,anchor="w",width=4,height=34)
        def start_width(e):
            self.width_drag = (e.x_root,self.controls.winfo_width())
        def change_width(e):
            x, width = self.width_drag
            width = min(max(120,self.body.winfo_width()-16), max(235,width+x-e.x_root))
            self.controls.preferred_width = width
            self.controls.place_configure(width=width)
        grip.bind("<ButtonPress-1>",start_width)
        grip.bind("<B1-Motion>",change_width)
        side = self.controls.body
        self.canvas = tk.Canvas(body, background=p["preview"], borderwidth=0, highlightthickness=0)
        self.canvas.pack(side="left", fill="both", expand=True)
        self.canvas.bind("<Configure>", self.resized)
        self.canvas.bind("<ButtonPress-1>", self.pressed)
        self.canvas.bind("<Motion>", self.hover)
        self.canvas.bind("<Leave>", self.hide_mask_cursor)
        self.canvas.bind("<B1-Motion>", self.motion)
        self.canvas.bind("<Double-Button-1>", self.double_click)
        self.canvas.bind("<ButtonRelease-1>", self.released)
        for button in (2, 3):
            self.canvas.bind(f"<ButtonPress-{button}>", self.pan_start)
            self.canvas.bind(f"<B{button}-Motion>", self.pan_motion)
        self.canvas.bind("<MouseWheel>", self.wheel)
        self.position = label(self.frame, "", p, bg="bg", fg="muted", anchor="w", padx=14, pady=6)
        self.position.pack(fill="x")
        head = ttk.Frame(side)
        head.pack(fill="x", pady=(0, 5))
        ttk.Label(head, text="图层", style="Section.TLabel").pack(side="left")
        ttk.Button(head, text="×", style="Tool.TButton", command=self.toggle_layers).pack(side="right")
        layer_box = ttk.Frame(side)
        layer_box.pack(fill="x")
        self.listing = ttk.Treeview(layer_box, height=3, show="tree", selectmode="browse", style="Layer.Treeview")
        self.listing.column("#0", minwidth=75, width=150, stretch=True)
        scroll = ttk.Scrollbar(layer_box, orient="vertical", command=self.listing.yview)
        self.listing.configure(yscrollcommand=scroll.set)
        self.listing.pack(side="left", fill="x", expand=True)
        scroll.pack(side="right", fill="y")
        self.listing.bind("<<TreeviewSelect>>", self.choose_layer)
        actions = ttk.Frame(side)
        actions.pack(fill="x", pady=(5, 8))
        for text, command in (("添加", self.add), ("上移", lambda: self.shift_layer(1)),
                              ("下移", lambda: self.shift_layer(-1)), ("移除", self.remove)):
            ttk.Button(actions, text=text, style="Tool.TButton", command=command).pack(side="left", padx=1)

        ttk.Label(self.options.body, text="画布设置", style="Section.TLabel").pack(anchor="w", pady=(0,5))
        row = ttk.Frame(self.options.body)
        row.pack(fill="x")
        for title, var in (("显示网格", self.grid), ("吸附网格", self.snap_grid),
                           ("吸附边缘", self.snap_edges)):
            ttk.Checkbutton(row, text=title, variable=var, command=self.schedule_render).pack(side="left")
        # One group per row, each field with room for its number: sharing a row with
        # three checkboxes used to squeeze the spinbox until the value was cut off.
        row = ttk.Frame(self.options.body)
        row.pack(fill="x", pady=2)
        self.number(row, "网格间距", self.spacing, 2, 1024, self.schedule_render)
        self.number(row, "缩放 %", self.zoom_percent, 1, 800, self.apply_zoom)
        row = ttk.Frame(self.options.body)
        row.pack(fill="x", pady=2)
        self.number(row, "排列列数", self.columns, 1, 100)
        self.number(row, "图层间距", self.gap, 0, 2000)
        # The action gets its own line: sharing one with two numeric fields squeezed
        # the label until only "网格" was readable on a narrow window.
        arrange = ttk.Button(self.options.body, text="网格排列（排列列数 × 图层间距）",
                             style="Tool.TButton", command=self.arrange)
        arrange.pack(fill="x", pady=(4, 2))
        row = ttk.Frame(self.options.body)
        row.pack(fill="x", pady=2)
        ttk.Label(row, text="导出背景").pack(side="left")
        choice = ttk.Combobox(row, textvariable=self.backdrop, state="readonly", values=("透明", "白色", "黑色"), width=5)
        choice.pack(side="left", padx=5)
        choice.bind("<<ComboboxSelected>>", lambda _: self.schedule_render())
        ttk.Checkbutton(row, text="保留生成参数", variable=self.keep_metadata).pack(side="left")
        self.caption_option = ttk.Checkbutton(self.options.body, text="单图导出时复制同名 TXT", variable=self.copy_caption)
        self.caption_option.pack(anchor="w")
        self.refresh_layers()
        self.set_mode("move")

    def set_palette(self, p):
        self.p = p
        self.position.configure(background=p["bg"], foreground=p["muted"])
        self.canvas.configure(background=p["preview"])
        self.controls.set_palette(p)
        self.options.set_palette(p)
        self.schedule_render()

    def toggle_layers(self):
        self.layers_open = not self.layers_open
        self.layout_panels()

    def toggle_settings(self):
        self.settings_open = not self.settings_open
        self.layout_panels()

    def layout_panels(self, animate=True):
        y = 8
        if self.settings_open:
            self.options.show(y, animate=animate)
            # Use the height the panel really has: place_info() can lag behind the
            # content, and the layer panel then covered the last rows of the settings.
            self.frame.update_idletasks()
            y += self.options.winfo_height() + 8
        else:
            self.options.hide()
        if self.layers_open:
            self.controls.show(y, animate=animate)
        else:
            self.controls.hide()
        if self.settings_open:
            self.options.lift()
        self.settings_toggle.configure(text="设置 ▴" if self.settings_open else "设置 ▾")

    def zoom_label(self):
        return f"{self.zoom*100:.1f}".rstrip("0").rstrip(".")

    def apply_zoom(self):
        try:
            value = float(self.zoom_percent.get())
            if not math.isfinite(value):
                raise ValueError
        except ValueError:
            self.zoom_percent.set(f"{self.zoom*100:g}")
            return
        self.zoom_at(value / 100, self.canvas.winfo_width()/2, self.canvas.winfo_height()/2)

    def zoom_at(self, zoom, x, y):
        px, py = self.world(x, y)
        self.auto_fit = False
        self.zoom = max(.001, min(8, zoom))
        self.zoom_percent.set(self.zoom_label())
        self.origin = (x - px*self.zoom, y - py*self.zoom)
        self.schedule_render()

    def resized(self, event):
        if self.auto_fit and event.width > 40 and event.height > 40:
            if self.fit_job is not None:
                self.window.after_cancel(self.fit_job)
            self.fit_job = self.window.after_idle(self.fit)
        self.schedule_render()

    def show_drop(self, count):
        if self.drop_count != count:
            self.drop_count = count
            self.schedule_render()

    def number(self, parent, title, variable, small, big, command=None):
        row = ttk.Frame(parent)
        row.pack(side="left", padx=(0, 8))
        ttk.Label(row, text=title).pack(side="left")
        field = ttk.Spinbox(row, from_=small, to=big, textvariable=variable, width=5, command=command)
        field.pack(side="left", padx=(4, 0))
        if command:
            field.bind("<Return>", lambda _: command())
            if variable is self.zoom_percent:
                field.bind("<FocusOut>", lambda _: command() if variable.get() != self.zoom_label() else None)
            else:
                field.bind("<FocusOut>", lambda _: command())

    @staticmethod
    def read_number(var, default, low, high):
        try:
            return min(high, max(low, var.get()))
        except tk.TclError:
            return default

    def set_mode(self, mode):
        self.cancel_drag()
        if mode != "crop":
            self.crop_rect = None
            self.crop_drag = None
        if mode != "cutout":
            self.person_request = None
        self.mask_pointer = None
        self.crop_apply = self.crop_cancel = self.crop_hint = None
        self.mode = mode
        self.text_selected = None
        active_tool = "crop" if mode == "cutout" else mode
        for key, button in self.tools.items():
            button.configure(style="Accent.TButton" if key == active_tool else "TButton")
        for child in self.context.winfo_children():
            child.destroy()
        self.context.place_forget()
        if mode != "move":
            self.context.place(in_=self.body, x=10, rely=1, y=-10, anchor="sw")
            self.context.lift()
        if mode == "crop":
            row = ttk.Frame(self.context)
            row.pack(fill="x")
            ttk.Label(row, text="形状").pack(side="left")
            shape = ttk.Combobox(row, textvariable=self.crop_shape, state="readonly", width=8,
                                 values=("矩形", "正方形", "圆形", "椭圆", "圆角矩形"))
            shape.pack(side="left", padx=5)
            shape.bind("<<ComboboxSelected>>", lambda _: self.retune_crop())
            ttk.Label(row, text="比例").pack(side="left", padx=(4, 0))
            ratio = ttk.Combobox(row, textvariable=self.crop_ratio, values=tuple(CROP_RATIOS), state="readonly", width=6)
            ratio.pack(side="left", padx=5)
            ratio.bind("<<ComboboxSelected>>", lambda _: self.retune_crop(create=True))
            self.crop_apply = ttk.Button(row, text="确定裁剪", style="Accent.TButton",
                                         command=self.apply_crop)
            self.crop_apply.pack(side="left", padx=(10, 4))
            self.crop_cancel = ttk.Button(row, text="取消", style="Tool.TButton",
                                          command=self.clear_crop)
            self.crop_cancel.pack(side="left")
            edges = ttk.Frame(self.context)
            edges.pack(fill="x", pady=(3, 0))
            for title, command in (("四边精裁…", self.trim_pixels), ("人物抠图", self.start_cutout)):
                ttk.Button(edges, text=title, style="Tool.TButton", command=command).pack(side="left", padx=(0, 4))
            self.crop_hint = ttk.Label(edges, style="Muted.TLabel")
            self.crop_hint.pack(side="left", padx=3)
            self.update_crop_controls()
        if mode == "cutout":
            row = ttk.Frame(self.context)
            row.pack(fill="x")
            self.mask_buttons = {}
            for action, text in (("erase", "擦除背景"), ("restore", "恢复人物")):
                button = ttk.Button(row, text=text, command=lambda key=action: self.choose_mask_action(key))
                button.pack(side="left", padx=(0, 4))
                self.mask_buttons[action] = button
            self.choose_mask_action(self.mask_action)
            self.number(row, "画笔直径", self.mask_brush, 1, 500)
            ttk.Checkbutton(row, text="标记移除区域", variable=self.mask_overlay, command=self.schedule_render).pack(side="left")
            actions = ttk.Frame(self.context)
            actions.pack(fill="x", pady=(3, 0))
            ttk.Button(actions, text="重新识别", style="Tool.TButton", command=self.detect_person).pack(side="left", padx=(0, 4))
            ttk.Button(actions, text="完成", style="Accent.TButton", command=lambda: self.set_mode("crop")).pack(side="left")
            ttk.Label(actions, textvariable=self.mask_status, style="Muted.TLabel").pack(side="left", padx=8)
        if mode in ("paint", "mosaic"):
            self.number(self.context, "画笔直径", self.brush, 1, 500)
        if mode == "mosaic":
            self.number(self.context, "色块大小", self.block_size, 2, 150)
        if mode == "text":
            ttk.Label(self.context, text="字号").pack(side="left")
            size_field = ttk.Entry(self.context, textvariable=self.text_size, width=5)
            size_field.pack(side="left", padx=(3,6))
            size_field.bind("<Return>", self.apply_text_size)
            size_field.bind("<FocusOut>", self.apply_text_size)
        if mode in ("paint", "text"):
            self.color_button = ttk.Button(self.context, text=f"颜色  {self.color}", command=self.choose_color,
                                           style="Tool.TButton")
            self.color_button.pack(side="left")
        self.canvas.configure(cursor={"move": CURSOR_MOVE, "text": ""}.get(mode, CURSOR_DRAW))
        self.hover_box = None
        self.hint = None
        self.schedule_render()

    def refresh_layers(self):
        self.caption_option.state(["!disabled"] if len(self.layers) == 1 and self.layers[0].path.with_suffix(".txt").is_file()
                                  else ["disabled"])
        self.listing.delete(*self.listing.get_children())
        cached = {}
        for index in reversed(range(len(self.layers))):
            layer = self.layers[index]
            key = (id(layer.source), layer.crop, layer.strokes, layer.masks, layer.subject)
            photo = self.layer_thumbs.get(key)
            if photo is None:
                scale = min(44 / layer.width, 40 / layer.height)
                size = (max(1, round(layer.width * scale)), max(1, round(layer.height * scale)))
                if layer.strokes or layer.masks or layer.subject is not None:
                    thumb = layer_image(layer,composite=self.cached_composite(layer)).resize(size, Image.Resampling.LANCZOS, reducing_gap=2)
                else:
                    thumb = layer.source.resize(size, Image.Resampling.LANCZOS, box=layer.crop, reducing_gap=2)
                tile = Image.new("RGBA", (48, 44))
                tile.alpha_composite(thumb, ((tile.width - thumb.width) // 2, (tile.height - thumb.height) // 2))
                photo = ImageTk.PhotoImage(tile, master=self.frame)
            cached[key] = photo
            self.listing.insert("", "end", iid=str(index), image=photo, text="  " + layer.path.name)
        self.layer_thumbs = cached
        self.select_layer(self.active, True)

    def select_layer(self, index, update_list=False):
        index = min(max(index, 0), len(self.layers) - 1)
        if index != self.active and self.mode == "crop":
            self.clear_crop()
        if index != self.active and self.mode == "cutout":
            self.person_request = None
            self.mask_status.set("")
        self.active = index
        if update_list:
            row = str(self.active)
            self.listing.selection_set(row)
            self.listing.focus(row)
            self.listing.see(row)
        self.schedule_render()

    def choose_layer(self, _):
        selected = self.listing.selection()
        if selected and int(selected[0]) != self.active:
            self.select_layer(int(selected[0]))

    def update(self, layers, active=None, before=None):
        previous = before if before is not None else self.layers
        if layers == previous:
            return
        self.undo_stack.append((previous, self.active))
        self.undo_stack = self.undo_stack[-25:]
        self.redo_stack.clear()
        self.layers = layers
        if active is not None:
            self.active = active
        if self.mode == "crop" and self.crop_rect is not None:
            self.clear_crop()
        self.refresh_layers()

    def undo(self):
        self.cancel_drag()
        self.cancel_detection()
        if self.mode == "crop":
            self.clear_crop()
        if self.undo_stack:
            self.redo_stack.append((self.layers, self.active))
            self.layers, self.active = self.undo_stack.pop()
            self.refresh_layers()

    def redo(self):
        self.cancel_drag()
        self.cancel_detection()
        if self.mode == "crop":
            self.clear_crop()
        if self.redo_stack:
            self.undo_stack.append((self.layers, self.active))
            self.layers, self.active = self.redo_stack.pop()
            self.refresh_layers()

    def cancel_drag(self):
        if self.drag:
            if self.mode == "cutout":
                motion._release_precise_timer()
            self.layers = self.drag["before"]
            self.drag = None
            self.schedule_render()

    def arrange(self):
        cols = self.read_number(self.columns, 3, 1, 100)
        gap = self.read_number(self.gap, 0, 0, 2000)
        self.update(grid_layers(self.layers, cols, gap))
        self.fit()

    def shift_layer(self, change):
        destination = self.active + change
        if 0 <= destination < len(self.layers):
            layers = list(self.layers)
            layers[self.active], layers[destination] = layers[destination], layers[self.active]
            self.update(tuple(layers), destination)

    def remove(self):
        if len(self.layers) > 1:
            new_layers = self.layers[:self.active] + self.layers[self.active + 1:]
            self.update(new_layers, min(len(new_layers) - 1, self.active))

    def add(self):
        paths = filedialog.askopenfilenames(parent=self.window, title="添加图层",
                                           filetypes=[("图片", "*.png *.jpg *.jpeg *.webp *.bmp *.gif *.tif *.tiff *.avif"), ("全部", "*.*")])
        if not paths:
            return
        self.add_paths(paths)

    def add_paths(self, paths, point=None):
        self.position.configure(text=f"正在添加 {len(paths)} 张图片…")
        self.submit(lambda: load_layers(paths), lambda result, error: self.loaded_more(result, error, point))

    def loaded_more(self, result, error, point=None):
        if not self.frame.winfo_exists():
            return
        if error:
            messagebox.showerror("无法添加图层", str(error), parent=self.window)
            return
        loaded, failed = result
        if loaded:
            self.sources += tuple(layer.path for layer in loaded)
            if point is None:
                _, y, xmax, _ = bounds(self.layers)
                x = xmax + 8
            else:
                x, y = round(point[0] - loaded[0].width / 2), round(point[1] - loaded[0].height / 2)
            appended = tuple(replace(layer, x=layer.x + x, y=layer.y + y) for layer in grid_layers(loaded, 1, 4))
            self.update(self.layers + appended, len(self.layers))
            self.fit()
        if failed:
            messagebox.showwarning("部分图片无法打开", "\n".join(failed[:8]), parent=self.window)

    def choose_color(self):
        color = colorchooser.askcolor(self.color, title="画笔颜色", parent=self.window)[1]
        if color:
            self.color = color
            self.color_button.configure(text=f"颜色  {color}")
            current = self.selected_mark() if self.mode == "text" else None
            if current:
                i,mark = current
                layer = self.layers[self.active]
                marks = list(layer.strokes)
                marks[i] = replace(mark,color=color)
                self.update(self.replace_active(replace(layer,strokes=tuple(marks))))

    def fit(self):
        if self.fit_job is not None:
            self.window.after_cancel(self.fit_job)
            self.fit_job = None
        if not self.frame.winfo_exists():
            return
        x0, y0, x1, y1 = bounds(self.layers)
        w, h = self.canvas.winfo_width(), self.canvas.winfo_height()
        if w < 40 or h < 40:
            return
        self.auto_fit = True
        self.zoom = max(0.001, min(8, (w - 30) / (x1 - x0), (h - 30) / (y1 - y0)))
        self.zoom_percent.set(self.zoom_label())
        self.origin = ((w - (x0 + x1) * self.zoom) / 2, (h - (y0 + y1) * self.zoom) / 2)
        self.schedule_render()

    def nudge_view(self, dx, dy):
        """Shift the picture so it keeps its place after the canvas changed size.

        Collapsing the materials column widens the canvas; the automatic re-fit
        recentres the picture, which reads as a sideways jump even when it is not
        zoomed at all. Translating by half the size difference undoes exactly that.
        """
        if not dx and not dy:
            return
        self.origin = (self.origin[0] + dx, self.origin[1] + dy)
        self.schedule_render()

    def world(self, x, y):
        return (x - self.origin[0]) / self.zoom, (y - self.origin[1]) / self.zoom

    def surface(self, x, y):
        return self.origin[0] + x * self.zoom, self.origin[1] + y * self.zoom

    def wheel(self, event):
        step = 1 + self.read_number(self.zoom_step, 16, 1, 200)/100
        self.zoom_at(self.zoom * (step if event.delta > 0 else 1/step), event.x, event.y)

    def pan_start(self, event):
        self.auto_fit = False
        self.pan_anchor = event.x - self.origin[0], event.y - self.origin[1]

    def pan_motion(self, event):
        self.origin = event.x - self.pan_anchor[0], event.y - self.pan_anchor[1]
        self.schedule_render()

    def pressed(self, event):
        self.canvas.focus_set()
        point = self.world(event.x, event.y)
        x, y = point
        if self.mode == "cutout":
            layer = self.layers[self.active]
            left, top, right, bottom = layer.box
            if left <= x < right and top <= y < bottom and (layer.subject is not None or self.mask_action == "erase"):
                self.cancel_detection()
                if self.drag is None:
                    motion._hold_precise_timer()
                self.drag = {"start": point, "before": self.layers, "points": [self.mask_point(layer, point)],
                             "width": self.read_number(self.mask_brush, 24, 1, 500),
                             "opacity": 0 if self.mask_action == "erase" else 255,
                             "subject": layer.subject or SubjectMask(layer.crop, Image.new("L", (1, 1), 255))}
                self.mask_pointer = event.x, event.y
                self.schedule_render()
            return
        if self.mode == "crop":
            # Cropping is a mode of its own: the box is drawn and adjusted here,
            # and only the confirm button actually trims the layer.
            layer = self.layers[self.active]
            self.select_layer(self.active, True)
            self.crop_drag = self.crop_target(point)
            if self.crop_drag["mode"] == "new":
                self.crop_rect = self.refresh_crop(point, point, "new", layer)
            self.update_crop_controls()
            self.schedule_render()
            return
        order = list(reversed(range(len(self.layers))))
        if self.mode in ("paint", "mosaic", "text"):
            order.remove(self.active)
            order.insert(0, self.active)
        if self.mode == "move":
            handle = self.resize_target(point)
            if handle:
                # Grabbing an edge resizes the picture; grabbing its middle moves it.
                layer = self.layers[self.active]
                self.drag = {"start": point, "before": self.layers, "current": point,
                             "resize": handle, "points": [self.layer_point(layer, point)]}
                self.canvas.configure(cursor=HANDLE_CURSORS.get(handle, CURSOR_MOVE))
                self.schedule_render()
                return
        if self.mode == "text":
            self.hover_text(event)
            target = self.text_target(point)
            if target:
                index, mark_index, handle = target
                self.select_layer(index, True)
                self.text_selected = index, mark_index
                mark = self.layers[index].strokes[mark_index]
                self.text_size.set(mark.size)
                self.text_face = mark.face
                # A press on the body may still become a drag; a press that never
                # moves opens the text sheet on release, which is what the I-beam
                # cursor over the box promises.
                self.drag = {"before": self.layers, "start": point, "mark": mark_index,
                             "handle": handle, "screen": (event.x, event.y), "moved": False}
                self.schedule_render()
                return
        for index in order:
            layer = self.layers[index]
            left, top, right, bottom = layer.box
            if left <= x < right and top <= y < bottom:
                self.select_layer(index, True)
                if self.mode == "text":
                    self.edit_text(layer, self.layer_point(layer, point), None)
                    self.hover_text(event)
                    return
                self.drag = {"start": point, "before": self.layers, "current": point,
                             "points": [self.layer_point(layer, point)]}
                if self.mode == "mosaic":
                    block = self.read_number(self.block_size, 12, 2, 150)
                    self.drag["block"] = block
                    self.drag["width"] = self.read_number(self.brush, 24, 1, 500)
                    cached = self.cached_composite(layer)
                    if cached is None:
                        cached = layer.source if not layer.strokes else layer_image(
                            replace(layer, masks=(), subject=None), (0, 0, *layer.source.size))
                    self.drag["base"] = cached
                    self.drag["cells"] = cached.reduce(block)
                self.schedule_render()
                break

    def resize_target(self, point):
        """Which grip of the active layer the pointer is over, if any."""
        if self.mode != "move" or self.drag:
            return None
        layer = self.layers[self.active]
        tolerance = max(6.0, 9 / max(.05, self.zoom))
        for key, (x, y) in self.handles(layer.box).items():
            if abs(point[0] - x) <= tolerance and abs(point[1] - y) <= tolerance:
                return key
        return None

    def resize_layer(self, layer, handle, point, free=False):
        """Scale the layer so the dragged edge follows the pointer, anchored opposite.

        Shift stretches the picture instead of scaling it, which is the only way to
        make it wider without also making it taller.
        """
        if self.snap_grid.get():
            step = max(1, self.read_number(self.spacing, 32, 2, 1024))
            point = (round(point[0] / step) * step, round(point[1] / step) * step)
        left, top, right, bottom = layer.box
        base_width = max(1, layer.crop[2] - layer.crop[0])
        base_height = max(1, layer.crop[3] - layer.crop[1])
        # The dragged edge moves; the opposite edge is the anchor.
        anchor_x = right if "w" in handle else left if "e" in handle else None
        anchor_y = bottom if "n" in handle else top if "s" in handle else None
        if free:
            scale = layer.scale
            scale_y = layer.height_scale
            if anchor_x is not None:
                scale = abs(point[0] - anchor_x) / base_width
            if anchor_y is not None:
                scale_y = abs(point[1] - anchor_y) / base_height
            scale = min(16.0, max(.03, scale))
            scale_y = min(16.0, max(.03, scale_y))
        else:
            # Scaling an already stretched picture keeps the stretch it has, so the
            # ratio is measured against what is on screen rather than the source.
            current_width = max(1, layer.width)
            current_height = max(1, layer.height)
            if anchor_x is not None and anchor_y is not None:
                spread_x = abs(point[0] - anchor_x) / current_width
                spread_y = abs(point[1] - anchor_y) / current_height
                factor = (spread_x + spread_y) / 2
            elif anchor_x is not None:
                factor = abs(point[0] - anchor_x) / current_width
            else:
                factor = abs(point[1] - anchor_y) / current_height
            factor = min(16.0, max(.03, factor))
            scale = min(16.0, max(.03, layer.scale * factor))
            scale_y = (min(16.0, max(.03, layer.height_scale * factor))
                       if layer.stretched else None)
        width = max(1, round(base_width * scale))
        height = max(1, round(base_height * (scale if scale_y is None else scale_y)))
        x = anchor_x - width if "w" in handle else left
        y = anchor_y - height if "n" in handle else top
        return replace(layer, x=round(x), y=round(y), scale=scale, scale_y=scale_y)

    @staticmethod
    def handles(box):
        l,t,r,b = box
        return {key:(x,y) for key,x,y in (("nw",l,t),("n",(l+r)/2,t),("ne",r,t),("e",r,(t+b)/2),
                                          ("se",r,b),("s",(l+r)/2,b),("sw",l,b),("w",l,(t+b)/2))}

    def text_hit(self,index,where):
        layer = self.layers[index]
        x,y = where
        for i in reversed(range(len(layer.strokes))):
            mark = layer.strokes[i]
            if not isinstance(mark,TextMark):
                continue
            l, t, r, b = text_box(mark)
            tolerance = 6 / self.zoom
            cx, cy, cr, cb = layer.crop
            if not (cx-tolerance <= x <= cr+tolerance and cy-tolerance <= y <= cb+tolerance):
                continue
            if not (l-tolerance <= x <= r+tolerance and t-tolerance <= y <= b+tolerance):
                continue
            # Leave a draggable interior even when the box is small on screen.
            tx, ty = min(tolerance, (r-l)/4), min(tolerance, (b-t)/4)
            horizontal = "w" if abs(x-l) <= tx else "e" if abs(x-r) <= tx else ""
            vertical = "n" if abs(y-t) <= ty else "s" if abs(y-b) <= ty else ""
            if (l <= x <= r or horizontal) and (t <= y <= b or vertical):
                return i, vertical + horizontal or "move"

    def text_target(self, point):
        order = [self.active, *(i for i in reversed(range(len(self.layers))) if i != self.active)]
        for index in order:
            layer = self.layers[index]
            where = point[0]-layer.x+layer.crop[0], point[1]-layer.y+layer.crop[1]
            hit = self.text_hit(index, where)
            if hit:
                return index, *hit

    def hover(self, event):
        """Put the right cursor under the pointer before a press happens.

        Without this the canvas kept the four-way move arrow over the grips, so the
        cursor never told the truth about what a drag would do.
        """
        if self.drag or self.crop_drag:
            return
        if self.mode == "cutout":
            self.mask_pointer = event.x, event.y
            self.draw_mask_cursor()
            return
        if self.mode == "move":
            point = self.world(event.x, event.y)
            handle = self.resize_target(point)
            cursor = HANDLE_CURSORS.get(handle, CURSOR_MOVE) if handle else CURSOR_MOVE
            if str(self.canvas.cget("cursor")) != cursor:
                self.canvas.configure(cursor=cursor)
            return
        if self.mode == "crop":
            target = self.crop_target(self.world(event.x, event.y))
            cursor = HANDLE_CURSORS.get(target.get("handle"), CURSOR_MOVE if target["mode"] == "move" else CURSOR_DRAW)
            if str(self.canvas.cget("cursor")) != cursor:
                self.canvas.configure(cursor=cursor)
            return
        self.hover_text(event)

    def hover_text(self, event):
        """Keep the pointer honest: I-beam means a click edits, handles mean resize."""
        if self.mode != "text" or self.drag:
            return
        point = self.world(event.x, event.y)
        target = self.text_target(point)
        cursor = HANDLE_CURSORS.get(target[2], CURSOR_TEXT) if target else ""
        if str(self.canvas.cget("cursor")) != cursor:
            self.canvas.configure(cursor=cursor)
        box = None
        hint = None
        if target:
            index, mark_index, handle = target
            layer = self.layers[index]
            mark = layer.strokes[mark_index]
            left, top, right, bottom = text_box(mark)
            box = (*self.surface(layer.x + left - layer.crop[0], layer.y + top - layer.crop[1]),
                   *self.surface(layer.x + right - layer.crop[0], layer.y + bottom - layer.crop[1]))
            if handle == "move":
                hint = "单击修改文字 · 拖动移动位置 · 双击也可修改"
            else:
                hint = "拖动控制点调整文字框 · 单击文字修改内容"
        if (box, hint) != (self.hover_box, self.hint):
            self.hover_box, self.hint = box, hint
            self.draw_hover()
            self.update_position()

    def draw_crop(self, c, width, height):
        """Dim everything outside the pending crop and show its handles."""
        l, t, r, b = self.crop_rect
        x0, y0 = self.surface(l, t)
        x1, y1 = self.surface(r, b)
        x0, x1 = (max(0, min(width, x)) for x in (x0, x1))
        y0, y1 = (max(0, min(height, y)) for y in (y0, y1))
        shade = "#000000"
        for box in ((0, 0, width, y0), (0, y1, width, height),
                    (0, y0, x0, y1), (x1, y0, width, y1)):
            if box[2] > box[0] and box[3] > box[1]:
                c.create_rectangle(*box, fill=shade, outline="", stipple="gray50", tags="crop")
        kind = self.crop_shape.get()
        if kind == "圆角矩形":
            round_shape(c, x0, y0, x1, y1, min(x1 - x0, y1 - y0) / 6,
                        outline="white", fill="", width=2, tags="crop")
        elif kind in ("圆形", "椭圆"):
            c.create_oval(x0, y0, x1, y1, outline="white", width=2, tags="crop")
        else:
            c.create_rectangle(x0, y0, x1, y1, outline="white", width=2, tags="crop")
        if kind in ("矩形", "正方形"):
            for fraction in (1 / 3, 2 / 3):
                x, y = x0 + (x1 - x0) * fraction, y0 + (y1 - y0) * fraction
                c.create_line(x, y0, x, y1, fill="white", dash=(3, 5), tags="crop")
                c.create_line(x0, y, x1, y, fill="white", dash=(3, 5), tags="crop")
        for x, y in self.handles((*self.surface(l, t), *self.surface(r, b))).values():
            c.create_rectangle(x - 4, y - 4, x + 4, y + 4, fill="white", outline="#111111",
                               tags="crop")

    def draw_hover(self):
        """A single lightweight canvas item; never forces a full repaint."""
        c = self.canvas
        c.delete("hoverbox")
        if not self.hover_box or self.drag or self.mode == "crop":
            return
        l, t, r, b = self.hover_box
        c.create_rectangle(l - 1, t - 1, r + 1, b + 1, outline=self.p["accent"], dash=(3, 3),
                           width=1, tags="hoverbox")

    def report_size(self, layer):
        """Show the size under the pointer while a grip is being dragged."""
        percent = layer.scale * 100
        detail = f"{layer.width} × {layer.height}    {percent:.0f}%"
        if layer.stretched:
            detail += f"  (横向 {layer.scale:.0%} · 纵向 {layer.height_scale:.0%})"
        self.position.configure(text=f"{detail}    拖角缩放 · 按住 Shift 自由拉伸")

    def update_position(self):
        x0, y0, x1, y1 = bounds(self.layers)
        action = self.hint or {
            "move": "拖动图层 · 拖动空白处平移画面",
            "crop": ("拖动四边或四角微调 · 拖动框内移动 · 点“确定裁剪”完成"
                     if self.crop_rect else "拖动框选裁剪区域 · 人物抠图可去掉背景"),
            "cutout": "擦除背景或恢复原图像素 · Ctrl+Z 撤销 · 棋盘格表示透明",
            "paint": "在图层上绘制",
            "mosaic": "拖动画笔打马赛克",
            "text": "单击空白处添加文字 · 单击文字修改内容 · 拖动移动 · 边框控制点调整大小",
        }[self.mode]
        self.position.configure(text=f"{x1-x0} × {y1-y0}    {self.zoom:.0%}    {action}  ·  滚轮缩放  ·  右键拖动平移")

    def selected_mark(self):
        if self.text_selected and self.text_selected[0] == self.active:
            i = self.text_selected[1]
            marks = self.layers[self.active].strokes
            if i < len(marks) and isinstance(marks[i],TextMark):
                return i,marks[i]

    def apply_text_size(self,_=None):
        current = self.selected_mark()
        if current and self.mode == "text" and not self.drag:
            i,mark = current
            size = self.read_number(self.text_size,mark.size,1,1000)
            self.text_size.set(size)
            if size != mark.size:
                layer = self.layers[self.active]
                marks = list(layer.strokes)
                marks[i] = replace(mark,size=size)
                self.update(self.replace_active(replace(layer,strokes=tuple(marks))))

    def double_click(self,event):
        if self.mode != "text":
            return self.pressed(event)
        layer = self.layers[self.active]
        x,y = self.world(event.x,event.y)
        hit = self.text_hit(self.active,(x-layer.x+layer.crop[0],y-layer.y+layer.crop[1]))
        if hit and hit[1] == "move":
            self.cancel_drag()
            self.edit_text(layer,None,hit[0])
        return "break"

    def edit_text(self, layer, point, mark_index):
        old = layer.strokes[mark_index] if mark_index is not None else None
        result = messagebox.sheet("编辑文字" if old else "添加文字", "输入文字后可拖动文本框，双击修改内容。",
                                  parent=self.window, initial=old.text if old else "", face=old.face if old else self.text_face,
                                  size=old.size if old else self.read_number(self.text_size,40,1,1000))
        if result is None:
            return
        text,size,face = result
        marks = list(layer.strokes)
        if text.strip():
            mark = TextMark(old.point if old else point,text,size,old.color if old else self.color,face,old.box if old else ())
            self.text_size.set(size)
            self.text_face = face
            if old:
                marks[mark_index] = mark
            else:
                mark_index = len(marks)
                marks.append(mark)
            self.text_selected = self.active,mark_index
        elif old:
            del marks[mark_index]
            self.text_selected = None
        self.update(self.replace_active(replace(layer, strokes=tuple(marks))))

    def transform_text(self,first,point):
        i = self.drag["mark"]
        mark = first.strokes[i]
        l,t,r,b = text_box(mark)
        dx,dy = round(point[0]-self.drag["start"][0]),round(point[1]-self.drag["start"][1])
        handle = self.drag["handle"]
        if dx == 0 and dy == 0:
            self.layers = self.drag["before"]
            return
        if handle == "move":
            xmin,ymin,xmax,ymax = first.crop
            changed = replace(mark,point=(min(xmax-4,max(xmin+4-(r-l),l+dx)),
                                          min(ymax-4,max(ymin+4-(b-t),t+dy))))
        else:
            if "w" in handle: l = min(r-10,l+dx)
            if "e" in handle: r = max(l+10,r+dx)
            if "n" in handle: t = min(b-10,t+dy)
            if "s" in handle: b = max(t+10,b+dy)
            changed = replace(mark,point=(l,t),box=(r-l,b-t))
        marks = list(first.strokes)
        marks[i] = changed
        self.layers = self.replace_active(replace(first,strokes=tuple(marks)))
    def layer_point(self, layer, point):
        x = round(min(layer.width - 1, max(0, point[0] - layer.x)))
        y = round(min(layer.height - 1, max(0, point[1] - layer.y)))
        return layer.crop[0] + x, layer.crop[1] + y

    def snap_axis(self, position, dimension, others):
        grid = self.read_number(self.spacing, 32, 2, 1024)
        if self.snap_grid.get():
            position = round(position / grid) * grid
        if self.snap_edges.get():
            snaps = [edge - offset for pair in others for edge in pair for offset in (0, dimension)]
            if snaps:
                nearest = min(snaps, key=lambda coord: abs(coord - position))
                if abs(nearest - position) * self.zoom <= 8:
                    position = nearest
        return round(position)

    def motion(self, event):
        if self.mode == "crop" and self.crop_drag:
            point = self.world(event.x, event.y)
            drag = self.crop_drag
            self.crop_rect = self.refresh_crop(drag["start"], point, drag["mode"],
                                               self.layers[self.active], drag.get("rect"),
                                               drag.get("handle"))
            self.update_crop_controls()
            self.schedule_render()
            return
        if not self.drag:
            if self.mode == "move":
                handle = self.resize_target(self.world(event.x, event.y))
                cursor = HANDLE_CURSORS.get(handle, CURSOR_MOVE) if handle else CURSOR_MOVE
                if str(self.canvas.cget("cursor")) != cursor:
                    self.canvas.configure(cursor=cursor)
            return
        screen = self.drag.get("screen")
        if screen and not self.drag.get("moved"):
            if abs(event.x - screen[0]) + abs(event.y - screen[1]) > 3:
                self.drag["moved"] = True
        point = self.world(event.x, event.y)
        self.drag["current"] = point
        first = self.drag["before"][self.active]
        if self.mode == "text":
            self.transform_text(first,point)
        elif self.mode == "move" and self.drag.get("resize"):
            # Shift = free stretch; missing state (synthetic events) means no Shift.
            free = bool(getattr(event, "state", 0) & 0x0001)
            resized = self.resize_layer(first, self.drag["resize"], point, free=free)
            self.layers = self.replace_active(resized)
            self.report_size(resized)
        elif self.mode == "move":
            start = self.drag["start"]
            others = [layer for i, layer in enumerate(self.layers) if i != self.active]
            x = self.snap_axis(first.x + point[0] - start[0], first.width,
                               [(layer.x, layer.x + layer.width) for layer in others])
            y = self.snap_axis(first.y + point[1] - start[1], first.height,
                               [(layer.y, layer.y + layer.height) for layer in others])
            self.layers = self.replace_active(replace(first, x=x, y=y))
        elif self.mode in ("paint", "mosaic", "cutout"):
            if self.mode == "cutout":
                self.mask_pointer = event.x, event.y
                point = self.mask_point(first, point)
            else:
                point = self.layer_point(first, point)
            if point != self.drag["points"][-1]:
                self.drag["points"].append(point)
        self.schedule_render()

    def replace_active(self, layer):
        return self.layers[:self.active] + (layer,) + self.layers[self.active + 1:]

    def crop_box(self):
        """The crop rectangle, independent of any in-progress drag."""
        return self.crop_rect or (0, 0, 0, 0)

    # -- interactive crop --------------------------------------------------
    def aspect_crop(self):
        if self.crop_shape.get() in ("正方形", "圆形"):
            return 1
        return CROP_RATIOS[self.crop_ratio.get()]

    def crop_target(self, point):
        """What a press at ``point`` starts: a new box, a move, or a handle drag."""
        rect = self.crop_rect
        tolerance = 8 / max(.05, self.zoom)
        if rect:
            l, t, r, b = rect
            x, y = point
            dx, horizontal = min((abs(x - l), "w"), (abs(x - r), "e"))
            dy, vertical = min((abs(y - t), "n"), (abs(y - b), "s"))
            horizontal = horizontal if dx <= tolerance and t - tolerance <= y <= b + tolerance else ""
            vertical = vertical if dy <= tolerance and l - tolerance <= x <= r + tolerance else ""
            handle = vertical + horizontal
            if handle:
                return {"mode": "resize", "handle": handle, "rect": rect, "start": point}
            if l < x < r and t < y < b:
                return {"mode": "move", "rect": rect, "start": point}
        return {"mode": "new", "start": point}

    def refresh_crop(self, start, point, kind, layer, rect=None, handle=None):
        """Clamp the crop to the layer and keep the selected aspect ratio."""
        left, top, right, bottom = layer.box
        ratio = self.aspect_crop()
        if kind == "move" and rect:
            dx = max(left - rect[0], min(right - rect[2], point[0] - start[0]))
            dy = max(top - rect[1], min(bottom - rect[3], point[1] - start[1]))
            return rect[0] + dx, rect[1] + dy, rect[2] + dx, rect[3] + dy
        if kind == "resize" and rect:
            l, t, r, b = rect
            x = max(left, min(right, (l if "w" in handle else r) + point[0] - start[0]))
            y = max(top, min(bottom, (t if "n" in handle else b) + point[1] - start[1]))
            if ratio:
                horizontal = "w" in handle or "e" in handle
                vertical = "n" in handle or "s" in handle
                anchor_x = r if "w" in handle else l
                anchor_y = b if "n" in handle else t
                sign_x = -1 if "w" in handle else 1
                sign_y = -1 if "n" in handle else 1
                room_x = anchor_x - left if sign_x < 0 else right - anchor_x
                room_y = anchor_y - top if sign_y < 0 else bottom - anchor_y
                if horizontal and vertical:
                    span = min(max(0, sign_x * (x - anchor_x)), max(0, sign_y * (y - anchor_y)) * ratio,
                               room_x, room_y * ratio)
                    xx, yy = anchor_x + sign_x * span, anchor_y + sign_y * span / ratio
                    proposal = min(anchor_x, xx), min(anchor_y, yy), max(anchor_x, xx), max(anchor_y, yy)
                elif horizontal:
                    center = (t + b) / 2
                    span = min(max(0, sign_x * (x - anchor_x)), room_x,
                               2 * ratio * min(center - top, bottom - center))
                    xx, half = anchor_x + sign_x * span, span / ratio / 2
                    proposal = min(anchor_x, xx), center - half, max(anchor_x, xx), center + half
                else:
                    center = (l + r) / 2
                    span = min(max(0, sign_y * (y - anchor_y)), room_y,
                               2 / ratio * min(center - left, right - center))
                    yy, half = anchor_y + sign_y * span, span * ratio / 2
                    proposal = center - half, min(anchor_y, yy), center + half, max(anchor_y, yy)
                return proposal if self.valid_crop(layer, proposal) else rect
            if "w" in handle:
                l = x
            if "e" in handle:
                r = x
            if "n" in handle:
                t = y
            if "s" in handle:
                b = y
            l, r = sorted((l, r))
            t, b = sorted((t, b))
            proposal = l, t, r, b
            return proposal if self.valid_crop(layer, proposal) else rect
        x0, y0 = start
        x1, y1 = point
        x0, x1 = (max(left, min(right, x)) for x in (x0, x1))
        y0, y1 = (max(top, min(bottom, y)) for y in (y0, y1))
        if ratio:
            span = min(abs(x1 - x0), abs(y1 - y0) * ratio)
            x1 = x0 + math.copysign(span, x1 - x0)
            y1 = y0 + math.copysign(span / ratio, y1 - y0)
        return min(x0, x1), min(y0, y1), max(x0, x1), max(y0, y1)

    def retune_crop(self, create=False):
        """Keep an existing rectangle valid when the shape changes."""
        ratio = self.aspect_crop()
        if self.crop_rect is None and create:
            self.crop_rect = self.layers[self.active].box
        if self.crop_rect and ratio:
            l, t, r, b = self.crop_rect
            span = min(r - l, (b - t) * ratio)
            half_w, half_h = span / 2, span / ratio / 2
            cx, cy = (l + r) / 2, (t + b) / 2
            self.crop_rect = cx - half_w, cy - half_h, cx + half_w, cy + half_h
        self.update_crop_controls()
        self.schedule_render()

    @staticmethod
    def valid_crop(layer, rect):
        if rect is None:
            return False
        l, t, r, b = crop_in_source(layer, rect)
        return r > l and b > t

    def update_crop_controls(self):
        layer = self.layers[self.active]
        ready = self.valid_crop(layer, self.crop_rect)
        for button in (self.crop_apply, self.crop_cancel):
            if button is not None and button.winfo_exists():
                button.state(["!disabled"] if (ready or button is self.crop_cancel) else ["disabled"])
        if self.crop_hint is not None and self.crop_hint.winfo_exists():
            value = ""
            if ready:
                l, t, r, b = crop_in_source(layer, self.crop_rect)
                w, h = max(1, round((r - l) * layer.scale)), max(1, round((b - t) * layer.height_scale))
                value = f"{w} × {h} px"
            self.crop_hint.configure(text=value)

    def apply_crop(self):
        """Commit the rectangle the user has been adjusting."""
        layer = self.layers[self.active]
        if not self.valid_crop(layer, self.crop_rect):
            return
        crop = crop_in_source(layer, self.crop_rect)
        x0, y0, _, _ = crop_on_canvas(layer, crop)
        shape = self.crop_shape.get()
        masks = layer.masks if shape in ("矩形", "正方形") else layer.masks + ((shape, crop),)
        self.crop_rect = None
        self.crop_drag = None
        self.update(self.replace_active(replace(layer, crop=crop, x=round(x0), y=round(y0), masks=masks)),
                    before=self.layers)
        self.update_crop_controls()
        self.hover_box = None
        self.hint = None
        self.schedule_render()

    def clear_crop(self):
        self.crop_rect = None
        self.crop_drag = None
        self.update_crop_controls()
        self.schedule_render()

    def preview_pixel_crop(self, layer, box):
        self.crop_shape.set("矩形")
        self.crop_ratio.set("自由")
        self.crop_rect = crop_on_canvas(layer, box)
        self.update_crop_controls()
        self.schedule_render()

    def trim_pixels(self):
        layer = self.layers[self.active]
        left, top, right, bottom = layer.crop
        l, t, r, b = crop_in_source(layer, self.crop_rect) if self.crop_rect else layer.crop

        def preview(values):
            dl, dt, dr, db = values
            if min(values) < 0 or dl + dr >= right - left or dt + db >= bottom - top:
                raise ValueError("四边应为非负整数，且需保留至少一个像素。")
            self.preview_pixel_crop(layer, (left + dl, top + dt, right - dr, bottom - db))

        fields = (("左侧", l - left), ("上侧", t - top), ("右侧", right - r), ("下侧", bottom - b))
        self.pixel_dialog("四边精裁", "填写当前图层各边要裁去的源图像素数。", fields, "预览裁剪", preview)

    def start_cutout(self):
        self.mask_overlay.set(False)
        self.choose_mask_action("erase")
        self.mask_status.set("")
        self.set_mode("cutout")
        if self.layers[self.active].subject is None:
            self.detect_person()

    def choose_mask_action(self, action):
        self.mask_action = action
        if self.mode == "cutout":
            for key, button in self.mask_buttons.items():
                button.configure(style="Accent.TButton" if key == action else "Tool.TButton")

    def cancel_detection(self):
        if self.person_request is not None:
            self.person_request = None
            self.mask_status.set("")

    def detect_person(self):
        if self.mode != "cutout" or self.person_request is not None:
            return
        layer = self.layers[self.active]
        self.person_request = token = object()
        self.mask_status.set("正在识别人物轮廓…")

        def done(alpha, error):
            if not self.frame.winfo_exists() or self.person_request is not token:
                return
            self.cancel_detection()
            if self.layers[self.active] is not layer:
                return
            if error:
                self.mask_status.set("识别失败，可手动擦除")
                messagebox.showerror("人物抠图失败", str(error), parent=self.window)
            elif alpha is None:
                self.mask_status.set("未识别到人物，可手动擦除")
            else:
                self.backdrop.set("透明")
                self.update(self.replace_active(replace(layer, subject=SubjectMask(layer.crop, alpha))))

        unmasked = replace(layer, subject=None)
        self.submit(lambda: person_mask(layer_image(unmasked)), done)

    @staticmethod
    def mask_point(layer, point):
        return (math.floor(layer.crop[0] + (point[0] - layer.x) / layer.scale),
                math.floor(layer.crop[1] + (point[1] - layer.y) / layer.height_scale))

    def live_subject(self):
        stroke = MaskStroke(tuple(self.drag["points"]), self.drag["width"], self.drag["opacity"])
        subject = self.drag["subject"]
        return replace(subject, strokes=subject.strokes + (stroke,))

    def hide_mask_cursor(self, _event):
        self.mask_pointer = None
        self.canvas.delete("mask-cursor")

    def draw_mask_cursor(self):
        c = self.canvas
        c.delete("mask-cursor")
        if self.mode != "cutout" or self.mask_pointer is None:
            return
        layer = self.layers[self.active]
        x, y = self.mask_pointer
        radius = self.read_number(self.mask_brush, 24, 1, 500) * self.zoom / 2
        rx, ry = max(2, radius * layer.scale), max(2, radius * layer.height_scale)
        color = self.p["accent"] if self.mask_action == "restore" else "#e53e55"
        c.create_oval(x - rx, y - ry, x + rx, y + ry, width=2, outline=color, tags="mask-cursor")

    def resize_pixels(self):
        layer = self.layers[self.active]

        def resize(values):
            width, height = values
            if not (0 < width <= 32768 and 0 < height <= 32768 and width * height <= 80_000_000):
                raise ValueError("宽高需在 1 至 32768 像素之间，且总像素不超过 8000 万。")
            if (width, height) == (layer.width, layer.height):
                return
            left, top, right, bottom = layer.crop
            sx, sy = width / (right - left), height / (bottom - top)
            self.clear_crop()
            self.update(self.replace_active(replace(layer, scale=sx, scale_y=sy)))
            self.fit()

        self.pixel_dialog("图层像素尺寸", "输入导出时的图层宽高。沿用原比例可避免拉伸。",
                          (("宽", layer.width), ("高", layer.height)), "应用尺寸", resize)

    def pixel_dialog(self, title, hint, fields, action, apply):
        dialog = tk.Toplevel(self.window)
        dialog.title(title)
        dialog.transient(self.window)
        dialog.resizable(False, False)
        dialog.after_idle(lambda: window_style(dialog, self.p))
        panel = RoundedPanel(dialog, self.p, inset=16)
        panel.pack(fill="both", expand=True)
        form = panel.body
        ttk.Label(form, text=title, font=(FONT, 13, "bold")).pack(anchor="w")
        ttk.Label(form, text=hint, style="Muted.TLabel").pack(anchor="w", pady=(4, 10))
        entries = []
        for label, value in fields:
            row = ttk.Frame(form)
            row.pack(fill="x", pady=2)
            ttk.Label(row, text=label, width=7).pack(side="left")
            var = tk.StringVar(dialog, str(value))
            field = ttk.Entry(row, textvariable=var, width=8)
            field.pack(side="left", padx=5)
            ttk.Label(row, text="px", style="Muted.TLabel").pack(side="left")
            entries.append((field, var))
        error = ttk.Label(form, style="Muted.TLabel", wraplength=310)
        error.pack(anchor="w", pady=3)

        def confirm(_=None):
            try:
                values = tuple(int(var.get()) for _, var in entries)
            except ValueError:
                error.configure(text="请输入整数像素值。")
                return "break"
            try:
                apply(values)
            except ValueError as exc:
                error.configure(text=str(exc))
            else:
                dialog.destroy()
            return "break"

        buttons = ttk.Frame(form)
        buttons.pack(fill="x", pady=(6, 0))
        ttk.Button(buttons, text=action, style="Accent.TButton", command=confirm).pack(side="right")
        ttk.Button(buttons, text="取消", command=dialog.destroy).pack(side="right", padx=6)
        dialog.bind("<Return>", confirm)
        dialog.bind("<Escape>", lambda _: (dialog.destroy(), "break")[1])
        dialog.wait_visibility()
        dialog.grab_set()
        entries[0][0].focus_set()
        entries[0][0].selection_range(0, "end")

    def released(self, event):
        if self.mode == "crop" and self.crop_drag:
            # The gesture only sizes the box; commit happens on the confirm button.
            self.motion(event)
            self.crop_drag = None
            if not self.valid_crop(self.layers[self.active], self.crop_rect):
                self.crop_rect = None
            self.update_crop_controls()
            self.schedule_render()
            return
        if not self.drag:
            return
        # A press on a text box that never turns into a drag is a click: it opens
        # the text sheet, which is exactly what the I-beam cursor over the box means.
        click = (self.mode == "text" and self.drag.get("handle") == "move"
                 and not self.drag.get("moved"))
        mark_index = self.drag.get("mark")
        if self.world(event.x, event.y) != self.drag["start"] or self.mode != "move":
            self.motion(event)
        layer = self.layers[self.active]
        updated = self.layers
        if self.mode == "mosaic":
            mark = Mosaic(tuple(self.drag["points"]), self.drag["width"], self.drag["block"])
            edited = replace(layer, strokes=layer.strokes + (mark,))
            base = self.drag["base"]
            if base is layer.source:
                base = base.copy()
            apply_mosaic(base,mark)
            self.composite = layer.source,edited.strokes,base
            updated = self.replace_active(edited)
        elif self.mode == "paint":
            width = self.read_number(self.brush, 24, 1, 500)
            stroke = Stroke(tuple(self.drag["points"]), self.color, width)
            updated = self.replace_active(replace(layer, strokes=layer.strokes + (stroke,)))
        elif self.mode == "cutout":
            self.backdrop.set("透明")
            updated = self.replace_active(replace(layer, subject=self.live_subject()))
            motion._release_precise_timer()
        before = self.drag["before"]
        resized = self.drag.get("resize")
        self.drag = None
        if self.mode == "move":
            self.canvas.configure(cursor=CURSOR_MOVE)
        if resized:
            self.update_position()
        self.update(updated, before=before)
        if click:
            self.edit_text(self.layers[self.active], None, mark_index)
            return
        self.hover_text(event)
        self.schedule_render()

    def cached_composite(self, layer):
        if self.composite and self.composite[0] is layer.source and self.composite[1] is layer.strokes:
            return self.composite[2]
        return None

    def mask_preview(self, live, layer, crop, size, base_photo, show_removed):
        view = crop, size, show_removed
        if live.get("view") != view:
            live["view"] = view
            live["count"] = 0
            display = live["display"] = tk.PhotoImage(master=self.canvas, width=size[0], height=size[1])
            display.tk.call(str(display), "copy", str(base_photo))
            unmasked = layer_image(replace(layer, subject=None), crop, self.cached_composite(layer))
            live["original"] = unmasked.resize(size, Image.Resampling.BILINEAR)
            live["matte"] = subject_alpha(live["subject"], crop).resize(size, Image.Resampling.BILINEAR)
        count, points = live["count"], live["points"]
        if count == len(points):
            return live["display"]
        live["count"] = len(points)
        source_size = crop[2] - crop[0], crop[3] - crop[1]
        sx, sy = size[0] / source_size[0], size[1] / source_size[1]
        localized = [(x - crop[0], y - crop[1]) for x, y in points]
        l, t, r, b = dirty = stroke_region(localized[max(0, count - 1):], live["width"], source_size)
        if r <= l or b <= t:
            return live["display"]
        box = math.floor(l * sx), math.floor(t * sy), math.ceil(r * sx), math.ceil(b * sy)
        target_size = box[2] - box[0], box[3] - box[1]
        # Keep the last committed matte and RGB tile. Only the newly touched rectangle
        # needs a new brush raster and upload to Tk.
        coverage = stroke_coverage(localized, live["width"], dirty).resize(target_size, Image.Resampling.BILINEAR)
        mask = live["matte"].crop(box)
        mask.paste(live["opacity"], (0, 0, *target_size), coverage)
        patch = live["original"].crop(box)
        apply_subject_alpha(patch, mask, show_removed)
        display = live["display"]
        stamp = ImageTk.PhotoImage(patch, master=self.canvas)
        display.tk.call(str(display), "copy", str(stamp), "-to", *box[:2], "-compositingrule", "set")
        live["patch_box"] = box
        return display

    def mosaic_preview(self, live, layer, crop, size, base_photo):
        # Only copy the changed brush rectangle across the Python/Tk boundary.
        if live.get("view") != (crop,size):
            live["view"] = crop,size
            live["count"] = 0
            live["display"] = tk.PhotoImage(master=self.canvas,width=size[0],height=size[1])
            live["display"].tk.call(str(live["display"]),"copy",str(base_photo))
            live["buffer"] = layer_image(layer,crop,live["base"]).resize(size,Image.Resampling.LANCZOS,reducing_gap=2)
        count = live["count"]
        points = live["points"]
        if count == len(points):
            return live["display"]
        sx,sy = size[0]/(crop[2]-crop[0]),size[1]/(crop[3]-crop[1])
        span = [((x-crop[0])*sx,(y-crop[1])*sy) for x,y in points[max(0,count-1):]]
        live["count"] = len(points)
        width = max(1,round(live["width"]*sx))
        box = stroke_region(span,width,size)
        l,t,r,b = box
        if l < r and t < b:
            patch = live["buffer"].crop(box)
            block = live["block"]
            affine = (1/(sx*block),0,(crop[0]+l/sx)/block,0,1/(sy*block),(crop[1]+t/sy)/block)
            color = live["cells"].transform(patch.size,Image.Transform.AFFINE,affine,Image.Resampling.NEAREST)
            color.putalpha(patch.getchannel("A"))
            mask = Image.new("L",patch.size)
            draw_stroke(ImageDraw.Draw(mask),[(x-l,y-t) for x,y in span],width,255)
            patch.paste(color,(0,0),mask)
            live["buffer"].paste(patch,(l,t))
            stamp = ImageTk.PhotoImage(patch,master=self.canvas)
            live["display"].tk.call(str(live["display"]),"copy",str(stamp),"-to",l,t,"-compositingrule","set")
        return live["display"]

    def schedule_render(self):
        if self.render_job is None:
            delay = 8 if self.mode == "cutout" and self.drag else 16
            self.render_job = self.window.after(delay, self.render)

    def draw_text_tile(self, canvas, mark, layer, crop, x, y):
        """Overlay one text mark on top of an already drawn layer."""
        source, spell = self.text_tile(mark)
        left, top = self.surface(layer.x - layer.crop[0], layer.y - layer.crop[1])
        tile_left = max(crop[0], spell[0])
        tile_top = max(crop[1], spell[1])
        tile_right = min(crop[2], spell[2])
        tile_bottom = min(crop[3], spell[3])
        if tile_right <= tile_left or tile_bottom <= tile_top:
            return
        slice_ = source.crop((tile_left - spell[0], tile_top - spell[1],
                              tile_right - spell[0], tile_bottom - spell[1]))
        size = (max(1, round((tile_right - tile_left) * self.zoom)),
                max(1, round((tile_bottom - tile_top) * self.zoom)))
        if slice_.size != size:
            slice_ = slice_.resize(size, Image.Resampling.BILINEAR)
        photo = ImageTk.PhotoImage(slice_, master=canvas)
        self.images.append(photo)
        canvas.create_image(round(left + tile_left * self.zoom), round(top + tile_top * self.zoom),
                            image=photo, anchor="nw")

    def text_tile(self, mark):
        """The mark rendered on transparent pixels, cached until its content changes."""
        key = (mark.text, mark.size, mark.face, mark.color, mark.box, mark.point)
        cached = self.text_tiles.get(key)
        if cached is not None:
            return cached
        left, top, right, bottom = text_box(mark)
        width, height = max(1, right - left), max(1, bottom - top)
        pixels = Image.new("RGBA", (width, height))
        draw_text(pixels, mark, (left, top))
        result = (pixels, (left, top, right, bottom))
        if len(self.text_tiles) > 12:
            self.text_tiles.clear()
        self.text_tiles[key] = result
        return result

    def draw_grid(self, c, w, h):
        # Canvas lines, not a bitmap: Tk uploads a mixed-alpha RGBA photo at
        # roughly 45 ns/px (20 ms for one screen), while these lines cost ~1 ms.
        spacing = self.read_number(self.spacing, 32, 2, 1024) * self.zoom
        if spacing < 11:
            return
        p = self.p
        x = self.origin[0] % spacing
        while x < w:
            c.create_line(x, 0, x, h, fill=p["grid"], stipple="gray50")
            x += spacing
        y = self.origin[1] % spacing
        while y < h:
            c.create_line(0, y, w, y, fill=p["grid"], stipple="gray50")
            y += spacing

    def draw_transparency(self, width, height):
        p = self.p
        key = width, height, p["theme"]
        if self.checker is None or self.checker[0] != key:
            base = p["preview"]
            contrast = blend(base, p["text"], .13)
            cell = 14
            tile = Image.new("RGB", (2 * cell, 2 * cell), base)
            tile.paste(contrast, (cell, 0, 2 * cell, cell))
            tile.paste(contrast, (0, cell, cell, 2 * cell))
            strip = Image.new("RGB", (width, 2 * cell))
            for x in range(0, width, 2 * cell):
                strip.paste(tile, (x, 0))
            bitmap = Image.new("RGB", (width, height))
            for y in range(0, height, 2 * cell):
                bitmap.paste(strip, (0, y))
            self.checker = key, ImageTk.PhotoImage(bitmap, master=self.canvas)
        self.canvas.create_image(0, 0, image=self.checker[1], anchor="nw", tags="transparency")

    def render(self):
        self.render_job = None
        c, p = self.canvas, self.p
        c.delete("all")
        self.images.clear()
        w, h = c.winfo_width(), c.winfo_height()
        color = self.backdrop.get()
        x0, y0, x1, y1 = bounds(self.layers)
        cutout_view = self.mode == "cutout"
        show_checker = cutout_view or (color == "透明" and any(layer.subject is not None for layer in self.layers))
        if show_checker and w > 1 and h > 1:
            self.draw_transparency(w, h)
        elif color != "透明":
            c.create_rectangle(*self.surface(x0, y0), *self.surface(x1, y1),
                               fill="#fff" if color == "白色" else "#000", outline=p["line"])
        # Bilinear while the pointer is down: it is far cheaper than LANCZOS and
        # indistinguishable at the moment an object is being dragged.
        quality = Image.Resampling.BILINEAR if self.drag and not cutout_view else Image.Resampling.LANCZOS
        # While a text mark is being moved or resized, only that mark changes:
        # the layer is rendered without it (and stays cached) and the mark is
        # overlaid as its own small tile, which a drag can simply reposition.
        moving = self.drag.get("mark") if self.mode == "text" and self.drag else None
        new_cache = {}
        for index, layer in enumerate(self.layers):
            x, y = self.surface(layer.x, layer.y)
            visible = (
                max(0, math.floor(-x / self.zoom)), max(0, math.floor(-y / self.zoom)),
                min(layer.width, math.ceil((w - x) / self.zoom)),
                min(layer.height, math.ceil((h - y) / self.zoom)),
            )
            l, t, r, b = visible
            if r <= l or b <= t:
                continue
            # `visible` is in display units; the source crop shrinks or grows with
            # the layer's scale, so a resized layer samples its own pixels.
            factor = max(.01, layer.scale)
            factor_y = max(.01, layer.height_scale)
            crop = (layer.crop[0] + round(l / factor), layer.crop[1] + round(t / factor_y),
                    layer.crop[0] + round(r / factor), layer.crop[1] + round(b / factor_y))
            size = (max(1, round((r - l) * self.zoom)), max(1, round((b - t) * self.zoom)))
            live = self.drag if self.mode == "mosaic" and self.drag and layer is self.layers[self.active] else None
            editing_mask = cutout_view and index == self.active
            split = index == self.active and moving is not None and moving < len(layer.strokes) and layer.subject is None
            shown = layer
            if split:
                shown = replace(layer, strokes=layer.strokes[:moving] + layer.strokes[moving + 1:])
            show_removed = editing_mask and self.mask_overlay.get()
            key = (id(layer.source),crop,size,shown.strokes,layer.masks,shown.subject,show_removed,quality,
                   round(factor, 4), round(factor_y, 4))
            photo = self.cache.get(key)
            if photo is None:
                pixels = layer_image(shown, crop, self.cached_composite(layer), show_removed=show_removed).resize(
                    size, quality, reducing_gap=2)
                photo = ImageTk.PhotoImage(pixels,master=c)
            new_cache[key] = photo
            if live:
                photo = self.mosaic_preview(live,layer,crop,size,photo)
            if editing_mask and self.drag:
                photo = self.mask_preview(self.drag, layer, crop, size, photo, show_removed)
            self.images.append(photo)
            c.create_image(round(x + l * self.zoom), round(y + t * self.zoom), image=photo, anchor="nw")
            if split:
                self.draw_text_tile(c, layer.strokes[moving], layer, crop, x, y)
        self.cache = new_cache
        if self.grid.get() and not (show_checker or (self.mode == "crop" and self.crop_rect)):
            self.draw_grid(c, w, h)
        layer = self.layers[self.active]
        l, t, r, b = layer.box
        c.create_rectangle(*self.surface(l, t), *self.surface(r, b), outline=p["accent"], width=2)
        if self.mode == "move":
            # Small grips so the edges read as draggable, in every mode that moves
            # the picture: they are the only affordance for resizing a layer.
            for hx, hy in self.handles((l, t, r, b)).values():
                sx, sy = self.surface(hx, hy)
                c.create_rectangle(sx - 3, sy - 3, sx + 3, sy + 3,
                                   fill=p["panel"], outline=p["accent"], width=1)
        current = self.selected_mark() if self.mode == "text" else None
        if current:
            box = text_box(current[1])
            def project(x,y):
                return self.surface(x-layer.crop[0]+layer.x,y-layer.crop[1]+layer.y)
            c.create_rectangle(*project(*box[:2]),*project(*box[2:]),outline=p["accent"],dash=(5,2),width=2)
            for pt in self.handles(box).values():
                x,y = project(*pt)
                c.create_rectangle(x-4,y-4,x+4,y+4,fill=p["panel"],outline=p["accent"])
        if self.crop_rect and self.mode == "crop":
            self.draw_crop(c, w, h)
        elif self.drag and self.mode == "paint":
            points = [self.surface(layer.x + x - layer.crop[0], layer.y + y - layer.crop[1])
                      for x, y in self.drag["points"]]
            width = max(1, self.read_number(self.brush, 24, 1, 500) * self.zoom)
            if len(points) > 1:
                c.create_line(*[coordinate for point in points for coordinate in point], width=width,
                              fill=self.color, capstyle="round", joinstyle="round")
            else:
                x, y = points[0]
                c.create_oval(x - width / 2, y - width / 2, x + width / 2, y + width / 2,
                              fill=self.color, outline="")
        self.update_position()
        self.draw_hover()
        if cutout_view:
            self.draw_mask_cursor()
        if self.drop_count and w > 90 and h > 72:
            round_shape(c, 4, 4, w - 4, h - 4, 14, fill="", outline=p["accent"], width=3)
            round_shape(c, w / 2 - 93, h - 55, w / 2 + 93, h - 17, 12,
                        fill=p["accent"], outline="")
            c.create_text(w / 2, h - 36, text=f"松开添加 {self.drop_count} 张图片",
                          fill=p["ink"], font=(FONT, 10, "bold"))

    def export(self):
        if self.exporting or self.person_request is not None:
            return
        filetypes = [("PNG", "*.png"), ("WebP", "*.webp")]
        if self.backdrop.get() != "透明" or not any(layer.subject is not None for layer in self.layers):
            filetypes.insert(1, ("JPEG", "*.jpg"))
        target = filedialog.asksaveasfilename(parent=self.window, title="导出编辑结果", defaultextension=".png",
                                             initialdir=str(self.layers[0].path.parent),
                                             initialfile=self.layers[0].path.stem + "_编辑.png",
                                             filetypes=filetypes)
        if not target:
            return
        if any(normalized(target) == normalized(source) for source in self.sources):
            messagebox.showerror("请选择另一个文件名", "编辑结果必须另存为新文件。", parent=self.window)
            return
        self.exporting = True
        self.export_button.configure(state="disabled", text="正在导出…")
        layers, keep = self.layers, self.keep_metadata.get()
        copy_caption = self.copy_caption.get() and not self.caption_option.instate(["disabled"])
        background = {"透明": (0, 0, 0, 0), "白色": "white", "黑色": "black"}[self.backdrop.get()]
        self.submit(lambda: export_image(layers, target, background, keep, copy_caption),
                    lambda _, error: self.exported(target, error, layers))

    def exported(self, target, error, layers):
        self.exporting = False
        if not self.frame.winfo_exists():
            return
        self.export_button.configure(state="normal", text="导出图片")
        if error:
            messagebox.showerror("导出失败", str(error), parent=self.window)
        else:
            self.saved_layers = layers
            self.on_export(target)
            self.position.configure(text=f"已导出  {target}")

    def can_close(self):
        if self.exporting:
            return False
        return self.layers is self.saved_layers or messagebox.askyesno(
            "离开编辑", "还有未导出的修改，确定放弃这些修改？", default="no", parent=self.window)

    def close(self):
        self.cancel_drag()
        if self.render_job is not None:
            self.window.after_cancel(self.render_job)
        if self.fit_job is not None:
            self.window.after_cancel(self.fit_job)
        self.frame.destroy()


def load_layers(paths):
    layers, errors = [], []
    for path in paths:
        try:
            layers.append(load_layer(path))
        except (OSError, ValueError, Image.DecompressionBombError) as error:
            errors.append(f"{Path(path).name}：{error}")
    return tuple(layers), errors
