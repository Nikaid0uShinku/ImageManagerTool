"""Folder browsing, categorization and the full-size image workspace."""

import math
import sqlite3
import time
from dataclasses import replace
from pathlib import Path

from PySide6.QtCore import (QEasingCurve, QEvent, QFile, QItemSelection, QItemSelectionModel,
                            QPoint, QRect, QRectF, Qt, QVariantAnimation)
from PySide6.QtGui import QColor, QPainter, QPainterPath, QPen, QPixmap
from PySide6.QtWidgets import (QApplication, QMenu, QSizePolicy, QSlider, QSplitter,
                               QStackedWidget, QWidget)

from image_batch import STRIPPABLE, rename_images, strip_metadata
from library import (CATEGORY_SORTS, FOLDER_SORTS, alphabetic_key, checked_folder, folder_cover_photo, normalized)
from media import media_kind

from .dialogs import ask_item, ask_text, confirm
from .image_actions import rename_template, strip_output
from .inspector import InspectorPanel
from .image_viewer import ImageViewer
from .library_motion import CategoryBounce, DragCard, DragLift, capture_slide, play_slide
from .theme import colors, update_icon
from .widgets import (Cards, Entry, Preview, button, combo, error_dialog, label,
                      layout, panel, read_mime, reveal, row, rule, scroll, select)

ALL, UNFILED = None, ""


class CategoryRow(QWidget):
    def __init__(self, view, key, title, count):
        super().__init__(view.category_list)
        self.setAcceptDrops(key is not ALL)
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        self.setProperty("currentCategory", view.category == key)
        box = layout(self, False, spacing=6)
        box.setContentsMargins(2, 3, 4, 3)
        item = button(title, lambda: view.choose_category(key), glyph="folder", role="category")
        item.setCheckable(True)
        item.setChecked(view.category == key)
        box.addWidget(item, 1)
        update_icon(item)
        self.count = label(str(count), "badge")
        box.addWidget(self.count)
        self.view, self.key = view, key
        self.drag_origin = None
        self.drop_kind = ""
        self.drop_after = False
        self.hover = QVariantAnimation(self, duration=140)
        self.hover.setEasingCurve(QEasingCurve.Type.OutCubic)
        self.hover.valueChanged.connect(lambda _: self.update())
        self.landing = QVariantAnimation(self, duration=175)
        self.landing.setStartValue(0)
        self.landing.setKeyValueAt(.28, -5)
        self.landing.setKeyValueAt(.62, 2)
        self.landing.setEndValue(0)
        self.landing.valueChanged.connect(self.landing_frame)
        self.landing_effect = None
        self.landing.finished.connect(self.finish_landing)
        if key:
            self.item = item
            item.installEventFilter(self)
            item.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
            item.customContextMenuRequested.connect(lambda pos: view.category_menu(key, item.mapToGlobal(pos)))
            if view.settings.category_sort == CATEGORY_SORTS[0]:
                item.setToolTip("拖动以调整分类顺序")

    def eventFilter(self, target, event):
        if self.view.settings.category_sort == CATEGORY_SORTS[0]:
            if event.type() == QEvent.Type.MouseButtonPress and event.button() == Qt.MouseButton.LeftButton:
                self.drag_origin = event.position().toPoint()
            elif (event.type() == QEvent.Type.MouseMove and self.drag_origin is not None
                  and event.buttons() & Qt.MouseButton.LeftButton):
                if (event.position().toPoint() - self.drag_origin).manhattanLength() >= QApplication.startDragDistance():
                    self.drag_origin = None
                    self.item.setDown(False)
                    palette = colors(self)
                    dpr = self.devicePixelRatioF() or 1.0
                    ghost = QPixmap(max(1, round(self.width() * dpr)), max(1, round(self.height() * dpr)))
                    ghost.setDevicePixelRatio(dpr)
                    ghost.fill(Qt.GlobalColor.transparent)
                    painter = QPainter(ghost)
                    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
                    radius = min(7, max(2, palette.card_radius))
                    profile = QPainterPath()
                    profile.addRoundedRect(QRectF(self.rect()).adjusted(.5, .5, -.5, -.5), radius, radius)
                    painter.fillPath(profile, QColor(palette.selected))
                    painter.setClipPath(profile)
                    # Render children directly onto the themed surface instead of self.grab(),
                    # which fills unstyled transparent containers with the OS default light gray (#f0f0f0).
                    self.render(painter, QPoint(), self.rect(), QWidget.RenderFlag.DrawChildren)
                    painter.setClipping(False)
                    painter.strokePath(profile, QPen(QColor(palette.accent), 1.25))
                    painter.end()
                    origin = self.view.mapFromGlobal(self.mapToGlobal(QPoint()))
                    self.view.begin_drag("category", [self.key], (DragCard(ghost, origin, self.size()),),
                                         event.globalPosition().toPoint())
                    return True
            elif event.type() == QEvent.Type.MouseButtonRelease:
                self.drag_origin = None
        return super().eventFilter(target, event)

    def drop_feedback(self, value):
        self.hover.stop()
        self.hover.setStartValue(float(self.hover.currentValue() or 0))
        self.hover.setEndValue(float(value))
        self.hover.start()

    def animate_landing(self):
        self.landing.stop()
        self.landing_effect = CategoryBounce(self)
        self.setGraphicsEffect(self.landing_effect)
        self.landing.start()

    def landing_frame(self, offset):
        if self.landing_effect is not None:
            self.landing_effect.set_offset(offset)

    def finish_landing(self):
        self.landing_effect = None
        self.setGraphicsEffect(None)

    def accepts(self, kind, values):
        if not values or not all(isinstance(value, str) for value in values):
            return False
        if kind == "folders":
            return self.key is not ALL
        return (kind == "category" and bool(self.key) and len(values) == 1 and values[0] != self.key
                and self.view.settings.category_sort == CATEGORY_SORTS[0]
                and values[0] in self.view.settings.categories)

    def dragEnterEvent(self, event):
        kind, values = read_mime(event.mimeData())
        if self.accepts(kind, values):
            self.highlight_drop(kind, event.position().y())
            event.acceptProposedAction()

    def dragMoveEvent(self, event):
        kind, values = read_mime(event.mimeData())
        if self.accepts(kind, values):
            self.highlight_drop(kind, event.position().y())
            event.acceptProposedAction()

    def dragLeaveEvent(self, event):
        self.drop_feedback(0)
        event.accept()

    def dropEvent(self, event):
        kind, values = read_mime(event.mimeData())
        self.drop_feedback(0)
        if not self.accepts(kind, values):
            return
        event.acceptProposedAction()
        self.commit_drop(kind, values, event.position().y())

    def highlight_drop(self, kind, y):
        self.drop_kind = kind
        self.drop_after = y >= self.height() / 2
        if self.hover.endValue() != 1.:
            self.drop_feedback(1)
        self.update()

    def commit_drop(self, kind, values, y):
        if kind == "folders":
            self.view.drop_folders(values, self.key)
        else:
            if self.view.reorder_category(values[0], self.key, y >= self.height() / 2):
                self.view.category_rows[values[0]].animate_landing()

    def paintEvent(self, event):
        super().paintEvent(event)
        strength = float(self.hover.currentValue() or 0)
        if strength <= 0:
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        accent = QColor(colors(self).accent)
        if self.drop_kind == "category":
            accent.setAlpha(round(strength * 255))
            pen = QPen(accent, 2.5)
            pen.setCapStyle(Qt.PenCapStyle.RoundCap)
            painter.setPen(pen)
            y = self.height() - 3 if self.drop_after else 3
            painter.drawLine(7, y, self.width() - 7, y)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(accent)
            painter.drawEllipse(QPoint(5, y), 3, 3)
            painter.drawEllipse(QPoint(self.width() - 5, y), 3, 3)
        else:
            glow = QColor(accent)
            glow.setAlpha(round(strength * 44))
            accent.setAlpha(round(strength * 235))
            painter.setPen(QPen(accent, 2))
            painter.setBrush(glow)
            painter.drawRoundedRect(QRectF(self.rect()).adjusted(1, 1, -1, -1), 7, 7)


