"""Decode on workers and create/cache QPixmaps only on the GUI thread."""

from collections import OrderedDict
from hashlib import sha256
from pathlib import Path
from threading import Lock
from time import time

from PIL import Image
from PySide6.QtCore import QObject, QRunnable, QThreadPool, Qt, Signal
from PySide6.QtGui import QImage, QPixmap

from library import atomic_output, load_preview, normalized
from media import media_kind


def pixels(image):
    image = image.convert("RGBA")
    return QImage(image.tobytes(), image.width, image.height, image.width * 4,
                  QImage.Format.Format_RGBA8888).copy()


def raw_pixels(image):
    image = image.convert("RGBA")
    return image.tobytes(), image.width, image.height


class WorkerSignals(QObject):
    done = Signal(object, object)
    progress = Signal(object)


class Worker(QRunnable):
    def __init__(self, work):
        super().__init__()
        self.work = work
        self.signals = WorkerSignals()

    def run(self):
        try:
            result = self.work(self.signals.progress.emit)
        except Exception as error:
            self.signals.done.emit(None, error)
        else:
            self.signals.done.emit(result, None)


class Jobs(QObject):
    def __init__(self, parent=None, threads=4):
        super().__init__(parent)
        self.pool = QThreadPool(self)
        self.pool.setMaxThreadCount(threads)
        self.active = set()

    def run(self, work, callback, progress=None, priority=0):
        worker = Worker(work)
        self.active.add(worker)

        def finished(result, error):
            self.active.discard(worker)
            callback(result, error)

        worker.signals.done.connect(finished, Qt.ConnectionType.QueuedConnection)
        if progress:
            worker.signals.progress.connect(progress, Qt.ConnectionType.QueuedConnection)
        self.pool.start(worker, priority)


class DiskThumbnails:
    def __init__(self, directory, limit=512 * 1024 * 1024):
        self.directory = Path(directory)
        self.limit = limit
        self.written = 0
        self.lock = Lock()

    def decode(self, path, size):
        if max(size) > 768 or media_kind(path) not in ("image", "gif"):
            return raw_pixels(load_preview(path, size))
        stat = path.stat()
        key = ("v1", normalized(path), stat.st_mtime_ns, stat.st_size, stat.st_ctime_ns, tuple(size))
        digest = sha256(repr(key).encode("utf-8")).hexdigest()
        destination = self.directory / digest[:2] / (digest + ".png")
        try:
            with Image.open(destination) as image:
                result = raw_pixels(image)
            if time() - destination.stat().st_mtime > 86400:
                destination.touch()
            return result
        except (OSError, ValueError):
            pass
        image = load_preview(path, size)
        try:
            current = path.stat()
            if (current.st_mtime_ns, current.st_size, current.st_ctime_ns) == (stat.st_mtime_ns, stat.st_size, stat.st_ctime_ns):
                destination.parent.mkdir(parents=True, exist_ok=True)
                with atomic_output(destination) as temporary:
                    image.save(temporary, format="PNG", compress_level=2)
                self.prune()
        except OSError:
            pass
        return raw_pixels(image)

    def prune(self):
        if not self.lock.acquire(blocking=False):
            return
        try:
            self.written += 1
            if (self.written - 1) % 128:
                return
            files = []
            for path in self.directory.glob("[0-9a-f][0-9a-f]/*.png"):
                if len(path.stem) != 64:
                    continue
                try:
                    stat = path.stat()
                    files.append((stat.st_mtime, stat.st_size, path))
                except OSError:
                    continue
            size = sum(entry[1] for entry in files)
            if size > self.limit:
                for _, cost, path in sorted(files):
                    try:
                        path.unlink(missing_ok=True)
                    except OSError:
                        continue
                    size -= cost
                    if size <= .9 * self.limit:
                        break
        finally:
            self.lock.release()


class ThumbnailLoader(QObject):
    ready = Signal(object)

    def __init__(self, parent=None, *, disk_dir=None):
        super().__init__(parent)
        self.jobs = Jobs(self, 4)
        self.cache = OrderedDict()
        self.pending = set()
        self.cost = 0
        self.max_bytes = 144 * 1024 * 1024
        self.disk = DiskThumbnails(disk_dir) if disk_dir is not None else None

    def request(self, path, size, stamp=None, priority=0):
        path = Path(path)
        if stamp is None:
            try:
                stamp = path.stat().st_mtime_ns
            except OSError:
                stamp = 0
        key = (normalized(path), stamp, tuple(size))
        if key in self.cache:
            self.cache.move_to_end(key)
        elif key not in self.pending:
            self.pending.add(key)
            self.jobs.run(lambda progress: self.disk.decode(path, size) if self.disk else raw_pixels(load_preview(path, size)),
                          lambda result, error: self.complete(key, result), priority=priority)
        return key

    def invalidate_paths(self, paths):
        keys = {normalized(path) for path in paths}
        if not keys:
            return
        for cache_key in list(self.cache):
            if cache_key[0] in keys:
                _, removed = self.cache.pop(cache_key)
                self.cost -= removed
        self.pending = {cache_key for cache_key in self.pending if cache_key[0] not in keys}

    def pixmap(self, key):
        if key in self.cache:
            self.cache.move_to_end(key)
            return self.cache[key][0]
        return None

    def complete(self, key, raw):
        self.pending.discard(key)
        if raw is not None:
            data, width, height = raw
            image = QImage(data, width, height, width * 4, QImage.Format.Format_RGBA8888)
            pixmap = QPixmap.fromImage(image)
        else:
            pixmap = QPixmap()
        cost = max(128, pixmap.width() * pixmap.height() * 4)
        self.cache[key] = pixmap, cost
        self.cost += cost
        while self.cost > self.max_bytes and len(self.cache) > 1:
            _, (_, removed) = self.cache.popitem(last=False)
            self.cost -= removed
        self.ready.emit(key)
