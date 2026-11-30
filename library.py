import errno
import ctypes
import json
import os
import re
import shutil
import stat
import tempfile
import time
from contextlib import contextmanager
from dataclasses import asdict, dataclass, is_dataclass
from functools import lru_cache
from pathlib import Path

from PIL import Image, ImageOps
from media import AUDIO_EXTENSIONS, VIDEO_EXTENSIONS, media_kind, media_preview

IMAGE_EXTENSIONS = {
    ".png", ".jpg", ".jpeg", ".webp", ".bmp", ".gif", ".tif", ".tiff",
    ".avif", ".ico", ".jfif", ".apng", ".jpe",
}
MEDIA_EXTENSIONS = IMAGE_EXTENSIONS | VIDEO_EXTENSIONS | AUDIO_EXTENSIONS


@dataclass(frozen=True)
class Photo:
    path: Path
    modified: int
    size: int

    @property
    def kind(self):
        return media_kind(self.path)

    @property
    def is_image(self):
        return self.kind in ("image", "gif")


@dataclass(frozen=True)
class Folder:
    path: Path
    cover: Photo | None
    count: int
    location: str
    modified: int


@dataclass
class Library:
    images: list
    folders: dict
    skipped: list


def normalized(path):
    return os.path.normcase(os.path.abspath(path))


def within(path, parent):
    try:
        return os.path.commonpath([normalized(path), normalized(parent)]) == normalized(parent)
    except ValueError:
        return False


def name_order(value):
    return tuple(int(part) if i % 2 else part for i, part in enumerate(re.split(r"(\d+)", value.casefold())))


FOLDER_SORTS = ("名称 A–Z", "名称 Z–A", "最近修改", "最早修改")
CATEGORY_SORTS = ("手动排序",) + FOLDER_SORTS


@lru_cache(maxsize=8192)
def alphabetic_key(name):
    # Windows' Chinese collation understands pinyin and numbers embedded in names.
    if os.name == "nt":
        mapper = ctypes.windll.kernel32.LCMapStringEx
        flags = 0x400 | 0x1 | 0x8  # LCMAP_SORTKEY, NORM_IGNORECASE, SORT_DIGITSASNUMBERS
        size = mapper("zh-CN", flags, name, -1, None, 0, None, None, 0)
        if size:
            buffer = ctypes.create_string_buffer(size)
            if mapper("zh-CN", flags, name, -1, buffer, size, None, None, 0):
                return buffer.raw
    return name.casefold().encode("utf-8")


def folder_cover_photo(photos, name=None):
    if name:
        wanted = os.path.normcase(name)
        for photo in photos:
            if os.path.normcase(photo.path.name) == wanted:
                return photo
    return photos[0] if photos else None


def group_folders(library, roots, covers=None):
    covers = covers or {}
    grouped = {key: [] for key in library.folders}
    for photo in library.images:
        grouped[normalized(photo.path.parent)].append(photo)
    folders = []
    roots = [Path(path) for path in roots]
    for key, path in library.folders.items():
        photos = grouped[key]
        photos.sort(key=lambda photo: (name_order(photo.path.name), photo.path.name))
        root = max((root for root in roots if within(path, root)), key=lambda item: len(item.parts), default=path)
        relative = os.path.relpath(path, root)
        location = str(root.parent if relative == "." else Path(root.name) / Path(relative).parent)
        try:
            modified = path.stat().st_mtime_ns
        except OSError:
            modified = 0
        folders.append(Folder(path, folder_cover_photo(photos, covers.get(key)), len(photos), location, modified))
    folders.sort(key=lambda folder: (name_order(folder.path.name), str(folder.path).casefold()))
    return folders, grouped


def scan(roots):
    images = []
    folders = {}
    seen = set()
    skipped = []

    def on_error(error):
        location = error.filename
        reason = error.strerror or str(error)
        code = getattr(error, "winerror", None) or error.errno
        skipped.append(f"{location}\n{reason} ({code})" if location else reason)

    for root in roots:
        for folder, children, filenames in os.walk(root, onerror=on_error):
            key = normalized(folder)
            if key in seen:
                children.clear()
                continue
            seen.add(key)
            folders[key] = Path(folder)
            for dirname in children[:]:
                child = Path(folder, dirname)
                try:
                    if child.lstat().st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT:
                        children.remove(dirname)
                except (AttributeError, OSError):
                    if child.is_symlink():
                        children.remove(dirname)
            for filename in filenames:
                path = Path(folder, filename)
                if path.suffix.lower() not in MEDIA_EXTENSIONS:
                    continue
                try:
                    info = path.stat()
                except OSError as exc:
                    on_error(exc)
                else:
                    images.append(Photo(path, info.st_mtime_ns, info.st_size))
    return Library(images, folders, skipped)