class FolderCards(Cards):
    def __init__(self, view, section=False):
        self.library_view = view
        self.section = section
        self.press = None
        super().__init__(view.studio.thumbs, width=view.folder_card_width, multi=True, fill_width=True)
        if section:
            self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
            self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.doubleClicked.connect(lambda index: view.open_folder(index.data(Qt.ItemDataRole.UserRole).path))
        self.activated.connect(lambda index: view.open_folder(index.data(Qt.ItemDataRole.UserRole).path))
        self.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.customContextMenuRequested.connect(lambda point: view.folder_menu(self, point))

    def update_geometry(self):
        super().update_geometry()
        if self.section:
            columns = max(1, self.viewport().width() // self.gridSize().width())
            rows = (self.data_model.rowCount() + columns - 1) // columns
            height = rows * self.gridSize().height()
            if self.minimumHeight() != height:
                self.setFixedHeight(height)

    def wheelEvent(self, event):
        if event.modifiers() & Qt.KeyboardModifier.ControlModifier:
            super().wheelEvent(event)
            self.library_view.folder_card_width = self.width_hint
            for cards in self.library_view.folder_views:
                if cards is not self:
                    cards.width_hint = self.width_hint
                    cards.update_geometry()
        elif self.section:
            event.ignore()
        else:
            super().wheelEvent(event)

    def selectionCommand(self, index, event=None):
        if event is not None and event.type() in (QEvent.Type.MouseButtonPress, QEvent.Type.MouseButtonRelease,
                                                   QEvent.Type.MouseButtonDblClick):
            return QItemSelectionModel.SelectionFlag.NoUpdate
        return super().selectionCommand(index, event)

    def mousePressEvent(self, event):
        super().mousePressEvent(event)
        if event.button() == Qt.MouseButton.LeftButton:
            index = self.indexAt(event.position().toPoint())
            if index.isValid():
                self.press = (event.position().toPoint(), index, event.modifiers())
                if not self.selectionModel().isSelected(index) or event.modifiers() & Qt.KeyboardModifier.ShiftModifier:
                    self.library_view.select_folder(self, index, event.modifiers())
                    self.press = (self.press[0], index, None)
            else:
                self.library_view.clear_folder_selection()

    def mouseMoveEvent(self, event):
        if self.press is None or not event.buttons() & Qt.MouseButton.LeftButton:
            super().mouseMoveEvent(event)
            return
        origin, index, _ = self.press
        if (event.position().toPoint() - origin).manhattanLength() >= QApplication.startDragDistance():
            self.press = None
            view = self.library_view
            view.drag_folders(self, index, event.globalPosition().toPoint())

    def mouseReleaseEvent(self, event):
        if self.press is not None:
            _, index, modifiers = self.press
            self.press = None
            if event.button() == Qt.MouseButton.LeftButton and modifiers is not None:
                self.library_view.select_folder(self, index, modifiers)
        super().mouseReleaseEvent(event)


class LibraryView(QWidget):
    def __init__(self, studio):
        super().__init__()
        self.studio = studio
        self.settings = studio.settings
        self.category = ALL
        self.folder = None
        self.path = None
        self.keyword = ""
        self.inspector_open = True
        self.single = False
        self.image_viewer = None
        self.folders = []
        self.grouped = {}
        self.records = {}
        self.records_revision = 0
        self.refreshing = False
        self.file_actions_busy = False
        self.folder_card_width = 221
        self.folder_views = []
        self.folder_anchor = None
        self.drag = None
        self.drag_target = None
        self.returning_lift = None
        self.pending_folder_refresh = False
        self.folder_count = 0
        self.stack = QStackedWidget()
        self.stack.setProperty("studioSurface", "bg")
        self.stack.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        layout(self).addWidget(self.stack)
        self.home = self.build_home()
        self.detail = self.build_detail()
        self.stack.addWidget(self.home)
        self.stack.addWidget(self.detail)
        studio.library_changed.connect(self.on_library)
        studio.index_changed.connect(self.on_index)
        studio.annotations_changed.connect(self.on_annotations)
        self.refresh_categories()

    def build_home(self):
        splitter = QSplitter()
        sidebar = panel()
        sidebar.setMinimumWidth(182)
        sidebar.setMaximumWidth(340)
        sidebar_box = layout(sidebar, margin=12, spacing=10)
        add = button(glyph="plus", action=self.create_category, tool=True)
        add.setToolTip("新建分类")
        sidebar_box.addLayout(row(label("文件夹分类", "heading"), None, add))
        self.category_sort = combo(CATEGORY_SORTS)
        select(self.category_sort, self.settings.category_sort)
        self.category_sort.currentTextChanged.connect(self.sort_categories)
        sidebar_box.addWidget(self.category_sort)
        self.category_list = QWidget()
        self.category_box = layout(self.category_list, spacing=4)
        self.category_scroll = scroll(self.category_list)
        sidebar_box.addWidget(self.category_scroll, 1)
        splitter.addWidget(sidebar)

        content = QWidget()
        box = layout(content, margin=16, spacing=11)
        self.folder_sort = combo(FOLDER_SORTS)
        self.folder_sort.setMinimumWidth(113)
        select(self.folder_sort, self.settings.folder_sort)
        self.folder_sort.currentTextChanged.connect(self.sort_folders)
        sort_row = row(None, label("排序", "muted"), self.folder_sort)
        sort_row.setContentsMargins(0, 0, 18, 0)
        box.addLayout(sort_row)
        self.home_stack = QStackedWidget()
        self.folder_cards = FolderCards(self)
        self.home_stack.addWidget(self.folder_cards)
        groups = QWidget()
        self.folder_groups = layout(groups, spacing=10)
        self.group_scroll = scroll(groups, "bg")
        self.home_stack.addWidget(self.group_scroll)
        empty = self.empty_home = QWidget()
        empty_box = layout(empty, spacing=11)
        empty_box.addStretch()
        self.home_empty_title = label("先添加一个图库目录", "heading")
        self.home_empty_title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.home_empty_info = label("可同时浏览多个磁盘或项目目录", "muted")
        self.home_empty_info.setAlignment(Qt.AlignmentFlag.AlignCenter)
        empty_box.addWidget(self.home_empty_title)
        empty_box.addWidget(self.home_empty_info)
        empty_box.addLayout(row(None, button("添加图库目录", self.studio.add_root, glyph="plus"), None))
        empty_box.addStretch()
        self.home_stack.addWidget(empty)
        box.addWidget(self.home_stack, 1)
        box.addWidget(rule())
        box.addWidget(label("Ctrl 多选  ·  Shift 连选  ·  拖到左侧分类  ·  Ctrl + 滚轮调整卡片大小", "muted"))
        splitter.addWidget(content)
        splitter.setStretchFactor(1, 1)
        splitter.setSizes([self.settings.category_width, 1080])
        splitter.splitterMoved.connect(lambda *_: self.save_width(splitter.sizes()[0]))
        return splitter

    def build_detail(self):
        outer = QSplitter()
        content = QWidget()
        box = layout(content, margin=12, spacing=8)
        self.detail_bar = QWidget()
        self.folder_title = label("", "heading")
        self.folder_title.setMinimumWidth(0)
        self.folder_title.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.detail_count = label("", "badge")
        self.gif = button("播放 GIF", self.toggle_playback, glyph="play")
        self.fit = button("100%", self.toggle_fit, glyph="expand")
        self.fit.setToolTip("适应窗口 / 100%")
        self.inspector_button = button(glyph="panel", action=self.toggle_inspector, tool=True)
        self.inspector_button.setToolTip("显示 / 隐藏检查器")
        self.image_only_button = button("只看图", self.open_image_viewer, glyph="eye")
        self.image_only_button.setToolTip("在可最大化的独立窗口中查看 (F11)")
        self.select_photos = button("全选", lambda: self.photo_cards.selectAll())
        self.select_photos.setToolTip("选中网格中显示的全部图片")
        actions = button("图片操作", glyph="chevron")
        actions.setProperty("noMenuIndicator", True)
        menu = self.photo_menu = QMenu(actions)
        menu.addAction("加入对比池", lambda: self.studio.add_xy(self.selected_photos(), False))
        menu.addAction("在打标站打开当前目录", lambda: self.path and self.studio.open_tagger(self.path))
        menu.addAction("在编辑器中打开", lambda: self.path and self.studio.open_editor(self.path))
        menu.addAction("在资源管理器显示", lambda: self.path and reveal(self.path))
        self.rename_action = menu.addAction("批量按模板重命名…", self.rename_photos)
        self.strip_action = menu.addAction("去除图片元数据…", self.strip_photos)
        menu.aboutToShow.connect(self.update_photo_actions)
        actions.setMenu(menu)
        self.back = button(glyph="back", action=self.go_back, tool=True)
        bar = layout(self.detail_bar, False)
        bar.addWidget(self.back)
        bar.addWidget(self.folder_title, 1)
        for item in (self.detail_count, self.gif, self.fit, self.image_only_button, self.select_photos,
                     actions, self.inspector_button):
            bar.addWidget(item)
        box.addWidget(self.detail_bar)
        self.pages = QStackedWidget()
        self.photo_cards = Cards(self.studio.thumbs, width=175, multi=True)
        self.photo_cards.doubleClicked.connect(lambda _: self.set_single(True))
        self.photo_cards.activated.connect(lambda _: self.set_single(True))
        self.photo_cards.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.photo_cards.customContextMenuRequested.connect(self.open_photo_menu)
        self.pages.addWidget(self.photo_cards)
        single = QWidget()
        single_box = layout(single, spacing=7)
        self.preview = Preview(self.studio.thumbs)
        self.preview.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.preview.fit_changed.connect(lambda fit: self.fit.setText("100%" if fit else "适应窗口"))
        self.preview.playback_changed.connect(self.playback_changed)
        self.preview.playback_error.connect(lambda reason: self.studio.notify(f"无法播放媒体 · {reason}", "danger"))
        self.previous_photo, self.next_photo = self.preview.add_navigation(self.step_photo)
        single_box.addWidget(self.preview, 1)
        self.seek_row = QWidget()
        self.seek_slider = QSlider(Qt.Orientation.Horizontal)
        self.seek_slider.setAccessibleName("播放进度")
        self.seek_slider.sliderReleased.connect(lambda: self.preview.seek(self.seek_slider.value()))
        self.seek_slider.actionTriggered.connect(self.seek_action)
        self.seek_time = label("", "muted")
        layout(self.seek_row, False).addLayout(row(self.seek_slider, self.seek_time))
        self.preview.seek_changed.connect(self.update_seek)
        single_box.addWidget(self.seek_row)
        self.film = Cards(self.studio.thumbs, "film", width=100)
        self.film.doubleClicked.connect(lambda _: self.set_single(False))
        single_box.addWidget(self.film)
        self.pages.addWidget(single)
        for inventory in (self.photo_cards, self.film):
            inventory.selectionModel().currentChanged.connect(lambda current, previous, inventory=inventory:
                                                               self.photo_selected(inventory))
        box.addWidget(self.pages, 1)
        box.addWidget(rule())
        self.detail_hint = label("空格切换网格 / 精看   ·   ← / → 切换   ·   P 保留 / X 废片 / U 清除", "muted")
        box.addWidget(self.detail_hint)
        outer.addWidget(content)
        self.inspector = InspectorPanel(self.studio)
        outer.addWidget(self.inspector)
        outer.setStretchFactor(0, 1)
        outer.setSizes([950, 350])
        self.set_single(False)
        return outer

    def toggle_inspector(self):
        self.inspector_open = not self.inspector_open
        self.inspector.setVisible(self.inspector_open)

    def selected_photos(self):
        if not self.single:
            indices = sorted(self.photo_cards.selectedIndexes(), key=lambda index: index.row())
            if indices:
                return [index.data(Qt.ItemDataRole.UserRole).path for index in indices]
        return [self.path] if self.path else []

    def open_photo_menu(self, point):
        index = self.photo_cards.indexAt(point)
        if not index.isValid():
            return
        selection = self.photo_cards.selectionModel()
        flags = QItemSelectionModel.SelectionFlag
        selection.setCurrentIndex(index, flags.NoUpdate if selection.isSelected(index) else flags.ClearAndSelect)
        self.photo_menu.exec(self.photo_cards.viewport().mapToGlobal(point))

    def update_photo_actions(self):
        paths = self.selected_photos()
        self.rename_action.setEnabled(bool(paths) and not self.file_actions_busy and not self.studio.tagger.busy)
        self.strip_action.setEnabled(not self.file_actions_busy and any(path.suffix.lower() in STRIPPABLE for path in paths))

    def rename_photos(self):
        paths = self.selected_photos()
        tagger = self.studio.tagger
        if not paths or self.file_actions_busy or tagger.busy:
            return
        if any(path.with_suffix(".txt") in tagger.drafts for path in paths):
            return error_dialog(self, "请先保存标签草稿", "所选图片中有未保存的标签稿，请保存或撤销后再重命名。")
        template = rename_template(self, paths)
        if template is None:
            return
        self.file_actions_busy = True
        tagger.setEnabled(False)
        self.studio.index_cancel.set()
        self.studio.notify(f"正在重命名 {len(paths)} 项…")

        def work(progress):
            moves = rename_images(paths, template)
            try:
                self.studio.index.remap_paths(moves)
            except (OSError, sqlite3.Error) as error:
                return moves, str(error)
            return moves, ""

        def done(result, error):
            self.file_actions_busy = False
            tagger.setEnabled(True)
            if error:
                error_dialog(self, "批量重命名失败", error)
            else:
                moves, index_error = result
                self.studio.thumbs.invalidate_paths([*moves.keys(), *moves.values()])
                if self.path in moves:
                    self.path = moves[self.path]
                for source, target in moves.items():
                    key = normalized(source.parent)
                    if self.settings.covers.get(key) == source.name:
                        self.settings.covers[key] = target.name
                        self.studio.settings_dirty.start()
                self.studio.xy.remap_paths(moves)
                self.studio.editor.remap_paths(moves)
                if self.image_viewer is not None:
                    self.image_viewer.remap_paths(moves)
                if tagger.image_viewer is not None:
                    tagger.image_viewer.remap_paths(moves)
                if tagger.folder and any(normalized(path.parent) == normalized(tagger.folder) for path in moves):
                    if tagger.path in moves:
                        tagger.wanted = moves[tagger.path]
                    tagger.reload()
                if index_error:
                    self.studio.notify(f"已重命名 {len(moves)} 项，索引将重新同步 · {index_error}", "warning")
                else:
                    self.studio.notify(f"已重命名 {len(moves)} 项", "success")
            self.studio.scan_library()

        self.studio.jobs.run(work, done)

    def strip_photos(self):
        selected = self.selected_photos()
        paths = [path for path in selected if path.suffix.lower() in STRIPPABLE]
        if not paths or self.file_actions_busy:
            return
        output = strip_output(self, len(paths), len(selected) - len(paths))
        if output is None:
            return
        copy = output == "copy"
        self.file_actions_busy = True
        self.studio.notify(f"正在清除 {len(paths)} 张图片的元数据…")

        def work(progress):
            failures = []
            succeeded = []
            for path in paths:
                try:
                    strip_metadata(path, copy=copy)
                except (OSError, ValueError, SyntaxError, TypeError) as error:
                    failures.append(f"{path.name} · {error}")
                else:
                    succeeded.append(path)
            return succeeded, failures

        def done(result, error):
            self.file_actions_busy = False
            succeeded = []
            if error:
                error_dialog(self, "去除元数据失败", error)
            else:
                succeeded, failures = result
                count = len(succeeded)
                notice = f"已新建 {count} 张去元数据副本" if copy else f"已去除 {count} 张图片的内嵌元数据"
                self.studio.notify(notice, "success")
                if failures:
                    error_dialog(self, f"{len(failures)} 张图片未能处理", "\n".join(failures[:12]))
            if not copy and succeeded:
                self.studio.thumbs.invalidate_paths(succeeded)
                if self.path in succeeded and self.single:
                    self.preview.set_path(None)
                    self.preview.set_path(self.path)
                if self.inspector.path in succeeded:
                    self.inspector.set_path(None)
                    self.inspector.set_path(self.path)
                if self.image_viewer is not None:
                    self.image_viewer.reload_paths(succeeded)
                if self.studio.tagger.image_viewer is not None:
                    self.studio.tagger.image_viewer.reload_paths(succeeded)
                self.studio.editor.reload_modified_paths(succeeded)
            self.studio.scan_library()

        self.studio.jobs.run(work, done)

    def go_back(self):
        if self.single:
            self.set_single(False)
        else:
            self.go_home(animate=True)

    def open_image_viewer(self):
        if not self.single or not self.path:
            return
        paths = [item.path for item in self.photo_cards.data_model.entries]
        if self.path not in paths:
            return
        if self.image_viewer is None:
            self.image_viewer = ImageViewer(self.studio)
            self.image_viewer.finished.connect(self.viewer_closed)
        self.image_viewer.set_images(paths, self.path)
        self.image_viewer.show()
        self.image_viewer.raise_()
        self.image_viewer.activateWindow()
        self.image_viewer.preview.setFocus()

    def viewer_closed(self, _):
        path = self.image_viewer.preview.path if self.image_viewer is not None else None
        self.image_viewer = None
        if not path or self.studio.closing:
            return
        if self.folder and normalized(self.folder) == normalized(path.parent) and self.photo_cards.focus_path(path):
            return
        if any(item.path == path for item in self.grouped.get(normalized(path.parent), ())):
            was_single = self.single
            self.open_folder(path.parent, wanted=path)
            if was_single:
                self.set_single(True)

    def toggle_fit(self):
        self.preview.fit_view(not self.preview.fit)

    def toggle_playback(self):
        self.preview.toggle_playback()

    def playback_changed(self, playing):
        kind = media_kind(self.preview.path) if self.preview.path else ""
        name = {"gif": "GIF", "video": "视频", "audio": "音频"}.get(kind, "")
        self.gif.setText(f"{'暂停' if playing else '播放'} {name}".strip())
        self.gif.setProperty("studioIcon", "pause" if playing else "play")
        update_icon(self.gif)

    def set_single(self, enabled):
        entering = enabled and not self.single and self.pages.isVisible()
        self.single = enabled
        self.pages.setCurrentIndex(int(enabled))
        self.fit.setVisible(enabled)
        if enabled:
            self.preview.set_path(self.path, fade=entering)
            self.film.focus_path(self.path)
        else:
            self.preview.pause_playback()
            self.photo_cards.focus_path(self.path)
        self.update_single_controls()

    def step_photo(self, direction):
        index = self.film.currentIndex()
        target = self.film.data_model.index(index.row() + direction)
        if index.isValid() and target.isValid():
            self.film.setCurrentIndex(target)
            self.film.scrollTo(target)

    @staticmethod
    def playback_time(milliseconds):
        minutes, seconds = divmod(milliseconds // 1000, 60)
        return f"{minutes}:{seconds:02d}"

    def update_seek(self, position, duration):
        self.seek_slider.setRange(0, duration)
        self.seek_slider.setEnabled(duration > 0)
        if not self.seek_slider.isSliderDown():
            self.seek_slider.setValue(position)
        self.seek_time.setText(f"{self.playback_time(position)} / {self.playback_time(duration)}")

    def seek_action(self, _):
        if not self.seek_slider.isSliderDown():
            self.preview.seek(self.seek_slider.sliderPosition())

    def update_single_controls(self):
        kind = media_kind(self.path) if self.path else ""
        single = self.single
        index = self.film.currentIndex()
        self.preview.set_navigation(index.row(), self.film.data_model.rowCount())
        self.gif.setVisible(single and kind in ("gif", "video", "audio"))
        self.seek_row.setVisible(single and kind in ("video", "audio"))
        self.image_only_button.setVisible(single)
        self.select_photos.setVisible(not single)
        self.select_photos.setEnabled(bool(self.photo_cards.data_model.rowCount()))
        self.image_only_button.setEnabled(bool(self.path))
        self.back.setToolTip("返回网格" if single else "返回图库首页")
        title = self.folder.name if self.folder else ""
        if single and self.path:
            title += " / " + self.path.name
        self.folder_title.setText(title)
        self.folder_title.setToolTip(title)
        if not self.preview.player or not self.preview.player.source().isValid():
            self.update_seek(0, 0)

    def on_library(self):
        self.folders, self.grouped = self.studio.folders, self.studio.grouped
        self.refresh_categories()
        self.refresh_folders()
        if self.folder:
            if normalized(self.folder) not in self.grouped:
                self.go_home()
            else:
                self.refresh_photos()

    def on_index(self):
        if self.folder:
            self.refresh_records()

    def on_annotations(self, paths):
        if self.folder and any(normalized(path.parent) == normalized(self.folder) for path in paths):
            self.refresh_records()

    def set_search(self, text):
        self.keyword = text
        self.refresh_photos() if self.folder else self.refresh_folders()
        if not self.folder:
            self.group_scroll.verticalScrollBar().setValue(0)

    def refresh_categories(self):
        self.finish_drag()
        while self.category_box.count():
            item = self.category_box.takeAt(0)
            if item.widget():
                item.widget().hide()
                item.widget().deleteLater()
        self.category_rows = {}
        folder_dates = {normalized(item.path): item.modified for item in self.folders}
        counts = self.category_counts()
        for key, name in [(ALL, "全部文件夹"), (UNFILED, "未分类"),
                          *((key, key) for key in self.settings.category_names(folder_dates))]:
            widget = self.category_rows[key] = CategoryRow(self, key, name, counts[key])
            self.category_box.addWidget(widget)
        self.category_box.addStretch()

    def category_counts(self):
        folders = {normalized(item.path) for item in self.folders}
        members = {name: {normalized(path) for path in paths} & folders
                   for name, paths in self.settings.categories.items()}
        unfiled = folders - set().union(*members.values())
        return {ALL: len(folders), UNFILED: len(unfiled), **{name: len(paths) for name, paths in members.items()}}

    def save_width(self, width):
        if width >= 182:
            self.settings.category_width = width
            self.studio.settings_dirty.start()

    def sort_categories(self, name):
        self.settings.category_sort = name
        self.refresh_categories()
        if self.category is ALL:
            self.refresh_folders()
            self.group_scroll.verticalScrollBar().setValue(0)
        self.studio.save_settings()

    def sort_folders(self, name):
        self.settings.folder_sort = name
        self.refresh_folders()
        self.studio.save_settings()

    def choose_category(self, key):
        self.category = key
        self.clear_folder_selection()
        self.refresh_categories()
        self.refresh_folders()
        self.group_scroll.verticalScrollBar().setValue(0)

    def category_name(self, title, existing=""):
        name, ok = ask_text(self, title, "分类名称", text=existing)
        if not ok:
            return None
        name = name.strip()
        if not name or name in ("全部文件夹", "未分类") or (name != existing and name in self.settings.categories):
            error_dialog(self, "分类名称无效", "请输入未使用的分类名称。")
            return None
        return name

    def create_category(self, name=None):
        if not isinstance(name, str):
            name = self.category_name("新建分类")
        if name and name not in self.settings.categories:
            self.settings.categories[name] = []
            self.category = name
            self.category_changed(name)

    def rename_category(self, old):
        name = self.category_name("重命名分类", old)
        if name and old != name:
            self.settings.categories = {name if key == old else key: value for key, value in self.settings.categories.items()}
            self.settings.category_dates.pop(old, None)
            if self.category == old:
                self.category = name
            self.category_changed(name)

    def remove_category(self, name):
        if confirm(self, "删除分类", f"删除分类「{name}」？文件夹及源文件将保留。"):
            self.settings.categories.pop(name)
            self.settings.category_dates.pop(name, None)
            if self.category == name:
                self.category = ALL
            self.category_changed()

    def reorder_category(self, name, target, after):
        names = list(self.settings.categories)
        if name in names and target in names and name != target:
            names.remove(name)
            names.insert(names.index(target) + int(after), name)
            self.settings.categories = {key: self.settings.categories[key] for key in names}
            self.category_changed()
            self.group_scroll.verticalScrollBar().setValue(0)
            return True
        return False

    def category_menu(self, name, position):
        menu = QMenu(self)
        menu.addAction("重命名", lambda: self.rename_category(name))
        menu.addAction("删除分类", lambda: self.remove_category(name))
        menu.exec(position)

    def category_changed(self, name=None, *, membership=False, refresh_folders=True):
        if name:
            self.settings.category_dates[name] = time.time_ns()
        self.studio.save_settings()
        if membership:
            for key, count in self.category_counts().items():
                self.category_rows[key].count.setText(str(count))
        else:
            self.refresh_categories()
        if refresh_folders:
            self.refresh_folders()

    def assign(self, paths, name, *, refresh_folders=True):
        if name is ALL or (name and name not in self.settings.categories):
            return False
        paths = list(dict.fromkeys(normalized(path) for path in paths if normalized(path) in self.grouped))
        if not paths:
            return False
        if name:
            self.preserve_category_date(name)
            target = self.settings.categories[name]
            existing = {normalized(item) for item in target}
            target.extend(path for path in paths if path not in existing)
        else:
            for category, items in self.settings.categories.items():
                remaining = [item for item in items if normalized(item) not in paths]
                if len(remaining) != len(items):
                    self.preserve_category_date(category)
                    self.settings.categories[category] = remaining
        self.category_changed(membership=True, refresh_folders=refresh_folders)
        return True

    def drop_folders(self, paths, name):
        returning = self.returning_lift is not None
        if self.assign(paths, name, refresh_folders=not returning):
            self.pending_folder_refresh = returning
            self.category_rows[name].animate_landing()

    def preserve_category_date(self, name):
        if name not in self.settings.category_dates:
            dates = {normalized(folder.path): folder.modified for folder in self.folders}
            self.settings.category_dates[name] = self.settings.category_timestamp(name, dates)

    def selected_folder_paths(self):
        return [path for cards in self.folder_views for path in cards.selected_paths()]

    def folder_anchor_path(self):
        """Identify the shift-selection anchor by path so a rebuild can restore it."""
        if self.folder_anchor is None:
            return None
        view, row = self.folder_anchor
        if 0 <= view < len(self.folder_views):
            entries = self.folder_views[view].data_model.entries
            if 0 <= row < len(entries):
                return normalized(entries[row].path)
        return None

    def restore_folder_selection(self, paths, anchor=None):
        flags = QItemSelectionModel.SelectionFlag
        restored = None
        for view, cards in enumerate(self.folder_views):
            model = cards.data_model
            for row, entry in enumerate(model.entries):
                key = normalized(entry.path)
                if key == anchor:
                    restored = (view, row)
                if key not in paths:
                    continue
                index = model.index(row)
                cards.selectionModel().select(index, flags.Select)
                cards.selectionModel().setCurrentIndex(index, flags.NoUpdate)
        self.folder_anchor = restored

    def refresh_folders(self):
        self.pending_folder_refresh = False
        self.finish_drag(refresh_return=False)
        # Rebuilding the sections below hides the card view that owns the keyboard focus,
        # so Qt hands focus to the next section and the scroll area auto-scrolls to it.
        # Remember the offset, the selected folders and the anchor, and put them back after.
        bar = self.group_scroll.verticalScrollBar()
        offset = bar.value()
        sections = self.home_stack.currentWidget() is self.group_scroll
        selection = [normalized(path) for path in self.selected_folder_paths()]
        anchor = self.folder_anchor_path()
        categories = {name: {normalized(path) for path in paths} for name, paths in self.settings.categories.items()}
        assigned = set().union(*categories.values())
        keyword = self.keyword.casefold().strip()
        items = [folder for folder in self.folders if keyword in (folder.path.name + " " + folder.location).casefold()]
        sort = self.settings.folder_sort
        roots = {normalized(root) for root in self.settings.roots}
        items.sort(key=lambda folder: (alphabetic_key(folder.path.name), str(folder.path).casefold()),
                   reverse=sort == FOLDER_SORTS[1])
        if sort in FOLDER_SORTS[2:]:
            items.sort(key=lambda folder: folder.modified, reverse=sort == FOLDER_SORTS[2])
        entries = {normalized(item.path): Entry(item.path, item.path.name,
                   f"{item.count} 项  ·  " + ("图库根目录" if normalized(item.path) in roots else item.location),
                   item.cover.path if item.cover else None, item.cover.modified if item.cover else None,
                   kind="folder") for item in items}
        unfiled = entries.keys() - assigned
        while self.folder_groups.count():
            item = self.folder_groups.takeAt(0)
            if item.widget():
                item.widget().hide()
                item.widget().deleteLater()
        self.folder_views = []
        self.folder_anchor = None
        if self.category is ALL:
            ordered = self.settings.category_names({normalized(item.path): item.modified for item in self.folders})
            for name, keys in [*((name, categories[name]) for name in ordered), ("未分类", unfiled)]:
                group = [entry for key, entry in entries.items() if key in keys]
                if group:
                    heading = QWidget()
                    layout(heading, False).addLayout(row(label(name, "heading"), label(str(len(group)), "badge"), None))
                    self.folder_groups.addWidget(heading)
                    cards = FolderCards(self, section=True)
                    self.folder_groups.addWidget(cards)
                    cards.set_entries(group)
                    self.folder_views.append(cards)
            self.folder_groups.addStretch()
            self.folder_count = len(entries)
            home = self.group_scroll
        else:
            keys = categories.get(self.category, unfiled)
            group = [entry for key, entry in entries.items() if key in keys]
            self.folder_cards.width_hint = self.folder_card_width
            self.folder_cards.set_entries(group)
            self.folder_views = [self.folder_cards]
            self.folder_count = len(group)
            home = self.folder_cards
        self.home_stack.setCurrentWidget(home if self.folder_count else self.empty_home)
        self.home_empty_title.setText("没有匹配的文件夹" if self.settings.roots else "先添加一个图库目录")
        self.home_empty_info.setText("更换搜索词或分类" if self.settings.roots else "可同时浏览多个磁盘或项目目录")
        self.restore_folder_selection(selection, anchor)
        if sections and self.home_stack.currentWidget() is self.group_scroll:
            bar.setValue(offset)
        self.studio.refresh_header()

    @property
    def category_title(self):
        return "全部文件夹" if self.category is ALL else self.category or "未分类"

    def clear_folder_selection(self):
        self.folder_anchor = None
        for cards in self.folder_views:
            cards.clearSelection()

    def drag_folders(self, source, index, pointer):
        active = index.data(Qt.ItemDataRole.UserRole)
        if active is None or source.visualRect(index).isEmpty():
            return
        items = {active.path: (source, index)}
        for cards in self.folder_views:
            for other in sorted(cards.selectedIndexes(), key=lambda idx: idx.row()):
                entry = other.data(Qt.ItemDataRole.UserRole)
                items.setdefault(entry.path, (cards, other))
        records = [(cards, item, self.folder_card_rect(cards, item)) for cards, item in items.values()]
        pixels = sum(rect.width() * rect.height() * cards.devicePixelRatioF() ** 2 for cards, _, rect in records)
        scale = min(1., math.sqrt(12_000_000 / max(1, pixels)))
        flights = []
        for cards, item, rect in records:
            size = rect.size()
            ratio = cards.devicePixelRatioF() * scale
            image = QPixmap(max(1, round(size.width() * ratio)), max(1, round(size.height() * ratio)))
            image.fill(Qt.GlobalColor.transparent)
            painter = QPainter(image)
            painter.scale(image.width() / size.width(), image.height() / size.height())
            cards.paint_drag_card(painter, item, QRect(QPoint(), size))
            painter.end()
            origin = self.mapFromGlobal(cards.viewport().mapToGlobal(rect.topLeft()))
            flights.append(DragCard(image, origin, size))
        self.begin_drag("folders", [str(path) for path in items], flights, pointer)

    @staticmethod
    def folder_card_rect(cards, item):
        rect = cards.visualRect(item)
        if not rect.isEmpty():
            return rect
        size = cards.gridSize()
        columns = max(1, cards.viewport().width() // size.width())
        row, column = divmod(item.row(), columns)
        point = QPoint(column * size.width() - cards.horizontalScrollBar().value(),
                       row * size.height() - cards.verticalScrollBar().value())
        return QRect(point, size)

    def begin_drag(self, kind, paths, cards, pointer):
        self.finish_drag(refresh_return=False)
        if kind == "folders":
            self.show_lifted_paths({Path(path) for path in paths})
        lift = DragLift(self, cards, self.mapFromGlobal(pointer))
        self.drag = kind, paths, lift
        QApplication.instance().installEventFilter(self)
        self.grabMouse()
        self.track_drag(pointer)

    def category_at(self, pointer, kind, paths):
        clip = self.category_scroll.viewport()
        if not clip.isVisible() or not clip.rect().contains(clip.mapFromGlobal(pointer)):
            return None
        for target in self.category_rows.values():
            if target.isVisible() and target.rect().contains(target.mapFromGlobal(pointer)) and target.accepts(kind, paths):
                return target
        return None

    def track_drag(self, pointer):
        kind, paths, lift = self.drag
        lift.track(self.mapFromGlobal(pointer))
        target = self.category_at(pointer, kind, paths)
        if target is not self.drag_target and self.drag_target is not None:
            self.drag_target.drop_feedback(0)
        self.drag_target = target
        if target is not None:
            target.highlight_drop(kind, target.mapFromGlobal(pointer).y())

    def show_lifted_paths(self, paths):
        for cards in self.folder_views:
            cards.lifted_paths = paths
            cards.viewport().update()

    def finish_drag_return(self, *, refresh=True):
        if self.returning_lift is not None:
            self.returning_lift.finish()
            self.returning_lift = None
            self.show_lifted_paths(set())
        if refresh and self.pending_folder_refresh:
            self.pending_folder_refresh = False
            self.refresh_folders()

    def finish_drag(self, *, fly_back=False, refresh_return=True):
        self.finish_drag_return(refresh=refresh_return and not fly_back)
        if self.drag is None:
            return
        kind, _, lift = self.drag
        self.drag = None
        if self.drag_target is not None:
            self.drag_target.drop_feedback(0)
            self.drag_target = None
        QApplication.instance().removeEventFilter(self)
        if QWidget.mouseGrabber() is self:
            self.releaseMouse()
        if fly_back and kind == "folders":
            self.returning_lift = lift
            lift.fly_back(self.finish_drag_return)
        else:
            lift.finish()
            self.show_lifted_paths(set())

    def eventFilter(self, target, event):
        if self.drag is not None:
            kind = event.type()
            if kind == QEvent.Type.MouseMove:
                if event.buttons() & Qt.MouseButton.LeftButton:
                    self.track_drag(event.globalPosition().toPoint())
                else:
                    self.finish_drag(fly_back=True)
                return True
            if kind == QEvent.Type.MouseButtonRelease and event.button() == Qt.MouseButton.LeftButton:
                payload_kind, paths, _ = self.drag
                pointer = event.globalPosition().toPoint()
                destination = self.category_at(pointer, payload_kind, paths)
                self.track_drag(pointer)
                self.finish_drag(fly_back=payload_kind == "folders")
                if destination is not None:
                    destination.commit_drop(payload_kind, paths, destination.mapFromGlobal(pointer).y())
                return True
            if kind == QEvent.Type.KeyPress and event.key() == Qt.Key.Key_Escape:
                self.finish_drag(fly_back=True)
                return True
            if ((kind == QEvent.Type.WindowDeactivate and target is self.window())
                    or (kind in (QEvent.Type.Hide, QEvent.Type.UngrabMouse) and target is self)):
                self.finish_drag()
        return super().eventFilter(target, event)

    def select_folder(self, cards, index, modifiers):
        flags = QItemSelectionModel.SelectionFlag
        range_select = bool(modifiers & Qt.KeyboardModifier.ShiftModifier)
        additive = bool(modifiers & Qt.KeyboardModifier.ControlModifier)
        anchor = self.folder_anchor if range_select else None
        if not additive:
            for view in self.folder_views:
                view.clearSelection()
        if anchor is not None:
            first, last = sorted([anchor, (self.folder_views.index(cards), index.row())])
            for i in range(first[0], last[0] + 1):
                view = self.folder_views[i]
                model = view.data_model
                start = first[1] if i == first[0] else 0
                end = last[1] if i == last[0] else model.rowCount() - 1
                view.selectionModel().select(QItemSelection(model.index(start), model.index(end)), flags.Select)
        else:
            cards.selectionModel().select(index, flags.Toggle if additive else flags.Select)
            self.folder_anchor = (self.folder_views.index(cards), index.row())
        cards.selectionModel().setCurrentIndex(index, flags.NoUpdate)

    def folder_menu(self, cards, point):
        index = cards.indexAt(point)
        if not index.isValid():
            return
        entry = index.data(Qt.ItemDataRole.UserRole)
        path = entry.path
        menu = QMenu(self)
        menu.addAction("打开文件夹", lambda: self.open_folder(path))
        sort = menu.addMenu("归入分类")
        for name in self.settings.categories:
            item = sort.addAction(name, lambda name=name: self.assign([path], name))
            item.setEnabled(normalized(path) not in {normalized(value) for value in self.settings.categories[name]})
        sort.addAction("移至未分类", lambda: self.assign([path], UNFILED))
        if self.category:
            menu.addAction("从当前分类移除", lambda: self.unassign(path, self.category))
        menu.addSeparator()
        menu.addAction("设置封面…", lambda: self.choose_cover(path))
        menu.addAction("重置封面", lambda: self.set_cover(path))
        menu.addAction("在资源管理器打开", lambda: reveal(path))
        menu.addAction("移入回收站…", lambda: self.recycle_folder(path))
        menu.exec(cards.viewport().mapToGlobal(point))

    def unassign(self, path, category):
        self.preserve_category_date(category)
        self.settings.categories[category] = [item for item in self.settings.categories[category]
                                              if normalized(item) != normalized(path)]
        self.category_changed(membership=True)

    def choose_cover(self, folder):
        photos = self.grouped.get(normalized(folder), [])
        if not photos:
            return error_dialog(self, "无法设置封面", "此文件夹没有可用的媒体。")
        selected, ok = ask_item(self, "设置文件夹封面", "选择此目录中的文件", [p.path.name for p in photos])
        if ok:
            self.set_cover(folder, selected)

    def set_cover(self, folder, name=None):
        key = normalized(folder)
        if name:
            self.settings.covers[key] = name
        else:
            self.settings.covers.pop(key, None)
        self.studio.save_settings()
        cover = folder_cover_photo(self.grouped.get(key, []), name)
        self.studio.folders = [replace(item, cover=cover) if normalized(item.path) == key else item
                               for item in self.studio.folders]
        self.studio.library_changed.emit()

    def recycle_folder(self, folder):
        try:
            path = checked_folder(folder, self.settings.roots)
            identity = path.lstat()
            resolved = path.resolve(strict=True)
        except (OSError, ValueError) as error:
            return error_dialog(self, "无法移入回收站", error)
        if not confirm(self, "移入回收站", f"将整个文件夹及其内容移入回收站？\n\n{path}"):
            return
        try:
            current = checked_folder(path, self.settings.roots).lstat()
            if path.resolve(strict=True) != resolved or (current.st_dev, current.st_ino) != (identity.st_dev, identity.st_ino):
                raise OSError("确认期间文件夹已变更，请刷新后重试。")
            if not QFile.moveToTrash(str(path)):
                raise OSError("Windows 无法将此文件夹移入回收站。")
        except (OSError, ValueError) as error:
            error_dialog(self, "无法移入回收站", error)
        else:
            self.studio.scan_library()

    def open_folder(self, path, wanted=None):
        path = Path(path)
        same = self.folder is not None and normalized(self.folder) == normalized(path)
        if same and wanted is None:
            return
        previous = capture_slide(self.stack, wanted is None and self.stack.currentWidget() is self.home)
        self.folder = path
        self.path = wanted
        if not same:
            self.records = {}
            self.photo_cards.clearSelection()
        self.clear_library_search()
        self.stack.setCurrentWidget(self.detail)
        self.set_single(False)
        self.refresh_photos()
        self.refresh_records()
        self.photo_cards.setFocus()
        play_slide(previous, QPoint(1, 0))

    def go_home(self, *, animate=False):
        previous = capture_slide(self.stack, animate and self.stack.currentWidget() is self.detail)
        self.folder = self.path = None
        self.records_revision += 1
        self.records = {}
        self.clear_library_search()
        self.preview.set_path(None)
        self.inspector.set_path(None)
        self.stack.setCurrentWidget(self.home)
        self.refresh_folders()
        play_slide(previous, QPoint(-1, 0))

    def clear_library_search(self):
        self.keyword = ""
        self.studio.searches["library"] = ""
        if self.studio.current_page == "library":
            self.studio.clear_search()

    @staticmethod
    def _matches_search(path, record, terms):
        if not terms:
            return True
        haystack_parts = [path.name]
        if record:
            for field in ("caption_text", "positive", "negative", "model", "sampler"):
                value = record.get(field)
                if value:
                    haystack_parts.append(str(value))
            loras = record.get("loras")
            if loras:
                haystack_parts.extend(str(item.get("name") or "") for item in loras if isinstance(item, dict))
        haystack = " ".join(haystack_parts).casefold()
        return all(term in haystack for term in terms)

    def refresh_photos(self):
        if self.folder is None:
            return
        raw = self.keyword.strip().casefold()
        terms = [part for part in raw.replace("，", ",").replace(",", " ").split() if part]
        entries = []
        for item in self.grouped.get(normalized(self.folder), []):
            record = self.records.get(normalized(item.path), {})
            if self._matches_search(item.path, record, terms):
                entries.append(photo_entry(item.path, record, item.modified, item.kind))
        self.refreshing = True
        for inventory in (self.photo_cards, self.film):
            inventory.set_entries(entries, preserve=inventory is self.photo_cards)
            if not inventory.focus_path(self.path) and entries:
                inventory.setCurrentIndex(inventory.data_model.index(0))
        self.refreshing = False
        self.photo_selected(self.photo_cards)
        self.detail_count.setText(f"{len(entries)} 项")
        self.studio.refresh_header()

    def refresh_records(self):
        folder = self.folder
        self.records_revision += 1
        revision = self.records_revision

        def work(progress):
            return {record["path"]: record for record in self.studio.index.query({"folder_keys": [folder]})}

        def done(records, error):
            if self.folder == folder and revision == self.records_revision:
                if error:
                    return self.studio.notify(f"无法读取文件夹索引 · {error}", "danger")
                self.records = records
                self.refresh_photos()

        self.studio.jobs.run(work, done)

    def photo_selected(self, inventory):
        if self.refreshing:
            return
        item = inventory.current_entry()
        path = item.path if item else None
        self.refreshing = True
        for other in (self.photo_cards, self.film):
            if other is not inventory:
                other.focus_path(path)
        self.refreshing = False
        self.path = path
        self.inspector.set_path(path)
        if self.single:
            self.preview.set_path(path)
        self.update_single_controls()


def photo_entry(path, record, stamp=None, kind="image"):
    width, height = record.get("width"), record.get("height")
    summary = f"{width} × {height}" if width and height else path.parent.name
    flag = record.get("flag")
    if flag:
        summary += "  ·  " + ("保留" if flag == "pick" else "废片")
    badges = (path.suffix.lstrip(".").upper(),)
    return Entry(path, path.name, summary, stamp=stamp, badges=badges, kind=kind)
