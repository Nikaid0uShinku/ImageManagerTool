from functools import lru_cache
import math
import os
from pathlib import Path
import winreg

from PIL import Image, ImageDraw, ImageFont


@lru_cache(maxsize=1)
def font_choices():
    directory = Path(os.environ.get("WINDIR", "C:/Windows"))/"Fonts"
    common = {"宋体":"simsun.ttc", "微软雅黑":"msyh.ttc", "黑体":"simhei.ttf", "楷体":"simkai.ttf",
              "仿宋":"simfang.ttf", "Arial":"arial.ttf", "Times New Roman":"times.ttf"}
    choices = {k:str(directory/v) for k,v in common.items() if (directory/v).is_file()}
    for name in ("DejaVuSans", "DejaVuSerif", "DejaVuSansMono"):
        choices[name+"（内置）"] = str(Path(__file__).with_name("fonts")/(name+".ttf"))
    for hive, folder in ((winreg.HKEY_LOCAL_MACHINE,directory),
                         (winreg.HKEY_CURRENT_USER,Path(os.environ.get("LOCALAPPDATA",""))/"Microsoft/Windows/Fonts")):
        try:
            with winreg.OpenKey(hive,r"SOFTWARE\Microsoft\Windows NT\CurrentVersion\Fonts") as key:
                for i in range(winreg.QueryInfoKey(key)[1]):
                    label, filename, _ = winreg.EnumValue(key,i)
                    if isinstance(filename,str):
                        path = folder/filename
                        if path.suffix.lower() in (".ttf",".ttc",".otf") and path.is_file():
                            choices.setdefault(label.split(" (")[0],str(path))
        except OSError:
            pass
    return choices


def default_face():
    choices = font_choices()
    return choices.get("宋体", next(iter(choices.values())))


@lru_cache(maxsize=96)
def text_font(size, face=""):
    path = face or default_face()
    return ImageFont.truetype(path,size)


@lru_cache(maxsize=160)
def layout_text(text,size,face,width):
    font = text_font(size,face)
    lines = []
    for line in text.split("\n"):
        while width and line and font.getlength(line) > width:
            low, high = 1,len(line)
            while low < high:
                n = (low+high+1)//2
                if font.getlength(line[:n]) <= width:
                    low = n
                else:
                    high = n-1
            n = line.rfind(" ",0,low+1)
            n = n+1 if n > 0 else low
            lines.append(line[:n].rstrip())
            line = line[n:]
        lines.append(line)
    wrapped = "\n".join(lines)
    bbox = ImageDraw.Draw(Image.new("L",(1,1))).multiline_textbbox((0,0), wrapped, font=font)
    return wrapped,bbox


def text_box(mark):
    _,(l,t,r,b) = layout_text(mark.text,mark.size,mark.face, max(1,mark.box[0]-6) if mark.box else 0)
    w,h = mark.box or (max(12,r-l+6),max(12,b-t+6))
    x,y = mark.point
    return x,y,x+w,y+h


def text_ink_box(mark):
    left, top, right, bottom = text_box(mark)
    width, height = right - left, bottom - top
    _, (l, t, r, b) = layout_text(mark.text, mark.size, mark.face, max(1, width - 6) if mark.box else 0)
    ink_width = max(1, min(width - 3, r - l))
    ink_height = max(1, min(height - 3, b - t))
    x = {"left": 3, "center": (width - ink_width) // 2, "right": max(3, width - ink_width - 3)}[mark.align]
    return x, 3, x + ink_width, 3 + ink_height


@lru_cache(maxsize=24)
def text_bitmap(text, size, color, face, box, align, clip_size):
    wrapped, (l, t, _, _) = layout_text(text, size, face, max(1, box[0] - 6) if box else 0)
    tile = Image.new("RGBA", clip_size)
    ImageDraw.Draw(tile).multiline_text((-l, -t), wrapped, font=text_font(size, face), fill=color, align=align)
    return tile


def draw_text(image, mark, origin):
    left, top, right, bottom = text_box(mark)
    l, t, r, b = text_ink_box(mark)
    tile = text_bitmap(mark.text, mark.size, mark.color, mark.face, mark.box, mark.align, (r - l, b - t))
    x, y = left + l, top + t
    if mark.angle:
        center_x, center_y = (left + right) / 2, (top + bottom) / 2
        dx, dy = x + tile.width / 2 - center_x, y + tile.height / 2 - center_y
        radians = math.radians(mark.angle)
        sine, cosine = math.sin(radians), math.cos(radians)
        tile = tile.rotate(-mark.angle, resample=Image.Resampling.BICUBIC, expand=True)
        x = center_x + dx * cosine - dy * sine - tile.width / 2
        y = center_y + dx * sine + dy * cosine - tile.height / 2
    x, y = round(x - origin[0]), round(y - origin[1])
    clip = max(0, -x), max(0, -y), min(tile.width, image.width - x), min(tile.height, image.height - y)
    if clip[2] > clip[0] and clip[3] > clip[1]:
        if clip != (0, 0, tile.width, tile.height):
            tile = tile.crop(clip)
        image.alpha_composite(tile, (max(0, x), max(0, y)))