def load_preview(path, box):
    if media_kind(path) in ("video", "audio"):
        return media_preview(path, box)
    with Image.open(path) as image:
        return make_preview(image, box)


def make_preview(image, box):
    """Prepare the first frame from a newly opened image owned by the caller."""
    image.draft("RGB", box)
    # Transpose in place so an unrotated original never needs a second full buffer.
    ImageOps.exif_transpose(image, in_place=True)
    image.thumbnail(box, Image.Resampling.LANCZOS, reducing_gap=2)
    return image.convert("RGBA") if image.mode not in ("RGB", "RGBA") else image


@contextmanager
def atomic_output(target, *, overwrite=True):
    """Yield a temporary sibling and publish it on successful exit."""
    target = Path(target)
    with tempfile.NamedTemporaryFile(dir=target.parent, suffix=target.suffix, delete=False) as file:
        temporary = Path(file.name)
    try:
        yield temporary
        if overwrite:
            temporary.replace(target)
        elif os.name == "nt":
            temporary.rename(target)
        else:
            os.link(temporary, target)
    finally:
        temporary.unlink(missing_ok=True)


def _settings_json(value):
    if isinstance(value, Path):
        return str(value)
    if is_dataclass(value) and not isinstance(value, type):
        return asdict(value)
    raise TypeError(f"Object of type {type(value).__name__} is not JSON serializable")


