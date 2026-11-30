"""SQLite-backed compound search with batch review actions."""

from pathlib import Path

from PySide6.QtCore import QSignalBlocker, QTimer, Qt
from PySide6.QtWidgets import QCheckBox, QMenu, QSplitter, QWidget

from .dialogs import confirm
from .inspector import InspectorPanel
from .library_view import photo_entry
from .widgets import (Cards, SearchField, Segments, button, combo, error_dialog, label, labelled,
                      layout, number, panel, recycle_file, row, rule, scroll, select)

ORIENTATIONS = [("全部", ""), ("竖图", "portrait"), ("横图", "landscape"), ("方图", "square")]
FLAGS = [("全部标记", "all"), ("仅保留", "pick"), ("仅废片", "reject"), ("未标记", "unflagged")]
SORTS = [("最近修改", "mtime_desc"), ("最早修改", "mtime_asc"), ("名称 A–Z", "name_asc"),
         ("名称 Z–A", "name_desc"), ("分辨率从高到低", "resolution_desc")]


class SearchView(QWidget):
    def __init__(self, studio):
        super().__init__()
        self.studio = studio
        self.keyword = ""
        self.records = []
        self.revision = 0
        self.pending = False
        self.initialized = False
        self.timer = QTimer(self, interval=150, singleShot=True)
        self.timer.timeout.connect(self.query)
        outer = QSplitter()
        layout(self).addWidget(outer)
        self.filters = self.build_filters()
        outer.addWidget(self.filters)
        content = QWidget()
        box = layout(content, margin=14, spacing=10)
        self.count = label("0 张", "badge")
        self.filter_button = button("筛选器", glyph="filter")
        self.filter_button.setCheckable(True)
        self.filter_button.setChecked(True)
        self.filter_button.toggled.connect(self.filters.setVisible)
        self.inspector_button = button(glyph="panel", tool=True)
        self.inspector_button.setToolTip("显示 / 隐藏检查器")
        self.inspector_button.setCheckable(True)
        self.inspector_button.setChecked(True)
        self.batch = button("批量标记", glyph="check")
        self.batch.setMenu(self.batch_menu())
        self.xy = button("加入对比池", self.send_xy, glyph="grid")
        box.addLayout(row(label("检索结果", "heading"), self.count, None, self.filter_button, self.batch,
                          self.xy, self.inspector_button))
        self.chosen = label("Ctrl / Shift 多选", "muted")
        self.empty = label("没有匹配的图片", "muted")
        self.cards = Cards(studio.thumbs, width=166, multi=True)
        self.cards.enable_drag("images")
        self.cards.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.cards.customContextMenuRequested.connect(self.result_menu)
        self.cards.selectionModel().currentChanged.connect(self.current_changed)
        self.cards.selectionModel().selectionChanged.connect(self.selection_changed)
        box.addWidget(self.cards, 1)
        self.empty.hide()
        box.addWidget(self.empty)
        box.addLayout(row(self.chosen, None, label("筛选结果来自图库索引", "muted")))
        outer.addWidget(content)
        self.inspector = InspectorPanel(studio)
        self.inspector_button.toggled.connect(self.inspector.setVisible)
        outer.addWidget(self.inspector)
        outer.setStretchFactor(1, 1)
        outer.setSizes([236, 765, 344])
        studio.index_changed.connect(self.refresh_facets)
        studio.annotations_changed.connect(lambda paths: self.schedule())
        self.selection_changed()

    def build_filters(self):
        widget = panel()
        widget.setMinimumWidth(219)
        widget.setMaximumWidth(316)
        shell = layout(widget, margin=12, spacing=8)
        shell.addLayout(row(label("复合筛选", "heading"), None, button("清空", self.clear_filters, role="quiet")))
        scroller = QWidget()
        box = layout(scroller, spacing=6)
        self.positive = labelled(box, "正向词", SearchField("搜索正向 Prompt"))
        self.negative = labelled(box, "负向词", SearchField("搜索负向 Prompt"))
        box.addWidget(rule())
        self.model = labelled(box, "底模", combo([("所有底模", "")]))
        self.lora = labelled(box, "LoRA", combo([("所有 LoRA", "")]))
        self.sampler = labelled(box, "采样器", combo([("所有采样器", "")]))
        box.addWidget(rule())
        self.orientation = labelled(box, "画幅方向", Segments(ORIENTATIONS))
        box.addWidget(label("最小分辨率", "muted"))
        self.min_width, self.min_height = number(0, 32000, 0), number(0, 32000, 0)
        self.min_width.setToolTip("最小宽度")
        self.min_height.setToolTip("最小高度")
        self.min_width.setSpecialValueText("不限")
        self.min_height.setSpecialValueText("不限")
        box.addLayout(row(self.min_width, label("×", "muted"), self.min_height))
        self.workflow = QCheckBox("仅看含工作流")
        box.addWidget(self.workflow)
        box.addWidget(rule())
        self.flag = labelled(box, "标记", combo(FLAGS))
        self.sort = labelled(box, "排序", combo(SORTS))
        self.trash = button("批量移入回收站", self.recycle_rejects, glyph="trash")
        self.trash.hide()
        box.addWidget(self.trash)
        box.addStretch()
        shell.addWidget(scroll(scroller), 1)
        for item in (self.positive, self.negative):
            item.textChanged.connect(self.schedule)
        for item in (self.model, self.lora, self.sampler, self.flag, self.sort):
            item.currentIndexChanged.connect(self.schedule)
        for item in (self.min_width, self.min_height):
            item.valueChanged.connect(self.schedule)
        self.workflow.toggled.connect(self.schedule)
        self.orientation.changed.connect(self.schedule)
        return widget

    def batch_menu(self):
        menu = QMenu(self)
        for title, flag in (("标记保留", "pick"), ("标记废片", "reject"), ("清除标记", "")):
            menu.addAction(title, lambda flag=flag: self.mark(flag=flag))
        return menu

    def mark(self, **values):
        self.studio.annotate(self.cards.selected_paths(), **values)

    def result_menu(self, point):
        index = self.cards.indexAt(point)
        if index.isValid():
            entry = self.cards.data_model.entries[index.row()]
            menu = QMenu(self.cards)
            menu.addAction("在图库中打开", lambda: self.studio.locate_in_library(entry.path))
            menu.exec(self.cards.viewport().mapToGlobal(point))
            menu.deleteLater()

    def current_changed(self, *_):
        current = self.cards.current_entry()
        self.inspector.set_path(current.path if current else None)

    def selection_changed(self, *_):
        count = len(self.cards.selectedIndexes())
        self.chosen.setText(f"已选 {count} 张  ·  Ctrl / Shift 多选" if count else "Ctrl / Shift 多选")
        self.batch.setEnabled(count > 0)
        self.xy.setEnabled(count > 0)

    def filter_spec(self):
        return dict(keyword=self.keyword, positive_query=self.positive.text(), negative_query=self.negative.text(),
                    model=self.model.currentData(), lora=self.lora.currentData(), sampler=self.sampler.currentData(),
                    orientation=self.orientation.value(), min_width=self.min_width.value() or None,
                    min_height=self.min_height.value() or None, has_workflow=True if self.workflow.isChecked() else None,
                    flag=self.flag.currentData(), sort_by=self.sort.currentData())

    def set_search(self, text):
        self.keyword = text
        self.schedule()

    def schedule(self, *_):
        self.revision += 1
        self.pending = True
        self.timer.start()
        self.trash.setVisible(self.flag.currentData() == "reject")
        self.trash.setEnabled(False)

    def refresh_facets(self):
        def done(facets, error):
            if error:
                return self.studio.notify(str(error), "danger")
            for widget, group, placeholder in ((self.model, "models", "所有底模"), (self.lora, "loras", "所有 LoRA"),
                                               (self.sampler, "samplers", "所有采样器")):
                val = widget.currentData()
                with QSignalBlocker(widget):
                    widget.clear()
                    widget.addItem(placeholder, "")
                    for item in facets[group]:
                        widget.addItem(f"{item['name']} · {item['count']}", item["name"])
                    if val and widget.findData(val) < 0:
                        widget.addItem(f"{val} · 0", val)
                    select(widget, val)
            self.schedule()

        self.studio.jobs.run(lambda progress: self.studio.index.facets(), done)

    def query(self):
        self.initialized = True
        revision, spec = self.revision, self.filter_spec()

        def done(results, error):
            if revision != self.revision:
                return
            self.pending = False
            if error:
                return self.studio.notify(str(error), "danger")
            self.records = results
            self.cards.set_entries([photo_entry(Path(rec["orig_path"]), rec, rec["mtime_ns"], rec["kind"])
                                    for rec in results], preserve=True)
            self.current_changed()
            self.selection_changed()
            self.count.setText(f"{len(results)} 张")
            self.empty.setVisible(not results)
            self.trash.setEnabled(bool(results))
            self.studio.refresh_header()

        self.studio.jobs.run(lambda progress: self.studio.index.query(spec), done)

    def clear_filters(self):
        self.studio.clear_search()
        for widget in (self.positive, self.negative):
            widget.clear()
        for widget in (self.model, self.lora, self.sampler, self.flag, self.sort):
            widget.setCurrentIndex(0)
        self.min_width.setValue(0)
        self.min_height.setValue(0)
        self.workflow.setChecked(False)
        self.orientation.set_value("")
        self.schedule()

    def filter_lora(self, name):
        self.clear_filters()
        if self.lora.findData(name) < 0:
            self.lora.addItem(name, name)
        select(self.lora, name)

    def send_xy(self):
        self.studio.add_xy(self.cards.selected_paths(), True)

    def recycle_rejects(self):
        if self.pending or self.flag.currentData() != "reject":
            return
        paths = self.cards.selected_paths() or [Path(record["orig_path"]) for record in self.records]
        if not paths:
            return
        if not confirm(self, "将废片移入回收站", f"将 {len(paths)} 个已标记为废片的媒体文件移入回收站？\n同名 TXT 会保留。"):
            return
        roots = tuple(self.studio.settings.roots)
        self.trash.setEnabled(False)

        def work(progress):
            removed, errors = 0, []
            for path in paths:
                try:
                    record = self.studio.index.get_record(path)
                    if not record or record["flag"] != "reject":
                        raise ValueError("废片标记已变化")
                    recycle_file(path, roots)
                except (OSError, ValueError) as error:
                    errors.append(f"{path.name} · {error}")
                else:
                    removed += 1
            return removed, errors

        def done(result, error):
            self.trash.setEnabled(True)
            if error:
                return error_dialog(self, "回收失败", error)
            removed, errors = result
            self.studio.notify(f"已将 {removed} 项移入回收站", "success")
            if errors:
                error_dialog(self, "部分文件无法移入回收站", "\n".join(errors))
            self.studio.scan_library()

        self.studio.jobs.run(work, done)
