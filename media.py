"""Media classification, video posters and incremental GIF decoding."""

import ctypes
from functools import lru_cache
from pathlib import Path

from PIL import Image, ImageDraw


VIDEO_EXTENSIONS = {".mp4", ".m4v", ".mov", ".avi", ".wmv", ".mpg", ".mpeg", ".mkv", ".webm"}
AUDIO_EXTENSIONS = {".mp3", ".wav", ".m4a", ".aac", ".wma", ".flac", ".ogg", ".opus"}


def media_kind(path):
    suffix = Path(path).suffix.lower()
    if suffix in VIDEO_EXTENSIONS:
        return "video"
    if suffix in AUDIO_EXTENSIONS:
        return "audio"
    return "gif" if suffix == ".gif" else "image"


def native_file(name):
    root = Path(__file__).resolve().parent
    direct = root / name
    return direct if direct.is_file() else root / ".build" / name


@lru_cache(maxsize=1)
def native_poster():
    try:
        function = ctypes.WinDLL(str(native_file("FrameChrome.dll"))).media_poster
    except (OSError, AttributeError):
        return None
    pointer = ctypes.POINTER(ctypes.c_int)
    function.argtypes = (ctypes.c_wchar_p, ctypes.c_int, ctypes.c_int, ctypes.c_void_p,
                         ctypes.c_uint, pointer, pointer)
    function.restype = ctypes.c_int
    return function


def movie_poster(path, box):
    function = native_poster()
    if function is not None:
        w, h = (max(16, min(1280, dim)) for dim in box)
        data = ctypes.create_string_buffer(w * h * 4)
        actual_w, actual_h = ctypes.c_int(), ctypes.c_int()
        if function(str(path), w, h, data, len(data), ctypes.byref(actual_w), ctypes.byref(actual_h)):
            size = actual_w.value, actual_h.value
            return Image.frombytes("RGB", size, data[:size[0] * size[1] * 4], "raw", "BGRX")
    # ComfyUI often saves a first frame with the same stem as the video.
    poster = path.with_suffix(".png")
    try:
        with Image.open(poster) as image:
            image.thumbnail(box, Image.Resampling.LANCZOS)
            return image.convert("RGB")
    except OSError:
        return None


def media_preview(path, box):
    path = Path(path)
    video = media_kind(path) == "video"
    if video:
        poster = movie_poster(path, box)
        if poster is not None:
            return poster
    w, h = max(1, box[0]), max(1, box[1])
    image = Image.new("RGB", (w, h), "#202d46" if video else "#273044")
    draw = ImageDraw.Draw(image)
    x, y = w / 2, h / 2 - h * .08
    radius = max(4, min(w, h) * .17)
    if video:
        draw.ellipse((x - radius, y - radius, x + radius, y + radius), fill="#476797")
        draw.polygon(((x - radius * .23, y - radius * .47), (x - radius * .23, y + radius * .47),
                      (x + radius * .52, y)), fill="#e1ecff")
    else:
        for index, strength in enumerate((.33, .68, 1, .64, .38)):
            cx = x + (index - 2) * radius * .38
            draw.rounded_rectangle((cx - radius * .105, y - radius * strength, cx + radius * .105,
                                    y + radius * strength), radius=max(1, radius * .10), fill="#b8d2ff")
    return image


class GifPlayback:
    def __init__(self, path):
        self.path = path
        self.image = None
        self.index = 0
        self.pending = False
        self.job = None

    def frame(self, box):
        if self.image is None:
            self.image = Image.open(self.path)
        try:
            self.image.seek(self.index)
        except EOFError:
            self.index = 0
            self.image.seek(0)
        delay = max(20, self.image.info.get("duration", 100) or 100)
        pixels = self.image.convert("RGBA")
        pixels.thumbnail(box, Image.Resampling.BILINEAR)
        self.index += 1
        return pixels, delay

    def close(self):
        if self.image is not None:
            self.image.close()
            self.image = None
