"""Interactive XY comparison matrix backed by the stage-one compositor."""

import re
from dataclasses import asdict, fields
from pathlib import Path

from PySide6.QtCore import (QItemSelection, QItemSelectionModel, QPointF, QRectF, QSize,
                            QSignalBlocker, QTimer, Qt)
from PySide6.QtGui import QColor, QPainter, QPainterPath, QPixmap
from PySide6.QtWidgets import (QApplication, QCheckBox, QDialog, QGridLayout,
                               QMenu, QSizePolicy, QSplitter, QWidget)

import xy_grid
from library import IMAGE_EXTENSIONS, normalized

from .dialogs import exec_dialog
from .compare_view import compare_images
from .gallery_picker import pick_gallery_images
from .icons import icon
from .theme import colors, mono
from .thumb_loader import pixels
from .widgets import (ALIGN, Cards, Entry, button, choose_export, combo, coord_color, crop_pixmap, error_dialog,
                      field, label, labelled, layout, number, panel, pill, read_mime,
                      row, rule, scroll, select, start_drag)

EXPORTS = [("PNG (*.png)", ".png"), ("JPEG (*.jpg *.jpeg)", ".jpg"), ("WebP (*.webp)", ".webp")]
PRESETS = [("深炭", "#111318"), ("纯黑", "#000000"), ("纯白", "#FFFFFF")]
INKS = [("雾白", "#F3F5F8"), ("纯黑", "#000000"), ("纯白", "#FFFFFF"), ("深炭", "#111318")]


def coord(r, c):
    return f"R{r + 1}·C{c + 1}"


class CanvasPreview(QWidget):
    def __init__(self, action=None):
        super().__init__()
        self.pixmap = QPixmap()
        self.action = action
        self.message = "填入图片后预览对比图"
        policy = self.sizePolicy()
        policy.setHeightForWidth(True)
        self.setSizePolicy(policy)
        if action:
            self.setCursor(Qt.CursorShape.PointingHandCursor)

    def sizeHint(self):
        return QSize(280, self.heightForWidth(280))

    def heightForWidth(self, width):
        if self.pixmap.isNull():
            return 136
        return round(max(0, width - 2) * self.pixmap.height() / self.pixmap.width()) + 2

    def paintEvent(self, event):
        painter = QPainter(self)
        p = colors(self)
        painter.setRenderHints(QPainter.RenderHint.Antialiasing | QPainter.RenderHint.SmoothPixmapTransform)
        area = QRectF(self.rect()).adjusted(0.5, .5, -.5, -.5)
        painter.setBrush(QColor(p.well))
        painter.setPen(QColor(p.border))
        painter.drawRoundedRect(area, 8, 8)
        if self.pixmap.isNull():
            painter.setPen(QColor(p.muted))
            painter.drawText(area.adjusted(8, 0, -8, 0), ALIGN.AlignCenter | Qt.TextFlag.TextWordWrap, self.message)
        else:
            image = QRectF(self.rect()).adjusted(1, 1, -1, -1)
            clip = QPainterPath()
            clip.addRoundedRect(image, 7, 7)
            painter.setClipPath(clip)
            crop_pixmap(painter, image, self.pixmap, "contain")

    def set_pixmap(self, pixmap):
        self.pixmap = pixmap
        self.updateGeometry()
        self.update()

    def mouseReleaseEvent(self, event):
        if self.action and not self.pixmap.isNull() and event.button() == Qt.MouseButton.LeftButton:
            self.action()


class SlotImage(QWidget):
    def __init__(self, slot):
        super().__init__(slot)
        self.slot = slot
        self.key = None
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        slot.studio_view.studio.thumbs.ready.connect(self.loaded)

    def loaded(self, key):
        if key == self.key:
            self.update()

    def paintEvent(self, event):
        slot = self.slot
        p = colors(self)
        painter = QPainter(self)
        painter.setRenderHints(QPainter.RenderHint.Antialiasing | QPainter.RenderHint.SmoothPixmapTransform)
        rect = QRectF(self.rect())
        painter.setClipRect(rect)
        if self.key:
            crop_pixmap(painter, rect, slot.studio_view.studio.thumbs.pixmap(self.key))
        else:
            icon("plus", p.accent_text if slot.is_active() else p.muted, 22).paint(painter, self.rect(), ALIGN.AlignCenter)
        painter.setFont(mono(10))
        coordinate = coord(slot.r, slot.c)
        pill(painter, QPointF(6, 5), coordinate, coord_color(coordinate))