class Settings:
    def __init__(self):
        default = Path(os.environ.get("LOCALAPPDATA") or Path.home()) / "ImageManager"
        self.path = Path(os.environ.get("IMAGE_MANAGER_DATA") or default) / "settings.json"
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            data = {}
        if not isinstance(data, dict):
            data = {}
        roots = data.get("roots")
        self.roots = [item for item in roots if isinstance(item, str)] if isinstance(roots, list) else []
        categories = data.get("categories")
        categories = categories if isinstance(categories, dict) else {}
        self.categories = {name: [str(path) for path in folders]
                           for name, folders in categories.items()
                           if isinstance(folders, list)}
        covers = data.get("covers", {})
        self.covers = {normalized(folder): name for folder, name in covers.items()
                       if isinstance(name, str) and Path(name).name == name} if isinstance(covers, dict) else {}
        self.theme = "light" if data.get("theme") == "light" else "dark"
        skin = data.get("skin")
        self.skin = skin if skin in ("studio", "darkroom", "atelier") else "studio"
        dates = data.get("category_dates")
        dates = dates if isinstance(dates, dict) else {}
        self.category_dates = {name: int(stamp) for name, stamp in dates.items()
                               if name in self.categories and isinstance(stamp, (int, float))}
        self.folder_sort = data.get("folder_sort") if data.get("folder_sort") in FOLDER_SORTS else FOLDER_SORTS[0]
        self.category_sort = data.get("category_sort") if data.get("category_sort") in CATEGORY_SORTS else CATEGORY_SORTS[0]
        width = data.get("category_width", 224)
        self.category_width = min(364, max(210, width)) if type(width) is int else 224
        self.editor_grid = data.get("editor_grid") is True
        self.editor_snap = data.get("editor_snap") is True
        pitch = data.get("editor_grid_size", 32)
        self.editor_grid_size = min(1024, max(2, pitch)) if type(pitch) is int else 32
        comfy_url = data.get("comfy_url")
        self.comfy_url = comfy_url if isinstance(comfy_url, str) and comfy_url.strip() else "http://127.0.0.1:8188"
        endpoint = data.get("hf_endpoint")
        self.hf_endpoint = endpoint if isinstance(endpoint, str) else ""
        tagger = data.get("tagger_config")
        self.tagger_config = tagger if isinstance(tagger, dict) else {}
        profiles = data.get("llm_profiles")
        self.llm_profiles = profiles if isinstance(profiles, (dict, list)) else {}
        xy = data.get("last_xy_spec")
        self.last_xy_spec = xy if isinstance(xy, dict) else None

    def category_timestamp(self, name, folder_dates):
        if name in self.category_dates:
            return self.category_dates[name]
        return max((folder_dates.get(normalized(path), 0) for path in self.categories[name]), default=0)

    def category_names(self, folder_dates):
        names = list(self.categories)
        if self.category_sort == "手动排序":
            return names
        names.sort(key=alphabetic_key, reverse=self.category_sort == "名称 Z–A")
        if self.category_sort in ("最近修改", "最早修改"):
            names.sort(key=lambda name: self.category_timestamp(name, folder_dates),
                       reverse=self.category_sort == "最近修改")
        return names

    def save(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        data = {"covers": self.covers, "roots": self.roots, "categories": self.categories, "theme": self.theme,
                "skin": self.skin,
                "category_dates": self.category_dates, "folder_sort": self.folder_sort, "category_sort": self.category_sort,
                "category_width": self.category_width, "comfy_url": self.comfy_url, "hf_endpoint": self.hf_endpoint,
                "editor_grid": self.editor_grid, "editor_snap": self.editor_snap, "editor_grid_size": self.editor_grid_size,
                "tagger_config": self.tagger_config, "llm_profiles": self.llm_profiles, "last_xy_spec": self.last_xy_spec}
        with atomic_output(self.path) as temp:
            temp.write_text(json.dumps(data, ensure_ascii=False, indent=2, default=_settings_json), encoding="utf-8")


def checked_folder(path, roots):
    path = Path(os.path.abspath(path))
    resolved = path.resolve(strict=True)
    if resolved == Path(resolved.anchor) or not path.is_dir():
        raise ValueError("请选择图库中的文件夹。磁盘和共享盘的根路径无法删除。")
    if not any(within(path, root) and within(resolved, Path(root).resolve()) for root in roots):
        raise ValueError("文件夹已移出图库根目录，请刷新后重试。")
    return path


def recycle_folder(path, roots, expected_identity, owner):
    from ctypes import wintypes

    path = checked_folder(path, roots)
    info = path.lstat()
    if (info.st_dev, info.st_ino) != expected_identity:
        raise OSError("确认期间文件夹已变更，请刷新后重试。")

    class FileOperation(ctypes.Structure):
        _fields_ = [("hwnd", wintypes.HWND), ("wFunc", wintypes.UINT), ("pFrom", wintypes.LPCWSTR),
                    ("pTo", wintypes.LPCWSTR), ("fFlags", wintypes.WORD), ("aborted", wintypes.BOOL),
                    ("mappings", wintypes.HANDLE), ("title", wintypes.LPCWSTR)]

    source = ctypes.create_unicode_buffer(str(path) + "\0")
    operation = FileOperation()
    operation.hwnd = owner
    operation.wFunc = 3  # FO_DELETE
    operation.pFrom = ctypes.cast(source, wintypes.LPCWSTR)
    # Allow undo, suppress the ordinary shell confirmation, retain the permanent-deletion
    # warning and keep unrelated connected items out of the operation.
    operation.fFlags = 0x0040 | 0x0010 | 0x4000 | 0x2000
    shell = ctypes.windll.shell32.SHFileOperationW
    shell.argtypes = [ctypes.POINTER(FileOperation)]
    ole = ctypes.windll.ole32
    initialized = ole.CoInitializeEx(None, 2)
    try:
        result = shell(ctypes.byref(operation))
    finally:
        if initialized in (0, 1):
            ole.CoUninitialize()
    if operation.aborted:
        return False
    if result or path.exists():
        raise OSError(f"Windows 未完成删除（0x{result:04X}）。")
    return True


def retry_sharing(operation, *args):
    for delay in (0.04, 0.08, 0.16, 0.32, 0.64, 1.0):
        try:
            return operation(*args)
        except OSError as exc:
            if getattr(exc, "winerror", None) not in (5, 32, 33):
                raise
            time.sleep(delay)
    return operation(*args)


def move_photo(source, directory):
    source, directory = Path(source), Path(directory)
    if normalized(source.parent) == normalized(directory):
        return source
    number = 0
    while True:
        name = source.name if not number else f"{source.stem} ({number}){source.suffix}"
        dest = directory / name
        try:
            # Windows rename fails if the destination already exists.
            retry_sharing(os.rename, source, dest)
            return dest
        except FileExistsError:
            number += 1
            continue
        except OSError as exc:
            if exc.errno != errno.EXDEV and getattr(exc, "winerror", None) != 17:
                raise
        try:
            with source.open("rb") as reader, dest.open("xb") as writer:
                try:
                    shutil.copyfileobj(reader, writer)
                except OSError:
                    writer.close()
                    dest.unlink(missing_ok=True)
                    raise
        except FileExistsError:
            number += 1
            continue
        try:
            shutil.copystat(source, dest)
            retry_sharing(source.unlink)
        except OSError:
            try:
                dest.unlink()
            except OSError as cleanup:
                raise OSError(f"原图仍在，无法移除目标副本 {dest}：{cleanup}") from cleanup
            raise
        return dest
