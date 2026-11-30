"""File operations used by the library's multi-image actions."""

import os
import re
from pathlib import Path
from string import Formatter
from uuid import uuid4

from PIL import Image, ImageOps, ImageSequence

from library import IMAGE_EXTENSIONS, atomic_output, normalized


STRIPPABLE = IMAGE_EXTENSIONS - {".ico"}
_INVALID = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
_RESERVED = re.compile(r"(?:CON|PRN|AUX|NUL|COM[1-9¹²³]|LPT[1-9¹²³]|CONIN\$|CONOUT\$)(?:\.|$)", re.I)


def template_paths(paths, template):
    parts = list(Formatter().parse(template.strip()))
    for _, key, spec, conversion in parts:
        if key is not None and (key not in ("stem", "n", "folder") or conversion or
                                (spec and (key != "n" or not re.fullmatch(r"0?[1-9]\d?d", spec)))):
            raise ValueError("模板支持 {stem}、{folder}、{n} 和 {n:03d}")
    for index, path in enumerate(paths, 1):
        name = template.format(stem=path.stem, n=index, folder=path.parent.name).strip()
        filename = name + path.suffix
        if (not name or name in (".", "..") or name.endswith(".") or _INVALID.search(name)
                or _RESERVED.match(filename) or len(filename.encode("utf-16-le")) > 510):
            raise ValueError(f"模板生成了无效文件名：{filename}")
        yield path, path.with_name(filename)


def _move(source, target):
    if os.name == "nt":
        source.rename(target)
    else:
        os.link(source, target)
        try:
            source.unlink()
        except OSError:
            target.unlink()
            raise


def plan_rename(paths, template):
    """Validate and build the complete move map (images + companion captions) for all paths."""
    images = dict(template_paths(paths, template))
    all_moves = dict(images)
    source_keys = {normalized(path) for path in images}
    captions = {}
    for source, target in images.items():
        caption = source.with_suffix(".txt")
        next_caption = target.with_suffix(".txt")
        if caption.is_file() and str(caption) != str(next_caption):
            if caption in captions and captions[caption] != next_caption:
                raise ValueError(f"所选图片共用一个标签文件：{caption.name}")
            if any(sibling.is_file() and normalized(sibling) not in source_keys
                   for ext in IMAGE_EXTENSIONS if (sibling := caption.with_suffix(ext)) != source):
                raise ValueError(f"还有未选中的图片共用标签文件：{caption.name}")
            captions[caption] = next_caption
        elif not caption.is_file() and normalized(caption) != normalized(next_caption) and next_caption.is_file():
            raise ValueError(f"新名称已有同名标签文件：{next_caption.name}")
    all_moves.update(captions)
    targets = set()
    sources = {normalized(path) for path in all_moves}
    for source, target in all_moves.items():
        if not source.is_file():
            raise FileNotFoundError(source)
        key = normalized(target)
        if key in targets or (os.path.lexists(target) and key not in sources):
            raise FileExistsError(f"目标文件已存在或名称重复：{target.name}")
        targets.add(key)
    return images, all_moves


def rename_images(paths, template):
    images, all_moves = plan_rename(paths, template)
    pending = {source: target for source, target in all_moves.items() if str(source) != str(target)}
    staged, placed = {}, []
    try:
        for source in pending:
            temporary = source.with_name(f".studio-rename-{uuid4().hex}.tmp")
            _move(source, temporary)
            staged[source] = temporary
        for source, target in pending.items():
            _move(staged[source], target)
            placed.append(source)
    except OSError as error:
        failures = []
        for source in reversed(placed):
            try:
                _move(pending[source], staged[source])
            except OSError:
                failures.append(str(pending[source]))
        for source, temporary in staged.items():
            if temporary.exists():
                try:
                    _move(temporary, source)
                except OSError:
                    failures.append(str(temporary))
        if failures:
            raise OSError(f"重命名中断，以下文件需要核对：{', '.join(failures)}") from error
        raise
    return {source: target for source, target in images.items() if source in pending}


def strip_metadata(path, *, copy=False):
    target = path.with_name(f"{path.stem}_stripped{path.suffix}") if copy else path
    if copy and os.path.lexists(target):
        raise FileExistsError(f"副本已存在：{target.name}")
    stamp = path.stat()
    with Image.open(path) as source:
        image_format = source.format
        animated = getattr(source, "n_frames", 1) > 1
        frames, durations = [], []
        options = {}
        if animated and image_format != "TIFF" and "loop" in source.info:
            options["loop"] = source.info["loop"]
        if animated and image_format == "PNG" and source.info.get("default_image"):
            options["default_image"] = True
        for frame in ImageSequence.Iterator(source):
            frame.load()
            durations.append(frame.info.get("duration", 0))
            clean = ImageOps.exif_transpose(frame)
            if animated and image_format in ("GIF", "PNG", "WEBP", "AVIF"):
                clean = clean.convert("RGBA")
            elif "transparency" in clean.info and image_format == "PNG":
                clean = clean.convert("RGBA")
            elif image_format == "GIF":
                clean = clean.convert("RGBA")
            clean.info.clear()
            frames.append(clean)
        if animated:
            options.update(save_all=True, append_images=frames[1:])
            if image_format != "TIFF":
                options["duration"] = durations[1:] if options.get("default_image") else durations
            if image_format == "GIF":
                options["disposal"] = 2
        if image_format == "WEBP":
            options["lossless"] = True
        elif image_format in ("JPEG", "AVIF"):
            options["quality"] = 95
    with atomic_output(target, overwrite=not copy) as temporary:
        frames[0].save(temporary, format=image_format, **options)
        current = path.stat()
        if (stamp.st_mtime_ns, stamp.st_size, stamp.st_ctime_ns) != (
                current.st_mtime_ns, current.st_size, current.st_ctime_ns):
            raise OSError(f"文件在操作期间发生变化：{path.name}")
    return target
