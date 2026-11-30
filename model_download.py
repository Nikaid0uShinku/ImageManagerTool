"""Resumable, user-controlled HTTP transfers for missing tagger model files."""

from dataclasses import dataclass
from pathlib import Path
from threading import Event
from time import monotonic
from urllib.parse import urlsplit

from filelock import FileLock, Timeout
from huggingface_hub import get_hf_file_metadata, hf_hub_url
from huggingface_hub.utils import build_hf_headers, get_session, hf_raise_for_status

from library import atomic_output


@dataclass(frozen=True)
class DownloadProgress:
    phase: str
    folder: Path
    filename: str = ""
    received: int = 0
    total: int = 0


class DownloadStopped(Exception):
    pass


class _Paused(Exception):
    pass


class ModelDownload:
    def __init__(self, cancelled, report):
        self.cancelled = cancelled
        self.report = report
        self.pause_requested = Event()
        self.discard_requested = Event()

    def toggle_pause(self):
        if self.pause_requested.is_set():
            self.pause_requested.clear()
        else:
            self.pause_requested.set()

    def discard(self):
        self.discard_requested.set()
        self.cancelled.set()

    def checkpoint(self):
        if self.cancelled.is_set():
            raise DownloadStopped()
        if self.pause_requested.is_set():
            raise _Paused()

    def fetch(self, repo, folder, filenames, *, endpoint, token):
        self.report(DownloadProgress("start", folder))
        try:
            folder.mkdir(parents=True, exist_ok=True)
            with FileLock(folder / ".studio-model.lock", timeout=0):
                try:
                    return tuple(self.fetch_file(repo, folder / name, endpoint, token) for name in filenames)
                except Exception as error:
                    if not self.cancelled.is_set():
                        raise
                    phase = "cancelled"
                    if self.discard_requested.is_set():
                        for name in filenames:
                            for partial in partial_files(folder / name):
                                partial.unlink(missing_ok=True)
                        phase = "discarded"
                    self.report(DownloadProgress(phase, folder))
                    raise DownloadStopped() from error
        except Timeout as error:
            raise OSError(f"另一个窗口正在下载此模型：{folder}") from error
        finally:
            self.report(DownloadProgress("end", folder))

    def fetch_file(self, repo, target, endpoint, token):
        while True:
            try:
                self.checkpoint()
                if not target.is_file():
                    self.transfer(repo, target, endpoint, token)
                return target
            except _Paused:
                self.report(DownloadProgress("paused", target.parent, target.name))
                while self.pause_requested.is_set():
                    if self.cancelled.wait(.15):
                        raise DownloadStopped()

    def transfer(self, repo, target, endpoint, token):
        self.report(DownloadProgress("connecting", target.parent, target.name))
        url = hf_hub_url(repo, target.name, endpoint=endpoint)
        remote = get_hf_file_metadata(url, token=token, timeout=10, endpoint=endpoint)
        self.checkpoint()
        if not remote.etag or remote.size is None:
            raise OSError(f"下载服务器未返回文件版本或大小：{target.name}")
        partial, stamp = partial_files(target)
        identity = url + "\n" + remote.etag
        if not stamp.is_file() or stamp.read_text(encoding="utf-8") != identity:
            partial.unlink(missing_ok=True)
            with atomic_output(stamp) as temporary:
                temporary.write_text(identity, encoding="utf-8")
        offset = partial.stat().st_size if partial.is_file() else 0
        if offset > remote.size:
            partial.unlink()
            offset = 0
        self.report(DownloadProgress("transfer", target.parent, target.name, offset, remote.size))
        if offset < remote.size or not partial.is_file():
            self.stream(url, remote.location, target, partial, offset, remote.size, token)
        self.checkpoint()
        if not target.is_file():
            partial.replace(target)
        partial.unlink(missing_ok=True)
        stamp.unlink(missing_ok=True)
        self.report(DownloadProgress("file_done", target.parent, target.name, remote.size, remote.size))

    def stream(self, url, location, target, partial, offset, total, token):
        # Keep Hub credentials scoped to the Hub origin.
        origin, delivery = urlsplit(url), urlsplit(location)
        same_origin = (origin.scheme, origin.netloc) == (delivery.scheme, delivery.netloc)
        headers = build_hf_headers(token=token) if same_origin else {}
        headers["Accept-Encoding"] = "identity"
        if offset:
            headers["Range"] = f"bytes={offset}-"
        last = monotonic()
        with get_session().stream("GET", location, headers=headers, timeout=10, follow_redirects=True) as response:
            hf_raise_for_status(response)
            if response.status_code == 200:
                if offset:
                    self.report(DownloadProgress("transfer", target.parent, target.name, 0, total))
                offset = 0
            elif response.status_code != 206 or not response.headers.get("Content-Range", "").startswith(f"bytes {offset}-"):
                raise OSError(f"服务器返回了无效的续传范围：{target.name}")
            self.checkpoint()
            with partial.open("ab" if offset else "wb") as file:
                for chunk in response.iter_bytes(chunk_size=256 * 1024):
                    self.checkpoint()
                    if offset + len(chunk) > total:
                        raise OSError(f"下载内容超过预期大小：{target.name}")
                    file.write(chunk)
                    offset += len(chunk)
                    now = monotonic()
                    if now - last >= .35 or offset == total:
                        self.report(DownloadProgress("transfer", target.parent, target.name, offset, total))
                        last = now
        self.checkpoint()
        if offset != total:
            raise OSError(f"下载中断：{target.name}（{offset} / {total} 字节）")


def partial_files(target):
    return target.with_name(target.name + ".studio.part"), target.with_name(target.name + ".studio.etag")
