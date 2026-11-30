"""Render labeled image comparison grids with Pillow."""

from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from PIL import Image, ImageColor, ImageDraw, ImageOps

from library import atomic_output
from typefaces import font_choices, layout_text, text_font


@dataclass
class XYGridSpec:
    rows: int
    cols: int
    x_axis_name: str
    y_axis_name: str
    x_labels: list[str]
    y_labels: list[str]
    cells: list[list[Path | None]]
    title: str = ""
    cell_width: int = 512
    cell_height: int = 512
    fit_mode: str = "contain"
    padding: int = 16
    bg_color: str = "#111318"
    text_color: str = "#F3F5F8"
    show_cell_coords: bool = True
    font_size: int = 24


@lru_cache(maxsize=1)
def _font_face():
    choices = font_choices()
    for name in ("微软雅黑", "黑体", "DejaVuSans（内置）"):
        if (path := choices.get(name)) and Path(path).is_file():
            return path
    return "DejaVuSans.ttf"


def _label(size, text, font_size, color, margin=0):
    tile = Image.new("RGBA", size)
    if not text or min(size) < 2:
        return tile
    width, height = (max(1, dimension - 2 * margin) for dimension in size)
    face = _font_face()
    font = text_font(font_size, face)
    wrapped, _ = layout_text(str(text).strip(), font_size, face, width)
    lines = wrapped.splitlines()
    draw = ImageDraw.Draw(tile)
    spacing = max(1, font_size // 5)
    max_lines = max(1, (height + spacing) // (font_size + spacing))
    if len(lines) > max_lines:
        lines = lines[:max_lines]
        while lines[-1] and font.getlength(lines[-1] + "…") > width:
            lines[-1] = lines[-1][:-1]
        lines[-1] = lines[-1].rstrip() + "…"
    text = "\n".join(lines)
    left, top, right, bottom = draw.multiline_textbbox((0, 0), text, font=font, spacing=spacing, align="center")
    if right - left <= width and bottom - top <= height:
        draw.multiline_text(((size[0] - right - left) / 2, (size[1] - bottom - top) / 2), text,
                            font=font, spacing=spacing, align="center", fill=color)
    return tile


def _paint_cell(canvas, box, path, fit_mode):
    left, top, right, bottom = box
    size = right - left, bottom - top
    with Image.open(path) as image:
        image.draft("RGB", size)
        ImageOps.exif_transpose(image, in_place=True)
        source = image.convert("RGBA")
    if fit_mode == "cover":
        rendered = ImageOps.fit(source, size, Image.Resampling.LANCZOS)
    else:
        scale = min(size[0] / source.width, size[1] / source.height)
        rendered = source.resize(tuple(max(1, round(n * scale)) for n in source.size), Image.Resampling.LANCZOS,
                                 reducing_gap=2)
    position = left + (size[0] - rendered.width) // 2, top + (size[1] - rendered.height) // 2
    canvas.paste(rendered, position, rendered)


def build_xy_grid(spec: XYGridSpec, preview_max_side: int | None = None) -> Image.Image:
    if min(spec.rows, spec.cols, spec.cell_width, spec.cell_height, spec.font_size) < 1 or spec.padding < 0:
        raise ValueError("行列数、单元格大小及字号须为正数，间距不可为负数")
    if len(spec.cells) != spec.rows or any(len(row) != spec.cols for row in spec.cells):
        raise ValueError("单元格矩阵尺寸必须与 rows 和 cols 一致")
    if len(spec.x_labels) != spec.cols or len(spec.y_labels) != spec.rows:
        raise ValueError("横纵轴标签数量必须与列数和行数一致")
    if spec.fit_mode not in ("contain", "cover"):
        raise ValueError("fit_mode 必须是 contain 或 cover")
    if preview_max_side is not None and preview_max_side < 1:
        raise ValueError("preview_max_side 必须为正数")

    pad, font = spec.padding, spec.font_size
    title_height = font * 3 if spec.title else 0
    x_axis_height = font * 2 if spec.x_axis_name else 0
    y_axis_width = font * 2 if spec.y_axis_name else 0
    y_label_width = max(font * 4, min(font * 8, spec.cell_width // 2))
    x_label_height = font * 3
    grid_left = pad * 2 + y_axis_width + y_label_width
    grid_top = pad * 2 + title_height + x_axis_height + x_label_height
    grid_width = spec.cols * spec.cell_width + (spec.cols - 1) * pad
    grid_height = spec.rows * spec.cell_height + (spec.rows - 1) * pad
    width, height = grid_left + grid_width + pad, grid_top + grid_height + pad
    scale = min(1, preview_max_side / max(width, height)) if preview_max_side is not None else 1

    def scaled(value):
        return round(value * scale)

    canvas = Image.new("RGB", (max(1, scaled(width)), max(1, scaled(height))), spec.bg_color)
    draw = ImageDraw.Draw(canvas)
    foreground = ImageColor.getcolor(spec.text_color, "RGB")
    background = ImageColor.getcolor(spec.bg_color, "RGB")
    matte = tuple(round(a * .93 + b * .07) for a, b in zip(background, foreground))
    border = tuple(round(a * .7 + b * .3) for a, b in zip(background, foreground))

    def label(text, x, y, w, h, size=font, rotate=False):
        left, top, right, bottom = map(scaled, (x, y, x + w, y + h))
        dimensions = right - left, bottom - top
        if min(dimensions) <= 0 or not text:
            return
        tile = _label(dimensions[::-1] if rotate else dimensions, text, max(1, scaled(size)), foreground,
                      margin=min(scaled(3), (min(dimensions) - 1) // 2))
        if rotate:
            tile = tile.transpose(Image.Transpose.ROTATE_90)
        canvas.paste(tile, (left, top), tile)

    label(spec.title, pad, pad, width - 2 * pad, title_height, round(font * 1.4))
    label(spec.x_axis_name, grid_left, pad + title_height, grid_width, x_axis_height)
    label(spec.y_axis_name, pad, grid_top, y_axis_width, grid_height, rotate=True)
    for col, text in enumerate(spec.x_labels):
        x = grid_left + col * (spec.cell_width + pad)
        label(text, x, grid_top - pad - x_label_height, spec.cell_width, x_label_height)

    for row, (row_label, cells) in enumerate(zip(spec.y_labels, spec.cells)):
        y = grid_top + row * (spec.cell_height + pad)
        label(row_label, pad + y_axis_width, y, y_label_width, spec.cell_height)
        for col, path in enumerate(cells):
            x = grid_left + col * (spec.cell_width + pad)
            left, top, right, bottom = map(scaled, (x, y, x + spec.cell_width, y + spec.cell_height))
            if right <= left or bottom <= top:
                continue
            coords = f"R{row + 1}C{col + 1}"
            draw.rectangle((left, top, right - 1, bottom - 1), fill=matte, outline=border)
            if path is None:
                label(f"{coords} 空", x, y, spec.cell_width, spec.cell_height, min(font, spec.cell_height // 2))
                continue
            _paint_cell(canvas, (left, top, right, bottom), path, spec.fit_mode)
            if spec.show_cell_coords:
                badge_width, badge_height = min(spec.cell_width, font * 4), min(spec.cell_height, font * 2)
                draw.rectangle((left, top, max(left, scaled(x + badge_width) - 1),
                                max(top, scaled(y + badge_height) - 1)), fill=background)
                label(coords, x, y, badge_width, badge_height, max(1, font * 2 // 3))
    return canvas


def export_xy_grid(spec: XYGridSpec, target_path: Path, quality: int = 95) -> Path:
    target = Path(target_path)
    image_format = {".png": "PNG", ".jpg": "JPEG", ".jpeg": "JPEG", ".webp": "WEBP"}.get(target.suffix.lower())
    if image_format is None:
        raise ValueError("请使用 .png、.jpg、.jpeg 或 .webp 扩展名")
    options = {"quality": quality} if image_format != "PNG" else {}
    with build_xy_grid(spec) as image, atomic_output(target) as temporary:
        image.save(temporary, image_format, **options)
    return target


def auto_fill_cells(paths: list[Path], rows: int, cols: int, order: str = "row") -> list[list[Path | None]]:
    if rows < 1 or cols < 1 or order not in ("row", "column", "col"):
        raise ValueError("请指定正数行列数，以及 row 或 column 填充顺序")
    cells = [[None] * cols for _ in range(rows)]
    for index, path in enumerate(paths[:rows * cols]):
        if order == "row":
            row, col = divmod(index, cols)
        else:
            col, row = divmod(index, rows)
        cells[row][col] = Path(path)
    return cells
