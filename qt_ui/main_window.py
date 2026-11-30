"""Application shell, shared settings, and serialized library mutations."""

from dataclasses import replace
from pathlib import Path
from threading import Event

from PySide6.QtCore import QEvent, QPoint, QSignalBlocker, QTimer, Qt, QUrl, Signal
from PySide6.QtWidgets import (QAbstractSpinBox, QApplication, QButtonGroup, QComboBox, QDialog,
                               QLineEdit, QListWidget, QMainWindow, QMenu,
                               QPlainTextEdit, QProgressBar, QSizePolicy, QStackedWidget,
                               QTextBrowser, QTextEdit, QWidget)

from library import Library, Settings, folder_cover_photo, group_folders, normalized, scan, within
from metadata_index import MetadataIndex
from studio_version import VERSION

from . import theme
from .dialogs import choose_directory, confirm, exec_dialog, prepare_dialog, style_dialog_buttons
from .editor_view import EditorView
from .library_motion import capture_slide, play_slide
from .presentation import capture_cover
from .library_view import LibraryView
from .search_view import SearchView
from .tagger_studio import TaggerStudio
from .thumb_loader import Jobs, ThumbnailLoader
from .widgets import (SearchField, button, error_dialog, field, label, labelled, layout, reveal, row,
                      rule, set_role)
from .xy_studio import XYStudio

PAGES = (
    ("library", "图库", "library"), ("search", "全库检索", "search"), ("xy", "对比", "grid"),
    ("tagger", "打标站", "tag"), ("editor", "编辑", "edit"),
)


class SettingsDialog(QDialog):
    def __init__(self, window):
        super().__init__(window)
        self.studio = window
        self.setWindowTitle("工作台设置")
        self.resize(590, 490)
        settings = window.settings
        box = layout(self, margin=17, spacing=9)
        box.addWidget(label("工作台设置", "title"))
        box.addLayout(row(label("图库根目录", "heading"), None, button("添加", self.add, glyph="plus"),
                          button("移除所选", self.remove)))
        self.roots = QListWidget()
        self.roots.setFont(theme.mono())
        self.roots.addItems(settings.roots)
        box.addWidget(self.roots, 1)
        box.addWidget(rule())
        self.comfy = labelled(box, "ComfyUI 地址", field("http://127.0.0.1:8188", settings.comfy_url))
        self.mirror = labelled(box, "Hugging Face 镜像", field("例如 https://hf-mirror.com", settings.hf_endpoint))
        box.addWidget(label("本地打标模型目录", "muted"))
        self.models = field("留空使用默认目录", str(settings.tagger_config.get("model_dir") or ""))
        box.addLayout(row(self.models, button("浏览", self.select_models, glyph="folder")))
        for item in (self.comfy, self.mirror, self.models):
            item.setFont(theme.mono())
        self.license_notice = Path(__file__).resolve().parents[1] / "licenses" / "THIRD_PARTY_NOTICES.md"
        license_button = button("第三方许可", self.show_third_party_licenses) if self.license_notice.is_file() else None
        box.addLayout(row(license_button, None, button("取消", self.reject), button("保存设置", self.accept, role="primary")))

    def show_third_party_licenses(self):
        try:
            notice = self.license_notice.read_text(encoding="utf-8")
        except (OSError, UnicodeError) as error:
            error_dialog(self, "无法读取第三方许可", error)
            return

        dialog = QDialog(self)
        dialog.setWindowTitle("第三方许可")
        dialog.resize(740, 520)
        box = layout(dialog, margin=14)
        reader = QTextBrowser()
        reader.setOpenExternalLinks(True)
        reader.document().setBaseUrl(QUrl.fromLocalFile(self.license_notice.parent.as_posix() + "/"))
        reader.setMarkdown(notice)
        box.addWidget(reader, 1)
        box.addLayout(row(button("打开许可文件夹", lambda: reveal(self.license_notice.parent)),
                          None, button("关闭", dialog.accept)))
        exec_dialog(dialog)
        dialog.deleteLater()

    def add(self):
        path = choose_directory(self, "添加图库根目录")
        if path and normalized(path) not in {normalized(self.roots.item(i).text()) for i in range(self.roots.count())}:
            self.roots.addItem(str(Path(path)))

    def remove(self):
        index = self.roots.currentRow()
        if index >= 0:
            self.roots.takeItem(index)

    def select_models(self):
        path = choose_directory(self, "选择模型目录", self.models.text())
        if path:
            self.models.setText(str(Path(path)))

    def accept(self):
        settings = self.studio.settings
        roots = [self.roots.item(i).text() for i in range(self.roots.count())]
        roots_changed = settings.roots != roots
        settings.roots = roots
        settings.comfy_url = self.studio.url(self.comfy.text())
        settings.hf_endpoint = self.mirror.text().strip()
        settings.tagger_config["model_dir"] = self.models.text().strip()
        self.studio.save_settings()
        if roots_changed:
            self.studio.scan_library()
        super().accept()