class MatrixSlot(QWidget):
    def __init__(self, view, r, c):
        super().__init__()
        self.r, self.c, self.studio_view = r, c, view
        self.press = None
        self.setAcceptDrops(True)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setMinimumSize(132, 121)
        self.setMaximumHeight(258)
        box = layout(self, margin=4, spacing=0)
        self.image = SlotImage(self)
        self.image.setMinimumHeight(64)
        box.addWidget(self.image, 1)
        self.filename = label("", "muted")
        self.filename.setFixedHeight(19)
        self.filename.setIndent(3)
        self.filename.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.axes = label("", "muted")
        self.axes.setFixedHeight(17)
        self.axes.setIndent(3)
        self.axes.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        box.addWidget(self.filename)
        box.addWidget(self.axes)
        self.clear = button(glyph="close", action=lambda: view.clear_slot(r, c), tool=True)
        self.clear.setParent(self)
        self.clear.setProperty("studioIconSize", 12)
        self.clear.setFixedSize(23, 23)
        self.clear.setToolTip("清空此格")
        self.clear.setProperty("role", "slotClose")
        self.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.customContextMenuRequested.connect(self.menu)
        self.refresh()

    def paintEvent(self, event):
        p = colors(self)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(QColor(p.accent if self.is_active() or self.underMouse() else p.border))
        painter.setBrush(QColor(p.selected if self.is_active() else p.well))
        painter.drawRoundedRect(QRectF(self.rect()).adjusted(.5, .5, -.5, -.5), 8, 8)
        if self.is_active():
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawRoundedRect(QRectF(self.rect()).adjusted(1.5, 1.5, -1.5, -1.5), 7, 7)

    def is_active(self):
        return self.studio_view.active_slot == (self.r, self.c)

    def current_path(self):
        cells = self.studio_view.cells
        return cells[self.r][self.c] if self.r < len(cells) and self.c < len(cells[self.r]) else None

    def refresh(self):
        if self.r >= len(self.studio_view.y_labels) or self.c >= len(self.studio_view.x_labels):
            return
        path = self.current_path()
        self.image.key = self.studio_view.studio.thumbs.request(path, (448, 320)) if path else None
        description = self.studio_view.axes_text(self.r, self.c)
        self.setToolTip(f"{coord(self.r, self.c)} · {description}\n{path if path else '点击设为活动槽位，或拖入图片'}")
        self.clip_label(self.filename, path.name if path else "空槽位")
        self.clip_label(self.axes, description)
        self.clear.setVisible(path is not None)
        self.image.update()
        self.update()

    def clip_label(self, widget, text):
        widget.setText(widget.fontMetrics().elidedText(text, Qt.TextElideMode.ElideRight, max(85, self.width() - 12)))

    def resizeEvent(self, event):
        self.clear.move(self.width() - 29, 8)
        self.refresh()

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self.studio_view.commit_dimensions()
            self.press = event.position()
            self.studio_view.activate(self.r, self.c)

    def mouseReleaseEvent(self, event):
        self.press = None

    def mouseMoveEvent(self, event):
        if self.press is not None and self.current_path() and (event.position() - self.press).manhattanLength() >= QApplication.startDragDistance():
            self.press = None
            start_drag(self, "slot", [self.r, self.c])

    def dragEnterEvent(self, event):
        if read_mime(event.mimeData())[0] in ("images", "slot") or event.mimeData().hasUrls():
            event.acceptProposedAction()

    def dragMoveEvent(self, event):
        self.dragEnterEvent(event)

    def dropEvent(self, event):
        kind, data = read_mime(event.mimeData())
        if (kind == "slot" and len(data) == 2 and all(type(i) is int for i in data) and
                tuple(data) in self.studio_view.slots and
                (event.source() is None or event.source() in self.studio_view.slots.values())):
            self.studio_view.swap(tuple(data), (self.r, self.c))
        elif kind == "images" and data:
            self.studio_view.drop_image(self.r, self.c, Path(data[0]))
        elif event.mimeData().hasUrls():
            valid = [Path(url.toLocalFile()) for url in event.mimeData().urls() if url.isLocalFile()]
            if valid:
                self.studio_view.drop_image(self.r, self.c, valid[0])
        else:
            return
        event.acceptProposedAction()

    def menu(self, point):
        menu = QMenu(self)
        menu.addAction("从图库替换图片…", lambda: self.studio_view.choose_replacement(self.r, self.c))
        item = menu.addAction("清空此格", lambda: self.studio_view.clear_slot(self.r, self.c))
        item.setEnabled(self.current_path() is not None)
        menu.exec(self.mapToGlobal(point))


class XYStudio(QWidget):
    def __init__(self, studio):
        super().__init__()
        self.studio = studio
        self.pool = {}
        self.compare_selection = []
        self.cells = [[None] * 3 for _ in range(2)]
        self.x_labels = ["X1", "X2", "X3"]
        self.y_labels = ["Y1", "Y2"]
        self.active_slot = (0, 0)
        self.slots = {}
        self.revision = 0
        self.rendering = False
        self.exporting = False
        self.preview_ready = False
        self.preview_timer = QTimer(self, interval=240, singleShot=True)
        self.preview_timer.timeout.connect(self.render_preview)
        self.resize_timer = QTimer(self, interval=0, singleShot=True)
        self.resize_timer.timeout.connect(self.dimensions_changed)
        outer = QSplitter()
        layout(self).addWidget(outer)
        outer.addWidget(self.build_pool())
        outer.addWidget(self.build_matrix())
        outer.addWidget(self.build_output())
        outer.setStretchFactor(1, 1)
        outer.setSizes([252, 758, 334])
        self.restore(studio.settings.last_xy_spec)
        self.rebuild_matrix()
        self.update_pool()
        self.schedule()

    def build_pool(self):
        side = panel()
        side.setMinimumWidth(221)
        side.setMaximumWidth(354)
        box = layout(side, margin=11, spacing=8)
        self.pool_count = label("0 张", "badge")
        box.addLayout(row(label("对比候选池", "heading"), self.pool_count, None))
        self.add_images = button("添加图片", self.choose_images, glyph="plus")
        box.addWidget(self.add_images)
        self.compare_button = button("双图对比", self.compare_pool, glyph="panel")
        self.compare_button.setToolTip("Ctrl + 单击选两张图（左上角 1 为卷帘左侧/上层，2 为右侧/下层），选第三张时自动取消最早的选择")
        box.addWidget(self.compare_button)
        self.pool_cards = Cards(self.studio.thumbs, width=96, multi=True, name_elide=Qt.TextElideMode.ElideLeft)
        self.pool_cards.enable_drag("images")
        self.pool_cards.clicked.connect(self.click_pool_card)
        self.pool_cards.selectionModel().selectionChanged.connect(self.limit_pool_selection)
        self.pool_cards.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.pool_cards.customContextMenuRequested.connect(self.pool_menu)
        box.addWidget(self.pool_cards, 3)
        box.addLayout(row(button("按行填充", lambda: self.auto_fill("row")),
                          button("按列填充", lambda: self.auto_fill("column"))))
        box.addLayout(row(button("清空网格", self.clear_cells), button("清空候选池", self.clear_pool)))
        return side

    def build_matrix(self):
        widget = QWidget()
        box = layout(widget, margin=12, spacing=9)
        self.active_description = label("", "accent")
        self.active_description.setWordWrap(True)
        box.addLayout(row(label("对比矩阵", "heading"), None,
                          button("批量表头", self.edit_headers),
                          button("转置", self.transpose, glyph="transpose")))
        self.title = field("例如：训练轮次与 LoRA 权重对比")
        self.x_name = field("X 轴名称")
        self.y_name = field("Y 轴名称")
        self.rows = number(1, 12, 2)
        self.cols = number(1, 12, 3)
        self.rows.setKeyboardTracking(False)
        self.cols.setKeyboardTracking(False)
        self.rows.setToolTip("行数")
        self.cols.setToolTip("列数")
        box.addLayout(row(label("总标题", "muted"), self.title, label("行", "muted"), self.rows,
                          label("列", "muted"), self.cols))
        box.addLayout(row(label("X 轴", "muted"), self.x_name, label("Y 轴", "muted"), self.y_name))
        box.addWidget(self.active_description)
        self.matrix_area = scroll(QWidget(), "bg")
        box.addWidget(self.matrix_area, 1)
        box.addWidget(label("单击候选图填槽  ·  Ctrl + 单击选两张对比  ·  拖动可交换槽位", "muted"))
        for item in (self.title, self.x_name, self.y_name):
            item.textChanged.connect(self.schedule)
        self.rows.valueChanged.connect(lambda _: self.resize_timer.start())
        self.cols.valueChanged.connect(lambda _: self.resize_timer.start())
        return widget

    def build_output(self):
        widget = panel()
        widget.setMinimumWidth(249)
        widget.setMaximumWidth(355)
        box = layout(widget, margin=12, spacing=9)
        box.addWidget(label("样式与导出", "heading"))
        box.addWidget(label("单元格尺寸", "muted"))
        self.cell_width, self.cell_height = number(32, 4096, 512), number(32, 4096, 512)
        for item, title in ((self.cell_width, "单元格宽度"), (self.cell_height, "单元格高度")):
            item.setAccessibleName(title)
            item.setToolTip(title)
            item.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        dimensions = QGridLayout()
        dimensions.setHorizontalSpacing(4)
        dimensions.addWidget(self.cell_width, 0, 0)
        dimensions.addWidget(label("×", "muted"), 0, 1, ALIGN.AlignCenter)
        dimensions.addWidget(self.cell_height, 0, 2)
        dimensions.setColumnStretch(0, 1)
        dimensions.setColumnStretch(2, 1)
        box.addLayout(dimensions)
        self.fit = labelled(box, "图像适应", combo([("完整保留 · contain", "contain"), ("裁切铺满 · cover", "cover")]))
        options = QGridLayout()
        options.setHorizontalSpacing(dimensions.horizontalSpacing() * 2 + self.fontMetrics().horizontalAdvance("×"))
        options.setVerticalSpacing(4)
        self.padding, self.font_size = number(0, 256, 16), number(8, 200, 24)
        for column, (title, item) in enumerate((("间距", self.padding), ("字号", self.font_size))):
            heading = label(title, "muted")
            heading.setBuddy(item)
            options.addWidget(heading, 0, column)
            options.addWidget(item, 1, column)
            options.setColumnStretch(column, 1)
        box.addLayout(options)
        self.bg = labelled(box, "背景色", combo(PRESETS))
        self.ink = labelled(box, "文字色", combo(INKS))
        self.coords = QCheckBox("显示格子坐标")
        self.coords.setChecked(True)
        box.addWidget(self.coords)
        box.addWidget(rule())
        self.size_note = label("", "badge")
        box.addLayout(row(label("实时预览", "heading"), None, self.size_note))
        self.preview = CanvasPreview(self.enlarge)
        box.addWidget(self.preview)
        self.status = label("", "muted")
        self.status.setWordWrap(True)
        box.addWidget(self.status)
        self.export_button = button("导出高清对比图", self.export, glyph="download", role="primary")
        box.addWidget(self.export_button)
        box.addStretch()
        for item in (self.cell_width, self.cell_height, self.padding, self.font_size):
            item.valueChanged.connect(self.schedule)
        for item in (self.bg, self.ink, self.fit):
            item.currentIndexChanged.connect(self.schedule)
        self.bg.activated.connect(lambda _: select(self.ink, "#111318" if self.bg.currentData() == "#FFFFFF" else "#F3F5F8"))
        self.coords.toggled.connect(self.schedule)
        return widget

    def restore(self, data):
        if not isinstance(data, dict):
            return
        allowed = {item.name for item in fields(xy_grid.XYGridSpec)}
        try:
            spec = xy_grid.XYGridSpec(**{key: value for key, value in data.items() if key in allowed})
            row_count, col_count = len(spec.y_labels), len(spec.x_labels)
            if not 1 <= row_count <= 12 or not 1 <= col_count <= 12:
                return
            cells = [[Path(path) if path else None for path in line] for line in spec.cells]
            if len(cells) != row_count or any(len(line) != col_count for line in cells):
                return
            self.cells = cells
            for value in [*data.get("pool", []), *(p for line in cells for p in line if p)]:
                path = Path(value)
                self.pool[normalized(path)] = path
            self.x_labels, self.y_labels = list(map(str, spec.x_labels)), list(map(str, spec.y_labels))
            for widget, value in ((self.title, spec.title), (self.x_name, spec.x_axis_name), (self.y_name, spec.y_axis_name)):
                widget.setText(value)
            for widget, value in ((self.rows, row_count), (self.cols, col_count), (self.padding, spec.padding),
                                  (self.cell_width, spec.cell_width), (self.cell_height, spec.cell_height),
                                  (self.font_size, spec.font_size)):
                with QSignalBlocker(widget):
                    widget.setValue(value)
            for widget, value in ((self.fit, spec.fit_mode), (self.bg, spec.bg_color), (self.ink, spec.text_color)):
                select(widget, value)
            self.coords.setChecked(spec.show_cell_coords)
        except (TypeError, ValueError, AttributeError):
            return

    def choose_images(self):
        paths = pick_gallery_images(self.add_images, self.studio)
        if paths:
            self.add_paths(paths)

    def click_pool_card(self, index):
        modifiers = QApplication.keyboardModifiers()
        if not modifiers & (Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.ShiftModifier):
            self.fill_from_pool(index.data(Qt.ItemDataRole.UserRole).path)

    def limit_pool_selection(self):
        selection = self.pool_cards.selectionModel()
        indexes = {index.data(Qt.ItemDataRole.UserRole).path: index for index in selection.selectedIndexes()}
        ordered = [path for path in dict.fromkeys([*self.compare_selection, *indexes]) if path in indexes]
        self.compare_selection = ordered[-2:]
        if len(ordered) > 2:
            keep = QItemSelection()
            for path in self.compare_selection:
                keep.select(indexes[path], indexes[path])
            with QSignalBlocker(selection):
                selection.select(keep, QItemSelectionModel.SelectionFlag.ClearAndSelect)
            self.pool_cards.viewport().update()
        self.pool_cards.set_order_badges(self.compare_selection)
        self.compare_button.setEnabled(len(self.compare_selection) == 2)

    def compare_pool(self):
        if len(self.compare_selection) == 2:
            compare_images(self, self.studio, self.compare_selection[:])

    def add_paths(self, paths):
        for value in paths:
            path = Path(value).absolute()
            if path.is_file() and path.suffix.lower() in IMAGE_EXTENSIONS:
                self.pool.setdefault(normalized(path), path)
        self.update_pool()
        self.schedule()

    def positions(self):
        result = {}
        for r, line in enumerate(self.cells):
            for c, path in enumerate(line):
                if path:
                    result.setdefault(normalized(path), []).append(coord(r, c))
        return result

    def update_pool(self):
        positions = self.positions()
        entries = []
        for key, path in self.pool.items():
            coords = tuple(positions.get(key, []))
            badges = coords if len(coords) <= 2 else (coords[0], f"+{len(coords) - 1} 格")
            entries.append(Entry(path, path.name, path.parent.name, badges=badges))
        selection = self.pool_cards.selectionModel()
        current = self.pool_cards.current_entry()
        self.compare_selection = [path for path in self.compare_selection if normalized(path) in self.pool]
        with QSignalBlocker(selection):
            self.pool_cards.set_entries(entries)
            flags = QItemSelectionModel.SelectionFlag
            for row_number, entry in enumerate(entries):
                index = self.pool_cards.data_model.index(row_number)
                if entry.path in self.compare_selection:
                    selection.select(index, flags.Select)
                if current and entry.path == current.path:
                    selection.setCurrentIndex(index, flags.NoUpdate)
        self.pool_cards.set_order_badges(self.compare_selection)
        self.compare_button.setEnabled(len(self.compare_selection) == 2)
        self.pool_count.setText(f"{len(entries)} 张")
        self.studio.refresh_header()

    def pool_menu(self, point):
        index = self.pool_cards.indexAt(point)
        if not index.isValid():
            return
        path = index.data(Qt.ItemDataRole.UserRole).path
        menu = QMenu(self)
        menu.addAction("从候选池及网格移除", lambda: self.remove_path(path))
        menu.exec(self.pool_cards.viewport().mapToGlobal(point))

    def remove_path(self, path):
        key = normalized(path)
        self.pool.pop(key, None)
        self.cells = [[None if item and normalized(item) == key else item for item in line] for line in self.cells]
        self.changed_cells()

    def axes_text(self, r, c):
        return f"行 {self.y_labels[r]}  |  列 {self.x_labels[c]}"

    def activate(self, r, c):
        if (r, c) not in self.slots:
            return
        previous = self.active_slot
        self.active_slot = (r, c)
        for key in {previous, self.active_slot}:
            if key in self.slots:
                self.slots[key].refresh()
        self.update_active()
        path = self.cells[r][c]
        if path is not None:
            for row_number, entry in enumerate(self.pool_cards.data_model.entries):
                if entry.path == path:
                    self.pool_cards.scrollTo(self.pool_cards.data_model.index(row_number))
                    break

    def update_active(self):
        r, c = self.active_slot
        self.active_description.setText(f"正在填入：第 {r + 1} 行 第 {c + 1} 列 ({coord(r, c)}) · "
                                        f"{self.y_labels[r]} / {self.x_labels[c]}")
        self.active_description.setToolTip("网格已填满。点击候选图会替换当前槽位。"
                                           if all(path for line in self.cells for path in line)
                                           else "点击候选图填入当前槽位，然后跳到下一处空槽。")

    def fill_from_pool(self, path):
        r, c = self.active_slot
        self.cells[r][c] = path
        order = [(rr, cc) for rr, line in enumerate(self.cells) for cc in range(len(line))]
        start = order.index((r, c))
        self.active_slot = next(((rr, cc) for rr, cc in order[start + 1:] + order[:start]
                                 if self.cells[rr][cc] is None), (r, c))
        self.changed_cells()

    def drop_image(self, r, c, path):
        path = path.absolute()
        if path.is_file() and path.suffix.lower() in IMAGE_EXTENSIONS:
            self.pool.setdefault(normalized(path), path)
            self.cells[r][c] = path
            self.active_slot = (r, c)
            self.changed_cells()

    def choose_replacement(self, r, c):
        paths = pick_gallery_images(self.slots[r, c], self.studio, multiple=False)
        if paths:
            self.drop_image(r, c, paths[0])

    def swap(self, source, target):
        r, c = source
        rr, cc = target
        self.cells[r][c], self.cells[rr][cc] = self.cells[rr][cc], self.cells[r][c]
        self.active_slot = target
        self.changed_cells()

    def auto_fill(self, order):
        self.cells = xy_grid.auto_fill_cells(list(self.pool.values()), self.rows.value(), self.cols.value(), order)
        self.active_slot = next(((r, c) for r, line in enumerate(self.cells) for c, path in enumerate(line)
                                 if not path), (0, 0))
        self.changed_cells()

    def clear_slot(self, r, c):
        self.cells[r][c] = None
        self.active_slot = (r, c)
        self.changed_cells()

    def clear_cells(self):
        self.cells = [[None] * self.cols.value() for _ in range(self.rows.value())]
        self.active_slot = (0, 0)
        self.changed_cells()

    def clear_pool(self):
        self.pool.clear()
        self.clear_cells()

    def changed_cells(self):
        for slot in self.slots.values():
            slot.refresh()
        self.update_active()
        self.update_pool()
        self.schedule()

    def dimensions_changed(self, *_):
        rows, cols = self.rows.value(), self.cols.value()
        if (rows, cols) == (len(self.cells), len(self.cells[0])):
            return
        self.cells = [[self.cells[r][c] if r < len(self.cells) and c < len(self.cells[r]) else None
                       for c in range(cols)] for r in range(rows)]
        self.x_labels = (self.x_labels + [f"X{i + 1}" for i in range(len(self.x_labels), cols)])[:cols]
        self.y_labels = (self.y_labels + [f"Y{i + 1}" for i in range(len(self.y_labels), rows)])[:rows]
        r, c = self.active_slot
        self.active_slot = min(r, rows - 1), min(c, cols - 1)
        self.rebuild_matrix()
        self.changed_cells()

    def remap_paths(self, moves):
        if not (any(path in moves for path in self.pool.values()) or
                any(path in moves for line in self.cells for path in line)):
            return
        paths = [moves.get(path, path) for path in self.pool.values()]
        self.pool = {normalized(path): path for path in paths}
        self.compare_selection = [moves.get(path, path) for path in self.compare_selection]
        self.cells = [[moves.get(path, path) for path in line] for line in self.cells]
        self.changed_cells()

    def transpose(self):
        self.cells = [list(line) for line in zip(*self.cells)]
        self.x_labels, self.y_labels = self.y_labels, self.x_labels
        self.active_slot = self.active_slot[::-1]
        with QSignalBlocker(self.rows), QSignalBlocker(self.cols):
            self.rows.setValue(len(self.y_labels))
            self.cols.setValue(len(self.x_labels))
        x, y = self.x_name.text(), self.y_name.text()
        self.x_name.setText(y)
        self.y_name.setText(x)
        self.rebuild_matrix()
        self.changed_cells()

    def edit_headers(self):
        dialog = QDialog(self)
        dialog.setWindowTitle("批量填写行列标签")
        dialog.resize(480, 170)
        box = layout(dialog, margin=16)
        x = labelled(box, "X 列标签（逗号分隔）", field(value=", ".join(self.x_labels)))
        y = labelled(box, "Y 行标签（逗号分隔）", field(value=", ".join(self.y_labels)))
        box.addLayout(row(None, button("取消", dialog.reject), button("应用", dialog.accept, role="primary")))
        if exec_dialog(dialog):
            for axis, widget, entries in (("X", x, self.x_labels), ("Y", y, self.y_labels)):
                values = [value.strip() for value in re.split(r"[,，]", widget.text())]
                entries[:] = [values[i] if i < len(values) else f"{axis}{i + 1}" for i in range(len(entries))]
            self.rebuild_matrix()
            self.changed_cells()
        dialog.deleteLater()

    def rebuild_matrix(self):
        previous = self.matrix_area.takeWidget()
        if previous is not None:
            previous.hide()
            previous.deleteLater()
        widget = QWidget()
        grid = QGridLayout(widget)
        grid.setContentsMargins(0, 0, 5, 5)
        grid.setSpacing(6)
        grid.addWidget(label("Y / X", "muted"), 0, 0)
        self.x_fields, self.y_fields = [], []
        for axis, labels, widgets in (("x", self.x_labels, self.x_fields), ("y", self.y_labels, self.y_fields)):
            for i, value in enumerate(labels):
                item = field(f"{axis.upper()}{i + 1}", value)
                item.setToolTip(f"{axis.upper()} 轴标签 {i + 1}")
                item.setMaximumWidth(94 if axis == "y" else 16777215)
                item.setMinimumWidth(62)
                item.textChanged.connect(lambda text, i=i, labels=labels: self.axis_changed(labels, i, text))
                widgets.append(item)
                grid.addWidget(item, 0 if axis == "x" else i + 1, i + 1 if axis == "x" else 0)
        self.slots = {}
        for r, line in enumerate(self.cells):
            for c, _ in enumerate(line):
                slot = MatrixSlot(self, r, c)
                self.slots[r, c] = slot
                grid.addWidget(slot, r + 1, c + 1)
                grid.setColumnStretch(c + 1, 1)
                grid.setRowStretch(r + 1, 1)
        # A tall workspace leaves enough room for image cards without stretching two rows to poster size.
        grid.setRowStretch(len(self.cells) + 1, 1)
        self.matrix_area.setWidget(widget)
        self.update_active()

    def axis_changed(self, labels, i, text):
        labels[i] = text
        self.changed_cells()

    def spec(self):
        return xy_grid.XYGridSpec(rows=len(self.cells), cols=len(self.cells[0]),
                                  x_axis_name=self.x_name.text(), y_axis_name=self.y_name.text(),
                                  x_labels=self.x_labels[:], y_labels=self.y_labels[:],
                                  cells=[line[:] for line in self.cells], title=self.title.text(),
                                  cell_width=self.cell_width.value(), cell_height=self.cell_height.value(),
                                  padding=self.padding.value(), fit_mode=self.fit.currentData(),
                                  bg_color=self.bg.currentData(), text_color=self.ink.currentData(),
                                  show_cell_coords=self.coords.isChecked(), font_size=self.font_size.value())

    def persist(self):
        self.studio.settings.last_xy_spec = {**asdict(self.spec()), "pool": list(self.pool.values())}

    def schedule(self, *_):
        self.revision += 1
        self.preview_ready = False
        self.preview_timer.start()
        self.persist()
        self.studio.settings_dirty.start()

    def render_preview(self):
        if self.rendering:
            return
        revision, spec = self.revision, self.spec()
        count = sum(path is not None for line in spec.cells for path in line)
        self.size_note.setText(f"{len(spec.y_labels)} × {len(spec.x_labels)}")
        self.export_button.setEnabled(bool(count) and not self.exporting)
        if not count:
            self.preview.set_pixmap(QPixmap())
            self.status.setText("等待填入图片")
            return
        self.status.setText("正在生成预览…")
        self.rendering = True

        def done(image, error):
            self.rendering = False
            if revision != self.revision:
                self.preview_timer.start()
                return
            if error:
                self.preview.set_pixmap(QPixmap())
                self.status.setText(str(error))
            else:
                self.preview.set_pixmap(QPixmap.fromImage(image))
                self.preview_ready = True
                self.status.setText(f"已放入 {count} / {len(spec.y_labels) * len(spec.x_labels)} 格  ·  点击预览可放大")

        self.studio.jobs.run(lambda progress: pixels(xy_grid.build_xy_grid(spec, preview_max_side=720)), done)

    def commit_dimensions(self):
        self.rows.interpretText()
        self.cols.interpretText()

    def enlarge(self):
        self.commit_dimensions()
        self.resize_timer.stop()
        self.dimensions_changed()
        dialog = QDialog(self)
        dialog.setWindowTitle("对比图预览")
        dialog.resize(990, 696)
        canvas = CanvasPreview()
        canvas.set_pixmap(self.preview.pixmap)
        layout(dialog, margin=12).addWidget(canvas, 1)
        current = self.spec()
        done = False

        def render(pixmap, error):
            if not done and not error:
                canvas.set_pixmap(QPixmap.fromImage(pixmap))

        self.studio.jobs.run(lambda progress: pixels(xy_grid.build_xy_grid(current, preview_max_side=1600)), render)
        exec_dialog(dialog)
        done = True
        dialog.deleteLater()

    def export(self, target=None):
        self.commit_dimensions()
        self.resize_timer.stop()
        self.dimensions_changed()
        if self.exporting or not any(path for line in self.cells for path in line):
            return
        if not isinstance(target, (Path, str)):
            target = choose_export(self, "导出高清对比图", Path.home() / "对比图.png", EXPORTS)
        if not target:
            return
        spec = self.spec()
        self.exporting = True
        self.export_button.setEnabled(False)

        def done(result, error):
            self.exporting = False
            self.export_button.setEnabled(any(path for line in self.cells for path in line))
            if error:
                error_dialog(self, "无法导出对比图", error)
            else:
                self.studio.notify(f"已导出 {result.name}", "success")

        self.studio.jobs.run(lambda progress: xy_grid.export_xy_grid(spec, Path(target)), done)