class MainWindow(QMainWindow):
    library_changed = Signal()
    index_changed = Signal()
    annotations_changed = Signal(object)
    settings_changed = Signal()
    theme_changed = Signal()

    def __init__(self, settings=None):
        super().__init__()
        self.settings = settings or Settings()
        # Keep CPython cyclic GC strictly on the GUI thread (CPython 3.14 + PySide6 6.12
        # can segfault in python314.dll if cyclic GC triggers inside a background worker).
        import gc
        if gc.isenabled():
            gc.disable()
            self._gc_managed = True
        else:
            self._gc_managed = False
        self._gc_timer = QTimer(self, interval=400)
        self._gc_timer.timeout.connect(gc.collect)
        self._gc_timer.start()
        self.setWindowTitle(f"Image Manager Studio {VERSION}")
        self.setMinimumSize(1110, 660)
        self.resize(1440, 900)
        self.index = MetadataIndex(self.settings.path.parent / "metadata_index.db")
        self.jobs = Jobs(self)
        self.index_jobs = Jobs(self, 1)
        self.thumbs = ThumbnailLoader(self, disk_dir=self.settings.path.parent / "thumbnail_cache")
        self.library = Library([], {}, [])
        self.folders, self.grouped = [], {}
        self.scan_revision = 0
        self.indexing = False
        self.scan_active = False
        self.index_stats = None
        self.index_summary = ""
        self.index_cancel = Event()
        self.closing = False
        self.closed_ready = False
        self.current_page = "library"
        self.views = {}
        self.searches = dict.fromkeys(("library", "search", "tagger"), "")
        self.settings_dirty = QTimer(self, interval=450, singleShot=True)
        self.settings_dirty.timeout.connect(self.save_settings)
        self.notice_timer = QTimer(self, interval=6000, singleShot=True)
        self.notice_timer.timeout.connect(self.clear_notice)
        self.build()
        self.apply_theme()
        self.show_page("library")
        QApplication.instance().installEventFilter(self)
        QTimer.singleShot(0, self.scan_library)

    def build(self):
        workspace = QWidget()
        workspace.setObjectName("workspace")
        self.setCentralWidget(workspace)
        shell = layout(workspace, False, spacing=0)
        self.rail = self.build_rail()
        shell.addWidget(self.rail)
        host = QWidget()
        right = layout(host, spacing=0)
        self.topbar = self.build_topbar()
        right.addWidget(self.topbar)
        self.stack = QStackedWidget()
        self.stack.setProperty("studioSurface", "bg")
        self.stack.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        right.addWidget(self.stack, 1)
        banner = self.banner = QWidget()
        banner.setObjectName("notice")
        banner.setProperty("panel", True)
        flash = layout(banner, False, margin=6)
        flash.setContentsMargins(14, 5, 12, 5)
        self.notice = label("", "muted")
        flash.addLayout(row(self.notice, None, button(glyph="close", action=self.clear_notice, role="quiet", tool=True)))
        right.addWidget(banner)
        banner.hide()
        shell.addWidget(host, 1)
        self.library_view = LibraryView(self)
        self.search_view = SearchView(self)
        self.xy = XYStudio(self)
        self.tagger = TaggerStudio(self)
        self.editor = EditorView(self)
        self.topbar_items.insertWidget(2, self.editor.toolbar, 0, Qt.AlignmentFlag.AlignVCenter)
        self.views = dict(zip((page[0] for page in PAGES),
                              (self.library_view, self.search_view, self.xy, self.tagger, self.editor)))
        for view in self.views.values():
            self.stack.addWidget(view)

    def build_rail(self):
        rail = QWidget()
        rail.setObjectName("rail")
        rail.setFixedWidth(80)
        box = layout(rail, margin=7, spacing=7)
        mark = self.studio_button = button("STUDIO", glyph="library", role="nav", tool=True)
        mark.setProperty("studioIconTone", "accent_text")
        mark.setProperty("studioIconSize", 24)
        mark.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextUnderIcon)
        mark.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        mark.setFixedHeight(57)
        mark.setToolTip("返回图库首页")
        mark.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        mark.clicked.connect(self.open_home)
        box.addWidget(mark)
        box.addWidget(rule())
        group = QButtonGroup(rail)
        self.nav = {}
        for page, name, glyph in PAGES:
            item = button(name, lambda checked=False, page=page: self.show_page(page), glyph=glyph, role="nav", tool=True)
            item.setProperty("studioIconSize", 21)
            item.setCheckable(True)
            item.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextUnderIcon)
            item.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
            item.setFixedHeight(55)
            item.setAccessibleName(name)
            group.addButton(item)
            box.addWidget(item)
            self.nav[page] = item
        box.addStretch()
        self.skin_button = button("暗房", self.toggle_skin, glyph="aperture", role="nav", tool=True)
        self.theme_button = button("浅色", self.toggle_theme, glyph="sun", role="nav", tool=True)
        self.settings_button = button("设置", self.open_settings, glyph="settings", role="nav", tool=True)
        for item in (self.skin_button, self.theme_button, self.settings_button):
            item.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextUnderIcon)
            item.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
            item.setFixedHeight(51)
            box.addWidget(item)
        return rail

    def build_topbar(self):
        toolbar = QWidget()
        toolbar.setObjectName("topbar")
        toolbar.setFixedHeight(62)
        box = layout(toolbar, False, margin=10, spacing=16)
        self.topbar_items = box
        box.setContentsMargins(16, 0, 13, 0)
        self.page_name = label("图库", "title")
        self.page_name.setMinimumWidth(64)
        self.crumb = label("", "muted")
        self.page_count = label("", "badge")
        head = QWidget()
        head_box = layout(head, False, spacing=9)
        for item in (self.page_name, self.crumb, self.page_count):
            head_box.addWidget(item)
        head_box.addStretch()
        box.addWidget(head, 1, Qt.AlignmentFlag.AlignVCenter)
        self.search = SearchField("搜索文件夹")
        self.search.setObjectName("globalSearch")
        self.search.setFixedWidth(306)
        self.search.textChanged.connect(self.search_changed)
        box.addWidget(self.search, 0, Qt.AlignmentFlag.AlignCenter)
        tail = QWidget()
        tail_box = layout(tail, False, spacing=8)
        tail_box.addStretch()
        self.index_label = button("图库索引", self.show_index_details, role="quiet")
        self.index_label.setMinimumWidth(80)
        self.index_progress = QProgressBar()
        self.index_progress.setTextVisible(False)
        self.index_progress.setFixedWidth(67)
        self.index_progress.hide()
        tail_box.addWidget(self.index_label)
        tail_box.addWidget(self.index_progress)
        self.sync = button("同步索引", glyph="refresh")
        sync_menu = QMenu(self.sync)
        sync_menu.addAction("扫描图库并同步索引", lambda: self.scan_library())
        sync_menu.addAction("重建元数据索引", lambda: self.scan_library(force=True))
        sync_menu.addAction("查看索引详情", self.show_index_details)
        self.sync.setMenu(sync_menu)
        tail_box.addWidget(self.sync)
        self.add = button("添加目录", self.add_root, glyph="plus", role="primary")
        tail_box.addWidget(self.add)
        box.addWidget(tail, 1, Qt.AlignmentFlag.AlignVCenter)
        return toolbar

    @staticmethod
    def url(value):
        value = value.strip().rstrip("/")
        if not value:
            return "http://127.0.0.1:8188"
        return value if "://" in value else f"http://{value}"

    def save_settings(self):
        self.settings_dirty.stop()
        try:
            self.settings.save()
        except OSError as error:
            self.notify(f"设置无法保存 · {error}", "danger")
        else:
            self.settings_changed.emit()

    def next_skin(self, current=None):
        order = theme.SKIN_ORDER
        skin = current if current is not None else getattr(self.settings, "skin", "studio")
        if skin not in order:
            skin = order[0]
        return order[(order.index(skin) + 1) % len(order)]

    def apply_theme(self):
        dark = self.settings.theme == "dark"
        skin = getattr(self.settings, "skin", "studio")
        if skin not in theme.SKINS:
            skin = "studio"
        other = self.next_skin(skin)
        labels = theme.SKIN_LABELS
        icons = theme.SKIN_ICONS
        self.theme_button.setText("浅色" if dark else "深色")
        if skin == "studio":
            self.theme_button.setToolTip("切换到 Light Paper" if dark else "切换到 Dark Studio")
        elif skin == "atelier":
            self.theme_button.setToolTip("切换到印样 · 浅纸" if dark else "切换到印样 · 深灰")
        else:
            self.theme_button.setToolTip("切换到纸本 · Paper" if dark else "切换到暗房 · Darkroom")
        self.theme_button.setProperty("studioIcon", "sun" if dark else "moon")
        self.skin_button.setText(labels[other])
        self.skin_button.setToolTip(f"皮肤：{labels[skin]}　→　切换到「{labels[other]}」")
        self.skin_button.setProperty("studioIcon", icons[other])
        self.studio_button.setProperty("studioIcon", icons[skin])
        theme.apply(self, self.settings.theme, skin)
        theme.color_title_bar(self, self.settings.theme, skin)
        for item in self.findChildren(SearchField):
            item.recolor()
        self.theme_changed.emit()

    def toggle_skin(self):
        workspace = self.centralWidget()
        current_skin = getattr(self.settings, "skin", "studio")
        next_skin = self.next_skin(current_skin)
        reveal = capture_cover(workspace, theme.SkinReveal, theme.colors(self).bg, reverse=False)
        self.settings.skin = next_skin
        self.apply_theme()
        if reveal is not None:
            reveal.start()
        self.save_settings()
        self.notify(f"皮肤已切换 · {theme.SKIN_LABELS[self.settings.skin]}")

    def toggle_theme(self):
        workspace = self.centralWidget()
        center = self.theme_button.mapTo(workspace, self.theme_button.rect().center())
        reveal = capture_cover(workspace, theme.ThemeReveal, theme.colors(self).bg, center)
        self.settings.theme = "light" if self.settings.theme == "dark" else "dark"
        self.apply_theme()
        if reveal is not None:
            reveal.start()
        self.save_settings()

    def open_settings(self):
        dialog = SettingsDialog(self)
        exec_dialog(dialog)
        dialog.deleteLater()

    def add_root(self):
        path = choose_directory(self, "添加图库根目录")
        if path and normalized(path) not in {normalized(root) for root in self.settings.roots}:
            self.settings.roots.append(str(Path(path)))
            self.save_settings()
            self.scan_library()

    def notify(self, text, tone="muted"):
        self.notice.setText(text.replace("\n", " "))
        self.notice.setToolTip(text)
        set_role(self.notice, tone)
        self.banner.show()
        self.notice_timer.start()

    def clear_notice(self):
        self.banner.hide()

    def show_page(self, page, *, prepare=None):
        start = self.stack.currentIndex()
        destination = self.stack.indexOf(self.views[page])
        previous = capture_slide(self.stack, start != destination)
        if self.current_page == "editor" and page != "editor":
            self.editor.canvas.text_boxes.finish_edit()
        self.clear_notice()
        self.current_page = page
        self.stack.setCurrentWidget(self.views[page])
        self.nav[page].setChecked(True)
        for item in self.nav.values():
            theme.update_icon(item)
        with QSignalBlocker(self.search):
            self.search.setVisible(page in self.searches)
            self.search.setText(self.searches.get(page, ""))
        self.search.update_clear_action()
        self.add.setVisible(page == "library")
        self.sync.setVisible(page in ("library", "search"))
        self.editor.toolbar.setVisible(page == "editor")
        if page == "search" and not self.search_view.initialized:
            self.search_view.schedule()
        if prepare is not None:
            prepare()
        self.refresh_header()
        play_slide(previous, QPoint(0, 1 if destination > start else -1))

    def open_home(self):
        def reset_library():
            self.library_view.go_home()
            self.library_view.choose_category(None)

        self.show_page("library", prepare=reset_library)

    def refresh_header(self):
        if not self.views:
            return
        page = self.current_page
        self.page_name.setText(next(title for key, title, _ in PAGES if key == page))
        detail, count, placeholder = "", "", ""
        if page == "library":
            view = self.library_view
            if not view.folder:
                detail, count = view.category_title, f"{view.folder_count} 个文件夹"
            placeholder = "搜索当前文件夹中的文件名或 Tag" if view.folder else "搜索文件夹"
        elif page == "search":
            count = self.search_view.count.text()
            placeholder = "搜索文件名、Prompt 或 Caption"
        elif page == "xy":
            count = self.xy.pool_count.text() + "候选"
        elif page == "tagger":
            detail = self.tagger.folder.name if self.tagger.folder else ""
            count = self.tagger.dataset_count.text()
            placeholder = "搜索数据集文件名"
        elif page == "editor":
            count = f"{len(self.editor.layers)} 个图层"
        self.crumb.setText(self.crumb.fontMetrics().elidedText(detail, Qt.TextElideMode.ElideMiddle, 174))
        self.crumb.setToolTip(detail)
        self.crumb.setVisible(bool(detail))
        self.page_count.setText(count)
        self.page_count.setVisible(bool(count))
        self.search.setPlaceholderText(placeholder)

    def clear_search(self):
        self.search.clear()

    def search_changed(self, text):
        if self.current_page in self.searches:
            self.searches[self.current_page] = text
            self.views[self.current_page].set_search(text)

    def index_status(self, text, more="", progress=None, *, warning=False):
        self.index_label.setText(text)
        self.index_summary = more or text
        self.index_label.setToolTip(f"{text} · 点击查看详情" if more else text)
        self.index_label.setProperty("indexWarning", warning)
        self.index_label.style().unpolish(self.index_label)
        self.index_label.style().polish(self.index_label)
        self.index_progress.setVisible(progress is not None)
        if progress is not None:
            done, total = progress
            self.index_progress.setRange(0, total)
            self.index_progress.setValue(done)

    def show_index_details(self):
        dialog = QDialog(self)
        dialog.setWindowTitle("图库索引详情")
        dialog.resize(650, 340)
        box = layout(dialog, margin=14)
        box.addWidget(label(self.index_label.text(), "heading"))
        detail = QPlainTextEdit()
        detail.setReadOnly(True)
        detail.setPlainText(self.index_summary)
        box.addWidget(detail, 1)
        box.addLayout(row(None, button("复制详情", lambda: QApplication.clipboard().setText(self.index_summary)),
                          button("关闭", dialog.accept)))
        exec_dialog(dialog)
        dialog.deleteLater()

    def scan_library(self, force=False):
        if self.closing:
            return
        self.scan_revision += 1
        revision = self.scan_revision
        self.index_cancel.set()
        self.scan_active = True
        self.index_status("扫描图库…", progress=(0, 0))
        roots = tuple(self.settings.roots)
        covers = self.settings.covers.copy()

        def work(progress):
            library = scan(roots)
            folders, grouped = group_folders(library, roots, covers)
            return library, folders, grouped

        def done(result, error):
            if revision != self.scan_revision or self.closing:
                return
            self.scan_active = False
            if error:
                self.index_status("扫描失败", str(error), warning=True)
                return error_dialog(self, "无法扫描图库", error)
            self.library, self.folders, self.grouped = result
            if covers != self.settings.covers:
                self.folders = [
                    replace(item, cover=folder_cover_photo(
                        self.grouped[normalized(item.path)], self.settings.covers.get(normalized(item.path))))
                    for item in self.folders
                ]
            self.library_changed.emit()
            self.sync_index(force=force)

        self.jobs.run(work, done, priority=1)

    def sync_index(self, force=False):
        if self.closing:
            return
        self.index_cancel.set()
        self.index_cancel = cancel = Event()
        photos = tuple(self.library.images)
        self.indexing = True
        self.index_stats = None
        self.index_status("正在索引…", progress=(0, len(photos)))

        def work(progress):
            last = -1

            def report(done, total):
                nonlocal last
                bucket = done * 100 // max(1, total)
                if bucket != last:
                    last = bucket
                    progress((done, total))

            return self.index.sync_photos(photos, report, cancel.is_set, force=force)

        def progress(value):
            if cancel is self.index_cancel and not cancel.is_set() and not self.scan_active:
                self.index_status(f"索引 {value[0]} / {value[1]}", progress=value)

        def done(result, error):
            if cancel is not self.index_cancel:
                return
            self.indexing = False
            if self.closing or cancel.is_set():
                return
            if error:
                self.index_status("索引失败", str(error), warning=True)
                return error_dialog(self, "索引同步失败", error)
            self.index_stats = result
            summary = f"新增 {result['added']}  ·  更新 {result['updated']}  ·  未变 {result['unchanged']}  ·  移除 {result['deleted']}"
            metadata_errors = [f"{path}\n{message}" for path, message in result["errors"].items()]
            scan_errors = self.library.skipped
            if scan_errors:
                summary += f"\n\n图库扫描异常 {len(scan_errors)} 项\n" + "\n\n".join(scan_errors)
            if metadata_errors:
                summary += f"\n\n元数据读取异常 {len(metadata_errors)} 项\n" + "\n\n".join(metadata_errors)
            problems = len(scan_errors) + len(metadata_errors)
            text = f"索引 · {problems} 项异常" if problems else f"已索引 {len(photos)} 项"
            self.index_status(text, summary, warning=bool(problems))
            self.index_changed.emit()

        self.index_jobs.run(work, done, progress)

    def annotate(self, paths, *, flag):
        paths = tuple(dict.fromkeys(Path(path) for path in paths))
        if not paths:
            return

        def work(progress):
            changed = []
            for path in paths:
                if self.index.set_flag(path, flag):
                    changed.append(path)
            return changed

        def done(result, error):
            if error:
                return error_dialog(self, "无法保存标记", error)
            if result:
                self.annotations_changed.emit(result)
                action = {
                    "pick": "已标记为保留", "reject": "已标记为废片", "": "已清除标记",
                }[flag]
                self.notify(f"{len(result)} 项 · {action}", "success")
            if len(result) < len(paths):
                self.notify("部分图片的索引尚未完成，请等待同步后重试", "danger")

        self.index_jobs.run(work, done)

    def captions_changed(self):
        self.library_view.inspector.refresh_caption()
        self.search_view.inspector.refresh_caption()
        if not self.scan_active:
            self.sync_index()

    def add_xy(self, paths, open_page=True):
        previous = set(self.xy.pool)
        self.xy.add_paths(paths)
        if open_page:
            self.show_page("xy")
        added = len(self.xy.pool.keys() - previous)
        self.notify(f"已将 {added} 张图片加入对比池" if added else "对比池已包含所选图片，或所选媒体无法加入")

    def search_lora(self, name):
        self.show_page("search")
        self.search_view.filter_lora(name)

    def open_tagger(self, path):
        if path:
            self.show_page("tagger")
            self.tagger.open_folder(path.parent, path)

    def open_editor(self, path):
        if path:
            self.show_page("editor")
            self.editor.load_paths([path])

    def locate_in_library(self, path):
        path = Path(path)
        photos = self.grouped.get(normalized(path.parent), ())
        if not any(normalized(photo.path) == normalized(path) for photo in photos):
            self.notify("图库中找不到这个文件，请同步索引后重试", "danger")
            return
        self.show_page("library", prepare=lambda: self.library_view.open_folder(path.parent, wanted=path))

    def rescan_if_inside(self, path):
        if any(within(path, root) for root in self.settings.roots):
            self.scan_library()

    def eventFilter(self, receiver, event):
        if event.type() == QEvent.Type.Show and isinstance(receiver, QDialog):
            owner = receiver.parentWidget()
            while owner is not None and owner is not self:
                owner = owner.parentWidget()
            if owner is self:
                if receiver.property("studioDialogPrepared"):
                    style_dialog_buttons(receiver)
                else:
                    prepare_dialog(receiver)
        if event.type() != QEvent.Type.KeyPress or not isinstance(receiver, QWidget) or receiver.window() is not self:
            return super().eventFilter(receiver, event)
        key = event.key()
        ctrl = bool(event.modifiers() & Qt.KeyboardModifier.ControlModifier)
        if key == Qt.Key.Key_F11 and self.current_page == "library" and self.library_view.single:
            self.library_view.open_image_viewer()
            return True
        if ctrl and key == Qt.Key.Key_F and self.current_page in self.searches:
            self.search.setFocus()
            self.search.selectAll()
            return True
        if ctrl and key == Qt.Key.Key_S and self.current_page == "tagger":
            self.tagger.save(True)
            return True
        if isinstance(QApplication.focusWidget(), (QLineEdit, QPlainTextEdit, QTextEdit, QComboBox, QAbstractSpinBox)):
            return False
        if self.current_page == "editor" and self.editor.canvas.text_boxes.editing:
            return False
        if self.current_page == "editor" and ctrl:
            if key == Qt.Key.Key_Z and not event.modifiers() & Qt.KeyboardModifier.ShiftModifier:
                self.editor.undo()
                return True
            if key in (Qt.Key.Key_Z, Qt.Key.Key_Y):
                self.editor.redo()
                return True
        if self.current_page == "editor" and key == Qt.Key.Key_Delete and self.editor.mode == "text":
            return self.editor.canvas.text_boxes.remove_selected()
        if self.current_page == "library" and self.library_view.folder and not ctrl:
            view = self.library_view
            if key == Qt.Key.Key_Space:
                view.set_single(not view.single)
                return True
            if key == Qt.Key.Key_Escape and view.single:
                view.set_single(False)
                return True
            if (view.single and QApplication.focusWidget() is not view.seek_slider
                    and key in (Qt.Key.Key_Left, Qt.Key.Key_Right)):
                view.step_photo(-1 if key == Qt.Key.Key_Left else 1)
                return True
            flags = {Qt.Key.Key_P: "pick", Qt.Key.Key_X: "reject", Qt.Key.Key_U: ""}
            if view.path and key in flags:
                self.annotate([view.path], flag=flags[key])
                return True
        return super().eventFilter(receiver, event)

    def closeEvent(self, event):
        if self.closed_ready:
            self._gc_timer.stop()
            if self._gc_managed:
                import gc
                gc.collect()
                gc.enable()
            QApplication.instance().removeEventFilter(self)
            event.accept()
            return
        if self.closing:
            event.ignore()
            return
        if self.tagger.drafts and not confirm(self, "关闭工作台", "退出并放弃未保存的标签草稿？"):
            event.ignore()
            return
        self.closing = True
        self.library_view.finish_drag()
        if self.library_view.image_viewer is not None:
            self.library_view.image_viewer.close()
        if self.tagger.image_viewer is not None:
            self.tagger.image_viewer.close()
        self.index_cancel.set()
        if self.tagger.cancel_event:
            self.tagger.cancel_event.set()
        if self.tagger.persist_timer.isActive():
            self.tagger.persist()
        if self.settings_dirty.isActive():
            self.save_settings()
        self.tagger.filter_timer.stop()
        self.tagger.stats_timer.stop()
        self.search_view.timer.stop()
        self.xy.preview_timer.stop()
        # Keep Qt alive until queued completions and PIL/SQLite workers finish.
        event.ignore()
        if any(jobs.active for jobs in (self.jobs, self.index_jobs, self.thumbs.jobs)):
            self.notify("正在结束后台任务…")
            self.setEnabled(False)
        QTimer.singleShot(0, self.finish_close)

    def finish_close(self):
        if any(jobs.active for jobs in (self.jobs, self.index_jobs, self.thumbs.jobs)):
            QTimer.singleShot(30, self.finish_close)
        else:
            self.closed_ready = True
            self.close()
